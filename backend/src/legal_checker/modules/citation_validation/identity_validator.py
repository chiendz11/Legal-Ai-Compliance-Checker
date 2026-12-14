"""Resolve citation identity without silently choosing a law version by today's date."""

import re
from dataclasses import dataclass, field
from typing import Any, Literal

from legal_checker.modules.citation_validation.normalizer import (
    fold,
    number_key,
    number_year,
    title_core,
)
from legal_checker.shared.contracts.citation import CitationExtraction

IDENTITY_POLICY = "C09_CATALOG_IDENTITY_V2"
# Exact, reviewable aliases; no fuzzy subset matching for name-only identity.
TITLE_ALIASES = {
    "luat bao ve nguoi tieu dung": "luat bao ve quyen loi nguoi tieu dung",
    "luat phong chay chua chay": "luat phong chay va chua chay",
    "luat pccc": "luat phong chay va chua chay",
    "quy che quan ly, su dung nha chung cu": (
        "thong tu ban hanh quy che quan ly, su dung nha chung cu"
    ),
    "quy che quan ly su dung nha chung cu": (
        "thong tu ban hanh quy che quan ly, su dung nha chung cu"
    ),
}
IdentityStatus = Literal["MATCHED", "MISMATCH", "UNKNOWN"]


@dataclass
class IdentityResult:
    status: IdentityStatus
    reason_code: str
    document: dict[str, Any] | None = None
    candidates: list[str] = field(default_factory=list)
    detail: str = ""
    anchor_citation_ids: list[str] = field(default_factory=list)


def canonical_title(title):
    key = fold(title or "")
    return TITLE_ALIASES.get(key, key)


def _titles_conflict(cited: str | None, catalog: str | None) -> bool:
    if not cited or not catalog:
        return False
    if not fold(cited).startswith(("luat", "bo luat")) or not fold(catalog).startswith(
        ("luat", "bo luat")
    ):
        return False
    a, b = title_core(cited), title_core(catalog)
    if not a or not b:
        return False
    words_a, words_b = set(a.split()), set(b.split())
    return not (words_a <= words_b or words_b <= words_a)


def numbered_anchors(citations, documents):
    """Anchor references via verified number or title+year citations in the same contract."""
    anchors = {}
    for citation in citations:
        if (
            citation.normalized.so_hieu is None and citation.normalized.nam is None
        ) or citation.extraction.status != "EXTRACTED":
            continue
        result = validate_identity(citation, documents)
        if result.status != "MATCHED" or result.document.get("identity_verified") is not True:
            continue
        title = canonical_title(result.document.get("ten_van_ban"))
        anchors.setdefault(title, []).append((result.document["van_ban_id"], citation.vien_dan_id))
    return anchors


def _issuer_root(segment: str) -> str:
    return re.sub(r"\d+$", "", segment) if segment.startswith("QH") else segment


def _shares_two_number_parts(cited_key: str, catalog_key: str | None) -> bool:
    if not catalog_key:
        return False
    a, b = cited_key.split("/"), catalog_key.split("/")
    if len(a) < 3 or len(b) < 3:
        return False
    return (
        int(a[0] == b[0]) + int(a[1] == b[1]) + int(_issuer_root(a[2]) == _issuer_root(b[2]))
    ) >= 2


def validate_identity(
    citation: CitationExtraction, documents: dict[str, dict[str, Any]], *, anchors=None
) -> IdentityResult:
    """Number, unique exact title+year, or a unique explicit reference in this contract.

    A bare name does not select the active/latest catalog version. Ambiguous candidates,
    conflicting anchors, unsupported aliases and dynamic references remain UNKNOWN.
    """
    normalized = citation.normalized
    key = number_key(normalized.so_hieu)
    if key is not None:
        parts = key.split("/")
        if len(parts) >= 3 and (not parts[1].isdigit() or not (1945 <= int(parts[1]) <= 2100)):
            return IdentityResult(
                "MISMATCH",
                "MALFORMED_DOCUMENT_NUMBER",
                detail=f"invalid promulgation year in {normalized.so_hieu}",
            )
    if key is None:
        short_match = re.search(
            r"\b(nghi dinh|thong tu)\s+(?:so\s+)?(\d{1,4})/(\d{4})\b",
            fold(citation.raw_text),
        )
        if short_match:
            doc_kind, num, year = short_match.groups()
            suffix_roots = ("ND",) if doc_kind == "nghi dinh" else ("TT", "TTLT")
            prefix = f"{num}/{year}/"
            short_cands = [
                doc_id
                for doc_id, doc in documents.items()
                if any(
                    (nk := number_key(doc.get("so_hieu_chuan") or doc.get("so_hieu")))
                    and nk.startswith(prefix)
                    and nk.rsplit("/", 1)[-1].split("-")[0] in suffix_roots
                    for _ in (0,)
                )
            ]
            if len(short_cands) == 1:
                document = documents[short_cands[0]]
                return IdentityResult(
                    "MATCHED",
                    "CATALOG_SHORT_NUMBER_MATCH",
                    document,
                    short_cands,
                    f"unique catalog {doc_kind} matching {num}/{year}",
                )
        title = canonical_title(normalized.ten_van_ban)
        candidates = sorted(
            doc_id
            for doc_id, doc in documents.items()
            if title and title == canonical_title(doc.get("ten_van_ban"))
        )
        if normalized.nam is not None:
            by_year = [
                doc_id
                for doc_id in candidates
                if number_year(
                    documents[doc_id].get("so_hieu_chuan") or documents[doc_id].get("so_hieu")
                )
                == normalized.nam
            ]
            if len(by_year) == 1:
                document = documents[by_year[0]]
                return IdentityResult(
                    "MATCHED",
                    "CATALOG_TITLE_YEAR_MATCH",
                    document,
                    by_year,
                    f"exact catalog title and promulgation year {normalized.nam}",
                )
            return IdentityResult(
                "UNKNOWN",
                "TITLE_YEAR_IDENTITY_UNRESOLVED",
                candidates=by_year or candidates,
                detail="title/year has no unique catalog identity",
            )
        linked = (anchors or {}).get(title, [])
        ids = sorted({doc_id for doc_id, _ in linked})
        dynamic = any(term in fold(citation.raw_text) for term in ("hien hanh", "tung thoi diem"))
        if len(ids) == 1 and not dynamic:
            return IdentityResult(
                "MATCHED",
                "CONTRACT_NUMBER_ANCHOR_MATCH",
                documents[ids[0]],
                ids,
                "unqualified same-title reference resolves to a unique explicit number "
                "in this contract",
                sorted({cid for _, cid in linked}),
            )
        return IdentityResult(
            "UNKNOWN",
            "NAME_ONLY_VERSION_IDENTITY_AMBIGUOUS",
            candidates=candidates,
            detail="no unique static number anchor; a bare law name does not identify the version",
        )
    matches = [
        doc
        for doc in documents.values()
        if key in {number_key(doc.get("so_hieu_chuan")), number_key(doc.get("so_hieu"))}
    ]
    if not matches:
        if normalized.ten_van_ban:
            title_matches = [
                doc
                for doc in documents.values()
                if not _titles_conflict(normalized.ten_van_ban, doc.get("ten_van_ban"))
                and (
                    _shares_two_number_parts(key, number_key(doc.get("so_hieu_chuan")))
                    or _shares_two_number_parts(key, number_key(doc.get("so_hieu")))
                )
            ]
            if len(title_matches) == 1:
                candidate = title_matches[0]
                return IdentityResult(
                    "MISMATCH",
                    "NUMBER_TITLE_MISMATCH",
                    candidate,
                    [candidate["van_ban_id"]],
                    f"cited number {normalized.so_hieu} conflicts with catalog number "
                    f"for '{candidate['ten_van_ban']}'",
                )
        return IdentityResult(
            "UNKNOWN", "NUMBER_NOT_IN_CATALOG", detail=f"{normalized.so_hieu} not in catalog"
        )
    if len(matches) > 1:
        return IdentityResult(
            "UNKNOWN",
            "MULTIPLE_CATALOG_CANDIDATES",
            candidates=sorted(d["van_ban_id"] for d in matches),
            detail=f"{len(matches)} catalog documents share {normalized.so_hieu}",
        )
    document = matches[0]
    if _titles_conflict(normalized.ten_van_ban, document.get("ten_van_ban")):
        return IdentityResult(
            "MISMATCH",
            "NUMBER_TITLE_MISMATCH",
            document,
            [document["van_ban_id"]],
            f"'{normalized.ten_van_ban}' cited with number of '{document['ten_van_ban']}'",
        )
    if normalized.nam is not None and normalized.nam != number_year(normalized.so_hieu):
        return IdentityResult(
            "MISMATCH",
            "NUMBER_YEAR_MISMATCH",
            document,
            [document["van_ban_id"]],
            "observed year conflicts with the explicitly cited number",
        )
    return IdentityResult(
        "MATCHED", "CATALOG_NUMBER_MATCH", document, [document["van_ban_id"]], "number match"
    )
