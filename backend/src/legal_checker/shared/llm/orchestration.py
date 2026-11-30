"""Run-local admission, resource accounting and metadata for native Ollama calls."""

import json
import logging
from collections import Counter, defaultdict
from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import wraps
from hashlib import sha256
from math import isfinite
from pathlib import Path
from threading import Lock
from time import monotonic, sleep
from types import MappingProxyType

from legal_checker.shared.llm.audit import payload_sha256

log = logging.getLogger(__name__)
_slot = Lock()
_run = ContextVar("llm_run_budget", default=None)
_attempt = ContextVar("llm_attempt", default=None)
_recovery = ContextVar("llm_recovery", default=None)

# Names also define independent resource reservations. Recovery cannot borrow primary funds.
STAGES = MappingProxyType(
    {
        "c02": "C02",
        "semantic": "C07",
        "full_review": "C07",
        "adverse_recheck": "C07",
        "micro_nlg": "C07",
        "recovery": "C07",
        "c11": "C11",
    }
)
_TRANSPORT_ERRORS = {"CONNECTION_ERROR", "DOCUMENT_LLM_UNAVAILABLE", "C11_MODEL_UNAVAILABLE"}
_CONNECT_RETRY = "PRE_DISPATCH_CONNECT_RETRY"
_CONNECT_BACKOFF_SECONDS = 0.25


@dataclass(frozen=True)
class DeploymentProfile:
    model: str = "qwen3.5:4b-q4_K_M"
    digest: str = "d8b0f5e9760cd1682034f292d7ef72ec46f432149be0df7574bf2d6e92e38c04"
    c07_context: int = 32768
    c07_output: int = 4096
    c07_chars: int = 55000
    c07_timeout: int = 150
    c11_output: int = 1024
    escalation_model: str | None = None
    escalation_digest: str | None = None
    escalation_context: int = 14336
    escalation_output: int = 2048
    escalation_chars: int = 22500
    escalation_timeout: int = 240


DEPLOYMENTS = MappingProxyType(
    {
        "qwen35_4b_f16": DeploymentProfile(),
        "qwen35_tiered_4b_9b": DeploymentProfile(
            escalation_model="qwen3.5:9b-q4_K_M",
            escalation_digest="56671c2ab9385f9cfcb404638e32cd62d88e3501d44822208363c010179a3c90",
            escalation_context=14336,
            escalation_output=2048,
            escalation_chars=22500,
            escalation_timeout=240,
        ),
    }
)


@dataclass(frozen=True)
class Limit:
    calls: int
    tokens: int
    seconds: float

    def __post_init__(self):
        if (
            type(self.calls) is not int
            or type(self.tokens) is not int
            or self.calls < 0
            or self.tokens < 0
            or not isfinite(self.seconds)
            or self.seconds < 0
        ):
            raise ValueError("Invalid orchestration budget")


class QwenEstimator:
    """Count local Qwen chat framing with a separate conservative schema allowance."""

    def __init__(self, tokenizer_path, tokenizer_sha256):
        from tokenizers import Tokenizer

        raw = Path(tokenizer_path).read_bytes()
        if sha256(raw).hexdigest() != tokenizer_sha256:
            raise ValueError("Pinned Ollama tokenizer checksum mismatch")
        self.tokenizer = Tokenizer.from_str(raw.decode("utf-8"))

    def estimate(self, body):
        frame = (
            "".join(
                f"<|im_start|>{message['role']}\n{message['content']}<|im_end|>\n"
                for message in body["messages"]
            )
            + "<|im_start|>assistant\n<think>\n\n</think>\n\n"
        )
        encode = self.tokenizer.encode
        measured = len(encode(frame, add_special_tokens=False).ids)
        schema = json.dumps(body.get("format", {}), ensure_ascii=False, separators=(",", ":"))
        return measured, len(encode(schema, add_special_tokens=False).ids)


@dataclass(frozen=True)
class Policy:
    run: Limit
    limits: Mapping[str, Limit]
    mode: str = "workload"
    estimator: QwenEstimator | None = None
    margin: int = 0
    deployment: str = "qwen35_4b_f16"
    optional_c11_borrow: bool = False

    def __post_init__(self):
        if self.mode not in {"static", "workload"} or self.deployment not in DEPLOYMENTS:
            raise ValueError("Invalid LLM orchestration policy")
        if self.mode == "workload" and self.estimator is None:
            raise ValueError("Workload orchestration requires a pinned tokenizer")
        if type(self.margin) is not int or self.margin < 0 or set(self.limits) != set(STAGES):
            raise ValueError("Invalid orchestration margin or call-kind limits")
        for key in ("calls", "tokens", "seconds"):
            total = getattr(self.run, key)
            if total <= 0 or sum(getattr(limit, key) for limit in self.limits.values()) > total:
                raise ValueError(f"Orchestration {key} reservations exceed global limit")
        object.__setattr__(self, "limits", MappingProxyType(dict(self.limits)))

    @classmethod
    def load(cls, path):
        path = Path(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        tokenizer_path = data.pop("tokenizer_path", None)
        tokenizer_sha = data.pop("tokenizer_sha256", None)
        return cls(
            run=Limit(**data.pop("run")),
            limits={kind: Limit(**limit) for kind, limit in data.pop("limits").items()},
            estimator=QwenEstimator(path.parent / tokenizer_path, tokenizer_sha)
            if tokenizer_path
            else None,
            **data,
        )


class RunBudget:
    def __init__(self, policy, context, contract_id, *, restart=False, clock=monotonic):
        self.policy = policy
        self.context = context
        self.contract_id = contract_id
        self.restart = restart
        self.clock = clock
        self.start = clock()
        self.by_kind = defaultdict(Counter)
        self.total = Counter()
        self.plans = {}
        self.seen = set()
        self.undispatched = set()
        self.last_call = {}

    def emit(self, name, **data):
        log.info(
            name,
            extra={
                "run_id": self.context.run_id,
                "ca_id": self.context.ca_id,
                "trace_id": self.context.trace_id,
                "llm": {"contract_id": self.contract_id, **data},
            },
        )

    def remaining(self, kind):
        usage = self.by_kind[kind]
        limit = self.policy.limits[kind]
        global_remaining = {
            "calls": self.policy.run.calls - self.total["calls"],
            "tokens": self.policy.run.tokens - self.total["tokens"],
            "seconds": self.policy.run.seconds - (self.clock() - self.start),
        }
        stage = {key: getattr(limit, key) - usage[key] for key in global_remaining}
        if kind == "c11" and self.policy.optional_c11_borrow:
            # C11 runs after all required legal stages and obeys its own work-unit limit.
            stage = dict(global_remaining)
        planned = self.plans.get(kind)
        if (
            self.policy.mode == "workload"
            and planned
            and kind
            in {
                "c02",
                "semantic",
                "full_review",
                "c11",
            }
        ):
            stage["calls"] = min(stage["calls"], planned["batches"] - usage["calls"])
        return stage, global_remaining

    def summary(self):
        stage_data = {}
        for kind in STAGES:
            tally = dict(self.by_kind[kind])
            plan = self.plans.get(kind, {})
            stage_data[kind] = {
                **tally,
                **plan,
                "remaining_work_units": max(
                    0, plan.get("planned_work_units", 0) - tally.get("completed_work_units", 0)
                ),
            }
        return {
            "mode": self.policy.mode,
            "global": dict(self.total),
            "stages": stage_data,
            "elapsed_seconds": round(self.clock() - self.start, 3),
            "restart": self.restart,
        }


@contextmanager
def run_scope(policy, context, contract_id, *, restart=False):
    budget = RunBudget(policy, context, contract_id, restart=restart) if policy else None
    token = _run.set(budget)
    try:
        yield budget
    finally:
        _run.reset(token)
        if budget:
            budget.emit("llm_run_budget", **budget.summary())


def workload_enabled():
    budget = _run.get()
    return budget is not None and budget.policy.mode == "workload"


def active():
    return _run.get() is not None


def model_matches(model_version):
    budget = _run.get()
    if budget is None:
        return True
    deployment = DEPLOYMENTS[budget.policy.deployment]
    allowed = {f"{deployment.model}@{deployment.digest}"}
    if deployment.escalation_model and deployment.escalation_digest:
        allowed.add(f"{deployment.escalation_model}@{deployment.escalation_digest}")
    return model_version in allowed


def plan(kind, *, eligible, work_units, batches):
    budget = _run.get()
    if budget:
        planned = dict(eligible_work_units=eligible, planned_work_units=work_units, batches=batches)
        budget.plans[kind] = planned
        budget.emit("llm_stage_plan", kind=kind, stage=STAGES[kind], **planned)


def outcome(kind, **counts):
    budget = _run.get()
    if budget:
        budget.by_kind[kind].update(counts)


def decision(kind, unit, status, *, error=None, **details):
    """Link module validation to the prior native request without emitting response text."""
    budget = _run.get()
    if budget:
        budget.emit(
            "llm_work_unit",
            kind=kind,
            stage=STAGES[kind],
            work_unit_id=unit,
            status=status,
            error=error,
            x02_call_id=budget.last_call.get((kind, unit)),
            **details,
        )


@contextmanager
def recovery(reason):
    token = _recovery.set(reason)
    try:
        yield
    finally:
        _recovery.reset(token)


def connect_failure(error):
    """Mark failures during connection establishment, before a request can be sent."""
    row = _attempt.get()
    if row is not None:
        error.before_dispatch = row["attempt_type"] == "primary"
        row["failure"] = "TRANSPORT_CONNECT_ERROR"
    return error


def retry_connect(complete):
    """Allow one native retry charged to recovery, without replaying a possible generation."""

    @wraps(complete)
    def wrapped(*args, **kwargs):
        try:
            return complete(*args, **kwargs)
        except Exception as error:
            if (
                not workload_enabled()
                or not getattr(error, "before_dispatch", False)
                or _recovery.get() is not None
            ):
                raise
            stage, run = _run.get().remaining("recovery")
            if (
                min(stage["calls"], run["calls"]) <= 0
                or min(stage["seconds"], run["seconds"]) <= _CONNECT_BACKOFF_SECONDS
            ):
                raise
            sleep(_CONNECT_BACKOFF_SECONDS)
            with recovery(_CONNECT_RETRY):
                return complete(*args, **kwargs)

    return wrapped


def _call_kind(module, prompt):
    if module == "DOCUMENT_INTELLIGENCE":
        return "c02"
    if module == "C11":
        return "c11"
    if "FULL_DOCUMENT_REVIEW" in prompt:
        return "full_review"
    if "ADVERSE" in prompt:
        return "adverse_recheck"
    if "MICRO_NLG" in prompt:
        return "micro_nlg"
    return "semantic"


def _units(payload):
    items = payload.get("criteria", [payload])
    result = []
    for item in items:
        criterion = item.get("criterion")
        unit = item.get("criterion_alias") or (
            criterion.get("tieu_chi_id") if isinstance(criterion, dict) else None
        )
        unit = unit or next(
            (item[k] for k in ("tieu_chi_id", "source_id", "khuyen_nghi_ca_id") if k in item), None
        )
        if isinstance(unit, str):
            result.append(unit)
    return result


@contextmanager
def admit(body, *, module, model_version, prompt_version, error):
    budget = _run.get()
    if budget is None:
        yield
        return
    policy = budget.policy
    body.update(truncate=False, shift=False)
    payload = json.loads(body["messages"][-1]["content"])
    recovered = _recovery.get() or ("EXISTING_REPAIR" if "_REPAIR" in prompt_version else None)
    task_kind = _call_kind(module, prompt_version)
    kind = "recovery" if recovered else task_kind
    counts = budget.by_kind[kind]
    counts["logical_intents"] += 1
    budget.total["logical_intents"] += 1
    context_size, output = (body["options"][k] for k in ("num_ctx", "num_predict"))
    units = _units(payload)
    fingerprint = payload_sha256(body)
    row = {
        "kind": kind,
        "work_kind": task_kind,
        "stage": STAGES[task_kind],
        "work_unit_ids": units,
        "batch_id": payload.get("batch_id") or fingerprint[:16],
        "model_version": model_version,
        "provider": "OLLAMA_LOCAL",
        "prompt_version": prompt_version,
        "input_sha256": fingerprint,
        "num_ctx": context_size,
        "num_predict": output,
        "recovery_reason": recovered,
        "attempt_type": (
            "transport_retry"
            if recovered == _CONNECT_RETRY
            else "recovery"
            if recovered
            else "primary"
        ),
        "admitted": False,
    }

    def fail(code):
        counts[code] += 1
        budget.total[code] += 1
        row["failure"] = code
        budget.emit("llm_request", **row)
        raise error(code)

    if not model_matches(model_version):
        fail("MODEL_PROFILE_MISMATCH")
    if budget.restart:
        fail("RESTART_LLM_DISABLED")
    stage, run = budget.remaining(kind)
    row.update(stage_remaining=stage, run_remaining=run)
    if min(stage["seconds"], run["seconds"]) <= 0:
        fail("DEADLINE_EXCEEDED")
    if min(stage["calls"], run["calls"]) <= 0:
        fail("CALL_BUDGET_EXHAUSTED")
    if fingerprint in budget.seen and not (
        recovered == _CONNECT_RETRY and fingerprint in budget.undispatched
    ):
        fail("DUPLICATE_LLM_REQUEST")
    if policy.estimator is not None:
        framed, schema = policy.estimator.estimate(body)
        row.update(
            estimated_input_tokens=framed,
            schema_allowance_tokens=schema,
            safety_margin_tokens=policy.margin,
        )
        if policy.mode == "workload" and framed + schema + output + policy.margin > context_size:
            fail("TOKEN_PREFLIGHT_LIMIT")
    # Reserve the entire negotiated window until actual usage is known.
    if min(stage["tokens"], run["tokens"]) < context_size:
        fail("TOKEN_BUDGET_EXHAUSTED")
    if not _slot.acquire(timeout=min(stage["seconds"], run["seconds"])):
        fail("DEADLINE_EXCEEDED")
    start = budget.clock()
    try:
        stage, run = budget.remaining(kind)
        left = min(stage["seconds"], run["seconds"])
        if left <= 0:
            fail("DEADLINE_EXCEEDED")
        budget.seen.add(fingerprint)
        budget.undispatched.discard(fingerprint)
        row.update(admitted=True, deadline=start + left, admitted_work_units=len(units))
        counts.update(calls=1, admitted_work_units=len(units))
        budget.total.update(calls=1)
        token = _attempt.set(row)
        try:
            yield
        except BaseException as exc:
            code = getattr(exc, "code", type(exc).__name__)
            row["adapter_error"] = code
            row.setdefault("failure", "TRANSPORT_ERROR" if code in _TRANSPORT_ERRORS else code)
            if kind != "recovery" and getattr(exc, "before_dispatch", False):
                budget.undispatched.add(fingerprint)
            raise
        finally:
            _attempt.reset(token)
            elapsed = budget.clock() - start
            usage = [row.get(key) for key in ("prompt_eval_count", "eval_count")]
            charged = sum(usage) if all(type(n) is int and n >= 0 for n in usage) else context_size
            counts.update(tokens=charged, seconds=elapsed)
            budget.total.update(tokens=charged, inference_seconds=elapsed)
            if row.get("failure"):
                counts[row["failure"]] += 1
            if call_id := row.get("x02_call_id"):
                for unit in units:
                    budget.last_call[task_kind, unit] = call_id
            row.pop("deadline")
            budget.emit("llm_request", latency_s=round(elapsed, 6), **row)
    finally:
        _slot.release()


def bind_audit(call):
    row = _attempt.get()
    if row is not None:
        row["x02_call_id"] = call.call_id


def audit_attempt():
    return 2 if _recovery.get() == _CONNECT_RETRY else 1


def timeout(default, path, error):
    budget = _run.get()
    if budget is None:
        return default
    row = _attempt.get()
    left = (row["deadline"] if row else budget.start + budget.policy.run.seconds) - budget.clock()
    if left <= 0 or budget.restart:
        raise error("RESTART_LLM_DISABLED" if budget.restart else "DEADLINE_EXCEEDED")
    if path == "/api/tags":
        budget.total["metadata_requests"] += 1
    if path == "/api/chat" and row is not None:
        row["transport_attempt"] = True
        budget.by_kind[row["kind"]]["physical_chat_attempts"] += 1
        budget.total["physical_chat_attempts"] += 1
        if row["attempt_type"] == "transport_retry":
            budget.by_kind[row["kind"]]["transport_retries"] += 1
            budget.total["transport_retries"] += 1
    return min(default, left)


def observe_http(response, error):
    row = _attempt.get()
    if row is None:
        return
    row["http_status"] = response.status_code
    if not response.is_error:
        return
    raw = next(response.iter_bytes(chunk_size=4096), b"")
    try:
        message = str(json.loads(raw).get("error", "")).casefold()
    except (ValueError, AttributeError):
        message = ""
    if response.status_code == 400 and ("context length" in message or "context window" in message):
        raise error("PROVIDER_CONTEXT_LIMIT")
    if "out of memory" in message or "cuda oom" in message:
        raise error("OOM")
    raise error("PROVIDER_ERROR")


def observe_native(result, schema, error):
    row = _attempt.get()
    if row is None:
        return
    for key in (
        "prompt_eval_count",
        "eval_count",
        "done_reason",
        "load_duration",
        "prompt_eval_duration",
        "eval_duration",
        "total_duration",
    ):
        row[key] = result.get(key)
    if row.get("estimated_input_tokens") is not None and type(row["prompt_eval_count"]) is int:
        row["input_residual_tokens"] = row["prompt_eval_count"] - row["estimated_input_tokens"]
    if result.get("done_reason") == "length":
        row["failure"] = "OUTPUT_TRUNCATED"
        if workload_enabled():
            raise error("OUTPUT_TRUNCATED")
        return
    if result.get("done_reason") != "stop" or result.get("done") is not True:
        row["failure"] = "INCOMPLETE_RESPONSE"
        return
    from jsonschema.validators import validator_for

    message = result.get("message")
    try:
        parsed = json.loads(message.get("content") if isinstance(message, dict) else "")
    except (ValueError, TypeError):
        row["json_valid"] = False
        row["failure"] = "INVALID_JSON"
    else:
        row["json_valid"] = True
        row["schema_valid"] = validator_for(schema)(schema).is_valid(parsed)
        if not row["schema_valid"]:
            row["failure"] = "SCHEMA_VALIDATION_FAILED"
