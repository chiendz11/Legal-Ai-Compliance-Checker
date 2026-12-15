"""Describe the legal-basis IDs a report cites, from the knowledge snapshot it pinned.

Reports store IDs only (legal documents, articles, requirement versions). Display names,
numbers, effective ranges and verification flags are read from the exact snapshot recorded
in audit.context, never from whatever knowledge is current.
"""

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from legal_checker.modules.citation_validation.temporal_validator import validate_temporal
from legal_checker.modules.legal_knowledge.models import KnowledgeSnapshot
from legal_checker.modules.reports.official_text import official_text
from legal_checker.shared.contracts.report import FinalReport

# vbpl.vn moved to a new site: the old document pages (".../Pages/vbpq-thuoctinh.aspx?ItemID=N"
# and "vbpq-toanvan.aspx") now land on the home page, while "/van-ban/chi-tiet/van-ban--N"
# opens the same document by the same ItemID (checked for every document in the catalogue).
# "Related documents" pages point at another document, so they are left for the data owner.
_OLD_VBPL = re.compile(
    r"^https?://(?:www\.)?vbpl\.vn/.+/Pages/vbpq-(?:thuoctinh|toanvan)\.aspx\?(?:.*&)?ItemID=(\d+)",
    re.IGNORECASE,
)


# Newer catalogues split one rule by the law it comes from and mark it with an internal code.
_SOURCE_LAWS = {
    "KDBDS": "theo Luật Kinh doanh bất động sản",
    "NHAO": "theo Luật Nhà ở",
}


def plain_title(text: str | None) -> str | None:
    """A catalogue name without its internal marks; None when it is only a code."""
    if not text or re.fullmatch(r"[A-Z0-9_]+", text):
        return None
    text = re.sub(
        r"\.?\s*\[nguồn (\w+)\]$",
        lambda m: f" ({_SOURCE_LAWS[m[1]]})" if m[1] in _SOURCE_LAWS else "",
        text,
    )
    text = re.sub(r"^NOXH:", "Nhà ở xã hội:", text)
    return re.sub(r"\bNOXH\b", "nhà ở xã hội", text)


def live_source_url(url: str | None) -> str | None:
    """The stored source link, rewritten when it uses vbpl.vn's retired address format."""
    if not url:
        return url
    match = _OLD_VBPL.match(url)
    return f"https://vbpl.vn/van-ban/chi-tiet/van-ban--{match.group(1)}" if match else url


def cited_ids(report: FinalReport) -> list[str]:
    content = report.report_json
    ids: set[str] = set()
    for criterion in content.compliance.criterion_results:
        ids.update(criterion.legal_basis_ids)
    for item in content.compliance.legal_basis:
        if isinstance(item.get("id"), str):
            ids.add(item["id"])
    for risk in (*content.risks.compliance, *content.risks.citation, *content.risks.verification):
        ids.update(risk.legal_basis_ids)
    for recommendation in content.recommendations:
        ids.update(recommendation.legal_basis_ids)
    for requirement in content.applicable_legal_scope:
        if requirement.requirement_version_id:
            ids.add(requirement.requirement_version_id)
    # Each requirement result names its source document and article; screens show them as the
    # requirement's legal basis, so they need display names too ("version" in reference runs,
    # "requirement_version" in module runs).
    for result in content.compliance.requirement_results:
        snapshot = result.requirement_snapshot_json or {}
        version = snapshot.get("version") or snapshot.get("requirement_version") or {}
        if isinstance(version, dict):
            ids.update(
                v for v in (version.get("source_van_ban_id"), version.get("dieu_khoan_id")) if v
            )
    for finding in content.citation_validation.findings:
        ids.update(i for i in (finding.normalized_van_ban_id, finding.replacement_van_ban_id) if i)
    return sorted(ids)


@dataclass
class ReportNames:
    """Readable names for the codes a report stores, from its pinned knowledge snapshot."""

    requirements: dict[str, str] = field(default_factory=dict)
    legal: dict[str, dict[str, Any]] = field(default_factory=dict)  # id -> describe() row

    def laws(self, ids: list[str]) -> list[str]:
        """Each law once: the article when one is named, else the document (as on the web).

        A source still awaiting review is marked; an ID the snapshot lacks stays visible.
        """
        rows = [(i, self.legal.get(i)) for i in dict.fromkeys(ids)]
        with_article = {_law_of(r) for _, r in rows if r and r["kind"] == "ARTICLE"}
        texts: dict[str, str] = {}
        pending: set[str | None] = set()
        for legal_id, row in rows:
            if row is None or row["kind"] == "UNKNOWN":
                texts.setdefault(legal_id, legal_id)
                continue
            law = _law_of(row)
            if re.search("CHUA|PENDING|UNVERIFIED", row.get("verification") or ""):
                pending.add(law or legal_id)
            if row["kind"] == "ARTICLE":
                texts[legal_id] = row.get("label") or row["title"]
            elif law not in with_article:
                texts.setdefault(law or legal_id, row.get("label") or row["title"])
        laws = {i: _law_of(r) if r else None for i, r in rows}
        return [
            text + (" (chưa duyệt)" if (laws.get(key) or key) in pending else "")
            for key, text in texts.items()
        ]


def _law_of(row: dict[str, Any]) -> str | None:
    return (row.get("document") or {}).get("so_hieu")


def report_names(report: FinalReport, knowledge: KnowledgeSnapshot) -> ReportNames:
    return ReportNames(
        requirements={
            r["requirement_id"]: r["title"] for r in requirement_names_for(report, knowledge)
        },
        legal={legal_id: describe(knowledge, legal_id) for legal_id in cited_ids(report)},
    )


_NUMBERED = re.compile(r"\d+/(?:(\d{4})/)?[\w-]+")
_KINDS = (
    ("NĐ-CP", "Nghị định"),
    ("/TT-", "Thông tư"),
    ("/QĐ-", "Quyết định"),
    ("VBHN", "Văn bản hợp nhất"),
)


def reader_name(document: dict[str, Any] | None) -> str | None:
    """How a reader names a law: "Luật Nhà ở 2023", "Nghị định 96/2024/NĐ-CP".

    A bare number ("29/2023/QH15") says nothing to someone who is not a lawyer. An annex, or an
    entry that stands for several documents, keeps its own title.
    """
    if not document:
        return None
    number = (document.get("so_hieu") or "").strip()
    title = (document.get("ten_van_ban") or "").strip()
    numbered = _NUMBERED.fullmatch(number)
    if not numbered:
        return title or number or None
    if title.startswith(("Luật", "Bộ luật")):
        return f"{title} {numbered[1]}" if numbered[1] else title
    if title.startswith("Nghị quyết"):
        return f"Nghị quyết {number}"
    kind = next((name for mark, name in _KINDS if mark in number), None)
    return f"{kind} {number}" if kind else title or number


def _label(row: dict[str, Any], source: dict[str, Any] | None) -> str:
    """The one line a law is cited by, on the web and in the files."""
    name = reader_name(source)
    if row["kind"] == "DOCUMENT":
        return name or row["title"]
    if row["kind"] == "REQUIREMENT_VERSION":
        return name or "Quy định trong kho tri thức"
    where = row["title"]
    if source and not _NUMBERED.fullmatch((source.get("so_hieu") or "").strip()):
        # An annex names itself in each of its articles ("Phụ lục I, Mẫu Ia, Điều 3").
        own = {part.strip() for part in re.split(r"\s+-\s+|,", source.get("so_hieu") or "")}
        where = ", ".join(p for p in where.split(", ") if p.strip() not in own) or where
    return ", ".join(part for part in (where, name) if part)


def _document(document: dict[str, Any] | None) -> dict[str, Any] | None:
    if not document:
        return None
    return {
        "van_ban_id": document["van_ban_id"],
        "so_hieu": document.get("so_hieu"),
        "ten_van_ban": document.get("ten_van_ban"),
    }


# Catalogue statuses that say an end date or later amendments were never confirmed.
_END_UNVERIFIED = "NGAY_HET_HIEU_LUC"
_AMENDMENTS_UNVERIFIED = ("CHUA_XAC_MINH", "CAN_KIEM_TRA", "REVIEW_REQUIRED")
_VALIDITY_STATES = {"IN_FORCE": "IN_FORCE", "STALE": "EXPIRED", "NOT_YET_IN_FORCE": "NOT_YET"}


def _iso_date(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None


def review_dates(report: FinalReport) -> list[tuple[str, date]]:
    """The two dates a reader cares about: the contract's own date and the assessment's."""
    content = report.report_json
    context = content.case.assessment_context
    signed = _iso_date(content.contract_profile.profile.ngay_giao_ket)
    if signed is None and context.loai_moc_ap_dung == "NGAY_GIAO_KET":
        signed = _iso_date(context.moc_ap_dung)
    dates = [("CONTRACT_DATE", signed), ("ASSESSMENT_DATE", _iso_date(context.ngay_danh_gia))]
    return [(basis, day) for basis, day in dates if day is not None]


def validity_of(
    knowledge: KnowledgeSnapshot,
    document: dict[str, Any] | None,
    dates: list[tuple[str, date]],
) -> list[dict[str, Any]]:
    """Whether the document was in force on each date, by the rule citation checks use.

    A document the catalogue marks as ended on an unconfirmed date stays UNKNOWN from its
    start on, instead of reading as still in force because the end date is empty.
    """
    if not document:
        return []
    relations = knowledge.tables.get("quan_he_van_ban", [])
    rows = []
    for basis, day in dates:
        state = _VALIDITY_STATES.get(validate_temporal(document, relations, day).status, "UNKNOWN")
        if state == "IN_FORCE" and _END_UNVERIFIED in (document.get("trang_thai") or ""):
            state = "UNKNOWN"
        rows.append({"basis": basis, "date": day.isoformat(), "state": state})
    return rows


def _annex_parent(knowledge: KnowledgeSnapshot, document: dict[str, Any]) -> dict | None:
    """The document an annex belongs to; what amends that document may amend the annex too."""
    if document.get("loai_ban_ghi") != "PHU_LUC_VAN_BAN":
        return None
    return knowledge.documents.get(document.get("van_ban_cha_id"))


def _text_note(article: dict[str, Any] | None) -> str | None:
    """Known defects of the stored text, from the note its extractor left."""
    note = (article or {}).get("ghi_chu_trich_xuat") or ""
    if "OCR" in note:
        return "OCR"
    return "MAY_BE_CUT" if "bị cắt" in note else None


def _document_detail(document: dict[str, Any], parent: dict | None = None) -> dict[str, Any]:
    status = document.get("trang_thai") or ""
    end_unverified = not document.get("hieu_luc_den") and _END_UNVERIFIED in status
    if not end_unverified and any(mark in status for mark in _AMENDMENTS_UNVERIFIED):
        amendment = "UNVERIFIED"
    else:
        amendment = "PARTIAL" if "AMENDED_PARTIAL" in status else "NONE"
    if amendment == "NONE" and parent and _document_detail(parent)["amendment"] != "NONE":
        amendment = "PARENT"
    return {
        "van_ban_id": document["van_ban_id"],
        "so_hieu": document.get("so_hieu"),
        "ten_van_ban": document.get("ten_van_ban"),
        "effective_from": document.get("hieu_luc_tu"),
        "effective_to": document.get("hieu_luc_den"),
        "end_unverified": end_unverified,
        "amendment": amendment,
        "consolidated": status.startswith("BAN_HOP_NHAT"),
        "url": live_source_url(document.get("url_nguon")),
        "checked_at": document.get("ngay_kiem_tra"),
    }


def _relations(knowledge: KnowledgeSnapshot, document_id: str) -> list[dict[str, Any]]:
    """Documents that changed this one (INCOMING) or that it changed (OUTGOING), one step."""
    rows = []
    if parent := _annex_parent(knowledge, knowledge.documents[document_id]):
        rows.append(
            {
                "relation_type": "PHU_LUC_CUA",
                "direction": "OUTGOING",
                "effective_from": parent.get("hieu_luc_tu"),
                "scope": None,
                "document": _document_detail(parent),
            }
        )
    for relation in knowledge.tables.get("quan_he_van_ban", []):
        source, target = relation["van_ban_nguon_id"], relation["van_ban_dich_id"]
        if document_id not in (source, target):
            continue
        other = knowledge.documents.get(source if target == document_id else target)
        if other is None:
            continue
        scope = relation.get("pham_vi")
        rows.append(
            {
                "relation_type": relation["loai_quan_he"],
                "direction": "INCOMING" if target == document_id else "OUTGOING",
                "effective_from": relation.get("moc_hieu_luc"),
                # Some rows hold an internal code instead of a sentence.
                "scope": scope if scope and not re.fullmatch(r"[A-Z0-9_]+", scope) else None,
                "document": _document_detail(other),
            }
        )
    return sorted(rows, key=lambda r: (r["effective_from"] or "", r["document"]["van_ban_id"]))


def describe(knowledge: KnowledgeSnapshot, legal_id: str) -> dict[str, Any]:
    """One display record; unknown IDs stay visible as UNKNOWN instead of being dropped."""
    row = _describe(knowledge, legal_id)
    if row["kind"] != "UNKNOWN":
        source = knowledge.documents.get((row.get("document") or {}).get("van_ban_id"))
        row["label"] = _label(row, source)
    return row


def _describe(knowledge: KnowledgeSnapshot, legal_id: str) -> dict[str, Any]:
    if document := knowledge.documents.get(legal_id):
        return {
            "id": legal_id,
            "kind": "DOCUMENT",
            "title": document.get("ten_van_ban") or legal_id,
            "number": document.get("so_hieu"),
            "effective_from": document.get("hieu_luc_tu"),
            "effective_to": document.get("hieu_luc_den"),
            "status": document.get("trang_thai"),
            "url": live_source_url(document.get("url_nguon")),
            "verification": document.get("trang_thai_xac_minh"),
            "document": _document(document),
        }
    if article := knowledge.articles.get(legal_id):
        document_id = article.get("van_ban_id") or article.get("source_van_ban_id")
        text = article.get("noi_dung_nguon") or article.get("noi_dung") or ""
        if published := official_text(legal_id, text):
            text = published[0]
        return {
            "id": legal_id,
            "kind": "ARTICLE",
            "title": article.get("vi_tri") or text[:80] or legal_id,
            "excerpt": text[:400],
            "effective_from": article.get("hieu_luc_tu"),
            "effective_to": article.get("hieu_luc_den"),
            "pages": [article.get("page_start"), article.get("page_end")],
            "url": live_source_url(article.get("url_nguon")),
            "verification": article.get("trang_thai_xac_minh") or article.get("loai_du_lieu"),
            "document": _document(knowledge.documents.get(document_id)),
        }
    if version := knowledge.versions.get(legal_id):
        return {
            "id": legal_id,
            "kind": "REQUIREMENT_VERSION",
            "title": plain_title(version.get("noi_dung")) or legal_id,
            "requirement_id": version.get("requirement_id"),
            "effective_from": version.get("hieu_luc_tu"),
            "effective_to": version.get("hieu_luc_den"),
            "article_id": version.get("dieu_khoan_id"),
            "verification": version.get("trang_thai_ra_soat"),
            "document": _document(knowledge.documents.get(version.get("source_van_ban_id"))),
        }
    return {"id": legal_id, "kind": "UNKNOWN", "title": legal_id}


def _require_pinned(report: FinalReport, knowledge: KnowledgeSnapshot) -> None:
    pinned = report.report_json.audit.get("context", {}).get("knowledge_snapshot_sha256")
    if pinned != knowledge.sha256:
        raise ValueError("Knowledge snapshot differs from the one the report pinned")


def legal_basis_for(report: FinalReport, knowledge: KnowledgeSnapshot) -> list[dict[str, Any]]:
    _require_pinned(report, knowledge)
    dates = review_dates(report)
    rows = []
    for legal_id in cited_ids(report):
        row = describe(knowledge, legal_id)
        document = knowledge.documents.get((row.get("document") or {}).get("van_ban_id"))
        rows.append({**row, "validity": validity_of(knowledge, document, dates)})
    return rows


def legal_source_for(
    report: FinalReport, knowledge: KnowledgeSnapshot, legal_id: str
) -> dict[str, Any] | None:
    """One law as the reader opens it: full stored text, validity and related documents.

    The text is the stored one, or its published wording where the stored one was misread from a
    scan (`text_source` then says where that comes from). A catalogue entry opens the article it
    comes from, or its document when it names none. None when the snapshot has no such source.
    """
    _require_pinned(report, knowledge)
    if version := knowledge.versions.get(legal_id):
        article_id = version.get("dieu_khoan_id")
        legal_id = (
            article_id if article_id in knowledge.articles else version.get("source_van_ban_id")
        )
    article = knowledge.articles.get(legal_id)
    document = knowledge.documents.get(
        (article.get("van_ban_id") or article.get("source_van_ban_id")) if article else legal_id
    )
    if article is None and document is None:
        return None
    row = describe(knowledge, legal_id)
    text = (article.get("noi_dung_nguon") or article.get("noi_dung") or None) if article else None
    published = official_text(legal_id, text)
    document_id = document["van_ban_id"] if document else None
    siblings = [
        {"id": other_id, "title": knowledge.articles[other_id].get("vi_tri") or other_id}
        for other_id in cited_ids(report)
        if other_id in knowledge.articles
        and document_id
        and knowledge.articles[other_id].get("van_ban_id") == document_id
    ]
    return {
        "id": legal_id,
        "kind": row["kind"],
        "title": row["title"],
        "text": published[0] if published else text,
        "text_note": None if published else _text_note(article),
        "text_source": published[1] if published else None,
        "pages": row.get("pages"),
        "url": row.get("url") or live_source_url((document or {}).get("url_nguon")),
        "verification": row.get("verification"),
        "document": _document_detail(document, _annex_parent(knowledge, document))
        if document
        else None,
        "validity": validity_of(knowledge, document, review_dates(report)),
        "relations": _relations(knowledge, document_id) if document_id else [],
        "cited_articles": siblings,
    }


def requirement_names_for(
    report: FinalReport, knowledge: KnowledgeSnapshot
) -> list[dict[str, Any]]:
    """Plain-language names of every requirement the report lists (checklist and scope).

    Requirements without a resolved version have no version text to show, so screens fell
    back to codes such as FAM_APT_DEPOSIT. The requirement row of the pinned snapshot names
    each one; an ID missing from the snapshot keeps its code as the title.
    """
    _require_pinned(report, knowledge)
    content = report.report_json
    ids = sorted(
        {a.requirement_id for a in content.applicable_legal_scope if a.requirement_id}
        | {c.requirement_id for c in content.checklist if c.requirement_id}
    )
    rows = {r["requirement_id"]: r for r in knowledge.tables.get("yeu_cau_phap_ly", [])}
    return [
        {
            "requirement_id": requirement_id,
            "title": plain_title((rows.get(requirement_id) or {}).get("ten_nhom_yeu_cau"))
            or requirement_id,
            "obligation_group": (rows.get(requirement_id) or {}).get("nhom_nghia_vu"),
        }
        for requirement_id in ids
    ]
