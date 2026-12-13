"""Notification e-mail: a short text/HTML message with a link to the report on the web.

Privacy: the e-mail never attaches the contract or the report. The reader signs in and opens
the report in the app, where access is checked again.
"""

import html
import logging
import smtplib
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from email.message import EmailMessage
from email.utils import formataddr
from typing import Protocol

from legal_checker.core.config import Settings
from legal_checker.modules.notifications.repository import EmailJob, NotificationRepository

log = logging.getLogger(__name__)


class EmailDispatcher(Protocol):
    def enqueue(self, notification_id: str) -> None: ...


def report_link(settings: Settings, job: EmailJob) -> str:
    base = settings.app_public_base_url.rstrip("/")
    item = job.notification
    return f"{base}/reports/{item.bao_cao_id}" if item.bao_cao_id else f"{base}/"


def build_message(settings: Settings, job: EmailJob) -> EmailMessage:
    item = job.notification
    link = report_link(settings, job)
    document = job.document_name or item.ca_id or "hợp đồng của bạn"
    message = EmailMessage()
    message["Subject"] = item.title
    message["From"] = settings.smtp_from or settings.smtp_username or "no-reply@localhost"
    message["To"] = formataddr((job.recipient_name, job.recipient_email or ""))
    message.set_content(
        f"Xin chào {job.recipient_name},\n\n"
        f"{item.body}\n\n"
        f"Hợp đồng: {document}\n"
        f"Mở báo cáo: {link}\n\n"
        "Vì lý do bảo mật, thư này không đính kèm hợp đồng hay báo cáo. "
        "Vui lòng đăng nhập Legal Checker để xem và tải bản chính thức.\n"
    )
    e = html.escape
    message.add_alternative(
        f"""<!doctype html><html><body style="font-family:Arial,sans-serif;color:#0f172a">
<p>Xin chào {e(job.recipient_name)},</p>
<h2 style="font-size:18px;margin:16px 0 8px">{e(item.title)}</h2>
<p>{e(item.body)}</p>
<p><b>Hợp đồng:</b> {e(document)}</p>
<p><a href="{e(link, quote=True)}" style="display:inline-block;padding:10px 18px;\
background:#1e3a8a;color:#fff;border-radius:8px;text-decoration:none">Mở báo cáo</a></p>
<p style="color:#64748b;font-size:12px">Vì lý do bảo mật, thư này không đính kèm hợp đồng hay
báo cáo. Vui lòng đăng nhập Legal Checker để xem và tải bản chính thức.</p>
</body></html>""",
        subtype="html",
    )
    return message


def _is_transient_smtp_error(error: BaseException) -> bool:
    if isinstance(error, (ConnectionError, TimeoutError, smtplib.SMTPServerDisconnected)):
        return True
    if isinstance(error, smtplib.SMTPResponseException):
        return 400 <= error.smtp_code < 500
    return False


def deliver_notification_email(
    settings: Settings,
    notifications: NotificationRepository,
    notification_id: str,
    smtp_factory: Callable[..., smtplib.SMTP] = smtplib.SMTP,
    *,
    raise_transient: bool = False,
) -> str:
    """Send one PENDING notification e-mail and record SENT/FAILED; returns the final status.

    Already handled notifications (SENT, SKIPPED, FAILED) are left alone, so a redelivered
    task never sends a second copy. When `raise_transient=True`, temporary network/4xx SMTP
    errors are re-raised so Celery retries can run before marking FAILED.
    """
    job = notifications.email_job(notification_id)
    if job is None:
        return "MISSING"
    if job.notification.email_status != "PENDING":
        return job.notification.email_status
    if not settings.email_enabled or not job.recipient_email:
        notifications.set_email_status(notification_id, "SKIPPED")
        return "SKIPPED"
    try:
        message = build_message(settings, job)
        with smtp_factory(settings.smtp_host, settings.smtp_port, timeout=20) as smtp:
            if settings.smtp_use_tls:
                smtp.starttls()
            if settings.smtp_username:
                smtp.login(settings.smtp_username, settings.smtp_password or "")
            smtp.send_message(message)
    except (OSError, smtplib.SMTPException) as error:
        if raise_transient and _is_transient_smtp_error(error):
            log.warning(
                "Transient e-mail error for %s (%s); will retry",
                notification_id,
                type(error).__name__,
            )
            raise
        # The error text may name the server, never the password.
        notifications.set_email_status(notification_id, "FAILED", f"{type(error).__name__}")
        log.warning("Notification e-mail %s failed: %s", notification_id, type(error).__name__)
        return "FAILED"
    notifications.set_email_status(notification_id, "SENT")
    return "SENT"


class CeleryEmailDispatcher:
    def enqueue(self, notification_id: str) -> None:
        from legal_checker.worker.tasks.notification_tasks import send_notification_email

        send_notification_email.delay(notification_id)


class InlineEmailDispatcher:
    """Local development without Redis: send on a background thread of the API process."""

    def __init__(self, settings: Settings, notifications: NotificationRepository):
        self.settings = settings
        self.notifications = notifications
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="email")

    def enqueue(self, notification_id: str) -> None:
        self.pool.submit(self._send, notification_id)

    def _send(self, notification_id: str) -> None:
        try:
            deliver_notification_email(self.settings, self.notifications, notification_id)
        except Exception:
            log.exception("Notification e-mail %s was not delivered", notification_id)
