"""Multi-model fallback LLM router with per-model quota/rate-limit cooldowns."""

import json
import logging
import time
from collections import Counter, defaultdict
from collections.abc import Mapping
from typing import Any

import httpx

from legal_checker.shared.contracts.common import Context
from legal_checker.shared.llm.audit import LlmAuditSink
from legal_checker.shared.llm.client import OpenAIResponsesClient
from legal_checker.shared.llm.config import (
    GeminiFallbackSettings,
    HybridCloudFallbackSettings,
    OpenAISettings,
)
from legal_checker.shared.llm.types import LlmClient, LlmClientError, LlmResponse

logger = logging.getLogger(__name__)

_NON_RETRYABLE_CODES = frozenset(
    {"AUTHENTICATION", "PERMISSION_DENIED", "INVALID_INPUT", "INVALID_REQUEST"}
)


class FallbackModelLlmClient:
    """Route LLM calls across ordered models with per-model cooldowns on quota/5xx errors."""

    def __init__(
        self,
        model_settings: list[OpenAISettings],
        audit_sink: LlmAuditSink,
        *,
        rate_limit_cooldown_seconds: float = 65.0,
        transient_cooldown_seconds: float = 45.0,
        quota_cooldown_seconds: float = 3600.0,
        max_cooldown_wait_seconds: float = 90.0,
        http_client: httpx.Client | None = None,
        clients_by_model: Mapping[str, LlmClient] | None = None,
        sleep=time.sleep,
        monotonic=time.monotonic,
        module: str = "COMPLIANCE",
        rotate_providers: bool = False,
    ):
        if not model_settings:
            raise ValueError("FallbackModelLlmClient requires at least one model configuration")
        self._model_settings = list(model_settings)
        self._settings_by_model = {s.model: s for s in self._model_settings}
        self.settings = self._model_settings[0]
        self.rate_limit_cooldown_seconds = rate_limit_cooldown_seconds
        self.transient_cooldown_seconds = transient_cooldown_seconds
        self.quota_cooldown_seconds = quota_cooldown_seconds
        self.max_cooldown_wait_seconds = max_cooldown_wait_seconds
        self._sleep = sleep
        self._monotonic = monotonic
        self._owns_client = http_client is None and clients_by_model is None
        self._http = (
            http_client
            if http_client is not None
            else (httpx.Client(follow_redirects=False) if clients_by_model is None else None)
        )
        if clients_by_model is not None:
            self._clients = {s.model: clients_by_model[s.model] for s in self._model_settings}
        else:
            self._clients = {
                s.model: OpenAIResponsesClient(
                    s,
                    audit_sink,
                    http_client=self._http,
                    sleep=sleep,
                    monotonic=monotonic,
                    module=module,
                )
                for s in self._model_settings
            }
        self._cooldown_until: dict[str, float] = {}
        self._consecutive_failures: Counter[str] = Counter()
        self._disabled: set[str] = set()
        self._rotate_providers = bool(rotate_providers)
        self._provider_order: list[str] = list(
            dict.fromkeys(s.provider for s in self._model_settings)
        )
        self._provider_cursor = 0
        self.attempts_by_model: Counter[str] = Counter()
        self.successes_by_model: Counter[str] = Counter()
        self.errors_by_model: dict[str, Counter[str]] = defaultdict(Counter)
        self.cooldown_events: list[dict[str, Any]] = []

    @classmethod
    def from_gemini_settings(
        cls,
        settings: GeminiFallbackSettings,
        audit_sink: LlmAuditSink,
        *,
        http_client: httpx.Client | None = None,
        module: str = "COMPLIANCE",
    ) -> "FallbackModelLlmClient":
        return cls(
            settings.per_model_settings(),
            audit_sink,
            rate_limit_cooldown_seconds=settings.rate_limit_cooldown_seconds,
            transient_cooldown_seconds=settings.transient_cooldown_seconds,
            quota_cooldown_seconds=settings.quota_cooldown_seconds,
            max_cooldown_wait_seconds=settings.max_cooldown_wait_seconds,
            http_client=http_client,
            module=module,
        )

    @classmethod
    def from_hybrid_settings(
        cls,
        settings: HybridCloudFallbackSettings,
        audit_sink: LlmAuditSink,
        *,
        http_client: httpx.Client | None = None,
        module: str = "COMPLIANCE",
    ) -> "FallbackModelLlmClient":
        return cls(
            list(settings.model_settings),
            audit_sink,
            rate_limit_cooldown_seconds=settings.rate_limit_cooldown_seconds,
            transient_cooldown_seconds=settings.transient_cooldown_seconds,
            quota_cooldown_seconds=settings.quota_cooldown_seconds,
            max_cooldown_wait_seconds=settings.max_cooldown_wait_seconds,
            http_client=http_client,
            module=module,
            rotate_providers=settings.rotate_providers,
        )

    def close(self) -> None:
        if self._owns_client and self._http is not None:
            self._http.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def stats(self) -> dict[str, Any]:
        return {
            "models": [s.model for s in self._model_settings],
            "disabled": sorted(self._disabled),
            "attempts_by_model": dict(self.attempts_by_model),
            "successes_by_model": dict(self.successes_by_model),
            "errors_by_model": {m: dict(c) for m, c in self.errors_by_model.items()},
            "cooldown_events": list(self.cooldown_events),
        }

    def _pick_ready_model(self, active: list[str], now: float) -> str | None:
        """Select highest-priority ready model, optionally round-robin across providers."""
        ready_models = [m for m in active if now >= self._cooldown_until.get(m, 0.0)]
        if not ready_models:
            return None
        if not self._rotate_providers or len(self._provider_order) < 2:
            return ready_models[0]
        by_provider: dict[str, str] = {}
        for m in ready_models:
            prov = self._settings_by_model[m].provider
            if prov not in by_provider:
                by_provider[prov] = m
        if len(by_provider) == 1:
            chosen = next(iter(by_provider.values()))
            prov = self._settings_by_model[chosen].provider
            self._provider_cursor = (self._provider_order.index(prov) + 1) % len(
                self._provider_order
            )
            return chosen
        n = len(self._provider_order)
        for offset in range(n):
            idx = (self._provider_cursor + offset) % n
            prov = self._provider_order[idx]
            if prov in by_provider:
                self._provider_cursor = (idx + 1) % n
                return by_provider[prov]
        return ready_models[0]

    def _active_models(self) -> list[str]:
        return [s.model for s in self._model_settings if s.model not in self._disabled]

    def _cooldown_duration(self, model: str, err: LlmClientError) -> float:
        if err.code == "QUOTA_EXHAUSTED":
            return max(self.quota_cooldown_seconds, err.retry_after or 0.0)
        streak = self._consecutive_failures[model] + 1
        self._consecutive_failures[model] = streak
        provider = self._settings_by_model[model].provider
        if err.code == "RATE_LIMIT":
            if provider == "GROQ" and err.retry_after is not None and err.retry_after <= 60.0:
                scaled = max(5.0, err.retry_after + 1.0) * (2 ** min(streak - 1, 2))
                return min(120.0, scaled)
            base = self.rate_limit_cooldown_seconds * (2 ** min(streak - 1, 3))
            cap = max(self.quota_cooldown_seconds, err.retry_after or 0.0)
            return min(cap, max(base, err.retry_after or 0.0))
        base = self.transient_cooldown_seconds * (2 ** min(streak - 1, 2))
        return min(300.0, max(base, err.retry_after or 0.0))

    def complete(
        self,
        context: Context,
        *,
        instructions: str,
        payload: dict[str, Any],
        schema: dict[str, Any],
        prompt_version: str,
        schema_version: str,
    ) -> LlmResponse:
        try:
            request_chars = (
                len(instructions)
                + len(json.dumps(payload, ensure_ascii=False, allow_nan=False, default=str))
                + len(json.dumps(schema, ensure_ascii=False, allow_nan=False, default=str))
            )
        except (TypeError, ValueError):
            raise LlmClientError("INVALID_INPUT") from None
        waited = 0.0
        last_error: LlmClientError | None = None
        skipped_for_request: set[str] = set()
        max_iterations = max(4, len(self._model_settings) * 4)
        for _ in range(max_iterations):
            active = [
                model
                for model in self._active_models()
                if model not in skipped_for_request
                and (
                    self._settings_by_model[model].max_request_chars is None
                    or request_chars <= self._settings_by_model[model].max_request_chars
                )
            ]
            if not active:
                fallback_code = "REQUEST_TOO_LARGE" if skipped_for_request else "MODEL_NOT_FOUND"
                raise last_error or LlmClientError(fallback_code)
            now = self._monotonic()
            ready = self._pick_ready_model(active, now)
            if ready is None:
                earliest = min(self._cooldown_until.get(m, 0.0) for m in active)
                wait = max(0.0, earliest - now)
                if wait <= 0.0:
                    ready = active[0]
                elif waited + wait <= self.max_cooldown_wait_seconds:
                    logger.info("All fallback models cooling down; sleeping %.1fs", wait)
                    self._sleep(wait)
                    waited += wait
                    continue
                else:
                    raise last_error or LlmClientError(
                        "RATE_LIMIT", retryable=True, retry_after=wait
                    )
            self.attempts_by_model[ready] += 1
            try:
                response = self._clients[ready].complete(
                    context,
                    instructions=instructions,
                    payload=payload,
                    schema=schema,
                    prompt_version=prompt_version,
                    schema_version=schema_version,
                )
            except LlmClientError as err:
                last_error = err
                self.errors_by_model[ready][err.code] += 1
                if err.code in _NON_RETRYABLE_CODES:
                    raise
                if err.code == "REQUEST_TOO_LARGE":
                    skipped_for_request.add(ready)
                    self.cooldown_events.append(
                        {"model": ready, "code": err.code, "cooldown_s": 0.0, "skipped": True}
                    )
                    logger.info(
                        "Skipping %s for oversized request (%d chars)", ready, request_chars
                    )
                    continue
                if err.code == "MODEL_NOT_FOUND":
                    self._disabled.add(ready)
                    self.cooldown_events.append(
                        {"model": ready, "code": err.code, "cooldown_s": None, "disabled": True}
                    )
                    logger.warning("Disabling unavailable fallback model %s (%s)", ready, err.code)
                    continue
                cooldown = self._cooldown_duration(ready, err)
                self._cooldown_until[ready] = self._monotonic() + cooldown
                self.cooldown_events.append(
                    {"model": ready, "code": err.code, "cooldown_s": round(cooldown, 2)}
                )
                logger.warning("Model %s hit %s; cooling down for %.1fs", ready, err.code, cooldown)
                continue
            self._consecutive_failures[ready] = 0
            self.successes_by_model[ready] += 1
            return response
        raise last_error or LlmClientError("RATE_LIMIT", retryable=True)
