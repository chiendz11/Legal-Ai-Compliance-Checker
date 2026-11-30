"""Bounded parent/sibling and explicit internal-reference context, never a finding.

Only the current extraction's chunks are accepted. A repeated/ambiguous reference
is left unresolved; context promotion is recorded separately from search relevance.
"""

import re
from collections.abc import Mapping

from legal_checker.shared.contracts.document_intelligence import Chunk

POLICY = "BOUNDED_STRUCTURAL_CONTEXT_V1"
_INTERNAL = re.compile(
    r"(?:(?P<contract_clause>Điều\s+\d+[a-z]?)"
    r"\s+(?:(?:đính|kèm)\s+theo\s+|của\s+)?(?:Hợp\s+đồng(?:\s+này)?|dưới\s+đây|nêu\s+trên)"
    r"|(?:quy\s+định\s+tại|theo\s+quy\s+định\s+tại|nêu\s+tại)"
    r"\s+(?:khoản\s+\d+\s+|điểm\s+[a-zđ]\s+(?:khoản\s+\d+\s+)?)?"
    r"(?P<cited_clause>Điều\s+\d+[a-z]?)"
    r"(?!\s+(?:của\s+)?(?:Luật|Bộ\s+luật|Nghị\s+định|Thông\s+tư|Quyết\s+định|Pháp\s+lệnh|Nghị\s+quyết|Bản\s+nội\s+quy)\b)"
    r"|(?P<annex>Phụ\s+lục(?:\s+số)?\s+(?:\d+|[IVXLC]+))"
    r"(?!\s+(?:của\s+|kèm\s+theo\s+|ban\s+hành\s+kèm\s+theo\s+)?(?:Luật|Bộ\s+luật|Nghị\s+định|Thông\s+tư|Quyết\s+định|Pháp\s+lệnh|Nghị\s+quyết)\b))",
    re.I,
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
    selected = set(selected_ids)
    parent_candidates = []
    ref_candidates = []
    for rank, anchor in enumerate(selected_ids, 1):
        if anchor not in owner:
            continue
        path, peers = groups[owner[anchor]]
        index = peers.index(anchor)
        # Parent introduction, then nearest siblings. Never return an unbounded article.
        ids = [peers[0], *peers[max(0, index - 1) : index + 2]]
        parent_candidates.extend((d, "parent_context", rank) for d in dict.fromkeys(ids))
        for match in _INTERNAL.finditer(by_id[anchor].noi_dung):
            raw_label = match["contract_clause"] or match["cited_clause"] or match["annex"]
            if not raw_label:
                continue
            label = _label(raw_label)
            targets = [
                group_ids
                for target, group_ids in groups
                if ">" not in target
                and "/" not in target
                and re.match(r"^" + re.escape(label) + r"(?:\b|$)", _label(target))
            ]
            if len(targets) == 1:
                ref_candidates.append((targets[0][0], "internal_reference_context", rank))
                if (
                    label.startswith("phụ lục ")
                    and len(targets[0]) > 1
                    and len(by_id[targets[0][0]].noi_dung) < 350
                ):
                    ref_candidates.append((targets[0][1], "internal_reference_context", rank))
    candidates = ref_candidates + parent_candidates if ref_candidates else parent_candidates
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
