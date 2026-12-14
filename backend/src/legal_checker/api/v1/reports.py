"""Read and export exact report versions. Export never changes the stored report."""

import hashlib
from datetime import datetime, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Response

from legal_checker.api.auth import ActorDependency, ServicesDependency
from legal_checker.api.dependencies import Services, knowledge_snapshot
from legal_checker.api.errors import ApiProblem
from legal_checker.api.v1.cases import accessible_case, report_record
from legal_checker.api.v1.schemas import (
    LegalBasisList,
    LegalSourceDetail,
    ReportRecord,
    RequirementNameList,
)
from legal_checker.core.security import Actor
from legal_checker.modules.reports.exporter import (
    LAYOUT,
    MEDIA_TYPES,
    ExportUnavailable,
    export_report,
    verification_stamp,
)
from legal_checker.modules.reports.legal_basis import (
    legal_basis_for,
    legal_source_for,
    report_names,
    requirement_names_for,
)
from legal_checker.modules.reports.repository import report_digest
from legal_checker.modules.reports.summary import Cover
from legal_checker.shared.storage.s3 import LocalReportExportStorage

router = APIRouter(prefix="/api/v1")


def _stored(services: Services, actor: Actor, bao_cao_id: str):
    stored = services.reports.get(bao_cao_id)
    if stored is None:
        raise ApiProblem("NOT_FOUND", f"Report {bao_cao_id} not found")
    accessible_case(services, actor, stored.report.ca_id)  # other tenants get the same 404
    return stored


@router.get("/reports/{bao_cao_id}", response_model=ReportRecord, tags=["reports"])
def get_report(bao_cao_id: str, services: ServicesDependency, actor: ActorDependency):
    return report_record(_stored(services, actor, bao_cao_id))


def _pinned_knowledge(services: Services, report):
    pinned = report.report_json.audit.get("context", {}).get("knowledge_snapshot_sha256")
    if not pinned:
        raise ApiProblem("CONFLICT", "Report has no pinned knowledge snapshot")
    try:
        return pinned, knowledge_snapshot(services, pinned)
    except ValueError as error:  # snapshot no longer in this DB
        raise ApiProblem("CONFLICT", str(error)) from error


@router.get("/reports/{bao_cao_id}/legal-basis", response_model=LegalBasisList, tags=["reports"])
def get_legal_basis(bao_cao_id: str, services: ServicesDependency, actor: ActorDependency):
    report = _stored(services, actor, bao_cao_id).report
    pinned, knowledge = _pinned_knowledge(services, report)
    return LegalBasisList(
        knowledge_snapshot_sha256=pinned, items=legal_basis_for(report, knowledge)
    )


@router.get(
    "/reports/{bao_cao_id}/legal-basis/{legal_id}",
    response_model=LegalSourceDetail,
    tags=["reports"],
)
def get_legal_source(
    bao_cao_id: str, legal_id: str, services: ServicesDependency, actor: ActorDependency
):
    report = _stored(services, actor, bao_cao_id).report
    _, knowledge = _pinned_knowledge(services, report)
    source = legal_source_for(report, knowledge, legal_id)
    if source is None:
        raise ApiProblem("NOT_FOUND", f"Legal source {legal_id} not found")
    return source


@router.get(
    "/reports/{bao_cao_id}/requirements", response_model=RequirementNameList, tags=["reports"]
)
def get_requirement_names(bao_cao_id: str, services: ServicesDependency, actor: ActorDependency):
    report = _stored(services, actor, bao_cao_id).report
    pinned, knowledge = _pinned_knowledge(services, report)
    return RequirementNameList(
        knowledge_snapshot_sha256=pinned, items=requirement_names_for(report, knowledge)
    )


def _cover(services: Services, actor: Actor, report) -> Cover:
    """The contract's file name and, for the report a lawyer released, their note to the client."""
    case = accessible_case(services, actor, report.ca_id)
    request = (
        services.review_requests.latest_for_case(report.ca_id) if services.review_requests else None
    )
    released = request is not None and request.published_bao_cao_id == report.bao_cao_id
    return Cover(
        document_name=case.ten_tai_lieu,
        lawyer_note=request.lawyer_summary_note if released else None,
    )


@router.get(
    "/reports/{bao_cao_id}/export",
    response_class=Response,
    responses={200: {"content": {media: {} for media in MEDIA_TYPES.values()}}},
    tags=["reports"],
)
def export(
    bao_cao_id: str,
    services: ServicesDependency,
    actor: ActorDependency,
    format: Annotated[Literal["pdf", "docx", "json"], Query()] = "pdf",
    detail: Annotated[Literal["full", "summary"], Query()] = "full",
):
    stored = _stored(services, actor, bao_cao_id)
    digest = report_digest(stored.report)
    short = detail == "summary" and format != "json"  # JSON is always the exact stored report
    suffix = "-rut-gon" if short else ""
    cover = _cover(services, actor, stored.report) if short else None
    export_store = services.report_exports or LocalReportExportStorage(
        services.settings.report_export_dir
    )
    revision = stored.review_revision if format == "json" else f"{stored.review_revision}-l{LAYOUT}"
    if cover:  # the file name and the lawyer's note can change without a new revision
        revision += f"{suffix}-{hashlib.sha256(repr(cover).encode()).hexdigest()[:12]}"
    cached = export_store.get(bao_cao_id, revision, format)
    cache_status = "HIT"
    if cached is None:
        cache_status = "MISS"
        stamp = verification_stamp(
            stored.report,
            run_id=stored.run_id,
            review_revision=stored.review_revision,
            report_sha256=digest,
            exported_at=datetime.now(timezone.utc).isoformat(),
            exported_by=actor.actor_id,
        )
        try:
            _, knowledge = _pinned_knowledge(services, stored.report)
            names = report_names(stored.report, knowledge)
        except ApiProblem:  # no such snapshot now: the file falls back to stored text and codes
            names = None
            revision += "-codes"  # never served as the cached file once the names are back
        try:
            content = export_report(stored.report, format, stamp, names, summary=cover)
        except ExportUnavailable as error:
            raise ApiProblem("INTERNAL_ERROR", str(error)) from error
        uri = export_store.put(bao_cao_id, revision, format, content, MEDIA_TYPES[format])
        services.reports.record_export(
            bao_cao_id, f"{format}{suffix}", uri, hashlib.sha256(content).hexdigest()
        )
    else:
        content = cached
    filename = f"{bao_cao_id}_{stored.report.phien_ban_bao_cao}{suffix}.{format}"
    return Response(
        content,
        media_type=MEDIA_TYPES[format],
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Report-SHA256": digest,
            "X-Export-Cache": cache_status,
        },
    )
