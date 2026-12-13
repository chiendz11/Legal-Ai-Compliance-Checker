"""Unit tests for Stage A production hardening features."""

import json
import ssl
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from legal_checker.api.dependencies import Services, session_signer
from legal_checker.core.config import Settings
from legal_checker.core.metrics import LlmAuditCollector
from legal_checker.core.rate_limit import LoginFailureStore
from legal_checker.main import create_app
from legal_checker.shared.contracts.common import Context
from legal_checker.shared.llm.client import OpenAIResponsesClient
from legal_checker.shared.llm.config import OpenAISettings
from legal_checker.shared.llm.context import tenant_scope
from legal_checker.worker.config import build_celery_config


def test_production_env_requires_auth_mode_on_and_strong_secret():
    with pytest.raises(ValueError, match="AUTH_MODE=on"):
        session_signer(Settings(database_url="postgresql://x/y", app_env="production"))

    with pytest.raises(ValueError, match="AUTH_SECRET"):
        session_signer(
            Settings(
                database_url="postgresql://x/y",
                app_env="production",
                auth_mode="on",
                auth_secret="too-short",
            )
        )

    signer = session_signer(
        Settings(
            database_url="postgresql://x/y",
            app_env="production",
            auth_mode="on",
            auth_secret="s" * 32,
        )
    )
    assert signer is not None


def test_readiness_endpoint_checks_postgres_and_redis(monkeypatch):
    app_ok = create_app(
        settings=Settings(database_url="postgresql://u:p@localhost/db", assessment_queue="inline"),
        services=Services(
            knowledge=None,
            assessments=None,
            settings=Settings(
                database_url="postgresql://u:p@localhost/db", assessment_queue="inline"
            ),
        ),
    )

    class _FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def execute(self, sql):
            return SimpleNamespace(fetchone=lambda: (1,))

    monkeypatch.setattr("legal_checker.api.v1.system.connect_postgres", lambda _url: _FakeConn())
    res_ok = TestClient(app_ok).get("/ready")
    assert res_ok.status_code == 200
    assert res_ok.json() == {"status": "ready", "checks": {"postgres": "ok", "redis": "skipped"}}

    # With celery enabled and unreachable Redis -> 503 not_ready (without breaking /health).
    celery_settings = Settings(
        database_url="postgresql://u:p@localhost/db",
        assessment_queue="celery",
        redis_url="redis://127.0.0.1:6399/0",
    )
    app_fail = create_app(
        settings=celery_settings,
        services=Services(knowledge=None, assessments=None, settings=celery_settings),
    )

    class _BrokenRedis:
        def ping(self):
            raise ConnectionError("redis down")

        def close(self):
            pass

    monkeypatch.setattr(
        "legal_checker.api.v1.system.redis.Redis.from_url", lambda *_a, **_kw: _BrokenRedis()
    )
    client_fail = TestClient(app_fail)
    assert client_fail.get("/health").status_code == 200
    res_fail = client_fail.get("/ready")
    assert res_fail.status_code == 503
    assert res_fail.json()["status"] == "not_ready"
    assert res_fail.json()["checks"]["redis"].startswith("error:")


def test_metrics_llm_audit_collector_uses_ttl_cache(monkeypatch):
    queries = 0

    class _FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def execute(self, _sql):
            nonlocal queries
            queries += 1
            return SimpleNamespace(
                fetchall=lambda: [
                    {
                        "provider": "OPENAI",
                        "trang_thai": "COMPLETED",
                        "calls": 3,
                        "duration": 1.5,
                        "inputs": 100,
                        "outputs": 50,
                    }
                ]
            )

    monkeypatch.setattr("legal_checker.core.postgres.connect_postgres", lambda _u: _FakeConn())
    collector = LlmAuditCollector("postgresql://x/y", cache_ttl_seconds=60.0)
    list(collector.collect())
    list(collector.collect())
    assert queries == 1


def test_slowapi_rate_limits_login_and_login_failure_store_supports_redis():
    class _FakeRedis:
        def __init__(self):
            self.counts: dict[str, int] = {}

        def get(self, key: str):
            return self.counts.get(key)

        def pipeline(self):
            client = self

            class _Pipe:
                def __init__(self):
                    self.ops = []

                def incr(self, key):
                    self.ops.append(("incr", key))

                def expire(self, key, ttl, nx=False):
                    self.ops.append(("expire", key))

                def execute(self):
                    for op, key in self.ops:
                        if op == "incr":
                            client.counts[key] = client.counts.get(key, 0) + 1

            return _Pipe()

    store = LoginFailureStore(max_failures=2, window_seconds=60, redis_client=_FakeRedis())
    assert store.is_throttled("user:u1") is False
    store.record_failure("user:u1")
    assert store.is_throttled("user:u1") is False
    store.record_failure("user:u1")
    assert store.is_throttled("user:u1") is True

    settings = Settings(
        database_url="postgresql://u:p@localhost/db",
        rate_limit_enabled=True,
        rate_limit_storage_url="memory://",
        rate_limit_login="2/minute",
    )
    app = create_app(
        settings=settings,
        services=Services(knowledge=None, assessments=None, settings=settings, sessions=None),
    )
    client = TestClient(app)
    statuses = [
        client.post("/api/v1/auth/login", json={"user_id": "u", "password": "p"}).status_code
        for _ in range(3)
    ]
    assert statuses == [409, 409, 429]
    assert (
        client.post("/api/v1/auth/login", json={"user_id": "u", "password": "p"}).json()["error"][
            "code"
        ]
        == "RATE_LIMITED"
    )


def test_openai_client_propagates_tenant_and_run_metadata_across_threads():
    captured = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append((dict(request.headers), json.loads(request.content)))
        return httpx.Response(
            200,
            json={
                "model": "litellm-legal",
                "status": "completed",
                "output": [
                    {
                        "type": "message",
                        "content": [
                            {
                                "type": "output_text",
                                "text": json.dumps(
                                    {
                                        "criterion_id": "C1",
                                        "finding": "SATISFIED",
                                        "explanation": "ok",
                                    }
                                ),
                            }
                        ],
                    }
                ],
                "usage": {"input_tokens": 10, "output_tokens": 5},
            },
        )

    http = httpx.Client(transport=httpx.MockTransport(handler))
    client = OpenAIResponsesClient(
        OpenAISettings(
            api_key="test-key",
            model="litellm-legal",
            base_url="http://litellm-proxy:4000/v1",
            provider="OPENAI",
        ),
        audit_sink=SimpleNamespace(append=lambda _event: None),
        http_client=http,
    )
    ctx = Context(
        ca_id="CA_99",
        phien_ban_id="P",
        rule_version="R",
        legal_knowledge_version="L",
        knowledge_snapshot_sha256="a" * 64,
        run_id="RUN_99",
        trace_id="TRACE_99",
    )
    schema = {
        "type": "object",
        "properties": {"criterion_id": {"type": "string"}},
        "required": ["criterion_id"],
        "additionalProperties": False,
    }
    with tenant_scope("RUN_99", "TENANT_ALPHA"):
        with ThreadPoolExecutor(max_workers=2) as pool:
            pool.submit(
                lambda: client.complete(
                    ctx,
                    instructions="test",
                    payload={"x": 1},
                    schema=schema,
                    prompt_version="v1",
                    schema_version="s1",
                )
            ).result()

    headers, body = captured[0]
    assert body["user"] == "TENANT_ALPHA"
    assert headers["x-litellm-tenant-id"] == "TENANT_ALPHA"
    assert headers["x-litellm-run-id"] == "RUN_99"
    assert headers["x-litellm-case-id"] == "CA_99"


def test_celery_config_enables_tls_for_rediss_and_worker_limits():
    plain = build_celery_config("redis://redis:6379/0")
    assert "broker_use_ssl" not in plain
    assert plain["task_default_queue"] == "assessments"
    assert plain["worker_max_tasks_per_child"] >= 1
    assert plain["task_time_limit"] >= plain["task_soft_time_limit"]

    tls = build_celery_config("rediss://master.prod.cache.amazonaws.com:6379/0")
    assert tls["broker_use_ssl"] == {"ssl_cert_reqs": ssl.CERT_REQUIRED}
