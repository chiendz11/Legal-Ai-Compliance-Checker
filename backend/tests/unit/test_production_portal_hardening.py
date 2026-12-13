"""Unit tests for production hardening of S3, Google OIDC rotation, and SMTP retries."""

from __future__ import annotations

import smtplib
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from legal_checker.core.config import Settings
from legal_checker.modules.accounts.google_oidc import GoogleOidcClient, GoogleSignInError
from legal_checker.modules.notifications.email import deliver_notification_email
from legal_checker.modules.notifications.repository import EmailJob, Notification
from legal_checker.shared.storage import s3 as s3_storage


def _settings() -> Settings:
    return Settings(
        database_url="postgresql://unused",
        smtp_host="smtp.example.test",
        smtp_port=587,
        smtp_use_tls=True,
        app_public_base_url="https://app.example.test",
    )


def _job(status: str = "PENDING") -> EmailJob:
    note = Notification(
        notification_id="NTF_1",
        user_id="U1",
        tenant_id="T1",
        kind="REPORT_PUBLISHED",
        title="Báo cáo chính thức",
        body="Đã phát hành",
        ca_id="CA_1",
        bao_cao_id="BC_1",
        request_id="REQ_1",
        read_at=None,
        email_status=status,
        email_error=None,
        created_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
    )
    return EmailJob(note, "client@example.test", "Khách A", "HD-01.pdf")


class _MemoryNotifications:
    def __init__(self, job: EmailJob | None):
        self.job = job
        self.updates: list[tuple[str, str | None]] = []

    def email_job(self, notification_id: str) -> EmailJob | None:
        return self.job

    def set_email_status(self, notification_id: str, status: str, error: str | None = None) -> None:
        self.updates.append((status, error))


def test_build_s3_client_uses_path_style_when_endpoint_url_set(monkeypatch):
    calls: list[dict] = []

    def fake_boto_client(service: str, **kwargs):
        calls.append({"service": service, **kwargs})
        return SimpleNamespace()

    monkeypatch.setattr(s3_storage.boto3, "client", fake_boto_client)

    s3_storage._build_s3_client("ap-southeast-1", "http://localstack:4566")
    assert calls[-1]["endpoint_url"] == "http://localstack:4566"
    assert calls[-1]["config"].s3["addressing_style"] == "path"

    s3_storage._build_s3_client("ap-southeast-1", None)
    assert "endpoint_url" not in calls[-1]
    assert "config" not in calls[-1]


def test_google_oidc_verify_id_token_refreshes_cached_certs_once_on_rotation(monkeypatch):
    import google.auth.jwt as google_jwt
    import httpx

    client = GoogleOidcClient("cid", "csec", "https://app.example.test/callback")
    client._certs = {"old-kid": "old-cert"}
    client._certs_expire = 10**12

    fetch_count = 0

    def fake_get(url: str, timeout: float):
        nonlocal fetch_count
        fetch_count += 1
        return SimpleNamespace(
            headers={"cache-control": "public, max-age=1800"},
            json=lambda: {"new-kid": "new-cert"},
            raise_for_status=lambda: None,
        )

    def fake_decode(token: str, certs: dict, audience: str, clock_skew_in_seconds: int):
        if "new-kid" not in certs:
            raise ValueError("Certificate for old-kid rotated")
        return {"sub": "sub-1", "email": "u@example.test", "iss": "https://accounts.google.com"}

    monkeypatch.setattr(httpx, "get", fake_get)
    monkeypatch.setattr(google_jwt, "decode", fake_decode)

    claims = client.verify_id_token("dummy-jwt")
    assert claims["sub"] == "sub-1"
    assert fetch_count == 1
    assert client._certs == {"new-kid": "new-cert"}


def test_google_oidc_verify_id_token_raises_when_refresh_still_fails(monkeypatch):
    import google.auth.jwt as google_jwt
    import httpx

    client = GoogleOidcClient("cid", "csec", "https://app.example.test/callback")
    client._certs = {"old-kid": "old-cert"}
    client._certs_expire = 10**12

    monkeypatch.setattr(
        httpx,
        "get",
        lambda url, timeout: SimpleNamespace(
            headers={}, json=lambda: {"other": "cert"}, raise_for_status=lambda: None
        ),
    )

    def always_bad(*args, **kwargs):
        raise ValueError("bad signature")

    monkeypatch.setattr(google_jwt, "decode", always_bad)

    with pytest.raises(GoogleSignInError, match="ID token signature or claims invalid"):
        client.verify_id_token("dummy-jwt")


def test_deliver_email_raises_transient_errors_when_enabled_and_marks_5xx_failed():
    class TransientSmtp:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def starttls(self):
            pass

        def login(self, user, password):
            pass

        def send_message(self, msg):
            raise smtplib.SMTPResponseException(421, b"Service not available, try again")

    repo = _MemoryNotifications(_job())
    with pytest.raises(smtplib.SMTPResponseException):
        deliver_notification_email(_settings(), repo, "NTF_1", TransientSmtp, raise_transient=True)
    assert repo.updates == []

    class PermanentSmtp(TransientSmtp):
        def send_message(self, msg):
            raise smtplib.SMTPResponseException(550, b"Mailbox unavailable")

    repo_perm = _MemoryNotifications(_job())
    assert (
        deliver_notification_email(
            _settings(), repo_perm, "NTF_1", PermanentSmtp, raise_transient=True
        )
        == "FAILED"
    )
    assert repo_perm.updates == [("FAILED", "SMTPResponseException")]
