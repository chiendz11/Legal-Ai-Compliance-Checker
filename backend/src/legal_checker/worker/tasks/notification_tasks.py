"""Notification e-mail delivery. Runs on the worker so SMTP latency or outages never slow or
break the API request (e.g. report publication) that created the notification."""

import smtplib
from functools import cache

from legal_checker.core.config import Settings
from legal_checker.modules.notifications.email import deliver_notification_email
from legal_checker.modules.notifications.repository import NotificationRepository
from legal_checker.worker.celery_app import app


@cache
def _settings() -> Settings:
    return Settings.from_env()


@app.task(
    name="legal_checker.send_notification_email",
    autoretry_for=(ConnectionError,),
    retry_backoff=10,
    max_retries=3,
)
def send_notification_email(notification_id: str) -> str:
    settings = _settings()
    return deliver_notification_email(
        settings, NotificationRepository(settings.database_url), notification_id, smtplib.SMTP
    )
