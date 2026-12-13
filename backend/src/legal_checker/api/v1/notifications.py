"""In-app notifications of the signed-in user only."""

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Query
from pydantic import Field

from legal_checker.api.auth import ActorDependency, ServicesDependency
from legal_checker.api.errors import ApiProblem
from legal_checker.modules.notifications.repository import Notification
from legal_checker.shared.contracts.common import Model

router = APIRouter(prefix="/api/v1/notifications", tags=["notifications"])


class NotificationRecord(Model):
    notification_id: str
    kind: Literal["NEW_REVIEW_REQUEST", "REVIEW_ACCEPTED", "REVIEW_DECLINED", "REPORT_PUBLISHED"]
    title: str
    body: str
    ca_id: str | None = None
    bao_cao_id: str | None = None
    request_id: str | None = None
    read_at: datetime | None = None
    email_status: Literal["PENDING", "SENT", "SKIPPED", "FAILED"]
    created_at: datetime


class NotificationList(Model):
    items: list[NotificationRecord]
    unread_count: int = Field(ge=0)


class MarkedRead(Model):
    updated: int = Field(ge=0)


def _record(item: Notification) -> NotificationRecord:
    return NotificationRecord.model_validate(item, from_attributes=True)


@router.get("", response_model=NotificationList)
def list_notifications(
    services: ServicesDependency,
    actor: ActorDependency,
    unread_only: bool = False,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
):
    items, unread = services.notifications.list_for_user(
        actor.actor_id, unread_only=unread_only, limit=limit
    )
    return NotificationList(items=[_record(item) for item in items], unread_count=unread)


@router.post("/read-all", response_model=MarkedRead)
def mark_all_read(services: ServicesDependency, actor: ActorDependency):
    return MarkedRead(updated=services.notifications.mark_all_read(actor.actor_id))


@router.post("/{notification_id}/read", response_model=NotificationRecord)
def mark_read(notification_id: str, services: ServicesDependency, actor: ActorDependency):
    item = services.notifications.mark_read(notification_id, actor.actor_id)
    if item is None:  # someone else's notification looks the same as a missing one
        raise ApiProblem("NOT_FOUND", f"Notification {notification_id} not found")
    return _record(item)
