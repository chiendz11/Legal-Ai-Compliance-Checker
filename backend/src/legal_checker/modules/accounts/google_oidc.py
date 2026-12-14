"""Google sign-in (OpenID Connect authorization-code flow with PKCE).

The browser is sent to Google with a random `state` and a PKCE challenge; the callback
exchanges the code (with the client secret and the PKCE verifier) for an ID token, whose
signature is checked against Google's published keys together with issuer, audience,
expiry and `email_verified`. Only then does the backend trust the e-mail address.
"""

import base64
import hashlib
import secrets
import threading
import time
from dataclasses import dataclass
from urllib.parse import urlencode

AUTHORIZATION_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
CERTS_URL = "https://www.googleapis.com/oauth2/v1/certs"
ISSUERS = ("accounts.google.com", "https://accounts.google.com")
SCOPE = "openid email profile"


class GoogleSignInError(ValueError):
    """The Google response cannot be trusted or the identity is not usable."""


@dataclass(frozen=True)
class GoogleIdentity:
    sub: str
    email: str
    name: str
    picture: str | None


def new_pkce() -> tuple[str, str]:
    """(code_verifier, S256 code_challenge)."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge


def identity_from_claims(claims: dict, client_id: str, now: float | None = None) -> GoogleIdentity:
    """Checks the claims of a signature-verified ID token."""
    if claims.get("iss") not in ISSUERS:
        raise GoogleSignInError("ID token issuer is not Google")
    audience = claims.get("aud")
    if audience != client_id and not (isinstance(audience, list) and client_id in audience):
        raise GoogleSignInError("ID token was issued for another client")
    if float(claims.get("exp", 0)) < (now if now is not None else time.time()) - 30:
        raise GoogleSignInError("ID token has expired")
    if claims.get("email_verified") not in (True, "true"):
        raise GoogleSignInError("Google e-mail address is not verified")
    sub, email = claims.get("sub"), claims.get("email")
    if not isinstance(sub, str) or not sub or not isinstance(email, str) or "@" not in email:
        raise GoogleSignInError("ID token lacks subject or e-mail")
    name = claims.get("name") if isinstance(claims.get("name"), str) else ""
    picture = claims.get("picture") if isinstance(claims.get("picture"), str) else None
    return GoogleIdentity(sub=sub, email=email, name=name or email.split("@")[0], picture=picture)


class GoogleOidcClient:
    """Talks to Google. Tests replace it with a fake exposing the same two methods."""

    def __init__(self, client_id: str, client_secret: str, redirect_uri: str, timeout: float = 10):
        self.client_id = client_id
        self.client_secret = client_secret
        self.redirect_uri = redirect_uri
        self.timeout = timeout
        self._certs: dict[str, str] = {}
        self._certs_expire = 0.0
        self._lock = threading.Lock()

    def authorization_url(self, state: str, code_challenge: str, nonce: str) -> str:
        query = {
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri,
            "response_type": "code",
            "scope": SCOPE,
            "state": state,
            "nonce": nonce,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "prompt": "select_account",
        }
        return f"{AUTHORIZATION_ENDPOINT}?{urlencode(query)}"

    def exchange(self, code: str, code_verifier: str, nonce: str | None = None) -> GoogleIdentity:
        import httpx

        try:
            response = httpx.post(
                TOKEN_ENDPOINT,
                data={
                    "code": code,
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "redirect_uri": self.redirect_uri,
                    "grant_type": "authorization_code",
                    "code_verifier": code_verifier,
                },
                timeout=self.timeout,
            )
        except httpx.HTTPError as error:
            raise GoogleSignInError(f"Google token endpoint unreachable: {error}") from error
        if response.status_code != 200:
            # Never echo the response body: it may contain token material.
            raise GoogleSignInError(f"Google refused the code (HTTP {response.status_code})")
        id_token = response.json().get("id_token")
        if not isinstance(id_token, str):
            raise GoogleSignInError("Google returned no ID token")
        claims = self.verify_id_token(id_token)
        if nonce is not None and claims.get("nonce") != nonce:
            raise GoogleSignInError("ID token nonce does not match this sign-in")
        return identity_from_claims(claims, self.client_id)

    def verify_id_token(self, id_token: str) -> dict:
        from google.auth import exceptions as google_exceptions
        from google.auth import jwt

        had_cached = bool(self._certs)
        try:
            return jwt.decode(
                id_token,
                certs=self._google_certs(),
                audience=self.client_id,
                clock_skew_in_seconds=30,
            )
        except (ValueError, google_exceptions.GoogleAuthError) as error:
            if not had_cached:
                raise GoogleSignInError(f"ID token signature or claims invalid: {error}") from error
            try:
                return jwt.decode(
                    id_token,
                    certs=self._google_certs(force_refresh=True),
                    audience=self.client_id,
                    clock_skew_in_seconds=30,
                )
            except (ValueError, google_exceptions.GoogleAuthError) as retry_error:
                raise GoogleSignInError(
                    f"ID token signature or claims invalid: {retry_error}"
                ) from retry_error

    def _google_certs(self, force_refresh: bool = False) -> dict[str, str]:
        import re

        import httpx

        with self._lock:
            if not force_refresh and self._certs and time.time() < self._certs_expire:
                return self._certs
            try:
                response = httpx.get(CERTS_URL, timeout=self.timeout)
                response.raise_for_status()
            except httpx.HTTPError as error:
                raise GoogleSignInError(f"Google signing keys unavailable: {error}") from error
            ttl = 3600
            cache_control = response.headers.get("cache-control", "")
            match = re.search(r"max-age=(\d+)", cache_control)
            if match:
                ttl = max(60, min(86400, int(match.group(1))))
            self._certs = response.json()
            self._certs_expire = time.time() + ttl
            return self._certs
