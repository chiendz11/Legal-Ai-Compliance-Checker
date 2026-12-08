"""Bounded parent/sibling and explicit internal-reference context, never a finding.

Only the current extraction's chunks are accepted. A repeated/ambiguous reference
is left unresolved; context promotion is recorded separately from search relevance.
"""

import re
from collections.abc import Mapping

from legal_checker.shared.contracts.document_intelligence import Chunk

POLICY = "BOUNDED_STRUCTURAL_CONTEXT_V2"
_INTERNAL = re.compile(
    r"(?:(?:khoản\s+(?P<contract_clause_num>\d+)\s+)?"
    r"(?P<contract_clause>Điều\s+\d+[a-z]?)"
    r"\s+(?:(?:đính|kèm)\s+theo\s+|của\s+)?(?:Hợp\s+đồng(?:\s+này)?|dưới\s+đây|nêu\s+trên)"
    r"|(?:quy\s+định\s+tại|theo\s+quy\s+định\s+tại|nêu\s+tại)"
    r"\s+(?:điểm\s+[a-zđ]\s+)?(?:khoản\s+(?P<cited_clause_num>\d+)\s+)?"
    r"(?P<cited_clause>Điều\s+\d+[a-z]?)"
    r"(?!\s+(?:của\s+)?(?:Luật|Bộ\s+luật|Nghị\s+định|Thông\s+tư|Quyết\s+định|Pháp\s+lệnh|Nghị\s+quyết|Bản\s+nội\s+quy)\b)"
    r"|(?P<annex>Phụ\s+lục(?:\s+số)?\s+(?:\d+|[IVXLC]+))"
    r"(?!\s+(?:của\s+|kèm\s+theo\s+|ban\s+hành\s+kèm\s+theo\s+)?(?:Luật|Bộ\s+luật|Nghị\s+định|Thông\s+tư|Quyết\s+định|Pháp\s+lệnh|Nghị\s+quyết)\b))",
    re.I,
)
_DEFINITIONS_HEADING = re.compile(r"giải\s+thích\s+từ\s+ngữ|định\s+nghĩa", re.I)
_DEFINED_TERM_DECL = re.compile(
    r'[“"](?P<term>[^“”"\n]{4,60})[”"]\s*(?:là|có\s+nghĩa\s+là|được\s+hiểu\s+là)\b',
    re.I,
)
# High-frequency generic party/document nouns appear in almost every clause; skip them so
# defined-term expansion only triggers on substantive legal terms (e.g. "Ngày Bàn Giao Dự Kiến").
_GENERIC_DEFINED_TERMS = frozenset(
    {
        "bên bán",
        "bên mua",
        "hai bên",
        "các bên",
        "hợp đồng",
        "hợp đồng này",
        "căn hộ",
        "dự án",
        "nhà chung cư",
        "chủ đầu tư",
    }
)


def _label(value: str) -> str:
    folded = " ".join(value.casefold().split())
    return re.sub(r"^phụ lục(?:\s+số)?\s+0*(\d+)", r"phụ lục \1", folded)


def _parent_path(value: str) -> str:
    parts = re.split(r"\s*(?:>|/)\s*", value)
    parts = [p for p in parts if _label(p) not in {"hợp đồng", "đoạn"}]
    while parts and re.match(r"^(?:khoản|điểm)\s", parts[-1], re.I):
        parts.pop()
    return " > ".join(parts)


def _index_defined_terms(
    groups: list[tuple[str, list[str]]],
    by_id: Mapping[str, Chunk],
) -> tuple[set[str], dict[str, str]]:
    """Index substantive quoted terms explicitly defined in a top-level definitions article."""
    def_chunk_ids: set[str] = set()
    term_to_chunk: dict[str, str] = {}
    for target, group_ids in groups:
        if ">" in target or "/" in target:
            continue
        first_text = by_id[group_ids[0]].noi_dung
        if not (
            _DEFINITIONS_HEADING.search(target) or _DEFINITIONS_HEADING.search(first_text[:250])
        ):
            continue
        def_chunk_ids.update(group_ids)
        for cid in group_ids:
            for match in _DEFINED_TERM_DECL.finditer(by_id[cid].noi_dung):
                term = " ".join(match.group("term").strip().split())
                folded = term.casefold()
                if folded in _GENERIC_DEFINED_TERMS or len(term.split()) < 2:
                    continue
                term_to_chunk.setdefault(folded, cid)
    return def_chunk_ids, term_to_chunk


def _subclause_chunk(
    group_ids: list[str], clause_num: str, by_id: Mapping[str, Chunk]
) -> str | None:
    pattern = re.compile(
        rf"(?:^[ \t]*{re.escape(clause_num)}\.[ \t]|\bKhoản[ \t]+{re.escape(clause_num)}\b)",
        re.I | re.M,
    )
    for cid in group_ids:
        if pattern.search(by_id[cid].noi_dung):
            return cid
    return None


def context_chunks(
    chunks: list[Chunk],
    paths: Mapping[str, str],
    selected_ids: list[str],
    *,
    max_chunks: int = 3,
    max_chars: int = 6000,
) -> dict[str, dict[str, float]]:
    """Expand a selected child into a small source-backed structural neighborhood.

    Exact parent path and adjacency are required. In particular, Điều 1 in an annex
    is not merged with Điều 1 in the contract body or a later appendix.
    """
    if max_chunks < 0 or max_chars < 0:
        raise ValueError("Context limits must be non-negative")
    if len({c.hop_dong_id for c in chunks}) > 1:
        raise ValueError("Context chunks belong to several contracts")
    if len({c.doan_id for c in chunks}) != len(chunks):
        raise ValueError("Duplicate chunk IDs in structural context")
    by_id = {c.doan_id: c for c in chunks}
    if not set(selected_ids) <= by_id.keys():
        raise ValueError("Selected context anchor is not in the current extraction")
    groups: list[tuple[str, list[str]]] = []
    owner = {}
    for chunk in chunks:
        path = _parent_path(paths.get(chunk.doan_id, ""))
        if not path:
            continue
        if not groups or groups[-1][0] != path:
            groups.append((path, []))
        groups[-1][1].append(chunk.doan_id)
        owner[chunk.doan_id] = len(groups) - 1
    def_chunk_ids, term_to_chunk = _index_defined_terms(groups, by_id)
    selected = set(selected_ids)
    parent_candidates = []
    ref_candidates = []
    def_candidates = []
    for rank, anchor in enumerate(selected_ids, 1):
        if anchor not in owner:
            continue
        path, peers = groups[owner[anchor]]
        index = peers.index(anchor)
        # Parent introduction, then nearest siblings. Never return an unbounded article.
        ids = [peers[0], *peers[max(0, index - 1) : index + 2]]
        parent_candidates.extend((d, "parent_context", rank) for d in dict.fromkeys(ids))
        anchor_text = by_id[anchor].noi_dung
        for match in _INTERNAL.finditer(anchor_text):
            raw_label = match["contract_clause"] or match["cited_clause"] or match["annex"]
            if not raw_label:
                continue
            clause_num = match["contract_clause_num"] or match["cited_clause_num"]
            label = _label(raw_label)
            targets = [
                group_ids
                for target, group_ids in groups
                if ">" not in target
                and "/" not in target
                and re.match(r"^" + re.escape(label) + r"(?:\b|$)", _label(target))
            ]
            if len(targets) == 1:
                target_ids = targets[0]
                if label.startswith("phụ lục "):
                    # Long annexes (payment schedules, material tables) often span 2-3 chunks.
                    for annex_cid in target_ids[:3]:
                        ref_candidates.append((annex_cid, "internal_reference_context", rank))
                else:
                    if clause_num and len(target_ids) > 1:
                        matched_sub = _subclause_chunk(target_ids, clause_num, by_id)
                        if matched_sub is not None:
                            ref_candidates.append((matched_sub, "internal_reference_context", rank))
                    ref_candidates.append((target_ids[0], "internal_reference_context", rank))
        if term_to_chunk and anchor not in def_chunk_ids:
            folded_anchor = " ".join(anchor_text.casefold().split())
            for term, def_cid in term_to_chunk.items():
                if term in folded_anchor:
                    def_candidates.append((def_cid, "defined_term_context", rank))
    candidates = ref_candidates + parent_candidates + def_candidates
    result, used = {}, 0
    for doan_id, role, rank in candidates:
        if doan_id in selected or doan_id in result:
            continue
        size = len(by_id[doan_id].noi_dung)
        if len(result) >= max_chunks or used + size > max_chars:
            continue
        result[doan_id] = {role: 1.0, "context_anchor_rank": float(rank)}
        used += size
    return result
