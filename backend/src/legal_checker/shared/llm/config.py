"""Explicit OpenAI configuration; secrets never appear in configuration reprs."""

import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

from legal_checker.core.config import PROJECT_ROOT

DEFAULT_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
DEFAULT_GEMINI_MODELS: tuple[str, ...] = (
    "gemini-3.8-flash",
    "gemini-3.7-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash",
    "gemini-3-flash-preview",
    "gemini-flash-latest",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3.1-flash-lite-preview",
    "gemini-flash-lite-latest",
    "gemini-4-hydrogen",
    "gemma-4-31b-it",
    "gemma-4-26b-a4b-it",
)
DEFAULT_GEMINI_TIER1_MODELS: tuple[str, ...] = (
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3.1-flash-lite-preview",
    "gemini-flash-lite-latest",
    "gemini-3-flash-preview",
    "gemini-4-hydrogen",
    "gemma-4-31b-it",
    "gemma-4-26b-a4b-it",
)
DEFAULT_GEMINI_ESCALATION_MODELS: tuple[str, ...] = (
    "gemini-3.8-flash",
    "gemini-3.7-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash",
    "gemini-3-flash-preview",
    "gemini-flash-latest",
)
DEFAULT_GROQ_BASE_URL = "https://api.groq.com/openai/v1"
DEFAULT_GROQ_PRIMARY_MODELS: tuple[str, ...] = (
    "openai/gpt-oss-20b",
    "qwen/qwen3.8-27b",
)
DEFAULT_GROQ_ESCALATION_MODELS: tuple[str, ...] = (
    "openai/gpt-oss-120b",
    "qwen/qwen3.8-27b",
    "openai/gpt-oss-20b",
)


class LlmConfigurationError(ValueError):
    """Safe configuration error containing a variable name, never its value."""


def _float(value, name: str, lower: float, upper: float) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        raise LlmConfigurationError(f"{name} must be a finite number") from None
    if isinstance(value, bool) or not math.isfinite(result) or not lower <= result <= upper:
        raise LlmConfigurationError(f"{name} must be within [{lower}, {upper}]")
    return result


def _int(value, name: str, lower: int, upper: int) -> int:
    if isinstance(value, bool) or not re.fullmatch(r"[0-9]+", str(value)):
        raise LlmConfigurationError(f"{name} must be an integer")
    result = int(value)
    if not lower <= result <= upper:
        raise LlmConfigurationError(f"{name} must be within [{lower}, {upper}]")
    return result


def _validate_reasoning_effort(value: str | None) -> None:
    if value is not None and value not in {"minimal", "low", "medium", "high", "none"}:
        raise LlmConfigurationError("reasoning_effort must be minimal, low, medium, high, or none")


def _parse_reasoning_effort(raw: str | None) -> str | None:
    cleaned = (raw or "").strip().lower()
    return None if cleaned in {"", "default", "off"} else cleaned


@dataclass(frozen=True)
class OpenAISettings:
    """No implicit model or key: the application must choose both explicitly."""

    api_key: str = field(repr=False)
    model: str
    base_url: str = "https://api.openai.com/v1"
    provider: str = "OPENAI"
    api_mode: str = "auto"
    timeout_seconds: float = 45.0
    max_output_tokens: int = 3000
    max_attempts: int = 2
    max_retry_delay_seconds: float = 10.0
    total_timeout_seconds: float = 120.0
    min_request_interval_seconds: float = 0.0
    reasoning_effort: str | None = None
    max_request_chars: int | None = None

    def __post_init__(self):
        _validate_reasoning_effort(self.reasoning_effort)
        if not isinstance(self.api_key, str) or not self.api_key.strip():
            raise LlmConfigurationError("OPENAI_API_KEY is required for live calls")
        if any(not 33 <= ord(character) <= 126 for character in self.api_key):
            raise LlmConfigurationError(
                "OPENAI_API_KEY must contain printable ASCII without spaces"
            )
        if not isinstance(self.model, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}", self.model
        ):
            raise LlmConfigurationError("OPENAI_MODEL is required and must be a model ID")
        for attr, name, lower, upper in (
            ("timeout_seconds", "C07_LLM_TIMEOUT_SECONDS", 0.1, 300.0),
            ("max_retry_delay_seconds", "C07_LLM_MAX_RETRY_DELAY_SECONDS", 0.0, 120.0),
            ("total_timeout_seconds", "C07_LLM_TOTAL_TIMEOUT_SECONDS", 0.1, 600.0),
            ("min_request_interval_seconds", "C07_LLM_MIN_REQUEST_INTERVAL_SECONDS", 0.0, 60.0),
        ):
            object.__setattr__(self, attr, _float(getattr(self, attr), name, lower, upper))
        object.__setattr__(
            self,
            "max_output_tokens",
            _int(self.max_output_tokens, "C07_LLM_MAX_OUTPUT_TOKENS", 1, 32768),
        )
        object.__setattr__(
            self, "max_attempts", _int(self.max_attempts, "C07_LLM_MAX_ATTEMPTS", 1, 5)
        )
        if self.max_request_chars is not None:
            object.__setattr__(
                self,
                "max_request_chars",
                _int(self.max_request_chars, "C07_LLM_MAX_REQUEST_CHARS", 1000, 500000),
            )
        # Determine provider and mode dynamically
        base = self.base_url.rstrip("/")
        if (
            "groq.com" in base.lower()
            or self.api_key.startswith("gsk_")
            or self.provider.upper() == "GROQ"
        ):
            object.__setattr__(self, "provider", "GROQ")
            if base == "https://api.openai.com/v1" or not base:
                base = "https://api.groq.com/openai/v1"
            if self.api_mode == "auto":
                object.__setattr__(self, "api_mode", "chat_completions")
        elif (
            "generativelanguage.googleapis.com" in base.lower() or self.provider.upper() == "GEMINI"
        ):
            object.__setattr__(self, "provider", "GEMINI")
            if base == "https://api.openai.com/v1" or not base:
                base = DEFAULT_GEMINI_BASE_URL
            if self.api_mode == "auto":
                object.__setattr__(self, "api_mode", "chat_completions")
        elif self.api_mode == "auto":
            object.__setattr__(
                self,
                "api_mode",
                "responses"
                if base.endswith("/responses") or "openai.com" in base
                else "chat_completions",
            )
        object.__setattr__(self, "base_url", base)

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None):
        """Load local .env only when no explicit mapping is supplied (e.g. in tests)."""
        if environ is None:
            load_dotenv(PROJECT_ROOT / ".env", override=False)
            environ = os.environ
        is_groq = environ.get("ASSESSMENT_LLM") == "groq"
        if is_groq:
            api_key = (
                environ.get("GROQ_API_KEY")
                or environ.get("LLM_API_KEY")
                or environ.get("OPENAI_API_KEY", "")
            )
            base_url = (
                environ.get("GROQ_BASE_URL")
                or environ.get("LLM_BASE_URL")
                or "https://api.groq.com/openai/v1"
            )
            model = environ.get("GROQ_MODEL") or environ.get("LLM_MODEL") or "openai/gpt-oss-20b"
        else:
            api_key = (
                environ.get("OPENAI_API_KEY")
                or environ.get("GROQ_API_KEY")
                or environ.get("LLM_API_KEY", "")
            )
            base_url = (
                environ.get("OPENAI_BASE_URL")
                or environ.get("GROQ_BASE_URL")
                or environ.get("LLM_BASE_URL", "")
            )
            model = (
                environ.get("OPENAI_MODEL")
                or environ.get("GROQ_MODEL")
                or environ.get("LLM_MODEL", "")
            )
            if api_key.startswith("gsk_"):
                is_groq = True
                if not base_url:
                    base_url = "https://api.groq.com/openai/v1"
                if not model:
                    model = environ.get("GROQ_MODEL", "openai/gpt-oss-20b")
        if not base_url:
            base_url = "https://api.openai.com/v1"
        provider = "GROQ" if is_groq else "OPENAI"
        return cls(
            api_key=api_key,
            model=model,
            base_url=base_url,
            provider=provider,
            timeout_seconds=environ.get("C07_LLM_TIMEOUT_SECONDS", "45"),
            max_output_tokens=environ.get("C07_LLM_MAX_OUTPUT_TOKENS", "3000"),
            max_attempts=environ.get("C07_LLM_MAX_ATTEMPTS", "2"),
            max_retry_delay_seconds=environ.get("C07_LLM_MAX_RETRY_DELAY_SECONDS", "10"),
            total_timeout_seconds=environ.get("C07_LLM_TOTAL_TIMEOUT_SECONDS", "120"),
            min_request_interval_seconds=environ.get("C07_LLM_MIN_REQUEST_INTERVAL_SECONDS", "0"),
            reasoning_effort=_parse_reasoning_effort(environ.get("OPENAI_REASONING_EFFORT")),
        )

    @classmethod
    def from_escalation_env(cls, environ: Mapping[str, str] | None = None):
        """Optional Tier-2 OpenAI/OpenRouter/vLLM settings for escalated C07 & adverse checks."""
        if environ is None:
            load_dotenv(PROJECT_ROOT / ".env", override=False)
            environ = os.environ
        esc_model = (environ.get("OPENAI_ESCALATION_MODEL") or "").strip()
        esc_effort_raw = environ.get("OPENAI_ESCALATION_REASONING_EFFORT")
        has_esc_effort = bool((esc_effort_raw or "").strip())
        if not esc_model and not has_esc_effort:
            return None
        esc_env = dict(environ)
        if esc_model:
            esc_env["OPENAI_MODEL"] = esc_model
        if has_esc_effort:
            esc_env["OPENAI_REASONING_EFFORT"] = esc_effort_raw or ""
        if (environ.get("OPENAI_ESCALATION_BASE_URL") or "").strip():
            esc_env["OPENAI_BASE_URL"] = environ["OPENAI_ESCALATION_BASE_URL"].strip()
        if (environ.get("OPENAI_ESCALATION_API_KEY") or "").strip():
            esc_env["OPENAI_API_KEY"] = environ["OPENAI_ESCALATION_API_KEY"].strip()
        return cls.from_env(esc_env)


def _read_key_file(path_value: str, env_name: str = "GEMINI_API_KEY_FILE") -> str:
    try:
        key = Path(path_value).expanduser().read_text(encoding="utf-8").strip()
    except OSError:
        raise LlmConfigurationError(f"{env_name} could not be read") from None
    if not key:
        raise LlmConfigurationError(f"{env_name} must not be empty")
    return key


@dataclass(frozen=True)
class GeminiFallbackSettings:
    """Multi-model Google AI Studio configuration; secrets never appear in reprs."""

    api_key: str = field(repr=False)
    extra_api_keys: tuple[str, ...] = field(default=(), repr=False)
    models: tuple[str, ...] = DEFAULT_GEMINI_MODELS
    base_url: str = DEFAULT_GEMINI_BASE_URL
    timeout_seconds: float = 90.0
    max_output_tokens: int = 8192
    max_retry_delay_seconds: float = 10.0
    total_timeout_seconds: float = 180.0
    min_request_interval_seconds: float = 2.0
    rate_limit_cooldown_seconds: float = 65.0
    transient_cooldown_seconds: float = 45.0
    quota_cooldown_seconds: float = 3600.0
    max_cooldown_wait_seconds: float = 90.0
    reasoning_effort: str | None = "low"

    def __post_init__(self):
        _validate_reasoning_effort(self.reasoning_effort)
        if not isinstance(self.api_key, str) or not self.api_key.strip():
            raise LlmConfigurationError("GEMINI_API_KEY or GEMINI_API_KEY_FILE is required")
        if any(not 33 <= ord(ch) <= 126 for ch in self.api_key):
            raise LlmConfigurationError(
                "GEMINI_API_KEY must contain printable ASCII without spaces"
            )
        cleaned_extra: list[str] = []
        seen_keys = {self.api_key}
        for raw_key in self.extra_api_keys:
            if not isinstance(raw_key, str) or not raw_key.strip():
                continue
            k = raw_key.strip()
            if any(not 33 <= ord(ch) <= 126 for ch in k):
                raise LlmConfigurationError(
                    "GEMINI_API_KEY_FILES must contain printable ASCII keys without spaces"
                )
            if k not in seen_keys:
                seen_keys.add(k)
                cleaned_extra.append(k)
        object.__setattr__(self, "extra_api_keys", tuple(cleaned_extra))
        models = tuple(m.strip() for m in self.models if isinstance(m, str) and m.strip())
        if not models or any(
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}", m) for m in models
        ):
            raise LlmConfigurationError("GEMINI_MODELS must contain valid model IDs")
        object.__setattr__(self, "models", models)
        object.__setattr__(self, "base_url", self.base_url.rstrip("/") or DEFAULT_GEMINI_BASE_URL)
        for attr, name, lower, upper in (
            ("timeout_seconds", "C07_LLM_TIMEOUT_SECONDS", 0.1, 300.0),
            ("max_retry_delay_seconds", "C07_LLM_MAX_RETRY_DELAY_SECONDS", 0.0, 120.0),
            ("total_timeout_seconds", "C07_LLM_TOTAL_TIMEOUT_SECONDS", 0.1, 600.0),
            ("min_request_interval_seconds", "C07_LLM_MIN_REQUEST_INTERVAL_SECONDS", 0.0, 60.0),
            ("rate_limit_cooldown_seconds", "GEMINI_RATE_LIMIT_COOLDOWN_SECONDS", 0.0, 86400.0),
            ("transient_cooldown_seconds", "GEMINI_TRANSIENT_COOLDOWN_SECONDS", 0.0, 3600.0),
            ("quota_cooldown_seconds", "GEMINI_QUOTA_COOLDOWN_SECONDS", 0.0, 86400.0),
            ("max_cooldown_wait_seconds", "GEMINI_MAX_COOLDOWN_WAIT_SECONDS", 0.0, 600.0),
        ):
            object.__setattr__(self, attr, _float(getattr(self, attr), name, lower, upper))
        object.__setattr__(
            self,
            "max_output_tokens",
            _int(self.max_output_tokens, "C07_LLM_MAX_OUTPUT_TOKENS", 1, 32768),
        )

    def all_api_keys(self) -> tuple[str, ...]:
        """Return ordered unique Gemini API keys without exposing them in repr."""
        return (self.api_key, *self.extra_api_keys)

    def per_model_settings(self) -> list[OpenAISettings]:
        """Build one OpenAISettings per (model, key) with max_attempts=1 so router rotates."""
        return [
            OpenAISettings(
                api_key=key,
                model=model,
                base_url=self.base_url,
                provider="GEMINI",
                api_mode="chat_completions",
                timeout_seconds=self.timeout_seconds,
                max_output_tokens=self.max_output_tokens,
                max_attempts=1,
                max_retry_delay_seconds=self.max_retry_delay_seconds,
                total_timeout_seconds=self.total_timeout_seconds,
                min_request_interval_seconds=self.min_request_interval_seconds,
                reasoning_effort=(
                    None if model.lower().startswith("gemma-") else self.reasoning_effort
                ),
            )
            for model in self.models
            for key in self.all_api_keys()
        ]

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None):
        """Read GEMINI_API_KEY, GEMINI_API_KEY_FILE, or GEMINI_API_KEY_FILES cleanly."""
        if environ is None:
            load_dotenv(PROJECT_ROOT / ".env", override=False)
            environ = os.environ
        keys: list[str] = []
        raw_files = (environ.get("GEMINI_API_KEY_FILES") or "").strip()
        if raw_files:
            for item in re.split(r"[,;]", raw_files):
                p = item.strip()
                if p:
                    keys.append(_read_key_file(p, "GEMINI_API_KEY_FILES"))
        single_key = (environ.get("GEMINI_API_KEY") or "").strip()
        if single_key:
            keys.append(single_key)
        elif environ.get("GEMINI_API_KEY_FILE"):
            keys.append(_read_key_file(environ["GEMINI_API_KEY_FILE"]))
        api_key = keys[0] if keys else ""
        extra_api_keys = tuple(keys[1:]) if len(keys) > 1 else ()
        raw_models = environ.get("GEMINI_MODELS")
        models = (
            tuple(m.strip() for m in raw_models.split(",") if m.strip())
            if raw_models
            else DEFAULT_GEMINI_MODELS
        )
        raw_effort = (environ.get("GEMINI_REASONING_EFFORT", "low") or "").strip().lower()
        reasoning_effort = None if raw_effort in {"", "default", "off"} else raw_effort
        return cls(
            api_key=api_key,
            extra_api_keys=extra_api_keys,
            models=models,
            base_url=environ.get("GEMINI_BASE_URL", DEFAULT_GEMINI_BASE_URL),
            timeout_seconds=environ.get("C07_LLM_TIMEOUT_SECONDS", "90"),
            max_output_tokens=environ.get("C07_LLM_MAX_OUTPUT_TOKENS", "8192"),
            max_retry_delay_seconds=environ.get("C07_LLM_MAX_RETRY_DELAY_SECONDS", "10"),
            total_timeout_seconds=environ.get("C07_LLM_TOTAL_TIMEOUT_SECONDS", "180"),
            min_request_interval_seconds=environ.get("C07_LLM_MIN_REQUEST_INTERVAL_SECONDS", "2"),
            rate_limit_cooldown_seconds=environ.get("GEMINI_RATE_LIMIT_COOLDOWN_SECONDS", "65"),
            transient_cooldown_seconds=environ.get("GEMINI_TRANSIENT_COOLDOWN_SECONDS", "45"),
            quota_cooldown_seconds=environ.get("GEMINI_QUOTA_COOLDOWN_SECONDS", "3600"),
            max_cooldown_wait_seconds=environ.get("GEMINI_MAX_COOLDOWN_WAIT_SECONDS", "90"),
            reasoning_effort=reasoning_effort,
        )

    @classmethod
    def from_escalation_env(cls, environ: Mapping[str, str] | None = None):
        """Optional Tier-2 Gemini fallback pool reserved for high-stakes semantic checks."""
        if environ is None:
            load_dotenv(PROJECT_ROOT / ".env", override=False)
            environ = os.environ
        raw_models = (environ.get("GEMINI_ESCALATION_MODELS") or "").strip()
        if not raw_models:
            return None
        esc_env = dict(environ)
        esc_env["GEMINI_MODELS"] = raw_models
        if "GEMINI_ESCALATION_REASONING_EFFORT" in environ:
            esc_env["GEMINI_REASONING_EFFORT"] = environ["GEMINI_ESCALATION_REASONING_EFFORT"]
        return cls.from_env(esc_env)


@dataclass(frozen=True)
class GroqFallbackSettings:
    """Multi-model Groq Cloud configuration; secrets never appear in reprs."""

    api_key: str = field(repr=False)
    models: tuple[str, ...] = DEFAULT_GROQ_ESCALATION_MODELS
    base_url: str = DEFAULT_GROQ_BASE_URL
    timeout_seconds: float = 90.0
    max_output_tokens: int = 750
    max_retry_delay_seconds: float = 10.0
    total_timeout_seconds: float = 180.0
    min_request_interval_seconds: float = 2.0
    rate_limit_cooldown_seconds: float = 20.0
    transient_cooldown_seconds: float = 30.0
    quota_cooldown_seconds: float = 3600.0
    max_cooldown_wait_seconds: float = 90.0
    max_request_chars: int = 22000

    def __post_init__(self):
        if not isinstance(self.api_key, str) or not self.api_key.strip():
            raise LlmConfigurationError("GROQ_API_KEY or GROQ_API_KEY_FILE is required")
        if any(not 33 <= ord(ch) <= 126 for ch in self.api_key):
            raise LlmConfigurationError("GROQ_API_KEY must contain printable ASCII without spaces")
        models = tuple(m.strip() for m in self.models if isinstance(m, str) and m.strip())
        if not models or any(
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}", m) for m in models
        ):
            raise LlmConfigurationError("GROQ_MODELS must contain valid model IDs")
        object.__setattr__(self, "models", models)
        object.__setattr__(self, "base_url", self.base_url.rstrip("/") or DEFAULT_GROQ_BASE_URL)
        for attr, name, lower, upper in (
            ("timeout_seconds", "C07_LLM_TIMEOUT_SECONDS", 0.1, 300.0),
            ("max_retry_delay_seconds", "C07_LLM_MAX_RETRY_DELAY_SECONDS", 0.0, 120.0),
            ("total_timeout_seconds", "C07_LLM_TOTAL_TIMEOUT_SECONDS", 0.1, 600.0),
            ("min_request_interval_seconds", "C07_LLM_MIN_REQUEST_INTERVAL_SECONDS", 0.0, 60.0),
            ("rate_limit_cooldown_seconds", "GROQ_RATE_LIMIT_COOLDOWN_SECONDS", 0.0, 86400.0),
            ("transient_cooldown_seconds", "GROQ_TRANSIENT_COOLDOWN_SECONDS", 0.0, 3600.0),
            ("quota_cooldown_seconds", "GROQ_QUOTA_COOLDOWN_SECONDS", 0.0, 86400.0),
            ("max_cooldown_wait_seconds", "GROQ_MAX_COOLDOWN_WAIT_SECONDS", 0.0, 600.0),
        ):
            object.__setattr__(self, attr, _float(getattr(self, attr), name, lower, upper))
        object.__setattr__(
            self,
            "max_output_tokens",
            _int(self.max_output_tokens, "GROQ_MAX_OUTPUT_TOKENS", 1, 32768),
        )
        object.__setattr__(
            self,
            "max_request_chars",
            _int(self.max_request_chars, "GROQ_MAX_REQUEST_CHARS", 1000, 500000),
        )

    def per_model_settings(self) -> list[OpenAISettings]:
        """Build per-model settings respecting Groq free-tier OTPM and TPM caps."""
        items: list[OpenAISettings] = []
        for model in self.models:
            is_qwen3 = "qwen3" in model.lower()
            items.append(
                OpenAISettings(
                    api_key=self.api_key,
                    model=model,
                    base_url=self.base_url,
                    provider="GROQ",
                    api_mode="chat_completions",
                    timeout_seconds=self.timeout_seconds,
                    max_output_tokens=(
                        min(self.max_output_tokens, 900)
                        if is_qwen3
                        else min(self.max_output_tokens, 2048)
                    ),
                    max_attempts=1,
                    max_retry_delay_seconds=self.max_retry_delay_seconds,
                    total_timeout_seconds=self.total_timeout_seconds,
                    min_request_interval_seconds=self.min_request_interval_seconds,
                    reasoning_effort="none" if is_qwen3 else "low",
                    max_request_chars=self.max_request_chars,
                )
            )
        return items

    @classmethod
    def from_env(
        cls, environ: Mapping[str, str] | None = None, *, escalation: bool = False
    ) -> "GroqFallbackSettings | None":
        """Read GROQ_API_KEY or GROQ_API_KEY_FILE; return None when not configured."""
        if environ is None:
            load_dotenv(PROJECT_ROOT / ".env", override=False)
            environ = os.environ
        api_key = (environ.get("GROQ_API_KEY") or "").strip()
        if not api_key and environ.get("GROQ_API_KEY_FILE"):
            api_key = _read_key_file(environ["GROQ_API_KEY_FILE"], "GROQ_API_KEY_FILE")
        if not api_key:
            return None
        raw_models = environ.get("GROQ_ESCALATION_MODELS" if escalation else "GROQ_MODELS")
        default_models = (
            DEFAULT_GROQ_ESCALATION_MODELS if escalation else DEFAULT_GROQ_PRIMARY_MODELS
        )
        models = (
            tuple(m.strip() for m in raw_models.split(",") if m.strip())
            if raw_models
            else default_models
        )
        return cls(
            api_key=api_key,
            models=models,
            base_url=environ.get("GROQ_BASE_URL", DEFAULT_GROQ_BASE_URL),
            timeout_seconds=environ.get("C07_LLM_TIMEOUT_SECONDS", "90"),
            max_output_tokens=environ.get("GROQ_MAX_OUTPUT_TOKENS", "750"),
            max_retry_delay_seconds=environ.get("C07_LLM_MAX_RETRY_DELAY_SECONDS", "10"),
            total_timeout_seconds=environ.get("C07_LLM_TOTAL_TIMEOUT_SECONDS", "180"),
            min_request_interval_seconds=environ.get(
                "GROQ_MIN_REQUEST_INTERVAL_SECONDS",
                environ.get("C07_LLM_MIN_REQUEST_INTERVAL_SECONDS", "2.1"),
            ),
            rate_limit_cooldown_seconds=environ.get("GROQ_RATE_LIMIT_COOLDOWN_SECONDS", "20"),
            transient_cooldown_seconds=environ.get("GROQ_TRANSIENT_COOLDOWN_SECONDS", "30"),
            quota_cooldown_seconds=environ.get("GROQ_QUOTA_COOLDOWN_SECONDS", "3600"),
            max_cooldown_wait_seconds=environ.get("GROQ_MAX_COOLDOWN_WAIT_SECONDS", "90"),
            max_request_chars=environ.get("GROQ_MAX_REQUEST_CHARS", "22000"),
        )


@dataclass(frozen=True)
class HybridCloudFallbackSettings:
    """Capacity-aware multi-provider pool combining Groq and Gemini models."""

    model_settings: tuple[OpenAISettings, ...]
    rate_limit_cooldown_seconds: float = 65.0
    transient_cooldown_seconds: float = 30.0
    quota_cooldown_seconds: float = 3600.0
    max_cooldown_wait_seconds: float = 300.0
    rotate_providers: bool = True

    @classmethod
    def from_env(
        cls, environ: Mapping[str, str] | None = None, *, escalation: bool = False
    ) -> "HybridCloudFallbackSettings":
        if environ is None:
            load_dotenv(PROJECT_ROOT / ".env", override=False)
            environ = os.environ
        groq_cfg = GroqFallbackSettings.from_env(environ, escalation=escalation)
        has_gemini = bool(
            (environ.get("GEMINI_API_KEY") or "").strip()
            or (environ.get("GEMINI_API_KEY_FILE") or "").strip()
            or (environ.get("GEMINI_API_KEY_FILES") or "").strip()
        )
        if groq_cfg is None and not has_gemini:
            raise LlmConfigurationError(
                "ASSESSMENT_LLM=hybrid_cloud requires GROQ_API_KEY(_FILE) or GEMINI_API_KEY(_FILE)"
            )
        combined: list[OpenAISettings] = []
        seen_slots: set[tuple[str, str, str]] = set()
        if groq_cfg is not None:
            for item in groq_cfg.per_model_settings():
                slot_key = (item.provider, item.model, item.api_key)
                if slot_key not in seen_slots:
                    combined.append(item)
                    seen_slots.add(slot_key)
        gemini_primary: GeminiFallbackSettings | None = None
        if has_gemini:
            gem_env = dict(environ)
            if escalation:
                raw_esc = (environ.get("GEMINI_ESCALATION_MODELS") or "").strip()
                if raw_esc:
                    gem_env["GEMINI_MODELS"] = raw_esc
                else:
                    gem_env.setdefault(
                        "GEMINI_MODELS",
                        ",".join(DEFAULT_GEMINI_ESCALATION_MODELS),
                    )
            else:
                gem_env.setdefault("GEMINI_MODELS", ",".join(DEFAULT_GEMINI_TIER1_MODELS))
            gemini_primary = GeminiFallbackSettings.from_env(gem_env)
            for item in gemini_primary.per_model_settings():
                slot_key = (item.provider, item.model, item.api_key)
                if slot_key not in seen_slots:
                    combined.append(item)
                    seen_slots.add(slot_key)
            if escalation:
                # Fallback to stronger medium-effort Gemini Flash-Lite when Flash RPD depletes.
                lite_specs = [
                    ("gemini-3.5-flash-lite", "medium"),
                    ("gemini-3.1-flash-lite", "low"),
                    ("gemini-3.1-flash-lite-preview", "low"),
                    ("gemini-flash-lite-latest", "low"),
                ]
                for model_name, effort in lite_specs:
                    for gem_key in gemini_primary.all_api_keys():
                        slot_key = ("GEMINI", model_name, gem_key)
                        if slot_key in seen_slots:
                            continue
                        combined.append(
                            OpenAISettings(
                                api_key=gem_key,
                                model=model_name,
                                base_url=gemini_primary.base_url,
                                provider="GEMINI",
                                api_mode="chat_completions",
                                timeout_seconds=gemini_primary.timeout_seconds,
                                max_output_tokens=gemini_primary.max_output_tokens,
                                max_attempts=1,
                                max_retry_delay_seconds=gemini_primary.max_retry_delay_seconds,
                                total_timeout_seconds=gemini_primary.total_timeout_seconds,
                                min_request_interval_seconds=gemini_primary.min_request_interval_seconds,
                                reasoning_effort=effort,
                            )
                        )
                        seen_slots.add(slot_key)
        ref = gemini_primary or groq_cfg
        assert ref is not None
        raw_rot = (environ.get("HYBRID_ROTATE_PROVIDERS") or "1").strip().lower()
        rotate_providers = raw_rot not in {"0", "false", "no", "off"}
        return cls(
            model_settings=tuple(combined),
            rate_limit_cooldown_seconds=ref.rate_limit_cooldown_seconds,
            transient_cooldown_seconds=ref.transient_cooldown_seconds,
            quota_cooldown_seconds=ref.quota_cooldown_seconds,
            max_cooldown_wait_seconds=ref.max_cooldown_wait_seconds,
            rotate_providers=rotate_providers,
        )
