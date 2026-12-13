"""B2B2C portal units without a database: bulk-confirm selection, Google ID-token claims,
signed OAuth state, and notification e-mail (mocked SMTP, never an attachment)."""

import time
from datetime import datetime, timezone

import pytest
from legal_checker.core.config import Settings
from legal_checker.modules.accounts.google_oidc import (
    GoogleOidcClient,
    GoogleSignInError,
    identity_from_claims,
    new_pkce,
)
from legal_checker.modules.accounts.security import SessionSigner
from legal_checker.modules.notifications.email import build_message, deliver_notification_email
from legal_checker.modules.notifications.repository import EmailJob, Notification
from legal_checker.modules.reviews.service import (
    ReviewError,
    TargetState,
    bulk_confirm_selection,
    is_adverse,
)
from legal_checker.shared.contracts.review import HumanReview, ReviewTarget

# Bulk confirm --------------------------------------------------------------------------------


def state(kind, target_id, reviewed=False, **machine):
    item = TargetState(kind, target_id, machine)
    if reviewed:
        item.reviews.append(
            HumanReview(
                review_id=f"RV_{target_id}",
                ca_id="CA",
                target=ReviewTarget(doi_tuong_loai=kind, doi_tuong_id=target_id),
                actor_id="lawyer",
                action="CONFIRM",
                before={},
                after={},
                reason="ok",
                reviewed_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                phien_ban_id="P",
            )
        )
    return item


STATES = {
    (s.kind, s.target_id): s
    for s in [
        state("ket_qua_tuan_thu", "compliant", status="COMPLIANT"),
        state("ket_qua_tuan_thu", "insufficient", status="INSUFFICIENT"),
        state("ket_qua_tuan_thu", "non_compliant", status="NON_COMPLIANT"),
        state("ket_qua_tuan_thu", "partial", status="PARTIAL"),
        state("ket_qua_tuan_thu", "already", reviewed=True, status="COMPLIANT"),
        state("ket_qua_tieu_chi", "satisfied", finding="SATISFIED"),
        state("ket_qua_tieu_chi", "unknown", finding="UNKNOWN"),
        state("ket_qua_tieu_chi", "violated", finding="VIOLATED"),
        state("ket_qua_tieu_chi", "missing", finding="MISSING"),
        state("ket_qua_rui_ro", "low_risk", severity="LOW"),
        state("ket_qua_rui_ro", "high_risk", severity="HIGH"),
        state("ket_qua_rui_ro", "critical_risk", severity="CRITICAL"),
        state("khuyen_nghi_danh_gia", "reco_medium", uu_tien="MEDIUM"),
        state("khuyen_nghi_danh_gia", "reco_high", uu_tien="HIGH"),
        state("phat_hien_vien_dan", "valid", status="VALID"),
        state("phat_hien_vien_dan", "invalid", status="INVALID"),
    ]
}
ADVERSE = {
    "non_compliant",
    "partial",
    "violated",
    "missing",
    "high_risk",
    "critical_risk",
    "reco_high",
    "invalid",
}


def selected_ids(scope):
    selected, skipped = bulk_confirm_selection(STATES, scope)
    return {s.target_id for s in selected}, skipped


def test_compliant_only_scope():
    ids, skipped = selected_ids("COMPLIANT_ONLY")
    assert ids == {"compliant", "satisfied", "valid"}
    assert skipped == len(STATES) - 1 - len(ids)  # one target was already reviewed


def test_transition_unknown_scope():
    assert selected_ids("TRANSITION_UNKNOWN")[0] == {"insufficient", "unknown"}


def test_all_non_violated_scope_never_includes_adverse_or_reviewed_findings():
    ids, _ = selected_ids("ALL_UNREVIEWED_NON_VIOLATED")
    assert ids == {
        "compliant",
        "insufficient",
        "satisfied",
        "unknown",
        "low_risk",
        "reco_medium",
        "valid",
    }
    assert not ids & ADVERSE and "already" not in ids
    assert {s.target_id for s in STATES.values() if is_adverse(s)} == ADVERSE


def test_overrides_count_when_deciding_adversity():
    overridden = state("ket_qua_tuan_thu", "x", status="COMPLIANT")
    overridden.overrides["status"] = "NON_COMPLIANT"
    assert is_adverse(overridden)


def test_unknown_scope_is_refused():
    with pytest.raises(ReviewError):
        bulk_confirm_selection(STATES, "EVERYTHING")


# Google ID token claims ----------------------------------------------------------------------

NOW = 1_800_000_000.0  # fixed clock: the suite may run longer than a token lives

CLAIMS = {
    "iss": "https://accounts.google.com",
    "aud": "client-id",
    "exp": NOW + 300,
    "sub": "123",
    "email": "khach@example.com",
    "email_verified": True,
    "name": "Khách",
    "picture": "https://example.com/a.png",
}


def test_valid_claims_give_an_identity():
    identity = identity_from_claims(CLAIMS, "client-id", now=NOW)
    assert (identity.sub, identity.email, identity.name) == ("123", "khach@example.com", "Khách")


@pytest.mark.parametrize(
    "change",
    [
        {"iss": "https://evil.example"},
        {"aud": "another-client"},
        {"exp": NOW - 3600},
        {"email_verified": False},
        {"email": None},
        {"sub": ""},
    ],
)
def test_untrusted_claims_are_rejected(change):
    with pytest.raises(GoogleSignInError):
        identity_from_claims({**CLAIMS, **change}, "client-id", now=NOW)


def test_signature_failure_is_a_sign_in_error(monkeypatch):
    client = GoogleOidcClient("client-id", "secret", "http://x/cb")
    monkeypatch.setattr(client, "_google_certs", lambda: {"kid": "not a certificate"})
    with pytest.raises(GoogleSignInError):
        client.verify_id_token("e30.e30.c2ln")


def test_pkce_challenge_is_s256_of_the_verifier():
    import base64
    import hashlib

    verifier, challenge = new_pkce()
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")
    assert challenge == expected.decode() and 43 <= len(verifier) <= 128


def test_authorization_url_requests_pkce_and_identity_scopes():
    url = GoogleOidcClient("client-id", "secret", "http://x/cb").authorization_url("st", "ch", "n")
    assert "code_challenge_method=S256" in url and "scope=openid+email+profile" in url
    assert "state=st" in url and "client_id=client-id" in url


# Signed OAuth state --------------------------------------------------------------------------


def test_oauth_state_and_session_tokens_cannot_be_swapped():
    signer = SessionSigner("k" * 40, 3600)
    state_token = signer.issue_payload("oauth", {"state": "s"}, 600)
    assert signer.verify_payload("oauth", state_token) == {"state": "s"}
    assert signer.verify(state_token) is None  # not a session
    assert signer.verify_payload("oauth", signer.issue("user")) is None
    assert signer.verify_payload("other", state_token) is None
    assert signer.verify_payload("oauth", state_token, now=time.time() + 601) is None
    assert signer.verify_payload("oauth", state_token[:-2] + "xx") is None


# Notification e-mail -------------------------------------------------------------------------

SETTINGS = Settings(
    database_url="postgresql://unused",
    app_public_base_url="https://app.example",
    smtp_host="smtp.example",
    smtp_port=1025,
    smtp_username="mailer",
    smtp_password="secret",
    smtp_from="Legal Checker <no-reply@example.com>",
)


def notification(status="PENDING"):
    return Notification(
        notification_id="NTF_1",
        user_id="client_a",
        tenant_id="T",
        ca_id="CA_1",
        bao_cao_id="BC_1",
        request_id="RR_1",
        kind="REPORT_PUBLISHED",
        title="Báo cáo chính thức đã được phát hành",
        body="Luật sư đã thẩm định <hợp đồng>.",
        read_at=None,
        email_status=status,
        email_error=None,
        created_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
    )


class FakeRepo:
    def __init__(self, job):
        self.job = job
        self.statuses = []

    def email_job(self, notification_id):
        return self.job

    def set_email_status(self, notification_id, status, error=None):
        self.statuses.append((status, error))


class FakeSmtp:
    sent = []

    def __init__(self, host, port, timeout):
        self.host, self.port = host, port
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self):
        self.calls.append("starttls")

    def login(self, user, password):
        self.calls.append(("login", user))

    def send_message(self, message):
        FakeSmtp.sent.append(message)


def job(email="a@example.com", status="PENDING"):
    return EmailJob(notification(status), email, "Khách A", "HĐ mua bán căn hộ A-12")


def test_email_links_to_the_report_and_never_attaches_files():
    FakeSmtp.sent = []
    repo = FakeRepo(job())
    assert deliver_notification_email(SETTINGS, repo, "NTF_1", FakeSmtp) == "SENT"
    assert repo.statuses == [("SENT", None)]
    (message,) = FakeSmtp.sent
    assert message["To"].endswith("<a@example.com>")
    assert message["Subject"] == "Báo cáo chính thức đã được phát hành"
    parts = list(message.walk())
    assert not any(part.get_content_disposition() == "attachment" for part in parts)
    assert {part.get_content_type() for part in parts} == {
        "multipart/alternative",
        "text/plain",
        "text/html",
    }
    text = message.get_body(("plain",)).get_content()
    html_body = message.get_body(("html",)).get_content()
    assert "https://app.example/reports/BC_1" in text and "HĐ mua bán căn hộ A-12" in text
    assert 'href="https://app.example/reports/BC_1"' in html_body
    assert "&lt;hợp đồng&gt;" in html_body  # escaped


def test_email_is_skipped_without_smtp_or_address_and_never_sent_twice():
    no_smtp = Settings(database_url="postgresql://unused")
    repo = FakeRepo(job())
    assert deliver_notification_email(no_smtp, repo, "NTF_1", FakeSmtp) == "SKIPPED"
    repo = FakeRepo(job(email=None))
    assert deliver_notification_email(SETTINGS, repo, "NTF_1", FakeSmtp) == "SKIPPED"
    repo = FakeRepo(job(status="SENT"))
    assert deliver_notification_email(SETTINGS, repo, "NTF_1", FakeSmtp) == "SENT"
    assert repo.statuses == []


def test_smtp_failure_is_recorded_without_secrets():
    class Failing(FakeSmtp):
        def send_message(self, message):
            raise ConnectionRefusedError("smtp.example refused secret")

    repo = FakeRepo(job())
    assert deliver_notification_email(SETTINGS, repo, "NTF_1", Failing) == "FAILED"
    status, error = repo.statuses[0]
    assert status == "FAILED" and "secret" not in error


def test_message_without_report_links_to_the_app():
    plain = EmailJob(
        Notification(**{**notification().__dict__, "bao_cao_id": None}), "a@x.test", "A", None
    )
    assert (
        "https://app.example/" in build_message(SETTINGS, plain).get_body(("plain",)).get_content()
    )
