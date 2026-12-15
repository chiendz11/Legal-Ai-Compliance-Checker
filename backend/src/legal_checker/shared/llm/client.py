"""OpenAI Responses API transport with bounded attempts and provider-independent audit.

Structured-output schema validation and legal interpretation belong to the caller.
The transport never logs request bodies, credentials, response bodies or raw errors.
"""

import json
import math
import random
import re
import threading
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from legal_checker.shared.contracts.common import Context
from legal_checker.shared.llm.audit import LlmAuditSink, audit_llm_call
from legal_checker.shared.llm.config import OpenAISettings
from legal_checker.shared.llm.context import get_tenant_for_run
from legal_checker.shared.llm.types import LlmClient, LlmClientError, LlmResponse

OPENAI_RESPONSES_URL = "https://api.openai.com/v1/responses"
__all__ = ["LlmClient", "LlmClientError", "LlmResponse", "OpenAIResponsesClient"]


def _token_count(value):
    return value if type(value) is int and value >= 0 else None


def _usage(data):
    usage = data.get("usage") if isinstance(data, dict) else None
    if not isinstance(usage, dict):
        return None, None
    input_tokens = _token_count(
        usage.get("input_tokens")
        if usage.get("input_tokens") is not None
        else usage.get("prompt_tokens")
    )
    output_tokens = _token_count(
        usage.get("output_tokens")
        if usage.get("output_tokens") is not None
        else usage.get("completion_tokens")
    )
    return input_tokens, output_tokens


def _model_version(value) -> str | None:
    """Accept a provider model identifier, never arbitrary response text as metadata."""
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}", value):
        return value
    return None


def _parse_duration_seconds(value: str | None) -> float | None:
    """Parse Go/Groq duration headers like '38.902s', '1m2.5s', or '500ms' into seconds."""
    if not value or not isinstance(value, str):
        return None
    raw = value.strip().lower()
    total = 0.0
    pos = 0
    for match in re.finditer(r"(\d+(?:\.\d+)?)(ms|s|m|h)", raw):
        if match.start() != pos:
            return None
        amount = float(match.group(1))
        unit = match.group(2)
        scale = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}[unit]
        total += amount * scale
        pos = match.end()
    if pos == 0 or pos != len(raw) or not math.isfinite(total):
        return None
    return max(0.0, total)


def _retry_after(value: str | None) -> float | None:
    """Retry-After is a minimum delay; excessive valid delays must not be truncated."""
    if value is None:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            date = parsedate_to_datetime(value)
            if date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
            seconds = (date - datetime.now(timezone.utc)).total_seconds()
        except (TypeError, ValueError, OverflowError):
            return None
    return max(0.0, seconds) if math.isfinite(seconds) else None


def strict_json_schema(schema):
    """Copy of a JSON schema that OpenAI strict structured outputs accept.

    Strict mode needs every property listed in ``required`` and closed objects. Optional
    model fields (``quote_id: str | None = None``) stay nullable, so the model can still
    send null; ``default`` is dropped because strict mode does not support it.
    """
    if isinstance(schema, list):
        return [strict_json_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    result = {k: strict_json_schema(v) for k, v in schema.items() if k != "default"}
    if isinstance(result.get("properties"), dict):
        result["required"] = list(result["properties"])
        result["additionalProperties"] = False
    return result


def _http_error(response: httpx.Response) -> LlmClientError:
    status = response.status_code
    detail = {}
    try:
        body = response.json()
        if isinstance(body, list) and body and isinstance(body[0], dict):
            body = body[0]
        detail = body.get("error", {}) if isinstance(body, dict) else {}
        identifiers = (
            {value for value in (detail.get("code"), detail.get("type")) if isinstance(value, str)}
            if isinstance(detail, dict)
            else set()
        )
    except (TypeError, ValueError):
        identifiers = set()
    if identifiers & {
        "insufficient_quota",
        "billing_hard_limit_reached",
        "billing_not_active",
        "usage_limit_reached",
    }:
        return LlmClientError("QUOTA_EXHAUSTED")
    if status == 402:
        # OpenRouter: insufficient credits / key spend limit reached.
        return LlmClientError("QUOTA_EXHAUSTED")
    if status == 401:
        return LlmClientError("AUTHENTICATION")
    if status == 403:
        return LlmClientError("PERMISSION_DENIED")
    if status == 404:
        return LlmClientError("MODEL_NOT_FOUND")
    if status == 413:
        return LlmClientError("REQUEST_TOO_LARGE", retryable=True)
    message = str(detail.get("message", "")).lower() if isinstance(detail, dict) else ""
    if status == 400 and "json_validate_failed" in identifiers:
        return LlmClientError("TEMPORARY_HTTP_ERROR", retryable=True)
    if status == 400 and (
        "maximum context length" in message or "context_length_exceeded" in message
    ):
        return LlmClientError("PROVIDER_CONTEXT_LIMIT")
    if status == 429 and "request too large" in message:
        return LlmClientError("REQUEST_TOO_LARGE", retryable=True)
    if status in {408, 409, 429} or status >= 500:
        retry_after = _retry_after(response.headers.get("retry-after"))
        # OpenAI-compatible Gemini responses can put RetryInfo in the JSON body
        # instead of an HTTP header. Keep only the numeric duration, never message/key.
        if isinstance(detail, dict):
            for item in (
                detail.get("details", []) if isinstance(detail.get("details"), list) else []
            ):
                if not isinstance(item, dict) or not str(item.get("@type", "")).endswith(
                    "google.rpc.RetryInfo"
                ):
                    continue
                delay = item.get("retryDelay")
                if isinstance(delay, str) and re.fullmatch(r"\d+(?:\.\d+)?s", delay):
                    seconds = float(delay[:-1])
                    if math.isfinite(seconds):
                        retry_after = max(retry_after or 0, seconds)
        if status == 429 and retry_after is None:
            for hdr_name in ("x-ratelimit-reset-tokens", "x-ratelimit-reset-requests"):
                parsed = _parse_duration_seconds(response.headers.get(hdr_name))
                if parsed is not None and 0.0 < parsed <= 3600.0:
                    retry_after = parsed
                    break
        return LlmClientError(
            "RATE_LIMIT" if status == 429 else "TEMPORARY_HTTP_ERROR",
            retryable=True,
            retry_after=retry_after,
        )
    return LlmClientError("INVALID_REQUEST")


def _embedded_error(data) -> LlmClientError | None:
    """OpenRouter may return HTTP 200 with only an upstream ``error`` object."""
    if not isinstance(data, dict) or "choices" in data or "output" in data:
        return None
    detail = data.get("error")
    if not isinstance(detail, dict):
        return None
    code = detail.get("code")
    try:
        status = int(code)
    except (TypeError, ValueError):
        status = 0
    if status == 402:
        return LlmClientError("QUOTA_EXHAUSTED")
    if status in {401, 403}:
        return LlmClientError("AUTHENTICATION" if status == 401 else "PERMISSION_DENIED")
    return LlmClientError("RATE_LIMIT" if status == 429 else "TEMPORARY_HTTP_ERROR", retryable=True)


def _strip_schema_titles(node: Any) -> Any:
    """Omit cosmetic JSON Schema titles and large enums (>12 items) to save tokens."""
    if isinstance(node, dict):
        result = {}
        for k, v in node.items():
            if k == "title":
                continue
            if k == "enum" and isinstance(v, list) and len(v) > 12:
                continue
            result[k] = _strip_schema_titles(v)
        return result
    if isinstance(node, list):
        return [_strip_schema_titles(item) for item in node]
    return node


def _parse_response(response: httpx.Response, data) -> LlmResponse:
    """Inspect protocol outcome after the completed HTTP attempt has been audited."""
    if not isinstance(data, dict):
        raise LlmClientError("INVALID_RESPONSE_JSON")
    texts = []
    if "choices" in data:
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise LlmClientError("INVALID_RESPONSE_JSON")
        first = choices[0]
        if not isinstance(first, dict):
            raise LlmClientError("INVALID_RESPONSE_JSON")
        msg = first.get("message", {})
        if not isinstance(msg, dict):
            raise LlmClientError("INVALID_RESPONSE_JSON")
        if msg.get("refusal"):
            raise LlmClientError("REFUSAL")
        content = msg.get("content")
        if not isinstance(content, str) or not content.strip():
            if first.get("finish_reason") == "length":
                raise LlmClientError("OUTPUT_TRUNCATED")
            raise LlmClientError("INVALID_RESPONSE_JSON")
        stripped = re.sub(
            r"^\s*<(?:thought|think)>.*?</(?:thought|think)>\s*",
            "",
            content,
            flags=re.DOTALL | re.IGNORECASE,
        ).strip()
        if stripped.startswith("```"):
            stripped = re.sub(
                r"^```(?:json)?\s*|\s*```$", "", stripped, flags=re.IGNORECASE
            ).strip()
        texts.append(stripped)
    else:
        if data.get("status") == "incomplete":
            raise LlmClientError("INCOMPLETE_RESPONSE")
        if data.get("status") != "completed":
            raise LlmClientError("FAILED_RESPONSE")
        output = data.get("output")
        if not isinstance(output, list):
            raise LlmClientError("INVALID_RESPONSE_JSON")
        for item in output:
            if not isinstance(item, dict) or item.get("type") != "message":
                continue
            content = item.get("content")
            if not isinstance(content, list):
                raise LlmClientError("INVALID_RESPONSE_JSON")
            for part in content:
                if not isinstance(part, dict):
                    raise LlmClientError("INVALID_RESPONSE_JSON")
                if part.get("type") == "refusal":
                    raise LlmClientError("REFUSAL")
                if part.get("type") == "output_text":
                    text = part.get("text")
                    if not isinstance(text, str):
                        raise LlmClientError("INVALID_RESPONSE_JSON")
                    texts.append(text)
    model = _model_version(data.get("model"))
    if not texts or not "".join(texts).strip() or model is None:
        raise LlmClientError("INVALID_RESPONSE_JSON")
    request_id = response.headers.get("x-request-id")
    if request_id is not None and not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", request_id):
        request_id = None
    input_tokens, output_tokens = _usage(data)
    return LlmResponse("".join(texts), model, request_id, input_tokens, output_tokens)


class OpenAIResponsesClient:
    """One non-streaming request per attempt; retry only transient transport failures.

    HTTPX phase timeouts bound individual socket operations. The total budget is
    checked before each attempt/retry, not advertised as a hard cancellation timer.
    Caller-injected HTTP clients must disable their own retries/redirect handling.
    """

    def __init__(
        self,
        settings: OpenAISettings,
        audit_sink: LlmAuditSink,
        *,
        http_client: httpx.Client | None = None,
        sleep=time.sleep,
        monotonic=time.monotonic,
        jitter=random.random,
        module: str = "COMPLIANCE",
    ):
        self.settings = settings
        self.audit_sink = audit_sink
        self._owns_client = http_client is None
        self._http = http_client or httpx.Client(follow_redirects=False)
        self._sleep = sleep
        self._monotonic = monotonic
        self._jitter = jitter
        self._last_attempt_started = None
        self._pace_lock = threading.Lock()
        if module not in {"COMPLIANCE", "DOCUMENT_INTELLIGENCE", "C11"}:
            raise ValueError("Unsupported LLM audit module")
        self.module = module

    def close(self) -> None:
        if self._owns_client:
            self._http.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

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
        """Call Responses with strict JSON schema and no server-side response storage."""
        context = Context.model_validate(context.model_dump())
        tenant_id = get_tenant_for_run(context.run_id)
        is_chat = self.settings.api_mode == "chat_completions"
        try:
            if is_chat:
                schema_str = json.dumps(_strip_schema_titles(schema), ensure_ascii=False)
                body = {
                    "model": self.settings.model,
                    "messages": [
                        {
                            "role": "system",
                            "content": (
                                f"{instructions}\n\n"
                                "You MUST return ONLY a valid JSON object strictly matching "
                                f"the requested schema:\n{schema_str}\n"
                                "Do not include any explanation or markdown formatting."
                            ),
                        },
                        {
                            "role": "user",
                            "content": json.dumps(payload, ensure_ascii=False, allow_nan=False),
                        },
                    ],
                    "response_format": {"type": "json_object"},
                    "max_tokens": self.settings.max_output_tokens,
                    "temperature": 0.0,
                }
                if self.settings.reasoning_effort is not None:
                    body["reasoning_effort"] = self.settings.reasoning_effort
            else:
                body = {
                    "model": self.settings.model,
                    "input": [
                        {"role": "system", "content": instructions},
                        {
                            "role": "user",
                            "content": json.dumps(payload, ensure_ascii=False, allow_nan=False),
                        },
                    ],
                    "text": {
                        "format": {
                            "type": "json_schema",
                            "name": "criterion_proposal",
                            "strict": True,
                            "schema": strict_json_schema(schema),
                        }
                    },
                    "max_output_tokens": self.settings.max_output_tokens,
                    "store": False,
                }
                if self.settings.reasoning_effort is not None:
                    body["reasoning"] = {"effort": self.settings.reasoning_effort}
            if tenant_id:
                body["user"] = tenant_id
            if "openrouter.ai" in self.settings.base_url and self.settings.model.startswith(
                "openai/"
            ):
                # The same model answers differently on each host, so one run prefers one host.
                body["provider"] = {"order": ["openai"], "allow_fallbacks": True}
            json.dumps(body, allow_nan=False)
        except (TypeError, ValueError):
            raise LlmClientError("INVALID_INPUT") from None
        deadline = self._monotonic() + self.settings.total_timeout_seconds
        for attempt in range(1, self.settings.max_attempts + 1):
            remaining = deadline - self._monotonic()
            if remaining <= 0:
                raise LlmClientError("DEADLINE_EXCEEDED")
            try:
                return self._attempt(
                    context,
                    body,
                    prompt_version,
                    schema_version,
                    attempt,
                    min(self.settings.timeout_seconds, remaining),
                )
            except LlmClientError as error:
                if (
                    not error.retryable
                    or attempt >= self.settings.max_attempts
                    or getattr(error, "__notes__", None)
                ):
                    raise
                delay = min(
                    2 ** (attempt - 1) + min(1.0, max(0.0, float(self._jitter()))),
                    self.settings.max_retry_delay_seconds,
                )
                if error.code == "RATE_LIMIT" and self.settings.min_request_interval_seconds:
                    delay = max(
                        delay,
                        min(
                            3 * self.settings.min_request_interval_seconds,
                            self.settings.max_retry_delay_seconds,
                        ),
                    )
                if error.retry_after is not None:
                    if error.retry_after > self.settings.max_retry_delay_seconds:
                        raise
                    delay = max(delay, error.retry_after)
                if delay >= deadline - self._monotonic():
                    raise
                self._sleep(delay)
        raise AssertionError("Attempt loop must either return or raise")

    def _attempt(self, context, body, prompt_version, schema_version, attempt, timeout):
        """Audit precisely one HTTP call; semantic parsing never replays a paid call."""
        with self._pace_lock:
            now = self._monotonic()
            delay = 0.0
            if self._last_attempt_started is not None:
                delay = self.settings.min_request_interval_seconds - (
                    now - self._last_attempt_started
                )
            if delay > 0:
                if delay >= timeout:
                    raise LlmClientError("DEADLINE_EXCEEDED")
                self._last_attempt_started = now + delay
            else:
                self._last_attempt_started = now
        if delay > 0:
            self._sleep(delay)
            timeout -= delay
        base = self.settings.base_url.rstrip("/")
        if self.settings.api_mode == "chat_completions":
            url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
        else:
            url = base if base.endswith("/responses") else f"{base}/responses"
        with audit_llm_call(
            self.audit_sink,
            context=context,
            module=self.module,
            provider=self.settings.provider,
            model_version=self.settings.model,
            prompt_version=prompt_version,
            schema_version=schema_version,
            input_payload=body,
            attempt=attempt,
        ) as call:
            request_headers = {
                "Authorization": f"Bearer {self.settings.api_key}",
                "User-Agent": "legal-checker-backend/1.0",
                "X-LiteLLM-Run-Id": context.run_id,
                "X-LiteLLM-Case-Id": context.ca_id,
            }
            tenant_id = get_tenant_for_run(context.run_id)
            if tenant_id:
                request_headers["X-LiteLLM-Tenant-Id"] = tenant_id
            try:
                response = self._http.post(
                    url,
                    json=body,
                    headers=request_headers,
                    timeout=timeout,
                    follow_redirects=False,
                )
            except httpx.TimeoutException:
                call.set_error_code("TIMEOUT")
                raise LlmClientError("TIMEOUT", retryable=True) from None
            except httpx.RequestError:
                call.set_error_code("CONNECTION_ERROR")
                raise LlmClientError("CONNECTION_ERROR", retryable=True) from None
            if not 200 <= response.status_code < 300:
                error = _http_error(response)
                call.set_error_code(error.code)
                raise error
            try:
                data = response.json()
            except ValueError:
                data = None
            embedded = _embedded_error(data)
            if embedded is not None:
                call.set_error_code(embedded.code)
                raise embedded
            input_tokens, output_tokens = _usage(data)
            # A completed HTTP call is audited even if its semantic result is later
            # refused, incomplete or malformed. No response body is persisted.
            actual_model = _model_version(data.get("model")) if isinstance(data, dict) else None
            call.complete(
                response.content,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                model_version=actual_model,
            )
        return _parse_response(response, data)
