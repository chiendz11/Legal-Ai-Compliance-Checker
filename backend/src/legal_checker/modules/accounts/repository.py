"""Web users: local accounts and Google sign-in. Passwords are verified here; routes never
see the stored hash."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from legal_checker.core.postgres import connect_postgres
from legal_checker.core.security import Actor
from legal_checker.modules.accounts.security import hash_password, verify_password

ROLES = ("viewer", "uploader", "reviewer", "publisher")
LAWYER_ROLES = ("reviewer", "publisher")
# Accounts created by Google sign-in are clients. Lawyer roles are granted only by the office.
CLIENT_ROLES = ("viewer", "uploader")
# Accounts people created themselves: nobody has checked that the e-mail is theirs.
SELF_REGISTERED_PREFIX = "USR_E_"
# Spent on unknown users too, so response time does not reveal which user IDs exist.
_DUMMY_HASH = hash_password("timing-equaliser-not-a-password")


class AccountDisabled(PermissionError):
    """The account exists but is disabled; sign-in is refused."""


@dataclass(frozen=True)
class User:
    user_id: str
    tenant_id: str
    display_name: str
    roles: tuple[str, ...]
    disabled: bool
    email: str | None = None
    avatar_url: str | None = None
    auth_provider: str = "local"

    def actor(self) -> Actor:
        return Actor(self.user_id, self.tenant_id, frozenset(self.roles))

    @property
    def is_lawyer(self) -> bool:
        return any(role in self.roles for role in LAWYER_ROLES)


def _user(row) -> User:
    return User(
        row["user_id"],
        row["tenant_id"],
        row["display_name"],
        tuple(row["roles"]),
        row["disabled"],
        row.get("email"),
        row.get("avatar_url"),
        row.get("auth_provider") or "local",
    )


class UserRepository:
    def __init__(self, database_url: str):
        self.database_url = database_url

    def create(
        self,
        user_id: str,
        tenant_id: str,
        display_name: str,
        roles: list[str],
        password: str | None,
        email: str | None = None,
    ) -> User:
        """`password=None`: the account only opens through Google, so it needs an e-mail."""
        if password is None and not email:
            raise ValueError("An account without a password needs an e-mail for Google sign-in")
        unknown = set(roles) - set(ROLES)
        if unknown:
            raise ValueError(f"Unknown roles: {sorted(unknown)}")
        with connect_postgres(self.database_url) as connection:
            row = connection.execute(
                """INSERT INTO runtime.app_users
                   (user_id, tenant_id, display_name, roles, password_hash, email, auth_provider)
                   VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING *""",
                (
                    user_id,
                    tenant_id,
                    display_name,
                    sorted(set(roles)),
                    hash_password(password) if password is not None else None,
                    email.strip() if email else None,
                    "local" if password is not None else "google",
                ),
            ).fetchone()
        return _user(row)

    def register_client(self, tenant_id: str, display_name: str, email: str, password: str) -> User:
        """Self-service sign-up: always a client. Raises UniqueViolation for a known e-mail."""
        user_id = f"{SELF_REGISTERED_PREFIX}{uuid.uuid4().hex[:12]}"
        return self.create(user_id, tenant_id, display_name, list(CLIENT_ROLES), password, email)

    def set_roles(self, login: str, roles: list[str]) -> User | None:
        """`login` is the user ID or e-mail; None when there is no such account."""
        with connect_postgres(self.database_url) as connection:
            row = connection.execute(
                """UPDATE runtime.app_users SET roles=%(roles)s
                   WHERE user_id=%(login)s OR LOWER(email)=LOWER(%(login)s) RETURNING *""",
                {"login": login.strip(), "roles": sorted(set(roles))},
            ).fetchone()
        return _user(row) if row else None

    def set_password(self, user_id: str, password: str) -> None:
        with connect_postgres(self.database_url) as connection:
            connection.execute(
                "UPDATE runtime.app_users SET password_hash=%s WHERE user_id=%s",
                (hash_password(password), user_id),
            )

    def set_email(self, user_id: str, email: str | None) -> None:
        with connect_postgres(self.database_url) as connection:
            connection.execute(
                "UPDATE runtime.app_users SET email=%s WHERE user_id=%s",
                (email.strip() if email else None, user_id),
            )

    def set_disabled(self, user_id: str, disabled: bool) -> None:
        with connect_postgres(self.database_url) as connection:
            connection.execute(
                "UPDATE runtime.app_users SET disabled=%s WHERE user_id=%s", (disabled, user_id)
            )

    def get(self, user_id: str) -> User | None:
        with connect_postgres(self.database_url) as connection:
            row = connection.execute(
                "SELECT * FROM runtime.app_users WHERE user_id=%s", (user_id,)
            ).fetchone()
        return _user(row) if row else None

    def list(self) -> list[User]:
        with connect_postgres(self.database_url) as connection:
            rows = connection.execute("SELECT * FROM runtime.app_users ORDER BY user_id").fetchall()
        return [_user(row) for row in rows]

    def list_reviewers(self, tenant_id: str) -> list[User]:
        """Active lawyer accounts of a tenant (reviewer or publisher), e.g. to notify them."""
        with connect_postgres(self.database_url) as connection:
            rows = connection.execute(
                """SELECT * FROM runtime.app_users
                   WHERE tenant_id=%s AND NOT disabled
                     AND ('reviewer' = ANY(roles) OR 'publisher' = ANY(roles))
                   ORDER BY user_id""",
                (tenant_id,),
            ).fetchall()
        return [_user(row) for row in rows]

    def authenticate(self, login: str, password: str) -> User | None:
        """`login` is the user ID or the account's e-mail; an exact user ID wins."""
        with connect_postgres(self.database_url) as connection:
            row = connection.execute(
                """SELECT * FROM runtime.app_users
                   WHERE user_id=%(login)s OR LOWER(email)=LOWER(%(login)s)
                   ORDER BY (user_id=%(login)s) DESC LIMIT 1""",
                {"login": login.strip()},
            ).fetchone()
        if row is None or row["password_hash"] is None:
            # Unknown user or a Google-only account: same work, same answer.
            verify_password(password, _DUMMY_HASH)
            return None
        if not verify_password(password, row["password_hash"]) or row["disabled"]:
            return None
        return _user(row)

    def upsert_google_user(
        self,
        email: str,
        google_sub: str,
        display_name: str,
        avatar_url: str | None,
        default_tenant_id: str,
    ) -> User:
        """The account for a verified Google identity.

        An existing account (matched by Google subject, then by e-mail, e.g. a lawyer the office
        created beforehand) keeps its tenant and roles; only the Google link and avatar are
        updated. A self-registered account loses its password here: Google proves who owns the
        e-mail, whoever chose that password did not. A new identity becomes a client account
        with viewer/uploader roles only.
        Raises AccountDisabled for a disabled account.
        """
        email = email.strip()
        with connect_postgres(self.database_url) as connection:
            connection.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (f"google-user/{email.lower()}",),
            )
            row = connection.execute(
                "SELECT * FROM runtime.app_users WHERE google_sub=%s", (google_sub,)
            ).fetchone()
            if row is None:
                row = connection.execute(
                    "SELECT * FROM runtime.app_users WHERE LOWER(email)=LOWER(%s)", (email,)
                ).fetchone()
            if row is not None:
                if row["disabled"]:
                    raise AccountDisabled(f"Account {row['user_id']} is disabled")
                existing_sub = row.get("google_sub")
                if existing_sub and existing_sub != google_sub:
                    raise ValueError("Email already linked to another Google account")
                row = connection.execute(
                    """UPDATE runtime.app_users
                       SET google_sub=%(sub)s, avatar_url=COALESCE(%(avatar)s, avatar_url),
                           email=COALESCE(email, %(email)s),
                           password_hash=CASE WHEN %(unproven)s THEN NULL ELSE password_hash END,
                           auth_provider=CASE WHEN %(unproven)s THEN 'google'
                                              ELSE auth_provider END
                       WHERE user_id=%(user)s RETURNING *""",
                    {
                        "sub": google_sub,
                        "avatar": avatar_url,
                        "email": email,
                        "user": row["user_id"],
                        "unproven": row["user_id"].startswith(SELF_REGISTERED_PREFIX)
                        and row["google_sub"] is None,
                    },
                ).fetchone()
                return _user(row)
            row = connection.execute(
                """INSERT INTO runtime.app_users
                   (user_id, tenant_id, display_name, roles, password_hash, email,
                    auth_provider, google_sub, avatar_url)
                   VALUES (%s, %s, %s, %s, NULL, %s, 'google', %s, %s) RETURNING *""",
                (
                    f"USR_G_{uuid.uuid4().hex[:12]}",
                    default_tenant_id,
                    (display_name or email.split("@")[0]).strip()[:200],
                    sorted(CLIENT_ROLES),
                    email,
                    google_sub,
                    avatar_url,
                ),
            ).fetchone()
        return _user(row)
