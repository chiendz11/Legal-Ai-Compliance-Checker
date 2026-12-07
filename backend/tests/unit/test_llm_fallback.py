"""Offline tests for multi-model Gemini fallback routing, cooldowns, and settings."""

import json
from dataclasses import replace

import httpx
import pytest
from legal_checker.api.dependencies import llm_client_factory
from legal_checker.core.config import Settings
from legal_checker.shared.contracts.common import Context
from legal_checker.shared.llm.client import _http_error
from legal_checker.shared.llm.config import GeminiFallbackSettings, LlmConfigurationError
from legal_checker.shared.llm.fallback import FallbackModelLlmClient
from legal_checker.shared.llm.types import LlmClientError, LlmResponse


class _NullAuditSink:
    def append(self, event):
        return None


CONTEXT = Context(
    ca_id="CA_FB_1",
    phien_ban_id="V_TEST",
    rule_version="R_TEST",
    legal_knowledge_version="K_TEST",
    knowledge_snapshot_sha256="0" * 64,
    run_id="RUN_FB_1",
    trace_id="TRACE_FB_1",
)


def _fake_call_kwargs():
    return {
        "instructions": "Return JSON",
        "payload": {"ping": 1},
        "schema": {"type": "object"},
        "prompt_version": "P_TEST",
        "schema_version": "S_TEST",
    }


def test_http_error_parses_gemini_list_wrapped_retry_info():
    payload = [
        {
            "error": {
                "code": 429,
                "message": "Resource exhausted",
                "status": "RESOURCE_EXHAUSTED",
                "details": [
                    {
                        "@type": "type.googleapis.com/google.rpc.RetryInfo",
                        "retryDelay": "42.5s",
                    }
                ],
            }
        }
    ]
    response = httpx.Response(429, json=payload)
    err = _http_error(response)
    assert err.code == "RATE_LIMIT"
    assert err.retryable is True
    assert err.retry_after == 42.5


def test_gemini_fallback_settings_from_key_file_and_secret_free_repr(tmp_path):
    secret = "AQ.TEST_GEMINI_SECRET_VALUE"
    key_file = tmp_path / "gemini_key.txt"
    key_file.write_text(f"  {secret}\n", encoding="utf-8")

    cfg = GeminiFallbackSettings.from_env(
        {
            "GEMINI_API_KEY_FILE": str(key_file),
            "GEMINI_MODELS": "gemini-3.6-flash, gemini-3.5-flash-lite",
            "GEMINI_RATE_LIMIT_COOLDOWN_SECONDS": "30",
        }
    )
    assert cfg.api_key == secret
    assert cfg.models == ("gemini-3.6-flash", "gemini-3.5-flash-lite")
    assert cfg.rate_limit_cooldown_seconds == 30.0
    assert secret not in repr(cfg)

    per_model = cfg.per_model_settings()
    assert [s.provider for s in per_model] == ["GEMINI", "GEMINI"]
    assert all(s.api_mode == "chat_completions" and s.max_attempts == 1 for s in per_model)
    assert all(secret not in repr(s) for s in per_model)

    with pytest.raises(LlmConfigurationError):
        GeminiFallbackSettings.from_env({"GEMINI_API_KEY_FILE": str(tmp_path / "missing.txt")})


class _StubModelClient:
    def __init__(self, model: str, outcomes: list):
        self.model = model
        self.outcomes = list(outcomes)

    def complete(self, context, **kwargs):
        action = self.outcomes.pop(0)
        if isinstance(action, Exception):
            raise action
        return LlmResponse(json.dumps({"ok": True}), self.model, f"req_{action}", 10, 5)


def test_fallback_rotates_on_errors_respects_cooldowns_and_recovers(tmp_path, monkeypatch):
    clock = [100.0]

    def monotonic():
        return clock[0]

    def sleep(dt):
        clock[0] += dt

    key_file = tmp_path / "k.txt"
    key_file.write_text("AQ.KEY", encoding="utf-8")
    cfg = GeminiFallbackSettings(
        api_key="AQ.KEY",
        models=("m1", "m2", "m3"),
        rate_limit_cooldown_seconds=50.0,
        transient_cooldown_seconds=20.0,
        quota_cooldown_seconds=500.0,
        max_cooldown_wait_seconds=40.0,
    )
    m1 = _StubModelClient(
        "m1",
        [
            LlmClientError("RATE_LIMIT", retryable=True, retry_after=5.0),
            "after_recovery",
        ],
    )
    m2 = _StubModelClient(
        "m2",
        [
            LlmClientError("TEMPORARY_HTTP_ERROR", retryable=True),
            LlmClientError("QUOTA_EXHAUSTED"),
        ],
    )
    m3 = _StubModelClient("m3", ["call1", "call2"])

    router = FallbackModelLlmClient(
        cfg.per_model_settings(),
        _NullAuditSink(),
        rate_limit_cooldown_seconds=cfg.rate_limit_cooldown_seconds,
        transient_cooldown_seconds=cfg.transient_cooldown_seconds,
        quota_cooldown_seconds=cfg.quota_cooldown_seconds,
        max_cooldown_wait_seconds=cfg.max_cooldown_wait_seconds,
        clients_by_model={"m1": m1, "m2": m2, "m3": m3},
        sleep=sleep,
        monotonic=monotonic,
    )

    # Call 1: m1 429 (cooldown 50s -> until 150), m2 503 (cooldown 20s -> until 120), m3 succeeds
    res1 = router.complete(CONTEXT, **_fake_call_kwargs())
    assert res1.model_version == "m3"
    assert res1.request_id == "req_call1"

    # Advance 25s -> t=125: m1 cooling (150), m2 recovered (120) -> m2 hits QUOTA_EXHAUSTED -> m3
    clock[0] = 125.0
    res2 = router.complete(CONTEXT, **_fake_call_kwargs())
    assert res2.model_version == "m3"
    assert res2.request_id == "req_call2"

    # Advance past m1 cooldown -> t=155: m1 recovered and takes primary traffic again
    clock[0] = 155.0
    res3 = router.complete(CONTEXT, **_fake_call_kwargs())
    assert res3.model_version == "m1"
    assert res3.request_id == "req_after_recovery"

    stats = router.stats()
    assert stats["successes_by_model"] == {"m3": 2, "m1": 1}
    assert stats["errors_by_model"]["m1"] == {"RATE_LIMIT": 1}
    assert stats["errors_by_model"]["m2"] == {"TEMPORARY_HTTP_ERROR": 1, "QUOTA_EXHAUSTED": 1}


def test_fallback_model_not_found_disabled_and_all_cooling_wait_vs_raise():
    clock = [0.0]
    slept = []

    def monotonic():
        return clock[0]

    def sleep(dt):
        slept.append(dt)
        clock[0] += dt

    cfg = GeminiFallbackSettings(
        api_key="AQ.KEY",
        models=("m_missing", "m_busy"),
        rate_limit_cooldown_seconds=25.0,
        max_cooldown_wait_seconds=30.0,
    )
    m_missing = _StubModelClient("m_missing", [LlmClientError("MODEL_NOT_FOUND")])
    m_busy = _StubModelClient(
        "m_busy",
        [
            LlmClientError("RATE_LIMIT", retryable=True, retry_after=10.0),
            "ok_after_wait",
            LlmClientError("RATE_LIMIT", retryable=True, retry_after=120.0),
        ],
    )
    router = FallbackModelLlmClient(
        cfg.per_model_settings(),
        _NullAuditSink(),
        rate_limit_cooldown_seconds=25.0,
        max_cooldown_wait_seconds=30.0,
        clients_by_model={"m_missing": m_missing, "m_busy": m_busy},
        sleep=sleep,
        monotonic=monotonic,
    )

    # m_missing disabled, m_busy cools 25s (<= max_cooldown_wait_seconds=30), sleeps & succeeds
    res = router.complete(CONTEXT, **_fake_call_kwargs())
    assert res.model_version == "m_busy"
    assert slept == [25.0]
    assert router.stats()["disabled"] == ["m_missing"]

    # Now m_busy cools 120s (> max_cooldown_wait_seconds=30) -> raises immediately without sleeping
    with pytest.raises(LlmClientError) as exc:
        router.complete(CONTEXT, **_fake_call_kwargs())
    assert exc.value.code == "RATE_LIMIT"
    assert slept == [25.0]


def test_fallback_fails_fast_on_non_retryable_auth_or_invalid_request():
    cfg = GeminiFallbackSettings(api_key="AQ.KEY", models=("m1", "m2"))
    m1 = _StubModelClient("m1", [LlmClientError("AUTHENTICATION")])
    m2 = _StubModelClient("m2", ["should_not_run"])
    router = FallbackModelLlmClient(
        cfg.per_model_settings(),
        _NullAuditSink(),
        clients_by_model={"m1": m1, "m2": m2},
    )
    with pytest.raises(LlmClientError) as exc:
        router.complete(CONTEXT, **_fake_call_kwargs())
    assert exc.value.code == "AUTHENTICATION"
    assert router.stats()["attempts_by_model"] == {"m1": 1}


def test_dependencies_llm_client_factory_supports_gemini(monkeypatch, tmp_path):
    key_file = tmp_path / "k.txt"
    key_file.write_text("AQ.FACTORY_KEY", encoding="utf-8")
    monkeypatch.setenv("GEMINI_API_KEY_FILE", str(key_file))
    settings = replace(Settings.from_env(), assessment_llm="gemini")
    factory = llm_client_factory(settings)
    assert factory is not None
    client = factory()
    try:
        assert isinstance(client, FallbackModelLlmClient)
        assert client.settings.provider == "GEMINI"
    finally:
        client.close()


def test_gemini_reasoning_effort_forwarded_and_markdown_fence_stripped():
    from legal_checker.shared.llm.client import OpenAIResponsesClient

    cfg = GeminiFallbackSettings(api_key="AQ.TEST_KEY", models=("gemini-3.8-flash",))
    assert cfg.reasoning_effort == "low"
    per_model = cfg.per_model_settings()
    assert per_model[0].reasoning_effort == "low"

    seen_bodies = []

    def handler(request):
        seen_bodies.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "model": "gemini-3.8-flash",
                "choices": [{"message": {"content": '```json\n{"ok": true}\n```'}}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 5},
            },
        )

    http = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        client = OpenAIResponsesClient(per_model[0], _NullAuditSink(), http_client=http)
        res = client.complete(CONTEXT, **_fake_call_kwargs())
        assert seen_bodies[0]["reasoning_effort"] == "low"
        assert res.content == '{"ok": true}'
    finally:
        http.close()


def test_escalation_factory_supports_tiered_gemini_models(monkeypatch, tmp_path):
    from legal_checker.api.dependencies import escalation_llm_client_factory

    key_file = tmp_path / "k.txt"
    key_file.write_text("AQ.TIER2_KEY", encoding="utf-8")
    monkeypatch.setenv("GEMINI_API_KEY_FILE", str(key_file))
    monkeypatch.delenv("GEMINI_ESCALATION_MODELS", raising=False)
    settings = replace(Settings.from_env(), assessment_llm="gemini")
    assert escalation_llm_client_factory(settings) is None

    monkeypatch.setenv("GEMINI_ESCALATION_MODELS", "gemini-3.8-flash,gemini-3.6-flash")
    factory = escalation_llm_client_factory(settings)
    assert factory is not None
    client = factory()
    try:
        assert isinstance(client, FallbackModelLlmClient)
        assert [s.model for s in client._model_settings] == [
            "gemini-3.8-flash",
            "gemini-3.6-flash",
        ]
    finally:
        client.close()


def test_groq_fallback_settings_enforces_qwen_otpm_cap_and_secret_free_repr(tmp_path):
    from legal_checker.shared.llm.config import GroqFallbackSettings

    secret = "gsk_TEST_GROQ_SECRET"
    key_file = tmp_path / "groq_key.txt"
    key_file.write_text(f" {secret}\n", encoding="utf-8")

    cfg = GroqFallbackSettings.from_env({"GROQ_API_KEY_FILE": str(key_file)}, escalation=True)
    assert cfg is not None
    assert cfg.api_key == secret
    assert secret not in repr(cfg)
    per_model = {s.model: s for s in cfg.per_model_settings()}
    assert per_model["qwen/qwen3.8-27b"].max_output_tokens == 750
    assert per_model["qwen/qwen3.8-27b"].reasoning_effort == "none"
    assert per_model["openai/gpt-oss-120b"].max_output_tokens == 750
    assert per_model["openai/gpt-oss-120b"].reasoning_effort == "low"
    assert all(s.max_request_chars == 22000 for s in per_model.values())


def test_hybrid_cloud_settings_and_capacity_aware_fallback_rotation(monkeypatch, tmp_path):
    from legal_checker.api.dependencies import escalation_llm_client_factory
    from legal_checker.shared.llm.config import HybridCloudFallbackSettings

    gem_file = tmp_path / "gem.txt"
    gem_file.write_text("AQ.HYBRID_GEM", encoding="utf-8")
    groq_file = tmp_path / "groq.txt"
    groq_file.write_text("gsk_HYBRID_GROQ", encoding="utf-8")
    monkeypatch.setenv("GEMINI_API_KEY_FILE", str(gem_file))
    monkeypatch.setenv("GROQ_API_KEY_FILE", str(groq_file))

    primary_cfg = HybridCloudFallbackSettings.from_env(escalation=False)
    esc_cfg = HybridCloudFallbackSettings.from_env(escalation=True)
    assert primary_cfg.model_settings[0].provider == "GROQ"
    assert any(s.provider == "GEMINI" for s in primary_cfg.model_settings)
    esc_map = {s.model: s for s in esc_cfg.model_settings}
    assert esc_map["gemini-3.5-flash-lite"].reasoning_effort == "medium"

    settings = replace(Settings.from_env(), assessment_llm="hybrid_cloud")
    p_client = llm_client_factory(settings)()
    e_client = escalation_llm_client_factory(settings)()
    try:
        assert isinstance(p_client, FallbackModelLlmClient)
        assert isinstance(e_client, FallbackModelLlmClient)
    finally:
        p_client.close()
        e_client.close()

    # Capacity-aware routing: REQUEST_TOO_LARGE skips groq once without cooling it down,
    # and oversized max_request_chars routes directly to Gemini.
    clock = [10.0]
    g_cfg = replace(
        esc_cfg,
        model_settings=tuple(
            [
                replace(esc_map["openai/gpt-oss-120b"], max_request_chars=1200),
                esc_map["gemini-3.6-flash"],
            ]
        ),
    )
    groq_stub = _StubModelClient(
        "openai/gpt-oss-120b",
        [LlmClientError("REQUEST_TOO_LARGE", retryable=True), "groq_ok"],
    )
    gem_stub = _StubModelClient("gemini-3.6-flash", ["gem_on_413", "gem_on_prefilter"])
    router = FallbackModelLlmClient(
        list(g_cfg.model_settings),
        _NullAuditSink(),
        clients_by_model={"openai/gpt-oss-120b": groq_stub, "gemini-3.6-flash": gem_stub},
        sleep=lambda dt: clock.__setitem__(0, clock[0] + dt),
        monotonic=lambda: clock[0],
    )
    r1 = router.complete(CONTEXT, **_fake_call_kwargs())
    assert r1.model_version == "gemini-3.6-flash"
    # Pre-filter skips openai/gpt-oss-120b cleanly when payload exceeds 1200 chars
    large_kwargs = {**_fake_call_kwargs(), "payload": {"big": "x" * 1300}}
    r2 = router.complete(CONTEXT, **large_kwargs)
    assert r2.model_version == "gemini-3.6-flash"
    # Normal request still invokes groq immediately (no cooldown penalty from REQUEST_TOO_LARGE)
    r3 = router.complete(CONTEXT, **_fake_call_kwargs())
    assert r3.model_version == "openai/gpt-oss-120b"


def test_http_error_maps_groq_413_and_429_request_too_large():
    assert _http_error(httpx.Response(413, json={"error": {"message": "too large"}})).code == (
        "REQUEST_TOO_LARGE"
    )
    r_tpm = httpx.Response(
        429,
        json={"error": {"message": "Request too large for model on tokens per minute (TPM)"}},
    )
    assert _http_error(r_tpm).code == "REQUEST_TOO_LARGE"
    r_val = httpx.Response(
        400,
        json={"error": {"code": "json_validate_failed", "message": "Failed to validate JSON"}},
    )
    assert _http_error(r_val).code == "TEMPORARY_HTTP_ERROR"


def test_parse_duration_seconds_and_groq_reset_headers():
    from legal_checker.shared.llm.client import _parse_duration_seconds
    from legal_checker.shared.llm.config import DEFAULT_GROQ_PRIMARY_MODELS, GroqFallbackSettings

    assert _parse_duration_seconds("38.902s") == pytest.approx(38.902)
    assert _parse_duration_seconds("1m2.5s") == pytest.approx(62.5)
    assert _parse_duration_seconds("500ms") == pytest.approx(0.5)
    assert _parse_duration_seconds("invalid") is None

    err = _http_error(
        httpx.Response(
            429,
            headers={"x-ratelimit-reset-tokens": "14.25s"},
            json={"error": {"message": "Rate limit reached"}},
        )
    )
    assert err.code == "RATE_LIMIT"
    assert err.retry_after == pytest.approx(14.25)

    assert "openai/gpt-oss-120b" not in DEFAULT_GROQ_PRIMARY_MODELS
    cfg = GroqFallbackSettings(api_key="gsk_TEST")
    by_model = {s.model: s for s in cfg.per_model_settings()}
    assert by_model["openai/gpt-oss-120b"].max_output_tokens == 750
    assert by_model["openai/gpt-oss-20b"].max_output_tokens == 750
    assert by_model["qwen/qwen3.8-27b"].max_output_tokens == 750
    assert cfg.max_request_chars == 22000


def test_gemma4_thought_stripping_and_lower_tier_model_settings(monkeypatch, tmp_path):
    from legal_checker.shared.llm.client import _parse_response
    from legal_checker.shared.llm.config import HybridCloudFallbackSettings

    raw_response = httpx.Response(
        200,
        json={
            "model": "gemma-4-26b-a4b-it",
            "choices": [
                {"message": {"content": '<thought>checking</thought>\n```json\n{"ok": true}\n```'}}
            ],
            "usage": {"prompt_tokens": 19, "completion_tokens": 18},
        },
    )
    parsed = _parse_response(raw_response, raw_response.json())
    assert json.loads(parsed.content) == {"ok": True}

    gem_cfg = GeminiFallbackSettings(
        api_key="AQ.TEST",
        models=("gemini-4-hydrogen", "gemma-4-31b-it", "gemma-4-26b-a4b-it"),
        reasoning_effort="low",
    )
    per_gem = {s.model: s for s in gem_cfg.per_model_settings()}
    assert per_gem["gemini-4-hydrogen"].reasoning_effort == "low"
    assert per_gem["gemma-4-31b-it"].reasoning_effort is None
    assert per_gem["gemma-4-26b-a4b-it"].reasoning_effort is None

    gem_file = tmp_path / "gem.txt"
    gem_file.write_text("AQ.LOWER", encoding="utf-8")
    groq_file = tmp_path / "groq.txt"
    groq_file.write_text("gsk_LOWER", encoding="utf-8")
    monkeypatch.setenv("GEMINI_API_KEY_FILE", str(gem_file))
    monkeypatch.setenv("GROQ_API_KEY_FILE", str(groq_file))

    tier1_cfg = HybridCloudFallbackSettings.from_env(escalation=False)
    tier1_by_model = {s.model: s for s in tier1_cfg.model_settings}
    assert tier1_by_model["gemini-4-hydrogen"].reasoning_effort == "low"
    assert tier1_by_model["gemma-4-31b-it"].reasoning_effort is None
    assert tier1_by_model["gemma-4-26b-a4b-it"].reasoning_effort is None
    assert tier1_cfg.rotate_providers is True

    # Escalation tier keeps reliable JSON-compliant Flash + Flash-Lite fallbacks and omits
    # non-JSON Gemma / empty-output Hydrogen fallbacks.
    esc_cfg = HybridCloudFallbackSettings.from_env(escalation=True)
    esc_by_model = {s.model: s for s in esc_cfg.model_settings}
    assert esc_by_model["gemini-3.5-flash-lite"].reasoning_effort == "medium"
    assert "gemma-4-26b-a4b-it" not in esc_by_model
    assert "gemini-4-hydrogen" not in esc_by_model
    assert esc_cfg.rotate_providers is True


def test_hybrid_provider_round_robin_alternates_groq_and_gemini():
    from legal_checker.shared.llm.config import OpenAISettings

    clock = [100.0]
    groq_120 = OpenAISettings(
        api_key="gsk_TEST",
        model="openai/gpt-oss-120b",
        provider="GROQ",
        max_request_chars=1200,
    )
    gem_flash = OpenAISettings(
        api_key="AQ.TEST",
        model="gemini-3.6-flash",
        provider="GEMINI",
    )
    groq_stub = _StubModelClient("openai/gpt-oss-120b", ["g1", "g2", "g3"])
    gem_stub = _StubModelClient("gemini-3.6-flash", ["m1", "m2", "m3"])
    router = FallbackModelLlmClient(
        [groq_120, gem_flash],
        _NullAuditSink(),
        clients_by_model={"openai/gpt-oss-120b": groq_stub, "gemini-3.6-flash": gem_stub},
        sleep=lambda dt: clock.__setitem__(0, clock[0] + dt),
        monotonic=lambda: clock[0],
        rotate_providers=True,
    )
    seq = [router.complete(CONTEXT, **_fake_call_kwargs()).model_version for _ in range(4)]
    assert seq == [
        "openai/gpt-oss-120b",
        "gemini-3.6-flash",
        "openai/gpt-oss-120b",
        "gemini-3.6-flash",
    ]
    # Oversized payload routes seamlessly to Gemini without breaking round-robin state.
    big = {**_fake_call_kwargs(), "payload": {"text": "x" * 1400}}
    assert router.complete(CONTEXT, **big).model_version == "gemini-3.6-flash"
    assert router.complete(CONTEXT, **_fake_call_kwargs()).model_version == "openai/gpt-oss-120b"


def test_multi_key_gemini_plus_groq_rotates_independently_with_per_key_cooldowns(
    monkeypatch, tmp_path
):
    from legal_checker.shared.llm.config import HybridCloudFallbackSettings

    k1 = tmp_path / "g1.txt"
    k2 = tmp_path / "g2.txt"
    gq = tmp_path / "groq.txt"
    k1.write_text("AQ.SECRET_KEY_ONE", encoding="utf-8")
    k2.write_text("AQ.SECRET_KEY_TWO", encoding="utf-8")
    gq.write_text("gsk_SECRET_GROQ", encoding="utf-8")

    cfg = HybridCloudFallbackSettings.from_env(
        {
            "GEMINI_API_KEY_FILES": f"{k1},{k2}",
            "GEMINI_MODELS": "gemini-3.6-flash",
            "GROQ_API_KEY_FILE": str(gq),
            "GROQ_MODELS": "openai/gpt-oss-20b",
        },
        escalation=False,
    )
    assert "AQ.SECRET_KEY_ONE" not in repr(cfg)
    assert "AQ.SECRET_KEY_TWO" not in repr(cfg)
    assert len(cfg.model_settings) == 3

    clock = [100.0]
    stubs = {
        "openai/gpt-oss-20b": _StubModelClient("openai/gpt-oss-20b", ["gq1", "gq2"]),
        "gemini-3.6-flash#k1": _StubModelClient(
            "gemini-3.6-flash",
            [LlmClientError("RATE_LIMIT", retryable=True, retry_after=30.0)],
        ),
        "gemini-3.6-flash#k2": _StubModelClient("gemini-3.6-flash", ["g2_a", "g2_b"]),
    }
    router = FallbackModelLlmClient(
        list(cfg.model_settings),
        _NullAuditSink(),
        clients_by_model=stubs,
        sleep=lambda dt: clock.__setitem__(0, clock[0] + dt),
        monotonic=lambda: clock[0],
        rotate_providers=True,
    )
    assert router.stats()["lanes"] == ["GROQ", "GEMINI#k1", "GEMINI#k2"]
    # Call 1 -> GROQ
    r1 = router.complete(CONTEXT, **_fake_call_kwargs())
    assert r1.request_id == "req_gq1"
    # Call 2 -> GEMINI#k1 hits 429 -> immediately falls over to GEMINI#k2 without blocking!
    r2 = router.complete(CONTEXT, **_fake_call_kwargs())
    assert r2.request_id == "req_g2_a"
    # Call 3 -> GROQ again
    r3 = router.complete(CONTEXT, **_fake_call_kwargs())
    assert r3.request_id == "req_gq2"
    # Call 4 -> GEMINI#k1 still cooling, GEMINI#k2 serves cleanly
    r4 = router.complete(CONTEXT, **_fake_call_kwargs())
    assert r4.request_id == "req_g2_b"


def test_fallback_router_is_thread_safe_under_parallel_rotation_and_cooldowns():
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from legal_checker.shared.llm.config import OpenAISettings

    class _ConcurrentStub:
        def __init__(self, model: str, *, fail_once: bool = False):
            self.model = model
            self._fail_once = fail_once
            self._lock = threading.Lock()
            self.calls = 0

        def complete(self, context, **kwargs):
            with self._lock:
                self.calls += 1
                idx = self.calls
            if self._fail_once and idx == 1:
                raise LlmClientError("RATE_LIMIT", retryable=True, retry_after=30.0)
            return LlmResponse('{"ok": true}', self.model, f"req_{self.model}_{idx}", 5, 2)

    settings = [
        OpenAISettings(api_key="AQ.K1", model="gemini-3.6-flash", provider="GEMINI"),
        OpenAISettings(api_key="AQ.K2", model="gemini-3.6-flash", provider="GEMINI"),
        OpenAISettings(api_key="gsk_K3", model="openai/gpt-oss-120b", provider="GROQ"),
    ]
    stubs = {
        "gemini-3.6-flash#k1": _ConcurrentStub("gemini-3.6-flash", fail_once=True),
        "gemini-3.6-flash#k2": _ConcurrentStub("gemini-3.6-flash"),
        "openai/gpt-oss-120b": _ConcurrentStub("openai/gpt-oss-120b"),
    }
    router = FallbackModelLlmClient(
        settings,
        _NullAuditSink(),
        clients_by_model=stubs,
        sleep=lambda _dt: None,
        monotonic=lambda: 100.0,
        rotate_providers=True,
    )
    total_requests = 24
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(
            pool.map(
                lambda _: router.complete(CONTEXT, **_fake_call_kwargs()), range(total_requests)
            )
        )
    assert len(results) == total_requests
    stats = router.stats()
    assert sum(stats["successes_by_model"].values()) == total_requests
    assert stats["errors_by_model"]["gemini-3.6-flash"]["RATE_LIMIT"] == 1
    assert sum(stats["attempts_by_model"].values()) == total_requests + 1
