"""Citation validity at the relevant date; the current status is reported separately."""

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal

TemporalStatus = Literal["IN_FORCE", "STALE", "NOT_YET_IN_FORCE", "UNKNOWN"]
# Relations that end the target document as a whole. Partial amendments
# (SUA_DOI_MOT_PHAN, SUA_DOI_NGAY_HIEU_LUC) never make the target stale.
_ENDING_RELATIONS = {"THAY_THE", "THAY_DANH_MUC_THEO_ND146"}
_PARTIAL_AMENDMENT_RELATIONS = {"SUA_DOI_MOT_PHAN", "BAI_BO_MOT_PHAN", "SUA_DOI_BO_SUNG"}
_REPEAL_KEYWORD_RE = re.compile(r"\bbãi\s+bỏ\b", re.I)
_ARTICLE_RANGE_RE = re.compile(r"\bĐiều\s+(\d+)\s*(?:[-–]|đến)\s*(?:Điều\s+)?(\d+)\b", re.I)
_ARTICLE_LIST_RE = re.compile(
    r"\bĐiều\s+\d+[a-z]?(?:(?:\s*,\s*|\s+và\s+)(?:Điều\s+)?\d+[a-z]?)*", re.I
)
_ARTICLE_TOKEN_RE = re.compile(r"\b(\d+[a-z]?)\b", re.I)


@dataclass
class TemporalResult:
    status: TemporalStatus
    reason_code: str
    detail: str
    replacement_van_ban_id: str | None = None
    amendment_warnings: list[dict[str, Any]] = field(default_factory=list)


def as_date(value: Any) -> date | None:
    if value is None or isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def _normalize_article(value: str | None) -> str | None:
    if not value:
        return None
    cleaned = re.sub(r"^\s*điều\s+", "", str(value).strip(), flags=re.I)
    m = _ARTICLE_TOKEN_RE.search(cleaned)
    return m.group(1).lower() if m else None


def _extract_articles_from_segment(segment: str) -> set[str]:
    found: set[str] = set()
    for m in _ARTICLE_RANGE_RE.finditer(segment):
        start_num, end_num = int(m.group(1)), int(m.group(2))
        if 0 <= end_num - start_num <= 50:
            found.update(str(n) for n in range(start_num, end_num + 1))
    for m in _ARTICLE_LIST_RE.finditer(segment):
        for tok in _ARTICLE_TOKEN_RE.findall(m.group(0)):
            found.add(tok.lower())
    return found


def find_partial_amendment_warnings(
    document: dict[str, Any],
    relations: list[dict[str, Any]],
    relevant_date: date | None,
    cited_article: str | None = None,
) -> list[dict[str, Any]]:
    """Detect active partial-amendment or article-level repeal advisories on IN_FORCE docs."""
    if relevant_date is None:
        return []
    cited = _normalize_article(cited_article)
    doc_id = document["van_ban_id"]
    warnings: list[dict[str, Any]] = []
    relevant_rels = sorted(
        (
            r
            for r in relations
            if r.get("van_ban_dich_id") == doc_id
            and r.get("loai_quan_he") in _PARTIAL_AMENDMENT_RELATIONS
            and as_date(r.get("moc_hieu_luc")) is not None
            and as_date(r.get("moc_hieu_luc")) <= relevant_date
        ),
        key=lambda r: (str(r.get("moc_hieu_luc")), str(r.get("van_ban_nguon_id") or "")),
    )
    for rel in relevant_rels:
        scope_text = str(rel.get("pham_vi") or "").strip()
        amended_articles: set[str] = set()
        repealed_articles: set[str] = set()
        for seg in re.split(r"[.;\n]+", scope_text):
            if not seg.strip():
                continue
            seg_articles = _extract_articles_from_segment(seg)
            if not seg_articles:
                continue
            if rel.get("loai_quan_he") == "BAI_BO_MOT_PHAN" or _REPEAL_KEYWORD_RE.search(seg):
                repealed_articles.update(seg_articles)
            else:
                amended_articles.update(seg_articles)
        all_mentioned = amended_articles | repealed_articles
        warning_code: str | None = None
        matched_article: str | None = None
        if all_mentioned:
            if cited is not None:
                if cited in repealed_articles:
                    warning_code = "REPEALED_ARTICLE"
                    matched_article = cited
                elif cited in amended_articles:
                    warning_code = "AMENDED_ARTICLE"
                    matched_article = cited
            else:
                warning_code = (
                    "REPEALED_ARTICLE"
                    if rel.get("loai_quan_he") == "BAI_BO_MOT_PHAN" and not amended_articles
                    else "PARTIALLY_AMENDED_DOCUMENT"
                )
        else:
            warning_code = (
                "REPEALED_ARTICLE"
                if rel.get("loai_quan_he") == "BAI_BO_MOT_PHAN"
                else "PARTIALLY_AMENDED_DOCUMENT"
            )
            matched_article = cited
        if warning_code is not None:
            eff = as_date(rel.get("moc_hieu_luc"))
            warnings.append(
                {
                    "warning_code": warning_code,
                    "amending_van_ban_id": rel.get("van_ban_nguon_id"),
                    "relation_type": rel.get("loai_quan_he"),
                    "effective_date": eff.isoformat() if eff else None,
                    "matched_article": matched_article,
                    "scope": scope_text or None,
                    "review_required": True,
                }
            )
    return warnings


def validate_temporal(
    document: dict[str, Any],
    relations: list[dict[str, Any]],
    relevant_date: date | None,
    *,
    cited_article: str | None = None,
) -> TemporalResult:
    """Valid on the signing date stays VALID even if replaced later (historical review)."""
    if relevant_date is None:
        return TemporalResult("UNKNOWN", "RELEVANT_DATE_UNKNOWN", "contract signing date unknown")
    start = as_date(document.get("hieu_luc_tu"))
    end = as_date(document.get("hieu_luc_den"))
    if start is None:
        return TemporalResult("UNKNOWN", "EFFECTIVE_DATE_UNKNOWN", "catalog has no effective date")
    if relevant_date < start:
        return TemporalResult(
            "NOT_YET_IN_FORCE",
            "NOT_YET_IN_FORCE_AT_DATE",
            f"in force from {start}, after the relevant date {relevant_date}",
        )
    replaced = sorted(
        (
            (as_date(r.get("moc_hieu_luc")), r["van_ban_nguon_id"])
            for r in relations
            if r.get("van_ban_dich_id") == document["van_ban_id"]
            and r.get("loai_quan_he") in _ENDING_RELATIONS
            and as_date(r.get("moc_hieu_luc")) is not None
            and as_date(r.get("moc_hieu_luc")) <= relevant_date
        ),
        key=lambda item: item[0],
    )
    if replaced:
        when, by = replaced[0]
        return TemporalResult("STALE", "REPLACED_BEFORE_DATE", f"replaced by {by} on {when}", by)
    if end is not None and end <= relevant_date:
        return TemporalResult(
            "STALE",
            "EXPIRED_BEFORE_DATE",
            f"no longer in force from {end}",
            document.get("van_ban_thay_the_id"),
        )
    warnings = find_partial_amendment_warnings(
        document, relations, relevant_date, cited_article=cited_article
    )
    return TemporalResult(
        "IN_FORCE",
        "IN_FORCE_AT_DATE",
        f"in force on {relevant_date} (from {start})",
        amendment_warnings=warnings,
    )
