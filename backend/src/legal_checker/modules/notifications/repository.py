"""In-app notifications of one user, and the delivery state of their optional e-mail.

Writers pass their own open connection so a notification commits atomically with the state
change it announces (a review request submitted, accepted, declined or completed).
"""

import uuid
from dataclasses import dataclass
from datetime import datetime

from legal_checker.core.postgres import connect_postgres

KINDS = ("NEW_REVIEW_REQUEST", "REVIEW_ACCEPTED", "REVIEW_DECLINED", "REPORT_PUBLISHED")
EMAIL_STATUSES = ("PENDING", "SENT", "SKIPPED", "FAILED")


@dataclass(frozen=True)
class Notification:
    notification_id: str
    user_id: str
    tenant_id: str
    ca_id: str | None
    bao_cao_id: str | None
    request_id: str | None
    kind: str
    title: str
    body: str
    read_at: datetime | None
    email_status: str
    email_error: str | None
    created_at: datetime


@dataclass(frozen=True)
class EmailJob:
    """What one notification e-mail needs; never contains contract bytes."""

    notification: Notification
    recipient_email: str | None
    recipient_name: str
    document_name: str | None


def _notification(row) -> Notification:
    return Notification(**{field: row[field] for field in Notification.__dataclass_fields__})


class NotificationRepository:
    def __init__(self, database_url: str):
        self.database_url = database_url

    @staticmethod
    def create(
        connection,
        *,
        user_id: str,
        tenant_id: str,
        kind: str,
        title: str,
        body: str,
        ca_id: str | None = None,
        bao_cao_id: str | None = None,
        request_id: str | None = None,
        email_status: str = "SKIPPED",
    ) -> Notification:
        if kind not in KINDS:
            raise ValueError(f"Unknown notification kind {kind}")
        if email_status not in EMAIL_STATUSES:
            raise ValueError(f"Unknown e-mail status {email_status}")
        row = connection.execute(
            """INSERT INTO runtime.notifications
               (notification_id, user_id, tenant_id, ca_id, bao_cao_id, request_id, kind,
                title, body, email_status)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *""",
            (
                f"NTF_{uuid.uuid4().hex}",
                user_id,
                tenant_id,
                ca_id,
                bao_cao_id,
                request_id,
                kind,
                title,
                body,
                email_status,
            ),
        ).fetchone()
        return _notification(row)

    def list_for_user(
        self, user_id: str, *, unread_only: bool = False, limit: int = 30
    ) -> tuple[list[Notification], int]:
        with connect_postgres(self.database_url) as connection:
            rows = connection.execute(
                """SELECT * FROM runtime.notifications
                   WHERE user_id=%s AND (NOT %s OR read_at IS NULL)
                   ORDER BY created_at DESC, notification_id DESC LIMIT %s""",
                (user_id, unread_only, limit),
            ).fetchall()
            unread = connection.execute(
                "SELECT count(*) AS n FROM runtime.notifications "
                "WHERE user_id=%s AND read_at IS NULL",
                (user_id,),
            ).fetchone()["n"]
        return [_notification(row) for row in rows], unread

    def for_user(self, user_id: str) -> list[Notification]:
        return self.list_for_user(user_id, limit=1000)[0]

    def mark_read(self, notification_id: str, user_id: str) -> Notification | None:
        """None when the notification does not exist or belongs to someone else."""
        with connect_postgres(self.database_url) as connection:
            row = connection.execute(
                """UPDATE runtime.notifications SET read_at = COALESCE(read_at, now())
                   WHERE notification_id=%s AND user_id=%s RETURNING *""",
                (notification_id, user_id),
            ).fetchone()
        return _notification(row) if row else None

    def mark_all_read(self, user_id: str) -> int:
        with connect_postgres(self.database_url) as connection:
            return connection.execute(
                "UPDATE runtime.notifications SET read_at=now() "
                "WHERE user_id=%s AND read_at IS NULL",
                (user_id,),
            ).rowcount

    def email_job(self, notification_id: str) -> EmailJob | None:
        with connect_postgres(self.database_url) as connection:
            row = connection.execute(
                """SELECT n.*, u.email AS recipient_email,
                          coalesce(u.display_name, n.user_id) AS recipient_name,
                          h.ten_tai_lieu AS document_name
                   FROM runtime.notifications n
                   LEFT JOIN runtime.app_users u ON u.user_id = n.user_id
                   LEFT JOIN runtime.ca_danh_gia c ON c.ca_id = n.ca_id
                   LEFT JOIN runtime.hop_dong h ON h.hop_dong_id = c.hop_dong_id
                   WHERE n.notification_id=%s""",
                (notification_id,),
            ).fetchone()
        if row is None:
            return None
        return EmailJob(
            notification=_notification(row),
            recipient_email=row["recipient_email"],
            recipient_name=row["recipient_name"],
            document_name=row["document_name"],
        )

    def set_email_status(self, notification_id: str, status: str, error: str | None = None):
        if status not in EMAIL_STATUSES:
            raise ValueError(f"Unknown e-mail status {status}")
        with connect_postgres(self.database_url) as connection:
            connection.execute(
                "UPDATE runtime.notifications SET email_status=%s, email_error=%s "
                "WHERE notification_id=%s",
                (status, error[:1000] if error else None, notification_id),
            )
