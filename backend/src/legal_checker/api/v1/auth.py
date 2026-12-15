"""Sign-in (local password or Google), sign-out and the current user.

Failed password sign-ins are throttled per user and client. Google sign-in is the OpenID
Connect code flow with PKCE: `state`, PKCE verifier and nonce travel in a short-lived signed
HttpOnly cookie, and the callback accepts only a matching `state` (CSRF protection).
"""

import hmac
import logging
import secrets
from typing import Literal

from fastapi import APIRouter, Request, Response
from fastapi.responses import RedirectResponse
from psycopg.errors import UniqueViolation
from pydantic import Field, field_validator

from legal_checker.api.auth import (
    SESSION_COOKIE,
    ActorDependency,
    ServicesDependency,
    is_lawyer,
)
from legal_checker.api.dependencies import Services
from legal_checker.api.errors import ApiProblem
from legal_checker.core.config import Settings
from legal_checker.core.rate_limit import LoginFailureStore, limit_for, limiter
from legal_checker.modules.accounts.google_oidc import GoogleSignInError, new_pkce
from legal_checker.modules.accounts.repository import AccountDisabled, User
from legal_checker.shared.contracts.common import Model

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])
log = logging.getLogger(__name__)

MAX_FAILURES, WINDOW_SECONDS = 10, 300
_default_failure_store = LoginFailureStore(max_failures=MAX_FAILURES, window_seconds=WINDOW_SECONDS)
# Preserved alias for integration fixtures clearing in-memory throttle state between tests.
_failures = _default_failure_store._failures
OAUTH_COOKIE = "lc_oauth"
OAUTH_COOKIE_PATH = "/api/v1/auth/google"
OAUTH_TTL_SECONDS = 600


class LoginRequest(Model):
    user_id: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=200)


class RegisterRequest(Model):
    display_name: str = Field(min_length=1, max_length=200)
    email: str = Field(max_length=254, pattern=r"^\s*[^\s@]+@[^\s@]+\.[^\s@]+\s*$")
    password: str = Field(min_length=8, max_length=200)

    @field_validator("display_name")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("A name is required")
        return value.strip()


class SessionInfo(Model):
    actor_id: str
    tenant_id: str
    display_name: str
    roles: list[str]
    auth_mode: str
    email: str | None = None
    avatar_url: str | None = None
    # "lawyer" for reviewer/publisher accounts (case queue, review desk); else "client".
    workspace_mode: Literal["client", "lawyer"] = "client"
    google_oauth_enabled: bool = False


class AuthConfig(Model):
    auth_mode: Literal["on", "off"]
    google_oauth_enabled: bool
    self_registration_enabled: bool = False


def _settings(services: Services) -> Settings:
    return services.settings or Settings.from_env()


def _google_enabled(services: Services) -> bool:
    return (
        services.sessions is not None
        and services.google_oidc is not None
        and _settings(services).google_oauth_enabled
    )


def _registration_enabled(services: Services) -> bool:
    return services.sessions is not None and _settings(services).auth_self_registration


def _session_info(services: Services, user: User) -> SessionInfo:
    actor = user.actor()
    return SessionInfo(
        actor_id=user.user_id,
        tenant_id=user.tenant_id,
        display_name=user.display_name,
        roles=list(user.roles),
        auth_mode="on",
        email=user.email,
        avatar_url=user.avatar_url,
        workspace_mode="lawyer" if is_lawyer(actor) else "client",
        google_oauth_enabled=_google_enabled(services),
    )


def _set_session_cookie(response: Response, request: Request, services: Services, user_id: str):
    response.set_cookie(
        SESSION_COOKIE,
        services.sessions.issue(user_id),
        max_age=services.sessions.ttl_seconds,
        httponly=True,
        # Lax (not Strict): the browser must send it on the top-level redirect back from Google.
        samesite="lax",
        secure=request.url.scheme == "https",
        path="/",
    )


def _failure_store(services) -> LoginFailureStore:
    return getattr(services, "login_failures", None) or _default_failure_store


def _throttled(key: str) -> bool:
    return _default_failure_store.is_throttled(key)


def _record_failure(key: str) -> None:
    _default_failure_store.record_failure(key)


@router.get("/config", response_model=AuthConfig)
def auth_config(services: ServicesDependency):
    """Public: lets the sign-in page decide which buttons to show before anyone signs in."""
    return AuthConfig(
        auth_mode="off" if services.sessions is None else "on",
        google_oauth_enabled=_google_enabled(services),
        self_registration_enabled=_registration_enabled(services),
    )


@router.post("/login", response_model=SessionInfo)
@limiter.limit(limit_for("login"))
def login(body: LoginRequest, request: Request, response: Response, services: ServicesDependency):
    if services.sessions is None:
        raise ApiProblem("CONFLICT", "Authentication is disabled on this server (AUTH_MODE=off)")
    store = _failure_store(services)
    # Case does not matter in an e-mail, so it must not buy extra attempts either.
    keys = (
        f"user:{body.user_id.strip().lower()}",
        f"client:{request.client.host if request.client else '-'}",
    )
    if any(store.is_throttled(key) for key in keys):
        raise ApiProblem("FORBIDDEN", "Too many failed sign-in attempts; try again later")
    user = services.users.authenticate(body.user_id, body.password)
    if user is None:
        for key in keys:
            store.record_failure(key)
        raise ApiProblem("UNAUTHENTICATED", "Wrong user ID, e-mail or password")
    _set_session_cookie(response, request, services, user.user_id)
    return _session_info(services, user)


@router.post("/register", response_model=SessionInfo, status_code=201)
@limiter.limit(limit_for("login"))
def register(
    body: RegisterRequest, request: Request, response: Response, services: ServicesDependency
):
    """Create a client account and sign it in. Lawyer roles are only granted by the office."""
    if not _registration_enabled(services):
        raise ApiProblem("CONFLICT", "Self-registration is disabled on this server")
    store = _failure_store(services)
    key = f"register:{request.client.host if request.client else '-'}"
    if store.is_throttled(key):
        raise ApiProblem("FORBIDDEN", "Too many sign-up attempts; try again later")
    store.record_failure(key)  # every attempt counts, so the form cannot be used to mass-create
    try:
        user = services.users.register_client(
            _settings(services).google_tenant_id, body.display_name, body.email, body.password
        )
    except UniqueViolation:
        raise ApiProblem("CONFLICT", "This e-mail already has an account") from None
    _set_session_cookie(response, request, services, user.user_id)
    return _session_info(services, user)


@router.post("/logout", status_code=204)
def logout(response: Response):
    response.delete_cookie(SESSION_COOKIE, path="/", samesite="lax", httponly=True)


@router.get("/me", response_model=SessionInfo)
def me(actor: ActorDependency, services: ServicesDependency):
    if services.sessions is None:
        return SessionInfo(
            actor_id=actor.actor_id,
            tenant_id=actor.tenant_id,
            display_name="Local development",
            roles=sorted(actor.roles),
            auth_mode="off",
            # The dev identity holds every role; the UI may preview either workspace.
            workspace_mode="lawyer",
            google_oauth_enabled=False,
        )
    return _session_info(services, services.users.get(actor.actor_id))


@router.get("/google/start", status_code=302, response_class=RedirectResponse)
@limiter.limit(limit_for("login"))
def google_start(request: Request, services: ServicesDependency):
    """Redirect to Google's consent screen."""
    if not _google_enabled(services):
        raise ApiProblem("CONFLICT", "Google sign-in is not enabled on this server")
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(16)
    verifier, challenge = new_pkce()
    response = RedirectResponse(
        services.google_oidc.authorization_url(state, challenge, nonce), status_code=302
    )
    response.set_cookie(
        OAUTH_COOKIE,
        services.sessions.issue_payload(
            "oauth",
            {"state": state, "verifier": verifier, "nonce": nonce},
            OAUTH_TTL_SECONDS,
        ),
        max_age=OAUTH_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
        path=OAUTH_COOKIE_PATH,
    )
    return response


def _back_to_app(error: str | None = None) -> RedirectResponse:
    response = RedirectResponse("/" if error is None else f"/?auth_error={error}", status_code=302)
    response.delete_cookie(OAUTH_COOKIE, path=OAUTH_COOKIE_PATH, samesite="lax", httponly=True)
    return response


@router.get("/google/callback", status_code=302, response_class=RedirectResponse)
@limiter.limit(limit_for("login"))
def google_callback(
    request: Request,
    services: ServicesDependency,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
):
    """Google redirects here. On success: session cookie, then back to the app ("/")."""
    if not _google_enabled(services):
        raise ApiProblem("CONFLICT", "Google sign-in is not enabled on this server")
    cookie = request.cookies.get(OAUTH_COOKIE)
    stored = services.sessions.verify_payload("oauth", cookie) if cookie else None
    if error:
        return _back_to_app("cancelled")
    if (
        stored is None
        or not state
        or not code
        or not hmac.compare_digest(str(stored.get("state", "")), state)
    ):
        return _back_to_app("state")
    try:
        identity = services.google_oidc.exchange(code, stored["verifier"], stored.get("nonce"))
    except GoogleSignInError as problem:
        log.warning("Google sign-in rejected: %s", problem)
        return _back_to_app("google")
    try:
        user = services.users.upsert_google_user(
            identity.email,
            identity.sub,
            identity.name,
            identity.picture,
            _settings(services).google_tenant_id,
        )
    except AccountDisabled:
        return _back_to_app("disabled")
    except ValueError as problem:
        log.warning("Google account link rejected: %s", problem)
        return _back_to_app("google")
    response = _back_to_app()
    _set_session_cookie(response, request, services, user.user_id)
    return response
