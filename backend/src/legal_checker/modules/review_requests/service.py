"""Review requests: a client shares a privately checked contract with the law office.

Lifecycle: SUBMITTED (client, with consent) → IN_REVIEW (lawyer accepted after a conflict
check) → COMPLETED (report published) or DECLINED (lawyer refused). Each transition and the
notification it causes commit in one transaction; status changes use guarded UPDATEs, so two
lawyers cannot both accept the same request.
"""

import uuid
from dataclasses import dataclass, field
from datetime import datetime

from psycopg.errors import UniqueViolation
from psycopg.types.json import Jsonb

from legal_checker.core.exceptions import ConflictError
from legal_checker.core.postgres import connect_postgres
from legal_checker.core.security import Actor
from legal_checker.modules.notifications.repository import Notification, NotificationRepository

STATUSES = ("SUBMITTED", "IN_REVIEW", "DECLINED", "COMPLETED")
OPEN = ("SUBMITTED", "IN_REVIEW")


class RequestNotFound(LookupError):
    pass


@dataclass(frozen=True)
class ReviewRequest:
    request_id: str
    ca_id: str
    run_id: str
    tenant_id: str
    requested_by: str
    status: str
    client_note: str
    consent_shared: bool
    assigned_reviewer_id: str | None
    conflict_check_note: str | None
    conflict_checked_by: str | None
    conflict_checked_at: datetime | None
    lawyer_summary_note: str | None
    published_bao_cao_id: str | None
    created_at: datetime
    updated_at: datetime
    client_intake: dict = field(default_factory=dict)


@dataclass(frozen=True)
class QueueItem:
    request: ReviewRequest
    ten_tai_lieu: str
    requester_name: str | None
    requester_email: str | None
    latest_report_id: str | None
    latest_report_status: str | None
    non_compliant_count: int
    high_risk_count: int


@dataclass(frozen=True)
class QueueFilter:
    tenant_id: str
    actor_id: str
    status: str | None = None
    mine: bool = False
    q: str | None = None


@dataclass(frozen=True)
class SummaryCounts:
    submitted: int = 0
    my_in_review: int = 0
    ready_to_publish: int = 0
    completed_this_month: int = 0


@dataclass(frozen=True)
class Publication:
    request: ReviewRequest
    notification: Notification
    email_pending: bool


@dataclass
class _Notice:
    user_id: str
    kind: str
    title: str
    body: str
    bao_cao_id: str | None = None
    email_status: str = "SKIPPED"
    extra: dict = field(default_factory=dict)


def _request(row) -> ReviewRequest:
    return ReviewRequest(
        **{
            name: (row.get(name) or {} if name == "client_intake" else row[name])
            for name in ReviewRequest.__dataclass_fields__
        }
    )


_LATEST_REPORT = """
LEFT JOIN LATERAL (
    SELECT v.bao_cao_id, v.report_json ->> 'report_status' AS report_status,
           COALESCE(
               v.report_json -> 'report_json' -> 'overall_summary'
                   -> 'requirement_display_statuses',
               v.report_json -> 'report_json' -> 'overall_summary' -> 'requirement_statuses')
               AS statuses,
           jsonb_array_length(jsonb_path_query_array(
               v.report_json,
               '$.report_json.risks.*[*] ? (@.severity == "HIGH" || @.severity == "CRITICAL")'))
               AS high_risk_count
    FROM runtime.report_versions v
    WHERE v.ca_id = rr.ca_id AND v.run_id = rr.run_id
    ORDER BY v.version_no DESC LIMIT 1
) rep ON TRUE
"""

_QUEUE = (
    """
SELECT rr.*, coalesce(h.ten_tai_lieu, c.hop_dong_id) AS ten_tai_lieu,
       u.display_name AS requester_name, u.email AS requester_email,
       rep.bao_cao_id AS latest_report_id, rep.report_status AS latest_report_status,
       rep.statuses AS requirement_statuses, coalesce(rep.high_risk_count, 0) AS high_risk_count
FROM runtime.review_requests rr
JOIN runtime.ca_danh_gia c ON c.ca_id = rr.ca_id
LEFT JOIN runtime.hop_dong h ON h.hop_dong_id = c.hop_dong_id
LEFT JOIN runtime.app_users u ON u.user_id = rr.requested_by
"""
    + _LATEST_REPORT
)


def _queue_item(row) -> QueueItem:
    statuses = row["requirement_statuses"] or []
    return QueueItem(
        request=_request(row),
        ten_tai_lieu=row["ten_tai_lieu"],
        requester_name=row["requester_name"],
        requester_email=row["requester_email"],
        latest_report_id=row["latest_report_id"],
        latest_report_status=row["latest_report_status"],
        non_compliant_count=sum(1 for status in statuses if status == "NON_COMPLIANT"),
        high_risk_count=int(row["high_risk_count"] or 0),
    )


def _escape_like(text: str) -> str:
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


class ReviewRequestService:
    def __init__(self, database_url: str, email_enabled: bool = False):
        self.database_url = database_url
        self.email_enabled = email_enabled

    # Reads ---------------------------------------------------------------------------------

    def get(self, request_id: str, tenant_id: str) -> ReviewRequest | None:
        with connect_postgres(self.database_url) as connection:
            row = connection.execute(
                "SELECT * FROM runtime.review_requests WHERE request_id=%s AND tenant_id=%s",
                (request_id, tenant_id),
            ).fetchone()
        return _request(row) if row else None

    def latest_for_case(self, ca_id: str) -> ReviewRequest | None:
        with connect_postgres(self.database_url) as connection:
            row = connection.execute(
                """SELECT * FROM runtime.review_requests WHERE ca_id=%s
                   ORDER BY created_at DESC, request_id DESC LIMIT 1""",
                (ca_id,),
            ).fetchone()
        return _request(row) if row else None

    def queue(
        self, f: QueueFilter, *, offset: int, limit: int
    ) -> tuple[list[QueueItem], int, SummaryCounts]:
        clauses = ["rr.tenant_id = %(tenant)s"]
        params: dict = {"tenant": f.tenant_id, "me": f.actor_id, "limit": limit, "offset": offset}
        if f.status:
            clauses.append("rr.status = %(status)s")
            params["status"] = f.status
        if f.mine:
            clauses.append("rr.assigned_reviewer_id = %(me)s")
        if f.q:
            clauses.append(
                "(rr.ca_id ILIKE %(q)s OR h.ten_tai_lieu ILIKE %(q)s OR rr.client_note ILIKE %(q)s"
                " OR u.display_name ILIKE %(q)s OR u.email ILIKE %(q)s)"
            )
            params["q"] = _escape_like(f.q)
        where = " WHERE " + " AND ".join(clauses)
        with connect_postgres(self.database_url) as connection:
            total = connection.execute(
                "SELECT count(*) AS n FROM (" + _QUEUE + where + ") x", params
            ).fetchone()["n"]
            rows = connection.execute(
                _QUEUE + where + " ORDER BY rr.created_at DESC, rr.request_id"
                " LIMIT %(limit)s OFFSET %(offset)s",
                params,
            ).fetchall()
            counts = connection.execute(
                """SELECT
                     count(*) FILTER (WHERE status = 'SUBMITTED') AS submitted,
                     count(*) FILTER (WHERE status = 'IN_REVIEW'
                                      AND assigned_reviewer_id = %(me)s) AS my_in_review,
                     count(*) FILTER (WHERE status = 'IN_REVIEW' AND EXISTS (
                         SELECT 1 FROM runtime.review_events e
                         WHERE e.ca_id = rr.ca_id AND e.run_id = rr.run_id))
                         AS ready_to_publish,
                     count(*) FILTER (WHERE status = 'COMPLETED'
                                      AND updated_at >= date_trunc('month', now()))
                         AS completed_this_month
                   FROM runtime.review_requests rr WHERE tenant_id = %(tenant)s""",
                params,
            ).fetchone()
        return [_queue_item(row) for row in rows], total, SummaryCounts(**counts)

    # Transitions ---------------------------------------------------------------------------

    def submit(
        self,
        ca_id: str,
        tenant_id: str,
        actor: Actor,
        run_id: str | None,
        client_note: str,
        client_intake: dict | None = None,
    ) -> ReviewRequest:
        """Share the case with the office: needs a COMPLETED run and no open request."""
        with connect_postgres(self.database_url) as connection:
            connection.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (f"review-request/{ca_id}",),
            )
            run = connection.execute(
                """SELECT run_id FROM runtime.workflow_runs
                   WHERE ca_id=%(ca)s AND status='COMPLETED'
                     AND (%(run)s::text IS NULL OR run_id=%(run)s)
                   ORDER BY created_at DESC, run_id DESC LIMIT 1""",
                {"ca": ca_id, "run": run_id},
            ).fetchone()
            if run is None:
                raise ConflictError(
                    "A completed assessment run is required before requesting a lawyer review"
                )
            open_request = connection.execute(
                "SELECT 1 FROM runtime.review_requests WHERE ca_id=%s AND status = ANY(%s)",
                (ca_id, list(OPEN)),
            ).fetchone()
            if open_request:
                raise ConflictError("This case already has an open review request")
            try:
                row = connection.execute(
                    """INSERT INTO runtime.review_requests
                       (request_id, ca_id, run_id, tenant_id, requested_by, status, client_note,
                        consent_shared, client_intake)
                       VALUES (%s, %s, %s, %s, %s, 'SUBMITTED', %s, TRUE, %s) RETURNING *""",
                    (
                        f"RR_{uuid.uuid4().hex[:16].upper()}",
                        ca_id,
                        run["run_id"],
                        tenant_id,
                        actor.actor_id,
                        client_note.strip(),
                        Jsonb(client_intake or {}),
                    ),
                ).fetchone()
            except UniqueViolation as error:  # concurrent submit of the same case
                raise ConflictError("This case already has an open review request") from error
            request = _request(row)
            report = self._latest_report_id(connection, request)
            lawyers = connection.execute(
                """SELECT user_id FROM runtime.app_users
                   WHERE tenant_id=%s AND NOT disabled
                     AND ('reviewer' = ANY(roles) OR 'publisher' = ANY(roles))""",
                (tenant_id,),
            ).fetchall()
            document = self._document_name(connection, ca_id)
            for lawyer in lawyers:
                self._notify(
                    connection,
                    request,
                    _Notice(
                        user_id=lawyer["user_id"],
                        kind="NEW_REVIEW_REQUEST",
                        title="Có hồ sơ mới cần thẩm định",
                        body=f"Khách hàng vừa gửi hợp đồng “{document}” để luật sư thẩm định.",
                        bao_cao_id=report,
                    ),
                )
        return request

    def accept(self, request_id: str, actor: Actor, note: str | None) -> ReviewRequest:
        with connect_postgres(self.database_url) as connection:
            row = connection.execute(
                """UPDATE runtime.review_requests
                   SET status='IN_REVIEW', assigned_reviewer_id=%(me)s,
                       conflict_checked_by=%(me)s, conflict_checked_at=now(),
                       conflict_check_note=%(note)s, updated_at=now()
                   WHERE request_id=%(id)s AND tenant_id=%(tenant)s AND status='SUBMITTED'
                   RETURNING *""",
                {
                    "me": actor.actor_id,
                    "note": (note or "").strip() or None,
                    "id": request_id,
                    "tenant": actor.tenant_id,
                },
            ).fetchone()
            if row is None:
                self._explain_refusal(connection, request_id, actor.tenant_id, "accepted")
            request = _request(row)
            document = self._document_name(connection, request.ca_id)
            self._notify(
                connection,
                request,
                _Notice(
                    user_id=request.requested_by,
                    kind="REVIEW_ACCEPTED",
                    title="Luật sư đã tiếp nhận hồ sơ",
                    body=f"Văn phòng Luật đã tiếp nhận và đang thẩm định hợp đồng “{document}”.",
                    bao_cao_id=self._latest_report_id(connection, request),
                ),
            )
        return request

    def decline(self, request_id: str, actor: Actor, reason: str) -> ReviewRequest:
        with connect_postgres(self.database_url) as connection:
            row = connection.execute(
                """UPDATE runtime.review_requests
                   SET status='DECLINED', conflict_check_note=%(reason)s,
                       conflict_checked_by=%(me)s, conflict_checked_at=now(), updated_at=now()
                   WHERE request_id=%(id)s AND tenant_id=%(tenant)s
                     AND status IN ('SUBMITTED', 'IN_REVIEW')
                   RETURNING *""",
                {
                    "me": actor.actor_id,
                    "reason": reason.strip(),
                    "id": request_id,
                    "tenant": actor.tenant_id,
                },
            ).fetchone()
            if row is None:
                self._explain_refusal(connection, request_id, actor.tenant_id, "declined")
            request = _request(row)
            document = self._document_name(connection, request.ca_id)
            self._notify(
                connection,
                request,
                _Notice(
                    user_id=request.requested_by,
                    kind="REVIEW_DECLINED",
                    title="Văn phòng Luật từ chối tiếp nhận",
                    body=f"Yêu cầu thẩm định hợp đồng “{document}” chưa được tiếp nhận. "
                    f"Lý do: {reason.strip()}",
                    bao_cao_id=self._latest_report_id(connection, request),
                ),
            )
        return request

    def complete_on_publish(
        self, ca_id: str, published_bao_cao_id: str, lawyer_summary_note: str | None
    ) -> Publication | None:
        """After a report of the case is published: close its IN_REVIEW request and tell the
        client. None when the case has no request under review (e.g. an office-only case)."""
        with connect_postgres(self.database_url) as connection:
            row = connection.execute(
                """UPDATE runtime.review_requests
                   SET status='COMPLETED', lawyer_summary_note=%s, published_bao_cao_id=%s,
                       updated_at=now()
                   WHERE ca_id=%s AND status='IN_REVIEW' RETURNING *""",
                ((lawyer_summary_note or "").strip() or None, published_bao_cao_id, ca_id),
            ).fetchone()
            if row is None:
                return None
            request = _request(row)
            email = connection.execute(
                "SELECT email FROM runtime.app_users WHERE user_id=%s", (request.requested_by,)
            ).fetchone()
            pending = bool(self.email_enabled and email and email["email"])
            document = self._document_name(connection, ca_id)
            notification = self._notify(
                connection,
                request,
                _Notice(
                    user_id=request.requested_by,
                    kind="REPORT_PUBLISHED",
                    title="Báo cáo chính thức đã được phát hành",
                    body=f"Luật sư đã thẩm định và phát hành báo cáo chính thức cho hợp đồng "
                    f"“{document}”.",
                    bao_cao_id=published_bao_cao_id,
                    email_status="PENDING" if pending else "SKIPPED",
                ),
            )
        return Publication(request, notification, pending)

    def rebind_run(self, ca_id: str, run_id: str) -> None:
        """Point any open review request of `ca_id` at the new run triggered by lawyer triage."""
        with connect_postgres(self.database_url) as connection:
            connection.execute(
                """UPDATE runtime.review_requests
                   SET run_id=%s, updated_at=now()
                   WHERE ca_id=%s AND status = ANY(%s)""",
                (run_id, ca_id, list(OPEN)),
            )

    # Helpers -------------------------------------------------------------------------------

    @staticmethod
    def _notify(connection, request: ReviewRequest, notice: _Notice) -> Notification:
        return NotificationRepository.create(
            connection,
            user_id=notice.user_id,
            tenant_id=request.tenant_id,
            kind=notice.kind,
            title=notice.title,
            body=notice.body,
            ca_id=request.ca_id,
            bao_cao_id=notice.bao_cao_id,
            request_id=request.request_id,
            email_status=notice.email_status,
        )

    @staticmethod
    def _latest_report_id(connection, request: ReviewRequest) -> str | None:
        row = connection.execute(
            """SELECT bao_cao_id FROM runtime.report_versions WHERE ca_id=%s AND run_id=%s
               ORDER BY version_no DESC LIMIT 1""",
            (request.ca_id, request.run_id),
        ).fetchone()
        return row["bao_cao_id"] if row else None

    @staticmethod
    def _document_name(connection, ca_id: str) -> str:
        row = connection.execute(
            """SELECT coalesce(h.ten_tai_lieu, c.hop_dong_id) AS name
               FROM runtime.ca_danh_gia c LEFT JOIN runtime.hop_dong h
                 ON h.hop_dong_id = c.hop_dong_id WHERE c.ca_id=%s""",
            (ca_id,),
        ).fetchone()
        return row["name"] if row else ca_id

    @staticmethod
    def _explain_refusal(connection, request_id: str, tenant_id: str, verb: str):
        row = connection.execute(
            "SELECT status FROM runtime.review_requests WHERE request_id=%s AND tenant_id=%s",
            (request_id, tenant_id),
        ).fetchone()
        if row is None:
            raise RequestNotFound(f"Review request {request_id} not found")
        raise ConflictError(f"A {row['status']} review request cannot be {verb}")
