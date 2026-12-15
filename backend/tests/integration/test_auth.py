"""AUTH_MODE=on: session cookie / bearer, role checks, disabled users, throttling."""

from dataclasses import replace

import pytest
from legal_checker.api.v1 import auth as auth_routes
from legal_checker.core.postgres import connect_postgres
from legal_checker.modules.accounts.repository import UserRepository
from legal_checker.modules.accounts.security import SessionSigner
from test_assessment_runs import CASE, env  # noqa: F401  (fixture re-export)

PASSWORD = "mat-khau-thu-nghiem"


@pytest.fixture
def secured(env):  # noqa: F811
    users = UserRepository(env.database_url)
    users.create("reviewer1", "TENANT_TEST", "Chuyên viên", ["viewer", "reviewer"], PASSWORD)
    users.create("uploader1", "TENANT_TEST", "Người tải", ["viewer", "uploader"], PASSWORD)
    users.create("outsider", "OTHER_TENANT", "Người ngoài", ["viewer", "uploader"], PASSWORD)
    env.app.state.services = replace(
        env.app.state.services, users=users, sessions=SessionSigner("k" * 40, 3600)
    )
    auth_routes._failures.clear()
    env.users = users
    return env


def login(client, user_id, password=PASSWORD):
    return client.post("/api/v1/auth/login", json={"user_id": user_id, "password": password})


def test_requests_need_a_session(secured):
    response = secured.client.get("/api/v1/cases")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHENTICATED"
    assert secured.client.get("/health").status_code == 200  # liveness stays public


def test_cookie_session_scopes_reads_to_the_users_tenant(secured):
    assert login(secured.client, "reviewer1", "wrong").status_code == 401
    response = login(secured.client, "reviewer1")
    assert response.status_code == 200
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie
    me = secured.client.get("/api/v1/auth/me").json()
    assert me["actor_id"] == "reviewer1" and me["roles"] == ["reviewer", "viewer"]
    assert [i["case"]["ca_id"] for i in secured.client.get("/api/v1/cases").json()["items"]] == [
        CASE
    ]
    secured.client.post("/api/v1/auth/logout")
    assert secured.client.get("/api/v1/cases").status_code == 401


def test_roles_gate_writes(secured):
    login(secured.client, "reviewer1")
    started = secured.client.post(f"/api/v1/cases/{CASE}/runs", headers={"Idempotency-Key": "k"})
    assert started.status_code == 403
    assert (
        secured.client.post(
            "/api/v1/contracts", files={"file": ("a.pdf", b"%PDF-1.4 x")}
        ).status_code
        == 403
    )
    secured.client.post("/api/v1/auth/logout")
    login(secured.client, "uploader1")
    # A viewer/uploader account is a client: it sees (and runs) only its own cases.
    started = secured.client.post(f"/api/v1/cases/{CASE}/runs", headers={"Idempotency-Key": "k"})
    assert started.status_code == 404
    with connect_postgres(secured.database_url) as connection:
        connection.execute(
            "UPDATE runtime.ca_danh_gia SET created_by='uploader1' WHERE ca_id=%s", (CASE,)
        )
    started = secured.client.post(f"/api/v1/cases/{CASE}/runs", headers={"Idempotency-Key": "k"})
    assert started.status_code == 202


def test_bearer_token_and_tampering(secured):
    token = secured.app.state.services.sessions.issue("outsider")
    client = secured.client
    client.cookies.clear()
    ok = client.get("/api/v1/cases", headers={"Authorization": f"Bearer {token}"})
    assert ok.status_code == 200 and ok.json()["total"] == 0  # other tenant sees nothing
    assert (
        client.get(
            f"/api/v1/cases/{CASE}", headers={"Authorization": f"Bearer {token}"}
        ).status_code
        == 404
    )
    body, signature = token.split(".")
    tampered = f"{body}x.{signature}"
    assert (
        client.get("/api/v1/cases", headers={"Authorization": f"Bearer {tampered}"}).status_code
        == 401
    )


def test_disabled_users_lose_access_immediately(secured):
    login(secured.client, "reviewer1")
    assert secured.client.get("/api/v1/cases").status_code == 200
    secured.users.set_disabled("reviewer1", True)
    assert secured.client.get("/api/v1/cases").status_code == 401
    assert login(secured.client, "reviewer1").status_code == 401


def test_repeated_failures_are_throttled(secured):
    for _ in range(10):
        assert login(secured.client, "reviewer1", "wrong").status_code == 401
    response = login(secured.client, "reviewer1")  # correct password, still throttled
    assert response.status_code == 403
    assert login(secured.client, "ghost", "x").status_code in (401, 403)


def test_auth_off_reports_dev_identity_and_refuses_login(env):  # noqa: F811
    me = env.client.get("/api/v1/auth/me").json()
    assert me["auth_mode"] == "off" and me["tenant_id"] == "TENANT_TEST"
    assert login(env.client, "anyone").status_code == 409


def test_sign_in_with_the_account_email(secured):
    secured.users.set_email("reviewer1", "Minh@LawFirm.test")
    response = login(secured.client, " minh@lawfirm.test ")
    assert response.status_code == 200 and response.json()["actor_id"] == "reviewer1"
    assert login(secured.client, "minh@lawfirm.test", "wrong").status_code == 401


def test_an_account_without_a_password_opens_only_through_google(secured):
    with pytest.raises(ValueError, match="e-mail"):
        secured.users.create("g1", "TENANT_TEST", "G", ["viewer"], None)
    secured.users.create("g1", "TENANT_TEST", "G", ["viewer"], None, email="g1@lawfirm.test")
    assert login(secured.client, "g1@lawfirm.test", "").status_code == 422
    assert login(secured.client, "g1@lawfirm.test").status_code == 401


def sign_up(client, email="khach@example.test", **changes):
    body = {"display_name": " Khách Mới ", "email": email, "password": PASSWORD, **changes}
    return client.post("/api/v1/auth/register", json=body)


@pytest.fixture
def open_signup(secured):
    services = secured.app.state.services
    settings = replace(
        services.settings, auth_mode="on", auth_self_registration=True, dev_tenant_id="TENANT_TEST"
    )
    secured.app.state.services = replace(services, settings=settings)
    return secured


def test_sign_up_is_closed_unless_enabled(secured):
    services = secured.app.state.services
    closed = replace(services.settings, auth_self_registration=False)
    secured.app.state.services = replace(services, settings=closed)
    assert secured.client.get("/api/v1/auth/config").json()["self_registration_enabled"] is False
    assert sign_up(secured.client).status_code == 409


def test_sign_up_creates_a_signed_in_client(open_signup):
    client = open_signup.client
    assert client.get("/api/v1/auth/config").json()["self_registration_enabled"] is True
    created = sign_up(client)
    assert created.status_code == 201
    me = client.get("/api/v1/auth/me").json()
    assert (me["display_name"], me["workspace_mode"]) == ("Khách Mới", "client")
    assert me["roles"] == ["uploader", "viewer"] and me["tenant_id"] == "TENANT_TEST"
    assert client.get("/api/v1/cases").json()["total"] == 0
    client.post("/api/v1/auth/logout")
    assert login(client, "KHACH@example.test").status_code == 200


def test_sign_up_rejects_bad_input_and_known_emails(open_signup):
    client = open_signup.client
    assert sign_up(client, password="ngan").status_code == 422
    assert sign_up(client, email="khong-phai-email").status_code == 422
    assert sign_up(client, display_name="  ").status_code == 422
    assert sign_up(client, roles=["publisher"]).status_code == 422  # no role from the client
    assert sign_up(client).status_code == 201
    assert sign_up(client, email="KHACH@example.test").status_code == 409


def test_sign_up_is_throttled(open_signup):
    codes = [sign_up(open_signup.client, f"k{i}@example.test").status_code for i in range(11)]
    assert codes == [201] * 10 + [403]


def test_google_owner_of_the_email_takes_over_a_self_registered_account(open_signup):
    user_id = sign_up(open_signup.client).json()["actor_id"]
    owner = open_signup.users.upsert_google_user(
        "khach@example.test", "sub-9", "Chủ thật", None, "TENANT_TEST"
    )
    assert owner.user_id == user_id and owner.auth_provider == "google"
    assert login(open_signup.client, "khach@example.test").status_code == 401
    # An account the office created keeps its password.
    open_signup.users.set_email("reviewer1", "r1@lawfirm.test")
    open_signup.users.upsert_google_user("r1@lawfirm.test", "sub-10", "R", None, "TENANT_TEST")
    assert login(open_signup.client, "reviewer1").status_code == 200


def test_the_office_can_make_a_registered_account_a_lawyer(open_signup):
    sign_up(open_signup.client)
    user = open_signup.users.set_roles("Khach@example.test", ["viewer", "reviewer"])
    assert user.is_lawyer
    assert open_signup.client.get("/api/v1/auth/me").json()["workspace_mode"] == "lawyer"
    assert open_signup.users.set_roles("nobody@example.test", ["viewer"]) is None
