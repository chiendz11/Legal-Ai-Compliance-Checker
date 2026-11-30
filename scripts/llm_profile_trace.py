"""Opt-in metadata recorder for the isolated Ollama workload harness."""

import json
import re
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from math import ceil
from time import monotonic
from uuid import uuid4

import httpx
from jsonschema.validators import validator_for
from legal_checker.modules.documents import ollama_client as documents
from legal_checker.modules.recommendations.personalization import (
    client as recommendations,
)
from legal_checker.shared.llm import ollama_client as compliance
from legal_checker.shared.llm.audit import audit_llm_call, payload_sha256
from legal_checker.shared.llm.types import LlmClientError

MODULE = {"DOCUMENT_INTELLIGENCE": "C02", "COMPLIANCE": "C07", "C11": "C11"}
PROFILERS = (
    (documents, documents.DocumentModelError),
    (compliance, LlmClientError),
    (recommendations, recommendations.C11ModelError),
)


def json_chars(data):
    return (
        len(json.dumps(data, ensure_ascii=False, default=str))
        if data is not None
        else 0
    )


def classify(prompt, payload):
    if "REPAIR" in prompt:
        return "repair"
    if "FULL_DOCUMENT_REVIEW" in prompt:
        return "document_review"
    if "ADVERSE" in prompt:
        return "adverse_recheck"
    if "MICRO_NLG" in prompt:
        return "micro_nlg"
    if payload.get("batch_id") and "criteria" in payload:
        return "document_review"
    return "primary"


def unit_ids(payload):
    if "criteria" in payload:
        return [
            row.get("criterion_alias") or criterion_id(row)
            for row in payload["criteria"]
        ]
    unit = criterion_id(payload) or next(
        (
            payload[key]
            for key in ("tieu_chi_id", "source_id", "khuyen_nghi_ca_id")
            if key in payload
        ),
        None,
    )
    return [unit] if unit else []


def criterion_id(payload):
    criterion = payload.get("criterion")
    return criterion.get("tieu_chi_id") if isinstance(criterion, dict) else None


def payload_sizes(payload):
    items = payload.get("criteria", [payload])
    contract = sum(json_chars(item.get("selected_contract_evidence")) for item in items)
    contract += sum(
        json_chars(payload.get(key)) for key in ("source_catalog", "chunks", "text")
    )
    if not payload.get("source_catalog"):
        contract = max(
            contract, sum(json_chars(item.get("quote_catalog")) for item in items)
        )
    legal = sum(
        json_chars(item.get(key))
        for item in items
        for key in (
            "legal_article",
            "legal_document",
            "related_legal_articles",
            "requirement_version",
            "decision_rules",
            "exceptions",
        )
    ) + json_chars(payload.get("legal_article_catalog"))
    return contract, legal


class Trace:
    def __init__(self, output, *, max_per_kind, token_cap, deadline):
        self.output = output
        self.max_per_kind = max_per_kind
        self.token_cap = token_cap
        self.deadline = deadline
        self.scope = ContextVar("ollama_profile_scope", default=None)

    def begin(self, case_id, pdf_name, variant, configured):
        self.case = {
            "case_id": case_id,
            "pdf": pdf_name,
            "variant": variant,
            **configured,
        }
        self.calls = Counter()
        self.retries = Counter()
        self.reserved = 0
        self.started = monotonic()
        self.inventory = {}

    def write(self, kind, **values):
        row = {
            "event": kind,
            "time_utc": datetime.now(UTC).isoformat(),
            **self.case,
            **values,
        }
        with self.output.open("a", encoding="utf-8") as out:
            out.write(json.dumps(row, ensure_ascii=False) + "\n")

    def response(self, response):
        url = response.request.url
        if url.host != "127.0.0.1" or url.port not in (11434, 11435):
            return
        if url.path == "/api/tags":
            self.write(
                "provider_metadata",
                http_status=response.status_code,
                endpoint=url.path,
                stage=None,
            )
            return
        row = self.scope.get()
        if row is None or url.path != "/api/chat":
            return
        row["http_status"] = response.status_code
        response.read()
        try:
            data = response.json()
        except ValueError:
            return
        for key in (
            "done",
            "done_reason",
            "prompt_eval_count",
            "prompt_eval_cached_count",
            "eval_count",
            "prompt_eval_duration",
            "eval_duration",
            "total_duration",
            "load_duration",
        ):
            row[key] = data.get(key)
        message = data.get("message") or {}
        content = message.get("content") or ""
        row["thinking_chars"] = len(message.get("thinking") or "")
        row["thinking_tokens"] = data.get("thinking_eval_count")
        if isinstance(content, str):
            row["response_chars"] = len(content)
            row["trailing_whitespace_chars"] = len(content) - len(content.rstrip())
        if response.is_error:
            error = str(data.get("error", "")).casefold()
            row["failure_class"] = (
                "PROVIDER_CONTEXT_LIMIT" if "context length" in error else "HTTP_ERROR"
            )
        elif data.get("done_reason") == "length":
            row["failure_class"] = "OUTPUT_TRUNCATED"
        try:
            parsed = json.loads(content)
        except (ValueError, TypeError):
            row.update(json_valid=False, schema_valid=False)
        else:
            schema = row["schema"]
            row.update(
                json_valid=True,
                schema_valid=validator_for(schema)(schema).is_valid(parsed),
            )
            expected = row.get("expected_aliases")
            if (
                expected
                and isinstance(parsed, dict)
                and isinstance(parsed.get("proposals"), list)
            ):
                returned = [
                    item.get("item_id") if isinstance(item, dict) else None
                    for item in parsed["proposals"]
                ]
                present = [alias for alias in returned if isinstance(alias, str)]
                row["alias_coverage"] = len(set(expected).intersection(present))
                row["duplicate_aliases"] = len(present) - len(set(present))
                row["foreign_or_invalid_aliases"] = sum(
                    alias not in expected for alias in returned
                )

    def recorder(self, error_type):
        @contextmanager
        def wrap(sink, **kwargs):
            ctx, stage = kwargs["context"], MODULE[kwargs["module"]]
            prompt, body = kwargs["prompt_version"], kwargs["input_payload"]
            system, user = (msg["content"] for msg in body["messages"])
            payload = json.loads(user)
            kind, units = classify(prompt, payload), unit_ids(payload)
            grouping = (stage, kind)
            options = body["options"]
            contract, legal = payload_sizes(payload)
            retry_key = (stage, tuple(units), kind)
            previous = self.retries[retry_key]
            self.retries[retry_key] += 1
            row = {
                "run_id": ctx.run_id,
                "runtime_case_id": ctx.ca_id,
                "trace_id": ctx.trace_id,
                "stage": stage,
                "batch_id": payload.get("batch_id") or uuid4().hex,
                "work_unit_ids": units,
                "batch_size": len(units) or None,
                "attempt_type": kind,
                "retry_count": max(previous, int(kind == "repair")),
                "model": body["model"],
                "model_digest": kwargs["model_version"].rpartition("@")[2],
                "prompt_version": prompt,
                "input_sha256": payload_sha256(body),
                "num_ctx": options["num_ctx"],
                "num_predict": options["num_predict"],
                "system_chars": len(system),
                "workload_chars": len(user),
                "estimated_input_tokens_chars_div3": ceil(
                    (len(system) + len(user)) / 3
                ),
                "contract_evidence_chars": contract,
                "legal_evidence_chars": legal,
                "remaining_profiling_call_budget": None
                if self.max_per_kind is None
                else max(0, self.max_per_kind - self.calls[grouping]),
                "transport_attempt": False,
                "evidence_validation": "SEE_WORK_UNIT_EVENTS",
            }
            charge = options["num_ctx"] + options["num_predict"]
            if self.max_per_kind is not None and (
                self.calls[grouping] >= self.max_per_kind
                or self.reserved + charge > self.token_cap
                or monotonic() - self.started > self.deadline
            ):
                self.write("llm_request", **row, failure_class="PROFILING_GUARD")
                raise error_type("PROFILING_GUARD")
            self.calls[grouping] += 1
            self.reserved += charge
            start = monotonic()
            schema = body["format"]
            row["schema"] = schema
            expected = [
                item["item_id"]
                for item in payload.get("criteria", [])
                if "item_id" in item
            ]
            if expected:
                row["expected_aliases"] = expected
            token = self.scope.set(row)
            try:
                with audit_llm_call(sink, **kwargs) as call:
                    row.update(x02_call_id=call.call_id, transport_attempt=True)
                    yield call
            except Exception as exc:
                row["adapter_error"] = getattr(exc, "code", type(exc).__name__)
                row.setdefault("failure_class", row["adapter_error"])
                raise
            finally:
                self.scope.reset(token)
                row.pop("schema")
                self.write(
                    "llm_request", **row, latency_s=round(monotonic() - start, 6)
                )

        return wrap

    def install(self):
        original_init = httpx.Client.__init__

        def observed_init(client, *args, **kwargs):
            hooks = dict(kwargs.get("event_hooks") or {})
            hooks["response"] = [*hooks.get("response", []), self.response]
            kwargs["event_hooks"] = hooks
            original_init(client, *args, **kwargs)

        httpx.Client.__init__ = observed_init
        for module, error_type in PROFILERS:
            module.audit_llm_call = self.recorder(error_type)

        from legal_checker.modules.compliance import llm_observations as observations
        from legal_checker.modules.documents import semantic_extractor as semantic

        package = observations._package
        analyze = observations.LLMObservationProvider.analyze

        def observed_package(request, knowledge, owner, criterion, *args, **kwargs):
            payload, selected = package(
                request, knowledge, owner, criterion, *args, **kwargs
            )
            evidence, law = payload_sizes(payload)
            cid = criterion["tieu_chi_id"]
            self.inventory[cid] = {
                "selected_chunks": len(selected),
                "serialized_payload_chars": json_chars(payload),
                "contract_evidence_chars": evidence,
                "legal_evidence_chars": law,
                "exceptions": len(payload.get("exceptions", [])),
            }
            return payload, selected

        def observed_analyze(provider, request, *args, **kwargs):
            result = analyze(provider, request, *args, **kwargs)
            active = provider.criterion_ids
            for item in result.analyses:
                cid = item.tieu_chi_id
                if active is None or cid in active:
                    self.write(
                        "c07_work_unit",
                        stage="C07",
                        run_id=request.run_id,
                        work_unit_id=cid,
                        reason=item.error_code,
                        proposed=item.proposal is not None,
                        evidence_checked=item.observation_proposal is not None,
                        finding=item.observation.proposed_finding,
                        **self.inventory.get(cid, {}),
                    )
            return result

        observations._package = observed_package
        observations.LLMObservationProvider.analyze = observed_analyze

        extract = semantic.SemanticDocumentExtractor.extract

        def observed_extract(extractor, chunks, profile, ctx, **kwargs):
            result = extract(extractor, chunks, profile, ctx, **kwargs)
            options = extractor.options
            requested = set(options.fields)
            if not options.recheck_existing:
                requested.difference_update(
                    fact.ten_truong
                    for fact in profile.facts
                    if fact.gia_tri_chuan_json is not None
                )
            counts = Counter(proposal.source_id for proposal in result.proposals)
            sources = {event.get("source_id") for event in result.diagnostics}
            eligible = 0
            for chunk in chunks:
                text = chunk.noi_dung[: options.max_chars]
                fields = sorted(
                    key
                    for key in requested
                    if re.search(semantic.FIELDS[key], text, re.IGNORECASE)
                )
                if fields:
                    eligible += 1
                    self.write(
                        "c02_work_unit",
                        stage="C02",
                        run_id=ctx.run_id,
                        work_unit_id=chunk.doan_id,
                        requested_fields=fields,
                        candidate_chars=len(text),
                        processed=chunk.doan_id in sources,
                        accepted_proposals=counts[chunk.doan_id],
                    )
            self.write(
                "c02_inventory",
                stage="C02",
                run_id=ctx.run_id,
                eligible_windows=eligible,
                configured_window_budget=options.max_calls,
            )
            return result

        semantic.SemanticDocumentExtractor.extract = observed_extract
