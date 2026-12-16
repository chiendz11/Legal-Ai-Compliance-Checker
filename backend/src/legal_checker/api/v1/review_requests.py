"""B2B2C review requests: a client shares a privately checked case with the law office, a
lawyer runs a conflict check and accepts or declines it.

The client's case stays private (PRIVATE_DRAFT) until the client submits a request with
explicit consent; only then does it appear in the office's review queue.
"""

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Query
from pydantic import Field

from legal_checker.api.auth import (
    ActorDependency,
    ServicesDependency,
    is_lawyer,
    require_role,
)
from legal_checker.api.errors import ApiProblem
from legal_checker.api.v1.cases import accessible_case
from legal_checker.core.exceptions import ConflictError
from legal_checker.modules.review_requests.service import (
    QueueFilter,
    QueueItem,
    RequestNotFound,
    ReviewRequest,
)
from legal_checker.shared.contracts.assessment import ClientIntake
from legal_checker.shared.contracts.common import Model

router = APIRouter(prefix="/api/v1", tags=["review-requests"])
PageNumber = Annotated[int, Query(ge=1)]
PageSize = Annotated[int, Query(ge=1, le=100)]
RequestStatus = Literal["SUBMITTED", "IN_REVIEW", "DECLINED", "COMPLETED"]


class ReviewRequestCreate(Model):
    run_id: str | None = Field(default=None, min_length=1)
    client_note: str = Field(default="", max_length=2000)
    consent_shared: bool
    client_intake: ClientIntake = Field(default_factory=ClientIntake)


class ReviewRequestRecord(Model):
    request_id: str
    ca_id: str
    run_id: str
    status: RequestStatus
    requested_by: str
    client_note: str
    consent_shared: bool
    client_intake: ClientIntake = Field(default_factory=ClientIntake)
    assigned_reviewer_id: str | None = None
    conflict_check_note: str | None = None
    conflict_checked_by: str | None = None
    conflict_checked_at: datetime | None = None
    lawyer_summary_note: str | None = None
    published_bao_cao_id: str | None = None
    created_at: datetime
    updated_at: datetime


class AcceptRequest(Model):
    conflict_check_note: str | None = Field(default=None, max_length=2000)


class DeclineRequest(Model):
    reason: str = Field(min_length=5, max_length=2000)


class ReviewQueueItem(ReviewRequestRecord):
    ten_tai_lieu: str
    requester_name: str | None = None
    requester_email: str | None = None
    latest_report_id: str | None = None
    latest_report_status: str | None = None
    latest_run_id: str
    non_compliant_count: int = 0
    high_risk_count: int = 0


class ReviewQueueSummary(Model):
    submitted: int = 0
    my_in_review: int = 0
    ready_to_publish: int = 0
    completed_this_month: int = 0


class ReviewQueuePage(Model):
    items: list[ReviewQueueItem]
    page: int = Field(ge=1)
    page_size: int = Field(ge=1, le=100)
    total: int = Field(ge=0)
    summary_counts: ReviewQueueSummary


def request_record(request: ReviewRequest) -> ReviewRequestRecord:
    return ReviewRequestRecord.model_validate(request, from_attributes=True)


def _queue_item(item: QueueItem) -> ReviewQueueItem:
    data = request_record(item.request).model_dump()
    return ReviewQueueItem(
        **data,
        ten_tai_lieu=item.ten_tai_lieu,
        requester_name=item.requester_name,
        requester_email=item.requester_email,
        latest_report_id=item.latest_report_id,
        latest_report_status=item.latest_report_status,
        latest_run_id=item.request.run_id,
        non_compliant_count=item.non_compliant_count,
        high_risk_count=item.high_risk_count,
    )


@router.post("/cases/{ca_id}/review-requests", response_model=ReviewRequestRecord, status_code=201)
def submit_review_request(
    ca_id: str, body: ReviewRequestCreate, services: ServicesDependency, actor: ActorDependency
):
    """The case owner asks the law office for an official review (needs explicit consent)."""
    require_role(actor, "uploader", "Requesting a lawyer review")
    row = accessible_case(services, actor, ca_id)
    if services.sessions is not None and not is_lawyer(actor):
        if row.case.created_by != actor.actor_id:  # unreachable via accessible_case; kept explicit
            raise ApiProblem("NOT_FOUND", f"Case {ca_id} not found")
    if not body.consent_shared:
        raise ApiProblem(
            "VALIDATION_ERROR",
            "Consent to share the contract with the law office is required",
            [{"field": "consent_shared"}],
        )
    try:
        request = services.review_requests.submit(
            ca_id,
            row.case.tenant_id or actor.tenant_id,
            actor,
            body.run_id,
            body.client_note,
            body.client_intake.model_dump(mode="json", exclude_none=True),
        )
    except ConflictError as error:
        raise ApiProblem("CONFLICT", str(error)) from error
    return request_record(request)


@router.get("/cases/{ca_id}/review-request", response_model=ReviewRequestRecord | None)
def latest_review_request(ca_id: str, services: ServicesDependency, actor: ActorDependency):
    """The case's most recent request, or null if it was never shared."""
    accessible_case(services, actor, ca_id)
    request = services.review_requests.latest_for_case(ca_id)
    return request_record(request) if request else None


@router.get("/review-requests", response_model=ReviewQueuePage)
def review_queue(
    services: ServicesDependency,
    actor: ActorDependency,
    status: RequestStatus | None = None,
    mine: bool = False,
    q: Annotated[str | None, Query(max_length=200)] = None,
    page: PageNumber = 1,
    page_size: PageSize = 20,
):
    """The office's review queue plus the four KPI counts."""
    require_role(actor, "reviewer", "Listing the review queue", "publisher")
    items, total, counts = services.review_requests.queue(
        QueueFilter(
            tenant_id=actor.tenant_id,
            actor_id=actor.actor_id,
            status=status,
            mine=mine,
            q=q.strip() if q and q.strip() else None,
        ),
        offset=(page - 1) * page_size,
        limit=page_size,
    )
    return ReviewQueuePage(
        items=[_queue_item(item) for item in items],
        page=page,
        page_size=page_size,
        total=total,
        summary_counts=ReviewQueueSummary.model_validate(counts, from_attributes=True),
    )


def _transition(call):
    try:
        return request_record(call())
    except RequestNotFound as error:
        raise ApiProblem("NOT_FOUND", str(error)) from error
    except ConflictError as error:
        raise ApiProblem("CONFLICT", str(error)) from error


@router.post("/review-requests/{request_id}/accept", response_model=ReviewRequestRecord)
def accept_review_request(
    request_id: str, body: AcceptRequest, services: ServicesDependency, actor: ActorDependency
):
    """No conflict of interest found: the lawyer takes the case (SUBMITTED → IN_REVIEW)."""
    require_role(actor, "reviewer", "Accepting a review request", "publisher")
    return _transition(
        lambda: services.review_requests.accept(request_id, actor, body.conflict_check_note)
    )


@router.post("/review-requests/{request_id}/decline", response_model=ReviewRequestRecord)
def decline_review_request(
    request_id: str, body: DeclineRequest, services: ServicesDependency, actor: ActorDependency
):
    """The office refuses the case (e.g. conflict of interest); the client is told why."""
    require_role(actor, "reviewer", "Declining a review request", "publisher")
    return _transition(lambda: services.review_requests.decline(request_id, actor, body.reason))
