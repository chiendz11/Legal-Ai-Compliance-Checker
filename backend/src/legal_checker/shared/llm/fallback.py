"""Multi-model fallback LLM router with per-model quota/rate-limit cooldowns."""

import json
import logging
import threading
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
        # Assign unique internal slot IDs so multiple API keys can serve the same model
        # with independent per-key rate-limit/quota cooldowns and round-robin lanes.
        model_counts = Counter(s.model for s in self._model_settings)
        provider_key_index: dict[tuple[str, str], int] = {}
        provider_key_counts: Counter[str] = Counter()
        for s in self._model_settings:
            pk = (s.provider, s.api_key)
            if pk not in provider_key_index:
                provider_key_counts[s.provider] += 1
                provider_key_index[pk] = provider_key_counts[s.provider]
        self._slot_ids: list[str] = []
        self._settings_by_slot: dict[str, OpenAISettings] = {}
        self._lane_by_slot: dict[str, str] = {}
        for s in self._model_settings:
            kidx = provider_key_index[(s.provider, s.api_key)]
            slot_id = s.model if model_counts[s.model] == 1 else f"{s.model}#k{kidx}"
            lane = s.provider if provider_key_counts[s.provider] == 1 else f"{s.provider}#k{kidx}"
            self._slot_ids.append(slot_id)
            self._settings_by_slot[slot_id] = s
            self._lane_by_slot[slot_id] = lane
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
            self._clients = {
                slot_id: (
                    clients_by_model[slot_id]
                    if slot_id in clients_by_model
                    else clients_by_model[s.model]
                )
                for slot_id, s in zip(self._slot_ids, self._model_settings, strict=True)
            }
        else:
            self._clients = {
                slot_id: OpenAIResponsesClient(
                    s,
                    audit_sink,
                    http_client=self._http,
                    sleep=sleep,
                    monotonic=monotonic,
                    module=module,
                )
                for slot_id, s in zip(self._slot_ids, self._model_settings, strict=True)
            }
        self._lock = threading.Lock()
        self._cooldown_until: dict[str, float] = {}
        self._consecutive_failures: Counter[str] = Counter()
        self._disabled: set[str] = set()
        self._rotate_providers = bool(rotate_providers)
        self._lane_order: list[str] = list(dict.fromkeys(self._lane_by_slot.values()))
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
        with self._lock:
            return {
                "models": list(dict.fromkeys(s.model for s in self._model_settings)),
                "lanes": list(self._lane_order),
                "disabled": sorted(self._disabled),
                "attempts_by_model": dict(self.attempts_by_model),
                "successes_by_model": dict(self.successes_by_model),
                "errors_by_model": {m: dict(c) for m, c in self.errors_by_model.items()},
                "cooldown_events": list(self.cooldown_events),
            }

    def _pick_ready_model(self, active: list[str], now: float) -> str | None:
        """Select highest-priority ready slot, optionally round-robin across provider/key lanes."""
        ready_slots = [sid for sid in active if now >= self._cooldown_until.get(sid, 0.0)]
        if not ready_slots:
            return None
        if not self._rotate_providers or len(self._lane_order) < 2:
            return ready_slots[0]
        by_lane: dict[str, str] = {}
        for sid in ready_slots:
            lane = self._lane_by_slot[sid]
            if lane not in by_lane:
                by_lane[lane] = sid
        if len(by_lane) == 1:
            chosen = next(iter(by_lane.values()))
            lane = self._lane_by_slot[chosen]
            self._provider_cursor = (self._lane_order.index(lane) + 1) % len(self._lane_order)
            return chosen
        n = len(self._lane_order)
        for offset in range(n):
            idx = (self._provider_cursor + offset) % n
            lane = self._lane_order[idx]
            if lane in by_lane:
                self._provider_cursor = (idx + 1) % n
                return by_lane[lane]
        return ready_slots[0]

    def _active_models(self) -> list[str]:
        return [sid for sid in self._slot_ids if sid not in self._disabled]

    def _cooldown_duration(self, slot_id: str, err: LlmClientError) -> float:
        if err.code == "QUOTA_EXHAUSTED":
            return max(self.quota_cooldown_seconds, err.retry_after or 0.0)
        streak = self._consecutive_failures[slot_id] + 1
        self._consecutive_failures[slot_id] = streak
        provider = self._settings_by_slot[slot_id].provider
        if err.code == "RATE_LIMIT":
            if provider == "GROQ" and err.retry_after is not None and err.retry_after <= 60.0:
                scaled = max(5.0, err.retry_after + 1.0) * (2 ** min(streak - 1, 2))
                return min(120.0, scaled)
            base = self.rate_limit_cooldown_seconds * (2 ** min(streak - 1, 3))
            cap = max(self.quota_cooldown_seconds, err.retry_after or 0.0)
            return min(cap, max(base, err.retry_after or 0.0))
        base = self.transient_cooldown_seconds * (2 ** min(streak - 1, 4))
        return min(600.0, max(base, err.retry_after or 0.0))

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
        max_iterations = max(4, len(self._slot_ids) * 4)
        for _ in range(max_iterations):
            sleep_wait = 0.0
            with self._lock:
                active = [
                    slot_id
                    for slot_id in self._active_models()
                    if slot_id not in skipped_for_request
                    and (
                        self._settings_by_slot[slot_id].max_request_chars is None
                        or request_chars <= self._settings_by_slot[slot_id].max_request_chars
                    )
                ]
                if not active:
                    fallback_code = (
                        "REQUEST_TOO_LARGE" if skipped_for_request else "MODEL_NOT_FOUND"
                    )
                    raise last_error or LlmClientError(fallback_code)
                now = self._monotonic()
                ready = self._pick_ready_model(active, now)
                if ready is None:
                    earliest = min(self._cooldown_until.get(sid, 0.0) for sid in active)
                    wait = max(0.0, earliest - now)
                    if wait <= 0.0:
                        ready = active[0]
                    elif waited + wait <= self.max_cooldown_wait_seconds:
                        sleep_wait = wait
                    else:
                        raise last_error or LlmClientError(
                            "RATE_LIMIT", retryable=True, retry_after=wait
                        )
                if ready is not None:
                    model_name = self._settings_by_slot[ready].model
                    self.attempts_by_model[model_name] += 1
                    target_client = self._clients[ready]
            if sleep_wait > 0.0:
                logger.info("All fallback models cooling down; sleeping %.1fs", sleep_wait)
                self._sleep(sleep_wait)
                waited += sleep_wait
                continue
            try:
                response = target_client.complete(
                    context,
                    instructions=instructions,
                    payload=payload,
                    schema=schema,
                    prompt_version=prompt_version,
                    schema_version=schema_version,
                )
            except LlmClientError as err:
                last_error = err
                with self._lock:
                    self.errors_by_model[model_name][err.code] += 1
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
                        logger.warning(
                            "Disabling unavailable fallback model %s (%s)", ready, err.code
                        )
                        continue
                    cooldown = self._cooldown_duration(ready, err)
                    until = self._monotonic() + cooldown
                    self._cooldown_until[ready] = max(self._cooldown_until.get(ready, 0.0), until)
                    if err.code in {"TIMEOUT", "TEMPORARY_HTTP_ERROR", "CONNECTION_ERROR"}:
                        # Endpoint/model-level outage affects every key for the same model;
                        # cool down sibling keys too so one stalled model never blocks calls.
                        for sid in self._slot_ids:
                            if self._settings_by_slot[sid].model == model_name:
                                skipped_for_request.add(sid)
                                self._cooldown_until[sid] = max(
                                    self._cooldown_until.get(sid, 0.0), until
                                )
                    self.cooldown_events.append(
                        {"model": ready, "code": err.code, "cooldown_s": round(cooldown, 2)}
                    )
                    logger.warning(
                        "Model %s hit %s; cooling down for %.1fs", ready, err.code, cooldown
                    )
                continue
            with self._lock:
                self._consecutive_failures[ready] = 0
                self.successes_by_model[model_name] += 1
            return response
        raise last_error or LlmClientError("RATE_LIMIT", retryable=True)
