"""A published report as its readers should see it: the lawyer's edits in place of machine values.

The stored report keeps the machine result and, apart from it, the edits (audit.review). This
builds a display copy with the edits applied; nothing is stored or scored again. A result the
lawyer overturned takes its machine risks with it. The web does the same
(frontend/src/features/reports/reviewed.ts) and the case list counts the same way
(modules/assessments/cases.py); keep the three in step.
"""

from collections.abc import Iterable
from typing import Any

from pydantic import BaseModel

UNMET = ("NON_COMPLIANT", "PARTIAL")
FAILED = ("VIOLATED", "MISSING")
BAD_CITATION = ("INVALID", "STALE")


def edits_of(content: Any) -> dict[str, dict[str, dict[str, Any]]]:
    return (content.audit.get("review") or {}).get("effective") or {}


def _apply(rows: Iterable[BaseModel], key: str, edits: dict[str, dict[str, Any]]) -> list[Any]:
    return [
        row.model_copy(update=edits[getattr(row, key)]) if getattr(row, key) in edits else row
        for row in rows
    ]


def _concluded(row: Any, edits: dict[str, dict[str, Any]]) -> Any:
    """A requirement whose status a lawyer set is no longer "not applicable" or "out of scope"."""
    if "status" not in edits.get(row.tuan_thu_id, {}):
        return row
    snapshot = {
        k: v for k, v in row.requirement_snapshot_json.items() if k != "assessment_disposition"
    }
    return row.model_copy(update={"requirement_snapshot_json": snapshot})


def _overturned(edits: dict[str, dict[str, Any]], field: str, bad: tuple[str, ...]) -> set[str]:
    return {key for key, values in edits.items() if field in values and values[field] not in bad}


def reviewed_content(content: Any) -> Any:
    edits = edits_of(content)
    if not edits:
        return content
    of = {
        kind: edits.get(kind, {})
        for kind in (
            "ket_qua_tuan_thu",
            "ket_qua_tieu_chi",
            "phat_hien_vien_dan",
            "ket_qua_rui_ro",
            "khuyen_nghi_danh_gia",
        )
    }
    results = content.compliance.requirement_results
    settled_ids = _overturned(of["ket_qua_tuan_thu"], "status", UNMET)
    settled = {r.yeu_cau_ca_id for r in results if r.tuan_thu_id in settled_ids}
    dropped = _overturned(of["ket_qua_tieu_chi"], "finding", FAILED) | {
        c.ket_qua_id for c in content.compliance.criterion_results if c.yeu_cau_ca_id in settled
    }
    citations = _overturned(of["phat_hien_vien_dan"], "status", BAD_CITATION)
    risks = content.risks
    return content.model_copy(
        update={
            "compliance": content.compliance.model_copy(
                update={
                    "requirement_results": [
                        _concluded(row, of["ket_qua_tuan_thu"])
                        for row in _apply(results, "tuan_thu_id", of["ket_qua_tuan_thu"])
                    ],
                    "criterion_results": _apply(
                        content.compliance.criterion_results, "ket_qua_id", of["ket_qua_tieu_chi"]
                    ),
                }
            ),
            "citation_validation": content.citation_validation.model_copy(
                update={
                    "findings": _apply(
                        content.citation_validation.findings,
                        "finding_id",
                        of["phat_hien_vien_dan"],
                    )
                }
            ),
            "risks": risks.model_copy(
                update={
                    "compliance": [
                        r
                        for r in _apply(risks.compliance, "ket_qua_rui_ro_id", of["ket_qua_rui_ro"])
                        if r.source.ket_qua_tieu_chi_id not in dropped
                    ],
                    "citation": [
                        r
                        for r in _apply(risks.citation, "ket_qua_rui_ro_id", of["ket_qua_rui_ro"])
                        if r.source.citation_finding_id not in citations
                    ],
                }
            ),
            "recommendations": _apply(
                content.recommendations, "khuyen_nghi_ca_id", of["khuyen_nghi_danh_gia"]
            ),
        }
    )
