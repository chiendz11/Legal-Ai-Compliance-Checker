"""Assessment cases (C01): read, filter for history, and create from an uploaded contract.

Authorization happens before these calls; `tenant_id` scopes every read and write, and a
`Viewer` adds the B2B2C privacy rule (see `case_visibility`).
"""

import uuid
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Literal

from psycopg.types.json import Jsonb

from legal_checker.core.postgres import connect_postgres
from legal_checker.core.security import Actor
from legal_checker.shared.contracts.assessment import (
    AssessmentCase,
    AssessmentTiming,
    DeclaredFacts,
    SourceDocument,
    VerifiedTransitionFact,
)
from legal_checker.shared.contracts.common import DeploymentPin

_CASE_QUERY = """
SELECT c.ca_id, c.hop_dong_id, c.ngay_danh_gia, c.moc_ap_dung, c.loai_moc_ap_dung,
       c.phien_ban_id, c.rule_version, c.legal_knowledge_version, c.tenant_id, c.created_by,
       c.review_mode, c.document_set_complete, c.declared_facts, c.verified_transitions,
       coalesce(h.ten_tai_lieu, c.hop_dong_id) AS ten_tai_lieu,
       t.tep_id, t.url_nguon, t.object_uri, t.mime_type, t.sha256,
       r.run_id AS latest_run_id, r.status AS latest_run_status, r.created_at AS latest_run_at,
       rep.bao_cao_id AS latest_report_id,
       rep.report_json ->> 'report_status' AS latest_report_status,
       coalesce(rr.status, 'NONE') AS review_request_status,
       COALESCE(
           rep.report_json -> 'report_json' -> 'overall_summary' -> 'requirement_display_statuses',
           rep.report_json -> 'report_json' -> 'overall_summary' -> 'requirement_statuses')
           AS requirement_statuses
FROM runtime.ca_danh_gia c
JOIN runtime.hop_dong h ON h.hop_dong_id = c.hop_dong_id
JOIN runtime.tep_nguon t ON t.tep_id = h.tep_nguon_id
LEFT JOIN runtime.contract_uploads u ON u.hop_dong_id = c.hop_dong_id
LEFT JOIN LATERAL (
    SELECT run_id, status, created_at FROM runtime.workflow_runs w
    WHERE w.ca_id = c.ca_id ORDER BY w.created_at DESC, w.run_id DESC LIMIT 1
) r ON TRUE
LEFT JOIN LATERAL (
    SELECT bao_cao_id, report_json FROM runtime.report_versions v
    WHERE v.ca_id = c.ca_id AND v.run_id = r.run_id ORDER BY v.version_no DESC LIMIT 1
) rep ON TRUE
LEFT JOIN LATERAL (
    SELECT status FROM runtime.review_requests q
    WHERE q.ca_id = c.ca_id ORDER BY q.created_at DESC, q.request_id DESC LIMIT 1
) rr ON TRUE
"""


@dataclass(frozen=True)
class Viewer:
    """Who reads, for privacy by default (AUTH_MODE=on only).

    Clients (no reviewer/publisher role) see only cases they created. Lawyers see office
    cases (created by office accounts or seeded without a known client) and client cases
    only once the client shared them with a review request.
    """

    actor_id: str
    lawyer: bool


# A client account: a known user without any lawyer role.
_CLIENT_ACCOUNT = """EXISTS (SELECT 1 FROM runtime.app_users au WHERE au.user_id = {who}
    AND NOT (au.roles && ARRAY['reviewer', 'publisher']::TEXT[]))"""


def case_visibility(viewer: Viewer, alias: str = "c") -> str:
    """SQL condition on a runtime.ca_danh_gia alias; uses the %(viewer)s parameter."""
    if not viewer.lawyer:
        return f"{alias}.created_by = %(viewer)s"
    created_by = f"{alias}.created_by"
    return (
        f"({created_by} IS NULL OR {created_by} = %(viewer)s"
        f" OR NOT {_CLIENT_ACCOUNT.format(who=created_by)}"
        " OR EXISTS (SELECT 1 FROM runtime.review_requests vr"
        f" WHERE vr.ca_id = {alias}.ca_id AND vr.tenant_id = {alias}.tenant_id))"
    )


def contract_visibility(viewer: Viewer) -> str:
    """Condition on runtime.hop_dong h / contract_uploads u (tenant scoping is separate)."""
    shared_case = (
        "EXISTS (SELECT 1 FROM runtime.ca_danh_gia vc WHERE vc.hop_dong_id = h.hop_dong_id"
        f" AND vc.tenant_id = %(tenant)s AND {case_visibility(viewer, 'vc')})"
    )
    if not viewer.lawyer:
        return f"(u.uploaded_by = %(viewer)s OR {shared_case})"
    office_upload = f"(u.uploaded_by IS NULL OR NOT {_CLIENT_ACCOUNT.format(who='u.uploaded_by')})"
    return f"({office_upload} OR {shared_case})"


Sort = Literal["-recent", "ca_id", "-ngay_danh_gia", "ngay_danh_gia", "-latest_run"]
_ORDER = {
    # Latest activity: the newest of its last run and, for uploaded contracts, the upload.
    # ca_danh_gia has no creation time, so seeded cases that never ran come last.
    "-recent": "GREATEST(r.created_at, u.uploaded_at) DESC NULLS LAST, c.ca_id",
    "ca_id": "c.ca_id",
    "ngay_danh_gia": "c.ngay_danh_gia, c.ca_id",
    "-ngay_danh_gia": "c.ngay_danh_gia DESC, c.ca_id",
    "-latest_run": "r.created_at DESC NULLS LAST, c.ca_id",
}


@dataclass(frozen=True)
class CaseFilter:
    tenant_id: str | None = None
    q: str | None = None  # ca_id, contract ID or title, case-insensitive substring
    run_status: str | None = None  # QUEUED/RUNNING/COMPLETED/FAILED, or NONE (never run)
    requirement_status: str | None = None  # latest report has a requirement with this status
    date_from: date | None = None
    date_to: date | None = None
    sort: Sort = "-recent"
    viewer: Viewer | None = None


# What the reader must look at in a report, from stored rows only (nothing is re-assessed). One
# point is one requirement: not met, or carrying a compliance risk through one of its criteria.
# Risks without a known criterion and citation risks count one each. The report page counts the
# same way (frontend/src/features/reports/attention.ts), after the lawyer's edits of a published
# report are applied (modules/reports/reviewed.py); keep them in step.
_ATTENTION_QUERY = """
WITH report AS MATERIALIZED (  -- unpack each stored report (about 2 MB) once
    SELECT v.bao_cao_id, v.report_json -> 'report_json' AS body,
           v.report_json #> '{report_json,audit,review,effective}' AS edits
    FROM runtime.report_versions v WHERE v.bao_cao_id = ANY(%(ids)s)
), part AS MATERIALIZED (
    SELECT bao_cao_id, edits,
           jsonb_path_query_array(body, '$.compliance.requirement_results[*]
               ? (@.status == "NON_COMPLIANT" || @.status == "PARTIAL").yeu_cau_ca_id') AS unmet,
           CASE WHEN edits ? 'ket_qua_tuan_thu'
                THEN body #> '{compliance,requirement_results}' ELSE '[]'::jsonb END AS results,
           body #> '{risks,compliance}' AS risks,
           (SELECT count(*) FROM jsonb_array_elements(body #> '{risks,citation}') AS k(row)
            WHERE coalesce(edits #>> ARRAY['phat_hien_vien_dan',
                                           k.row #>> '{source,citation_finding_id}', 'status'],
                           'INVALID') IN ('INVALID', 'STALE')) AS citation_risks,
           CASE WHEN jsonb_array_length(body #> '{risks,compliance}') > 0
                THEN body #> '{compliance,criterion_results}' ELSE '[]'::jsonb END AS criteria
    FROM report
), concluded AS (  -- requirements whose status a lawyer set
    SELECT p.bao_cao_id, r.row ->> 'yeu_cau_ca_id' AS requirement,
           p.edits #>> ARRAY['ket_qua_tuan_thu', r.row ->> 'tuan_thu_id', 'status']
               IN ('NON_COMPLIANT', 'PARTIAL') AS unmet
    FROM part p CROSS JOIN LATERAL jsonb_array_elements(p.results) AS r(row)
    WHERE p.edits #>> ARRAY['ket_qua_tuan_thu', r.row ->> 'tuan_thu_id', 'status'] IS NOT NULL
), risk AS (
    SELECT p.bao_cao_id, c.row ->> 'yeu_cau_ca_id' AS requirement
    FROM part p
    CROSS JOIN LATERAL jsonb_array_elements(p.risks) AS k(row)
    LEFT JOIN LATERAL jsonb_array_elements(p.criteria) AS c(row)
        ON c.row ->> 'ket_qua_id' = k.row #>> '{source,ket_qua_tieu_chi_id}'
    WHERE coalesce(p.edits #>> ARRAY['ket_qua_tieu_chi',
                                     k.row #>> '{source,ket_qua_tieu_chi_id}', 'finding'],
                   'VIOLATED') IN ('VIOLATED', 'MISSING')
)
SELECT p.bao_cao_id,
       (SELECT count(*) FROM (
            SELECT jsonb_array_elements_text(p.unmet) AS requirement
            UNION
            SELECT requirement FROM risk r
            WHERE r.bao_cao_id = p.bao_cao_id AND requirement IS NOT NULL
            UNION
            SELECT requirement FROM concluded d WHERE d.bao_cao_id = p.bao_cao_id AND d.unmet
        ) points
        WHERE NOT EXISTS (SELECT 1 FROM concluded d
                          WHERE d.bao_cao_id = p.bao_cao_id AND NOT d.unmet
                            AND d.requirement = points.requirement))
       + (SELECT count(*) FROM risk r
          WHERE r.bao_cao_id = p.bao_cao_id AND requirement IS NULL)
       + p.citation_risks AS attention_count
FROM part p
"""


@dataclass(frozen=True)
class CaseRow:
    case: AssessmentCase
    ten_tai_lieu: str
    latest_run_id: str | None
    latest_run_status: str | None
    latest_report_id: str | None
    requirement_status_counts: dict[str, int]
    latest_report_status: str | None = None
    review_request_status: str = "NONE"


def _case(row) -> CaseRow:
    return CaseRow(
        case=AssessmentCase(
            ca_id=row["ca_id"],
            hop_dong_id=row["hop_dong_id"],
            source=SourceDocument(
                tep_id=row["tep_id"],
                url_nguon=row["url_nguon"],
                object_uri=row["object_uri"],
                mime_type=row["mime_type"],
                sha256=row["sha256"],
            ),
            assessment_context=AssessmentTiming(
                ngay_danh_gia=row["ngay_danh_gia"].date(),
                moc_ap_dung=row["moc_ap_dung"],
                loai_moc_ap_dung=row["loai_moc_ap_dung"],
                review_mode=row["review_mode"],
                document_set_complete=row["document_set_complete"],
                declared_facts=row["declared_facts"],
                verified_transitions=row.get("verified_transitions") or {},
            ),
            deployment=DeploymentPin(
                phien_ban_id=row["phien_ban_id"],
                rule_version=row["rule_version"],
                legal_knowledge_version=row["legal_knowledge_version"],
            ),
            tenant_id=row["tenant_id"],
            created_by=row["created_by"],
        ),
        ten_tai_lieu=row["ten_tai_lieu"],
        latest_run_id=row["latest_run_id"],
        latest_run_status=row["latest_run_status"],
        latest_report_id=row["latest_report_id"],
        requirement_status_counts=dict(Counter(row["requirement_statuses"] or [])),
        latest_report_status=row["latest_report_status"],
        review_request_status=row["review_request_status"],
    )


def _where(f: CaseFilter) -> tuple[str, dict]:
    clauses, params = [], {}
    if f.tenant_id is not None:
        clauses.append("c.tenant_id = %(tenant)s")
        params["tenant"] = f.tenant_id
    if f.viewer is not None:
        clauses.append(case_visibility(f.viewer))
        params["viewer"] = f.viewer.actor_id
    if f.q:
        clauses.append(
            "(c.ca_id ILIKE %(q)s OR c.hop_dong_id ILIKE %(q)s OR h.ten_tai_lieu ILIKE %(q)s)"
        )
        params["q"] = "%" + f.q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    if f.run_status == "NONE":
        clauses.append("r.run_id IS NULL")
    elif f.run_status:
        clauses.append("r.status = %(run_status)s")
        params["run_status"] = f.run_status
    if f.requirement_status:
        clauses.append(
            "COALESCE(rep.report_json -> 'report_json' -> 'overall_summary' "
            "-> 'requirement_display_statuses', rep.report_json -> 'report_json' "
            "-> 'overall_summary' -> 'requirement_statuses')"
            " ? %(requirement_status)s"
        )
        params["requirement_status"] = f.requirement_status
    if f.date_from:
        clauses.append("c.ngay_danh_gia >= %(date_from)s")
        params["date_from"] = f.date_from
    if f.date_to:
        clauses.append("c.ngay_danh_gia < %(date_to)s::date + 1")
        params["date_to"] = f.date_to
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", params


class CaseRepository:
    """Cases with a registered source file; cases without one cannot be assessed or shown."""

    def __init__(self, database_url: str):
        self.database_url = database_url

    def list(
        self, f: CaseFilter | None = None, *, offset: int, limit: int
    ) -> tuple[list[CaseRow], int]:
        f = f or CaseFilter()
        where, params = _where(f)
        params.update(limit=limit, offset=offset)
        with connect_postgres(self.database_url) as connection:
            total = connection.execute(
                "SELECT count(*) AS n FROM (" + _CASE_QUERY + where + ") x", params
            ).fetchone()["n"]
            rows = connection.execute(
                _CASE_QUERY + where + f" ORDER BY {_ORDER[f.sort]}"
                " LIMIT %(limit)s OFFSET %(offset)s",
                params,
            ).fetchall()
        return [_case(row) for row in rows], total

    def attention_counts(self, report_ids: Sequence[str]) -> dict[str, int]:
        """Points to review per report, for reports the caller already got from ``list``."""
        if not report_ids:
            return {}
        with connect_postgres(self.database_url) as connection:
            rows = connection.execute(_ATTENTION_QUERY, {"ids": [*report_ids]}).fetchall()
        return {row["bao_cao_id"]: int(row["attention_count"]) for row in rows}

    def get(
        self, ca_id: str, tenant_id: str | None = None, viewer: Viewer | None = None
    ) -> CaseRow | None:
        query = _CASE_QUERY + " WHERE c.ca_id = %(ca_id)s"
        if tenant_id is not None:
            query += " AND c.tenant_id = %(tenant)s"
        if viewer is not None:
            query += " AND " + case_visibility(viewer)
        params = {"ca_id": ca_id, "tenant": tenant_id, "viewer": viewer and viewer.actor_id}
        with connect_postgres(self.database_url) as connection:
            row = connection.execute(query, params).fetchone()
        return _case(row) if row else None

    def tenant_of(self, ca_id: str) -> str | None:
        """Owning tenant of a case row (None if absent or created without a tenant)."""
        with connect_postgres(self.database_url) as connection:
            row = connection.execute(
                "SELECT tenant_id FROM runtime.ca_danh_gia WHERE ca_id=%s", (ca_id,)
            ).fetchone()
        return row["tenant_id"] if row else None

    def create(
        self,
        hop_dong_id: str,
        timing: AssessmentTiming,
        deployment: DeploymentPin,
        actor: Actor,
    ) -> CaseRow:
        """A new case pins deployment/knowledge versions; an unknown relevant date stays null."""
        ca_id = f"CA_UP_{uuid.uuid4().hex[:12].upper()}"
        with connect_postgres(self.database_url) as connection:
            connection.execute(
                """INSERT INTO runtime.ca_danh_gia
                   (ca_id, hop_dong_id, ngay_danh_gia, moc_ap_dung, loai_moc_ap_dung,
                    phien_ban_id, rule_version, legal_knowledge_version, tenant_id, created_by,
                    review_mode, document_set_complete, declared_facts, trang_thai, loai_du_lieu)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                           'CREATED', 'USER_UPLOAD')""",
                (
                    ca_id,
                    hop_dong_id,
                    timing.ngay_danh_gia,
                    timing.moc_ap_dung,
                    timing.loai_moc_ap_dung,
                    deployment.phien_ban_id,
                    deployment.rule_version,
                    deployment.legal_knowledge_version,
                    actor.tenant_id,
                    actor.actor_id,
                    timing.review_mode,
                    timing.document_set_complete,
                    Jsonb(timing.declared_facts.model_dump(mode="json", exclude_none=True)),
                ),
            )
        row = self.get(ca_id)
        assert row is not None
        return row

    def update_triage(
        self,
        ca_id: str,
        *,
        declared_facts: DeclaredFacts,
        review_mode: str | None,
        verified_transitions: dict[str, VerifiedTransitionFact],
    ) -> CaseRow:
        """Persist lawyer triage context (declared facts, review mode, verified transitions)."""
        transitions_json = {
            k: v.model_dump(mode="json") for k, v in verified_transitions.items()
        }
        with connect_postgres(self.database_url) as connection:
            if review_mode is not None:
                connection.execute(
                    """UPDATE runtime.ca_danh_gia
                       SET declared_facts = %s,
                           verified_transitions = %s,
                           review_mode = %s
                       WHERE ca_id = %s""",
                    (
                        Jsonb(declared_facts.model_dump(mode="json", exclude_none=True)),
                        Jsonb(transitions_json),
                        review_mode,
                        ca_id,
                    ),
                )
            else:
                connection.execute(
                    """UPDATE runtime.ca_danh_gia
                       SET declared_facts = %s,
                           verified_transitions = %s
                       WHERE ca_id = %s""",
                    (
                        Jsonb(declared_facts.model_dump(mode="json", exclude_none=True)),
                        Jsonb(transitions_json),
                        ca_id,
                    ),
                )
        row = self.get(ca_id)
        assert row is not None
        return row


class DeploymentCatalog:
    """Chooses the deployment pins for new cases: an allowed release plus its rule/knowledge
    versions (explicit settings first, else the versions existing cases of that release use)."""

    def __init__(
        self,
        database_url: str,
        *,
        rule_version: str | None = None,
        legal_knowledge_version: str | None = None,
    ):
        self.database_url = database_url
        self.rule_version = rule_version
        self.legal_knowledge_version = legal_knowledge_version

    def resolve(self, phien_ban_id: str | None) -> DeploymentPin:
        with connect_postgres(self.database_url) as connection:
            release = connection.execute(
                """SELECT phien_ban_id FROM knowledge.phien_ban_trien_khai
                   WHERE %(id)s::text IS NULL OR phien_ban_id = %(id)s
                   ORDER BY ngay_tao DESC NULLS LAST, phien_ban_id DESC LIMIT 1""",
                {"id": phien_ban_id},
            ).fetchone()
            if release is None:
                raise LookupError(f"Unknown deployment release {phien_ban_id!r}")
            used = connection.execute(
                """SELECT rule_version, legal_knowledge_version, count(*) AS n
                   FROM runtime.ca_danh_gia WHERE phien_ban_id = %s
                   AND rule_version IS NOT NULL AND legal_knowledge_version IS NOT NULL
                   GROUP BY 1, 2 ORDER BY n DESC LIMIT 1""",
                (release["phien_ban_id"],),
            ).fetchone()
        rule = self.rule_version or (used and used["rule_version"])
        legal = self.legal_knowledge_version or (used and used["legal_knowledge_version"])
        if not rule or not legal:
            raise LookupError(
                "No rule/knowledge version for this release; set DEPLOYMENT_RULE_VERSION and "
                "DEPLOYMENT_LEGAL_KNOWLEDGE_VERSION"
            )
        return DeploymentPin(
            phien_ban_id=release["phien_ban_id"], rule_version=rule, legal_knowledge_version=legal
        )
