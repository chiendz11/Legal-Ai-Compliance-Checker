"""Distributed rate limiting (`slowapi` + Redis) and login failure throttling."""

from __future__ import annotations

import ssl
import threading
import time
from collections import defaultdict, deque
from typing import TYPE_CHECKING

import redis
from fastapi import FastAPI, Request
from limits.storage import storage_from_string
from limits.strategies import MovingWindowRateLimiter
from slowapi import Limiter
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address

from legal_checker.api.errors import envelope

if TYPE_CHECKING:
    from legal_checker.core.config import Settings


limiter = Limiter(
    key_func=get_remote_address,
    enabled=False,
    headers_enabled=False,
    in_memory_fallback_enabled=True,
)
_LIMITS = {
    "login": "20/minute",
    "upload": "30/minute",
    "runs": "30/minute",
}


def limit_for(route_name: str):
    """Dynamic limit string resolver read at request time."""

    def _resolve() -> str:
        return _LIMITS.get(route_name, "30/minute")

    return _resolve


def _redis_storage_options(storage_url: str) -> dict[str, object]:
    if storage_url.startswith("rediss://"):
        return {"ssl_cert_reqs": ssl.CERT_REQUIRED}
    return {}


def install_rate_limiter(app: FastAPI, settings: Settings) -> Limiter:
    """Configure `slowapi` with Redis in multi-pod mode and map 429 onto ApiProblem."""
    _LIMITS["login"] = settings.rate_limit_login
    _LIMITS["upload"] = settings.rate_limit_upload
    _LIMITS["runs"] = settings.rate_limit_runs

    storage_uri = settings.rate_limit_storage_url or "memory://"
    limiter.enabled = bool(settings.rate_limit_enabled)
    if limiter.enabled:
        storage_options = _redis_storage_options(storage_uri)
        if storage_uri == "memory://" or storage_uri != getattr(limiter, "_storage_uri", None):
            limiter._storage = storage_from_string(storage_uri, **storage_options)
            limiter._limiter = MovingWindowRateLimiter(limiter._storage)
            limiter._storage_uri = storage_uri
            limiter._storage_dead = False

    app.state.limiter = limiter

    @app.exception_handler(RateLimitExceeded)
    async def rate_limit_exceeded(request: Request, exc: RateLimitExceeded):
        return envelope(request, "RATE_LIMITED", f"Rate limit exceeded: {exc.detail}", [])

    return limiter


class LoginFailureStore:
    """Track failed sign-ins per user/client in Redis across pods, with in-memory fallback."""

    def __init__(
        self,
        *,
        max_failures: int = 10,
        window_seconds: int = 300,
        redis_url: str | None = None,
        redis_client: redis.Redis | None = None,
    ):
        self.max_failures = max_failures
        self.window_seconds = window_seconds
        self._failures: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()
        self._redis = redis_client
        if self._redis is None and redis_url:
            kwargs: dict[str, object] = {
                "socket_connect_timeout": 1.0,
                "socket_timeout": 1.0,
                "decode_responses": True,
            }
            if redis_url.startswith("rediss://"):
                kwargs["ssl_cert_reqs"] = ssl.CERT_REQUIRED
            self._redis = redis.Redis.from_url(redis_url, **kwargs)

    def _redis_key(self, key: str) -> str:
        return f"lc:login_failures:{key}"

    def is_throttled(self, key: str) -> bool:
        if self._redis is not None:
            try:
                count = self._redis.get(self._redis_key(key))
                return int(count) >= self.max_failures if count is not None else False
            except Exception:
                pass
        now = time.monotonic()
        with self._lock:
            attempts = self._failures[key]
            while attempts and now - attempts[0] > self.window_seconds:
                attempts.popleft()
            return len(attempts) >= self.max_failures

    def record_failure(self, key: str) -> None:
        if self._redis is not None:
            rkey = self._redis_key(key)
            try:
                pipe = self._redis.pipeline()
                pipe.incr(rkey)
                pipe.expire(rkey, self.window_seconds, nx=True)
                pipe.execute()
                return
            except Exception:
                pass
        with self._lock:
            self._failures[key].append(time.monotonic())

    def clear(self) -> None:
        with self._lock:
            self._failures.clear()
