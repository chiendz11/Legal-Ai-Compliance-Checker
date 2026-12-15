"""B2B2C portal: Google sign-in, privacy by default, review requests, bulk confirm,
publication with the lawyer's note, notifications and the e-mail hand-off."""

from dataclasses import replace
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from legal_checker.core.postgres import connect_postgres
from legal_checker.modules.accounts.google_oidc import GoogleIdentity, GoogleSignInError
from legal_checker.modules.accounts.repository import UserRepository
from legal_checker.modules.accounts.security import SessionSigner
from legal_checker.modules.notifications.repository import NotificationRepository
from legal_checker.modules.review_requests.service import ReviewRequestService
from legal_checker.modules.reviews.service import is_adverse, target_states
from test_assessment_runs import CASE, env  # noqa: F401  (fixture re-export)

PASSWORD = "mat-khau-thu-nghiem"
OTHER_CASE = "CA_TEST_B"


class FakeGoogle:
    """Stands in for GoogleOidcClient; `identity` is what Google would vouch for."""

    def __init__(self):
        self.identity = GoogleIdentity("google-sub-1", "khach@example.com", "Khách A", None)
        self.exchanged = []

    def authorization_url(self, state, code_challenge, nonce):
        return f"https://accounts.google.test/auth?state={state}&code_challenge={code_challenge}"

    def exchange(self, code, code_verifier, nonce=None):
        self.exchanged.append((code, code_verifier, nonce))
        if code == "bad":
            raise GoogleSignInError("rejected")
        return self.identity


class RecordingDispatcher:
    def __init__(self):
        self.sent = []

    def enqueue(self, notification_id):
        self.sent.append(notification_id)


def add_other_case(database_url):
    """A second contract/case, owned by client B."""
    with connect_postgres(database_url) as connection:
        connection.execute(
            "INSERT INTO runtime.hop_dong (hop_dong_id, tep_nguon_id) VALUES ('HD_B', 'TEP_B')"
        )
        connection.execute(
            """INSERT INTO runtime.tep_nguon (tep_id, hop_dong_id, object_uri, mime_type, sha256)
               VALUES ('TEP_B', 'HD_B', 'fixture://b.pdf', 'application/pdf', %s)""",
            ("b" * 64,),
        )
        connection.execute(
            """INSERT INTO runtime.ca_danh_gia
               (ca_id, hop_dong_id, ngay_danh_gia, phien_ban_id, rule_version,
                legal_knowledge_version, tenant_id, created_by)
               VALUES (%s, 'HD_B', '2026-10-12', 'DEPLOY_TEST', 'RULE_TEST', 'LEGAL_TEST',
                       'TENANT_TEST', 'client_b')""",
            (OTHER_CASE,),
        )
        # The fixture's case belongs to client A from now on.
        connection.execute(
            "UPDATE runtime.ca_danh_gia SET created_by='client_a' WHERE ca_id=%s", (CASE,)
        )


@pytest.fixture
def portal(env):  # noqa: F811
    env.source.real_steps_5_7 = True  # reviewable findings for C12
    users = UserRepository(env.database_url)
    users.create("lawyer", "TENANT_TEST", "Luật sư Lan", ["viewer", "reviewer"], PASSWORD)
    users.create(
        "partner",
        "TENANT_TEST",
        "Luật sư Minh",
        ["viewer", "reviewer", "publisher"],
        PASSWORD,
        email="minh@lawfirm.test",
    )
    users.create(
        "client_a", "TENANT_TEST", "Khách A", ["viewer", "uploader"], PASSWORD, "a@example.com"
    )
    users.create("client_b", "TENANT_TEST", "Khách B", ["viewer", "uploader"], PASSWORD)
    add_other_case(env.database_url)
    settings = replace(
        env.app.state.services.settings,
        auth_mode="on",
        auth_self_registration=False,
        google_client_id="client-id",
        google_client_secret="client-secret",
        google_redirect_uri="http://testserver/api/v1/auth/google/callback",
        google_default_tenant_id="TENANT_TEST",
        smtp_host="smtp.test",
    )
    env.google = FakeGoogle()
    env.dispatcher = RecordingDispatcher()
    env.notifications = NotificationRepository(env.database_url)
    env.app.state.services = replace(
        env.app.state.services,
        settings=settings,
        users=users,
        sessions=SessionSigner("k" * 40, 3600),
        google_oidc=env.google,
        review_requests=ReviewRequestService(env.database_url, email_enabled=True),
        notifications=env.notifications,
        email_dispatcher=env.dispatcher,
    )
    env.users = users
    env.as_user = lambda user_id: TestClient(
        env.app,
        headers={"Authorization": f"Bearer {env.app.state.services.sessions.issue(user_id)}"},
    )
    return env


def case_ids(client):
    response = client.get("/api/v1/cases")
    assert response.status_code == 200, response.text
    return [item["case"]["ca_id"] for item in response.json()["items"]]


def run_case(client, ca_id=CASE):
    accepted = client.post(f"/api/v1/cases/{ca_id}/runs", headers={"Idempotency-Key": ca_id})
    assert accepted.status_code == 202, accepted.text
    return accepted.json()["context"]["run_id"]


def submit(client, ca_id=CASE, consent=True, note="Điều khoản phạt chậm bàn giao có ổn không?"):
    return client.post(
        f"/api/v1/cases/{ca_id}/review-requests",
        json={"client_note": note, "consent_shared": consent},
    )


def kinds(portal, user_id):
    return [n.kind for n in portal.notifications.for_user(user_id)]


# Privacy by default --------------------------------------------------------------------------


def test_clients_see_only_their_own_cases_and_lawyers_only_shared_ones(portal):
    client_a, client_b = portal.as_user("client_a"), portal.as_user("client_b")
    lawyer = portal.as_user("lawyer")
    assert case_ids(client_a) == [CASE]
    assert case_ids(client_b) == [OTHER_CASE]
    run_id = run_case(client_a)
    report_id = client_a.get(f"/api/v1/cases/{CASE}").json()["latest_report_id"]
    assert report_id

    # Client B cannot read, stream, export or open the source of client A's case: all 404.
    for url in (
        f"/api/v1/cases/{CASE}",
        f"/api/v1/cases/{CASE}/runs/{run_id}/status",
        f"/api/v1/cases/{CASE}/runs/{run_id}/events",
        f"/api/v1/reports/{report_id}",
        f"/api/v1/reports/{report_id}/export?format=json",
        "/api/v1/contracts/HD_TEST/source",
        f"/api/v1/cases/{CASE}/review-request",
    ):
        assert client_b.get(url).status_code == 404, url
    assert submit(client_b).status_code == 404

    # The lawyer does not see the PRIVATE_DRAFT either.
    assert CASE not in case_ids(lawyer)
    assert lawyer.get(f"/api/v1/reports/{report_id}").status_code == 404
    assert lawyer.get("/api/v1/review-requests").json()["total"] == 0
    assert client_a.get("/api/v1/review-requests").status_code == 403  # clients have no queue

    # Sharing needs explicit consent and a completed run; then the case reaches the office.
    assert submit(client_a, consent=False).status_code == 422
    shared = submit(client_a)
    assert shared.status_code == 201, shared.text
    assert shared.json()["status"] == "SUBMITTED" and shared.json()["run_id"] == run_id
    assert submit(client_a).status_code == 409  # one open request per case

    queue = lawyer.get("/api/v1/review-requests").json()
    assert queue["total"] == 1 and queue["summary_counts"]["submitted"] == 1
    item = queue["items"][0]
    assert item["ca_id"] == CASE and item["requester_email"] == "a@example.com"
    assert item["client_note"].startswith("Điều khoản phạt")
    assert item["latest_report_id"] == report_id
    assert CASE in case_ids(lawyer)
    assert lawyer.get(f"/api/v1/reports/{report_id}").status_code == 200
    assert OTHER_CASE not in case_ids(lawyer)  # client B never shared theirs

    record = client_a.get(f"/api/v1/cases/{CASE}").json()
    assert record["review_request_status"] == "SUBMITTED"
    assert record["latest_report_status"] == "DRAFT"
    assert kinds(portal, "lawyer") == ["NEW_REVIEW_REQUEST"]
    assert kinds(portal, "partner") == ["NEW_REVIEW_REQUEST"]
    assert kinds(portal, "client_b") == []


def test_sharing_needs_a_completed_run(portal):
    response = submit(portal.as_user("client_a"))
    assert response.status_code == 409


def test_client_uploads_are_private(portal):
    client_a, client_b = portal.as_user("client_a"), portal.as_user("client_b")
    lawyer = portal.as_user("lawyer")
    payload = b"%PDF-1.4 hop dong rieng"
    uploaded = client_a.post("/api/v1/contracts", files={"file": ("a.pdf", payload)})
    assert uploaded.status_code == 201, uploaded.text
    contract = uploaded.json()["hop_dong_id"]
    assert client_b.get(f"/api/v1/contracts/{contract}").status_code == 404
    assert lawyer.get(f"/api/v1/contracts/{contract}").status_code == 404
    # The same bytes from client B become B's own record, not a view of A's.
    again = client_b.post("/api/v1/contracts", files={"file": ("b.pdf", payload)})
    assert again.status_code == 201 and again.json()["hop_dong_id"] != contract
    assert (
        client_b.post(
            "/api/v1/cases", json={"hop_dong_id": contract, "ngay_danh_gia": "2026-11-01"}
        ).status_code
        == 404
    )


# Review lifecycle ----------------------------------------------------------------------------


def test_submitted_in_review_completed_with_bulk_confirm_and_publication(portal):
    client_a, lawyer, partner = (
        portal.as_user("client_a"),
        portal.as_user("lawyer"),
        portal.as_user("partner"),
    )
    run_id = run_case(client_a)
    request_id = submit(client_a).json()["request_id"]
    base = f"/api/v1/cases/{CASE}/runs/{run_id}"

    accepted = lawyer.post(
        f"/api/v1/review-requests/{request_id}/accept",
        json={"conflict_check_note": "Không xung đột lợi ích"},
    )
    assert accepted.status_code == 200, accepted.text
    body = accepted.json()
    assert body["status"] == "IN_REVIEW" and body["assigned_reviewer_id"] == "lawyer"
    assert body["conflict_checked_by"] == "lawyer" and body["conflict_checked_at"]
    assert lawyer.post(f"/api/v1/review-requests/{request_id}/accept", json={}).status_code == 409
    assert kinds(portal, "client_a") == ["REVIEW_ACCEPTED"]
    mine = lawyer.get("/api/v1/review-requests", params={"mine": True}).json()
    assert mine["total"] == 1 and mine["summary_counts"]["my_in_review"] == 1

    # Clients cannot review or bulk-confirm.
    bulk = {"scope": "ALL_UNREVIEWED_NON_VIOLATED", "reason": "Duyệt nhanh nhóm an toàn"}
    assert client_a.post(f"{base}/reviews/bulk-confirm", json=bulk).status_code == 403
    assert (
        lawyer.post(f"{base}/reviews/bulk-confirm", json={**bulk, "reason": "ok"}).status_code
        == 422
    )

    before = lawyer.get(f"{base}/review-state").json()
    result = lawyer.post(f"{base}/reviews/bulk-confirm", json=bulk)
    assert result.status_code == 200, result.text
    result = result.json()
    unreviewed = [t for t in before["targets"] if t["latest_decision"] is None]
    assert result["confirmed_count"] + result["skipped_count"] == len(unreviewed)
    assert result["confirmed_count"] > 0 and result["review_revision"] != "none"

    # Every bulk event is an append-only CONFIRM with the target's hash; nothing adverse.
    service = portal.service
    draft = service.runs.draft(CASE, run_id)
    events = service.reviews.for_run(CASE, run_id)
    assert len(events) == result["confirmed_count"]
    states = target_states(draft, [])
    hashes = {(t["doi_tuong_loai"], t["doi_tuong_id"]): t["target_sha256"] for t in unreviewed}
    for event, sha in events:
        key = (event.target.doi_tuong_loai, event.target.doi_tuong_id)
        assert event.action == "CONFIRM" and event.actor_id == "lawyer"
        assert sha == hashes[key] == event.before["target_sha256"]
        assert not is_adverse(states[key])
    with connect_postgres(portal.database_url) as connection:
        logged = connection.execute(
            "SELECT count(*) AS n FROM runtime.nhat_ky_review WHERE ca_id=%s", (CASE,)
        ).fetchone()["n"]
    assert logged == len(events)
    # A second bulk run finds nothing left in that group.
    again = lawyer.post(f"{base}/reviews/bulk-confirm", json=bulk).json()
    assert again["confirmed_count"] == 0

    # Adverse findings still need one-by-one review before publication.
    for target in lawyer.get(f"{base}/review-state").json()["targets"]:
        if target["latest_decision"] is None:
            assert is_adverse(states[(target["doi_tuong_loai"], target["doi_tuong_id"])])
            reviewed = lawyer.post(
                f"{base}/reviews",
                json={
                    "target": {
                        "doi_tuong_loai": target["doi_tuong_loai"],
                        "doi_tuong_id": target["doi_tuong_id"],
                    },
                    "action": "CONFIRM",
                    "reason": "Đã soát tay",
                    "expected_target_sha256": target["target_sha256"],
                },
            )
            assert reviewed.status_code == 201, reviewed.text
    state = lawyer.get(f"{base}/review-state").json()
    assert state["blockers"] == []
    rebuilt = lawyer.post(f"{base}/reports").json()
    note = "Hợp đồng ổn; lưu ý điều 8 về tiến độ bàn giao."
    published = partner.post(
        f"/api/v1/reports/{rebuilt['report']['bao_cao_id']}/publish",
        json={"expected_review_revision": state["review_revision"], "lawyer_summary_note": note},
    )
    assert published.status_code == 200, published.text
    published_id = published.json()["report"]["bao_cao_id"]

    final = client_a.get(f"/api/v1/cases/{CASE}/review-request").json()
    assert final["status"] == "COMPLETED" and final["lawyer_summary_note"] == note
    assert final["published_bao_cao_id"] == published_id
    record = client_a.get(f"/api/v1/cases/{CASE}").json()
    assert record["review_request_status"] == "COMPLETED"
    assert record["latest_report_status"] == "PUBLISHED"
    assert client_a.get(f"/api/v1/reports/{published_id}").status_code == 200

    published_notice = portal.notifications.for_user("client_a")[0]
    assert published_notice.kind == "REPORT_PUBLISHED"
    assert published_notice.bao_cao_id == published_id
    assert published_notice.email_status == "PENDING"
    assert portal.dispatcher.sent == [published_notice.notification_id]
    counts = lawyer.get("/api/v1/review-requests").json()["summary_counts"]
    assert counts["completed_this_month"] == 1 and counts["my_in_review"] == 0


def test_publish_survives_an_unavailable_mail_queue(portal):
    class Broken:
        def enqueue(self, notification_id):
            raise ConnectionError("broker down")

    portal.app.state.services = replace(portal.app.state.services, email_dispatcher=Broken())
    client_a, partner = portal.as_user("client_a"), portal.as_user("partner")
    run_id = run_case(client_a)
    request_id = submit(client_a).json()["request_id"]
    partner.post(f"/api/v1/review-requests/{request_id}/accept", json={})
    base = f"/api/v1/cases/{CASE}/runs/{run_id}"
    partner.post(
        f"{base}/reviews/bulk-confirm",
        json={"scope": "ALL_UNREVIEWED_NON_VIOLATED", "reason": "Duyệt nhanh nhóm an toàn"},
    )
    for target in partner.get(f"{base}/review-state").json()["targets"]:
        if target["latest_decision"] is None:
            partner.post(
                f"{base}/reviews",
                json={
                    "target": {
                        "doi_tuong_loai": target["doi_tuong_loai"],
                        "doi_tuong_id": target["doi_tuong_id"],
                    },
                    "action": "CONFIRM",
                    "reason": "Đã soát tay",
                    "expected_target_sha256": target["target_sha256"],
                },
            )
    revision = partner.get(f"{base}/review-state").json()["review_revision"]
    rebuilt = partner.post(f"{base}/reports").json()["report"]["bao_cao_id"]
    published = partner.post(
        f"/api/v1/reports/{rebuilt}/publish", json={"expected_review_revision": revision}
    )
    assert published.status_code == 200, published.text
    assert client_a.get(f"/api/v1/cases/{CASE}/review-request").json()["status"] == "COMPLETED"
    assert portal.notifications.for_user("client_a")[0].email_status == "PENDING"


def test_declined_request_tells_the_client_and_allows_a_new_one(portal):
    client_a, lawyer = portal.as_user("client_a"), portal.as_user("lawyer")
    run_case(client_a)
    request_id = submit(client_a).json()["request_id"]
    url = f"/api/v1/review-requests/{request_id}/decline"
    assert lawyer.post(url, json={"reason": "no"}).status_code == 422
    declined = lawyer.post(url, json={"reason": "Xung đột lợi ích với chủ đầu tư"})
    assert declined.status_code == 200, declined.text
    assert declined.json()["status"] == "DECLINED"
    assert declined.json()["conflict_check_note"] == "Xung đột lợi ích với chủ đầu tư"
    assert lawyer.post(url, json={"reason": "Lần nữa cho chắc"}).status_code == 409
    assert kinds(portal, "client_a") == ["REVIEW_DECLINED"]
    assert (
        portal.as_user("client_a").get(f"/api/v1/cases/{CASE}").json()["review_request_status"]
        == "DECLINED"
    )
    assert submit(client_a).status_code == 201  # the client may ask again
    assert lawyer.post("/api/v1/review-requests/RR_NOPE/accept", json={}).status_code == 404


# Notifications -------------------------------------------------------------------------------


def test_notifications_belong_to_their_user(portal):
    client_a, lawyer = portal.as_user("client_a"), portal.as_user("lawyer")
    run_case(client_a)
    submit(client_a)
    inbox = lawyer.get("/api/v1/notifications").json()
    assert inbox["unread_count"] == 1
    notice = inbox["items"][0]
    assert notice["kind"] == "NEW_REVIEW_REQUEST" and notice["ca_id"] == CASE
    assert notice["bao_cao_id"]
    assert client_a.get("/api/v1/notifications").json()["items"] == []
    other = client_a.post(f"/api/v1/notifications/{notice['notification_id']}/read")
    assert other.status_code == 404
    read = lawyer.post(f"/api/v1/notifications/{notice['notification_id']}/read")
    assert read.status_code == 200 and read.json()["read_at"]
    assert lawyer.get("/api/v1/notifications", params={"unread_only": True}).json()["items"] == []
    assert portal.as_user("partner").post("/api/v1/notifications/read-all").json()["updated"] == 1


# Google sign-in ------------------------------------------------------------------------------


def google_sign_in(portal, code="good", tamper_state=False):
    client = TestClient(portal.app, follow_redirects=False)
    start = client.get("/api/v1/auth/google/start")
    assert start.status_code == 302
    location = urlparse(start.headers["location"])
    assert location.hostname == "accounts.google.test"
    state = parse_qs(location.query)["state"][0]
    cookie = start.headers["set-cookie"].lower()
    assert "lc_oauth=" in cookie and "httponly" in cookie and "samesite=lax" in cookie
    callback = client.get(
        "/api/v1/auth/google/callback",
        params={"code": code, "state": state + ("x" if tamper_state else "")},
    )
    return client, callback


def test_auth_config_is_public(portal):
    anonymous = TestClient(portal.app)
    assert anonymous.get("/api/v1/auth/me").status_code == 401
    assert anonymous.get("/api/v1/auth/config").json() == {
        "auth_mode": "on",
        "google_oauth_enabled": True,
        "self_registration_enabled": False,
    }


def test_google_sign_in_creates_a_client_account(portal):
    client, callback = google_sign_in(portal)
    assert callback.status_code == 302 and callback.headers["location"] == "/"
    assert "lc_session=" in callback.headers["set-cookie"]
    me = client.get("/api/v1/auth/me").json()
    assert me["roles"] == ["uploader", "viewer"] and me["workspace_mode"] == "client"
    assert me["email"] == "khach@example.com" and me["tenant_id"] == "TENANT_TEST"
    assert me["actor_id"].startswith("USR_G_") and me["google_oauth_enabled"] is True
    user = portal.users.get(me["actor_id"])
    assert user.auth_provider == "google"
    assert portal.users.authenticate(me["actor_id"], "anything-at-all") is None
    # The PKCE verifier from the cookie reached the token exchange.
    code, verifier, nonce = portal.google.exchanged[-1]
    assert code == "good" and len(verifier) >= 43 and nonce
    # Signing in again reuses the same account.
    client, _ = google_sign_in(portal)
    assert client.get("/api/v1/auth/me").json()["actor_id"] == me["actor_id"]


def test_google_sign_in_keeps_an_office_account_and_its_roles(portal):
    portal.google.identity = GoogleIdentity("google-sub-partner", "MINH@lawfirm.test", "M", "pic")
    client, callback = google_sign_in(portal)
    assert callback.headers["location"] == "/"
    me = client.get("/api/v1/auth/me").json()
    assert me["actor_id"] == "partner" and me["workspace_mode"] == "lawyer"
    assert me["roles"] == ["publisher", "reviewer", "viewer"]
    assert me["avatar_url"] == "pic"
    # The local password still works for that account.
    assert portal.users.authenticate("partner", PASSWORD) is not None


def test_google_sign_in_rejects_forged_state_bad_tokens_and_disabled_accounts(portal):
    _, forged = google_sign_in(portal, tamper_state=True)
    assert forged.headers["location"] == "/?auth_error=state"
    assert "lc_session=" not in forged.headers.get("set-cookie", "")
    no_cookie = TestClient(portal.app, follow_redirects=False).get(
        "/api/v1/auth/google/callback", params={"code": "good", "state": "guess"}
    )
    assert no_cookie.headers["location"] == "/?auth_error=state"
    _, rejected = google_sign_in(portal, code="bad")
    assert rejected.headers["location"] == "/?auth_error=google"
    portal.users.set_disabled("partner", True)
    portal.google.identity = GoogleIdentity("google-sub-partner", "minh@lawfirm.test", "M", None)
    _, disabled = google_sign_in(portal)
    assert disabled.headers["location"] == "/?auth_error=disabled"
    assert "lc_session=" not in disabled.headers.get("set-cookie", "")


def test_google_endpoints_are_off_without_configuration(env):  # noqa: F811
    assert env.client.get("/api/v1/auth/config").json() == {
        "auth_mode": "off",
        "google_oauth_enabled": False,
        "self_registration_enabled": False,
    }
    assert env.client.get("/api/v1/auth/google/start").status_code == 409
    me = env.client.get("/api/v1/auth/me").json()
    assert me["workspace_mode"] == "lawyer" and me["auth_mode"] == "off"
