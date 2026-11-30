"""Admission and native transport contracts for the measured Ollama profile."""

import json
from collections import Counter
from functools import partial
from types import SimpleNamespace

import httpx
import pytest

from legal_checker.modules.documents.ollama_client import (
    DocumentModelError,
    OllamaDocumentClient,
    OllamaOptions,
)
from legal_checker.shared.contracts.common import Context
from legal_checker.shared.llm import orchestration as o
from legal_checker.shared.llm.audit import payload_sha256
from legal_checker.shared.llm.ollama_client import OllamaComplianceClient, OllamaComplianceSettings
from legal_checker.shared.llm.types import LlmClientError

DEPLOYMENT = o.DEPLOYMENTS["qwen35_4b_f16"]
MODEL_VERSION = f"{DEPLOYMENT.model}@{DEPLOYMENT.digest}"
CTX = Context(
    ca_id="CA_1",
    phien_ban_id="P1",
    rule_version="R1",
    legal_knowledge_version="L1",
    knowledge_snapshot_sha256="a" * 64,
    run_id="RUN_1",
    trace_id="TRACE_1",
)


def policy(*, estimate=800, clocks=10, margin=8, mode="workload"):
    return o.Policy(
        o.Limit(7, 7 * 4096, 7 * clocks),
        {key: o.Limit(1, 4096, clocks) for key in o.STAGES},
        mode=mode,
        estimator=SimpleNamespace(estimate=lambda body: (estimate, 20)),
        margin=margin,
    )


def admission(name="C07_SEMANTIC_V16", unit="a", ctx=1024):
    return o.admit(
        {
            "options": {"num_ctx": ctx, "num_predict": 128},
            "format": {},
            "messages": [{"content": '{"tieu_chi_id":"' + unit + '"}'}],
        },
        module="COMPLIANCE",
        model_version=MODEL_VERSION,
        prompt_version=name,
        error=LlmClientError,
    )


def response_record(prompt=700, output=50, reason="stop"):
    o.observe_native(
        {
            "done": True,
            "done_reason": reason,
            "prompt_eval_count": prompt,
            "eval_count": output,
            "message": {"content": "{}"},
        },
        {},
        LlmClientError,
    )


def test_token_reservation_rejects_before_chat_and_includes_schema_and_margin():
    with o.run_scope(policy(estimate=900), CTX, "contract") as budget:
        with pytest.raises(LlmClientError, match="TOKEN_PREFLIGHT_LIMIT"), admission():
            pytest.fail("must not send a known-overflowing body")
        assert budget.total == Counter(logical_intents=1, TOKEN_PREFLIGHT_LIMIT=1)
    with o.run_scope(policy(estimate=900, mode="static"), CTX, "contract"), admission():
        response_record()


def test_full_review_recovery_and_adverse_cannot_spend_semantic_reservation():
    with o.run_scope(policy(), CTX, "contract") as budget:
        o.plan("semantic", eligible=10, work_units=10, batches=10)
        o.plan("full_review", eligible=24, work_units=24, batches=2)
        with admission("C07_FULL_DOCUMENT_REVIEW", "tile1"):
            response_record()
        with pytest.raises(LlmClientError, match="CALL_BUDGET_EXHAUSTED"):
            with admission("C07_FULL_DOCUMENT_REVIEW", "tile2"):
                pytest.fail()
        with o.recovery("FULL_REVIEW_SPLIT"), admission("C07_FULL_DOCUMENT_REVIEW", "tile2"):
            response_record()
        with admission("C07_ADVERSE", "criterion"):
            response_record()
        with admission():
            response_record()
        assert budget.total["calls"] == 4
        assert budget.total["tokens"] == 3000
        assert budget.by_kind["semantic"]["calls"] == 1
        assert budget.by_kind["recovery"]["calls"] == 1
        assert budget.summary()["stages"]["full_review"]["remaining_work_units"] == 24


def test_deadline_accounting_metadata_and_cache_do_not_consume_chat(monkeypatch):
    now = [100.0]
    with monkeypatch.context() as patch:
        original = o.RunBudget
        patch.setattr(o, "RunBudget", lambda *a, **k: original(*a, **k, clock=lambda: now[0]))
        with o.run_scope(policy(), CTX, "contract") as budget:
            assert o.timeout(120, "/api/tags", LlmClientError) == 70
            o.outcome("c02", cache_hits=1, completed_work_units=1)
            with admission():
                assert o.timeout(120, "/api/chat", LlmClientError) == 10
                now[0] += 10
                response_record()
            now[0] += 60
            with pytest.raises(LlmClientError, match="DEADLINE_EXCEEDED"), admission(unit="b"):
                pytest.fail()
            assert budget.total["metadata_requests"] == budget.total["calls"] == 1
            assert budget.by_kind["c02"]["cache_hits"] == 1


@pytest.mark.parametrize(
    "status,message,classification",
    [
        (400, "prompt is longer than context length", "PROVIDER_CONTEXT_LIMIT"),
        (400, "request schema failed", "PROVIDER_ERROR"),
        (500, "CUDA out of memory", "OOM"),
    ],
)
def test_provider_error_classification_and_conservative_token_charge(
    status, message, classification
):
    with o.run_scope(policy(), CTX, "contract") as budget:
        with pytest.raises(LlmClientError, match=classification), admission():
            o.observe_http(httpx.Response(status, json={"error": message}), LlmClientError)
        assert budget.total["calls"] == 1
        assert budget.total["tokens"] == 1024


def test_length_usage_is_counted_and_restart_does_not_replay_inference():
    with o.run_scope(policy(), CTX, "contract") as budget:
        with pytest.raises(LlmClientError, match="OUTPUT_TRUNCATED"), admission():
            response_record(output=128, reason="length")
        assert budget.total["tokens"] == 828
    with o.run_scope(policy(), CTX, "contract", restart=True) as budget:
        with pytest.raises(LlmClientError, match="RESTART_LLM_DISABLED"), admission():
            pytest.fail()
        assert budget.total["calls"] == 0


@pytest.mark.parametrize("kind,overflow", [("semantic", 900), ("c02", 3600)])
def test_native_adapter_counts_metadata_separately_and_audits_only_admitted_chat(kind, overflow):
    paths, bodies, audit = [], [], []
    ctx = CTX

    def handle(request):
        paths.append(request.url.path)
        if request.url.path == "/api/tags":
            return httpx.Response(
                200, json={"models": [{"name": DEPLOYMENT.model, "digest": DEPLOYMENT.digest}]}
            )
        bodies.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "model": DEPLOYMENT.model,
                "done": True,
                "done_reason": "stop",
                "prompt_eval_count": 810,
                "eval_count": 7,
                "message": {"content": "{}"},
            },
        )

    sink, transport = SimpleNamespace(append=audit.append), httpx.MockTransport(handle)
    schema = {"type": "object"}
    if kind == "semantic":
        client = OllamaComplianceClient(
            OllamaComplianceSettings(
                model=DEPLOYMENT.model, context_tokens=1024, max_output_tokens=128
            ),
            sink,
            transport=transport,
        )
        complete = partial(
            client.complete,
            ctx,
            instructions="sys",
            payload={"tieu_chi_id": "TC_A"},
            schema=schema,
            prompt_version="C07_SEMANTIC_V16",
            schema_version="S1",
        )
        error = LlmClientError
    else:
        client = OllamaDocumentClient(
            OllamaOptions(model=DEPLOYMENT.model), sink, transport=transport
        )
        complete = partial(client.complete, ctx, {"source_id": "D1"}, schema, "sys")
        error = DocumentModelError
    with o.run_scope(policy(estimate=overflow), ctx, "contract") as rejected:
        with pytest.raises(error, match="TOKEN_PREFLIGHT_LIMIT"):
            complete()
    with o.run_scope(policy(), ctx, "contract") as admitted:
        complete()
    assert paths == ["/api/tags", "/api/chat"]
    assert rejected.total["metadata_requests"] == 1
    assert rejected.total["physical_chat_attempts"] == 0
    assert admitted.total["metadata_requests"] == 0
    assert admitted.total["physical_chat_attempts"] == 1
    assert admitted.by_kind[kind]["physical_chat_attempts"] == 1
    assert bodies[0]["truncate"] is bodies[0]["shift"] is False
    assert len(audit) == 1
    assert audit[0].input_sha256 == payload_sha256(bodies[0])
    assert audit[0].input_tokens == 810


@pytest.mark.parametrize(
    "failures,expected_attempts,succeeds",
    [
        ([httpx.ConnectError], 2, True),
        ([httpx.ConnectError, httpx.ConnectTimeout], 2, False),
        ([httpx.ReadTimeout], 1, False),
    ],
)
def test_native_retry_only_before_dispatch_and_uses_recovery_budget(
    failures, expected_attempts, succeeds, monkeypatch
):
    audit, backoffs, chat = [], [], []
    monkeypatch.setattr(o, "sleep", backoffs.append)

    def handle(request):
        if request.url.path == "/api/tags":
            return httpx.Response(
                200, json={"models": [{"name": DEPLOYMENT.model, "digest": DEPLOYMENT.digest}]}
            )
        index = len(chat)
        chat.append(request)
        if index < len(failures):
            raise failures[index]("test failure", request=request)
        return httpx.Response(
            200,
            json={
                "model": DEPLOYMENT.model,
                "done": True,
                "done_reason": "stop",
                "prompt_eval_count": 800,
                "eval_count": 2,
                "message": {"content": "{}"},
            },
        )

    client = OllamaComplianceClient(
        OllamaComplianceSettings(
            model=DEPLOYMENT.model, context_tokens=1024, max_output_tokens=128
        ),
        SimpleNamespace(append=audit.append),
        transport=httpx.MockTransport(handle),
    )
    complete = partial(
        client.complete,
        CTX,
        instructions="sys",
        payload={"tieu_chi_id": "TC_A"},
        schema={"type": "object"},
        prompt_version="C07_SEMANTIC_V16",
        schema_version="S1",
    )
    with o.run_scope(policy(), CTX, "contract") as budget:
        if succeeds:
            assert complete().content == "{}"
        else:
            with pytest.raises(LlmClientError, match="TIMEOUT"):
                complete()
    assert budget.by_kind["semantic"]["physical_chat_attempts"] == 1
    assert budget.by_kind["recovery"]["physical_chat_attempts"] == expected_attempts - 1
    assert len(chat) == len(audit) == expected_attempts
    assert len({record.lan_goi_id for record in audit}) == expected_attempts
    assert len({record.input_sha256 for record in audit}) == 1
    assert [record.so_lan_thu for record in audit] == list(range(1, expected_attempts + 1))
    assert budget.total["transport_retries"] == expected_attempts - 1
    assert len(backoffs) == expected_attempts - 1


@pytest.mark.parametrize(
    ("content", "failure"),
    [("{", "INVALID_JSON"), ("[]", "SCHEMA_VALIDATION_FAILED")],
)
def test_malformed_generation_is_classified_without_changing_business_validation(content, failure):
    with o.run_scope(policy(), CTX, "contract") as budget, admission():
        o.observe_native(
            {"done": True, "done_reason": "stop", "message": {"content": content}},
            {"type": "object"},
            LlmClientError,
        )
    assert budget.by_kind["semantic"][failure] == 1


def test_tiered_deployment_allows_primary_and_escalation_model_digests():
    from dataclasses import replace

    dep = o.DEPLOYMENTS["qwen35_tiered_4b_9b"]
    tiered_policy = replace(policy(), deployment="qwen35_tiered_4b_9b")
    with o.run_scope(tiered_policy, CTX, "contract"):
        assert o.model_matches(f"{dep.model}@{dep.digest}")
        assert o.model_matches(f"{dep.escalation_model}@{dep.escalation_digest}")
        assert not o.model_matches("qwen3.5:32b@" + ("0" * 64))
