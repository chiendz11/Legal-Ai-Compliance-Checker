"""Step 4 / BR-07, BR-08: candidate selection interface; no legal finding from a miss."""

import hashlib
import os
import re
from collections.abc import Callable, Mapping
from typing import Any, Protocol

from legal_checker.modules.legal_knowledge.models import KnowledgeSnapshot
from legal_checker.modules.retrieval.anchors import anchored_chunks
from legal_checker.modules.retrieval.embedding import release_models
from legal_checker.modules.retrieval.fact_evidence import (
    DEFAULT_FACT_PATTERNS,
    FactEvidence,
    fold,
    matching_chunks,
)
from legal_checker.modules.retrieval.indexer import BM25Index, EvidenceIndex, tokenize
from legal_checker.modules.retrieval.reranker import EvidenceReranker
from legal_checker.modules.retrieval.structural_context import context_chunks
from legal_checker.shared.contracts.common import Context
from legal_checker.shared.contracts.document_intelligence import Chunk, ContractProfile
from legal_checker.shared.contracts.retrieval import RetrievalEvidence
from legal_checker.shared.contracts.temporal import ApplicableRequirement
from legal_checker.shared.ids import retrieval_id


class RetrievalService(Protocol):
    def retrieve(
        self,
        context: Context,
        requirements: list[ApplicableRequirement],
        chunks: list[Chunk],
        knowledge: KnowledgeSnapshot,
    ) -> list[RetrievalEvidence]: ...


class RetrievalRefinementService(Protocol):
    """Optional orchestrator handoff before C07; returns the authoritative refined C06."""

    def refine(
        self,
        context: Context,
        profile: ContractProfile,
        requirements: list[ApplicableRequirement],
        retrieval: list[RetrievalEvidence],
        chunks: list[Chunk],
        knowledge: KnowledgeSnapshot,
    ) -> list[RetrievalEvidence]: ...


RETRIEVAL_VERSION = "BM25_SOURCE_ANCHORS_V2"
# Reciprocal Rank Fusion constant from Cormack et al. (2009); robust without tuning.
RRF_K = 60


def search_query(criterion: dict[str, Any]) -> str:
    """The criterion text alone. On DEV, adding `bang_chung_can_thiet` (or its 'Hồ sơ liên
    quan' list) lowered Recall@3/@10 against the reference selections."""
    return criterion["noi_dung"]


def parent_topic(criterion: dict[str, Any], knowledge: KnowledgeSnapshot | None) -> str:
    """Return parent requirement topic from `knowledge`, helping `_02` criteria stay scoped."""
    versions = getattr(knowledge, "versions", None)
    tables = getattr(knowledge, "tables", None)
    if not isinstance(versions, Mapping) or not isinstance(tables, Mapping):
        return ""
    ver = versions.get(criterion.get("requirement_version_id") or "")
    req_id = ver.get("requirement_id") if isinstance(ver, Mapping) else None
    if not req_id:
        return ""
    for row in tables.get("yeu_cau_phap_ly", ()):
        if row.get("requirement_id") == req_id:
            return str(row.get("ten_nhom_yeu_cau") or "").strip()
    return ""


_ADVERSE_OPERATIONAL_CUES: tuple[tuple[str, str], ...] = (
    (
        r"loai tru trach nhiem|han che trach nhiem|mien trach nhiem",
        (
            "miễn trừ trách nhiệm không chịu trách nhiệm bồi thường thiệt hại bảo hành "
            "bên thứ ba mất mát hư hỏng tài sản gửi xe liên đới khiếu nại"
        ),
    ),
    (
        r"che tai bat loi|thien chi|mat can bang",
        (
            "phạt vi phạm lãi suất chậm thanh toán chậm bàn giao gia hạn miễn lãi "
            "đơn phương chấm dứt hợp đồng mất tiền cọc ngừng cung cấp điện nước "
            "mặc nhiên nhận bàn giao miễn trừ liên đới"
        ),
    ),
    (
        r"don phuong thay doi|thay doi gia|dieu chinh gia|quy dinh ban hang",
        (
            "thỏa thuận thay đổi nội dung hợp đồng bằng văn bản sớm hơn hoặc muộn hơn "
            "giá bán diện tích tạm tính chênh lệch vật liệu trang thiết bị"
        ),
    ),
    (
        r"don phuong xac dinh|khong thuc hien nghia vu|thu giu.*tien|cham dut hop dong",
        (
            "trách nhiệm của các bên do vi phạm hợp đồng chậm thanh toán phạt vi phạm "
            "đơn phương chấm dứt hợp đồng"
        ),
    ),
    (
        r"giai thich hop dong|loai bo nguyen tac giai thich",
        "quyền và nghĩa vụ của bên bán bên mua giải quyết tranh chấp điều khoản hiệu lực",
    ),
    (
        r"bao hanh.*ben thu ba|uy quyen.*bao hanh|sua chua.*bao hanh|giam gia.*doi vat|"
        r"loai tru trach nhiem.*bao hanh",
        "nội dung bảo hành thời hạn bảo hành 60 tháng sửa chữa khắc phục hư hỏng thay thế",
    ),
    (
        r"thoi gian thanh toan|thoi han thanh toan|nghia vu tra tien|95%|giay chung nhan",
        (
            "tiến độ thanh toán đợt thanh toán thanh toán trước khi nhận bàn giao "
            "cấp giấy chứng nhận tự nguyện đi làm giấy chứng nhận 100% giá bán phụ lục"
        ),
    ),
    (
        r"mo ta san pham|hang hoa,\s*dich vu",
        "giải thích từ ngữ căn hộ nhà chung cư các thông tin về căn hộ mua bán đặc điểm căn hộ",
    ),
    (
        r"ngay ca khi ben ban khong hoan thanh|tuan thu nghia vu|"
        r"thuc hien trach nhiem khi.*chua hoan thanh",
        (
            "phí quản lý đóng trước bàn giao điều kiện bàn giao thanh toán 100% "
            "tự nguyện làm giấy chứng nhận hồ sơ cấp giấy chứng nhận cắt điện nước"
        ),
    ),
    (
        r"chuyen giao (?:quyen,\s*nghia vu|trach nhiem).*ben thu ba",
        (
            "chuyển giao quyền nghĩa vụ trách nhiệm cho bên thứ ba chuyển nhượng hợp đồng "
            "ủy quyền bảo lãnh đơn vị quản lý vận hành"
        ),
    ),
    (
        r"quyen va nghia vu|so huu chung|so huu rieng|ban ve",
        "quyền và nghĩa vụ phần sở hữu chung phần sở hữu riêng bản vẽ mặt bằng phụ lục",
    ),
    (
        r"phat vi pham|muc phat theo thoa thuan",
        "phạt vi phạm chậm thanh toán chậm bàn giao lãi suất quá hạn bồi thường",
    ),
    (
        r"chat luong tai san|chat luong va tieu chuan|giao khong dung|khong dong bo",
        (
            "chất lượng công trình nhà chung cư vật liệu thiết bị hoàn thiện "
            "diện tích thông thủy chênh lệch từ chối nhận bàn giao"
        ),
    ),
    (
        r"chi phi van chuyen|chuyen quyen",
        "thuế phí lệ phí trước bạ tiền sử dụng đất giấy chứng nhận",
    ),
    (
        r"thoi diem chiu rui ro|dang ky quyen so huu",
        "giấy chứng nhận quyền sở hữu bàn giao căn hộ chịu trách nhiệm rủi ro",
    ),
    (
        r"bao dam quyen so huu|trach nhiem bao ve ben mua",
        "cam kết căn hộ không thuộc diện đã bán thế chấp tranh chấp",
    ),
    (
        r"bao ve thong tin|thu thap thong tin|du lieu/thong tin",
        "bảo đảm an toàn an ninh bảo mật thông tin của bên mua người tiêu dùng",
    ),
    (
        r"khieu nai|khoi kien|cach hieu khac nhau|nhieu cach hieu",
        "giải quyết tranh chấp thương lượng tòa án hiệu lực từng phần điều khoản",
    ),
    (
        r"bao ve quyen loi nguoi tieu dung|dieu kien giao dich chung.*phap luat|"
        r"noi dung.*phu hop quy dinh|khong trai quy dinh",
        (
            "miễn trừ trách nhiệm liên đới đơn phương chấm dứt phạt vi phạm "
            "ngừng cung cấp điện nước mặc nhiên nhận bàn giao"
        ),
    ),
)


_VIOLATED_PREDICATE_PREFIX_RE = re.compile(
    r"^(?:hợp\s+đồng\s+(?:có\s+điều\s+khoản|quy\s+định)\s+|vi\s+phạm\s+khi\s+|"
    r"không\s+đáp\s+ứng\s+khi\s+|trái\s+quy\s+định\s+khi\s+)",
    flags=re.I,
)
_EXCEPTION_CUES = "ngoại lệ miễn trừ giới hạn trách nhiệm chấm dứt phạt vi phạm thay thế"
_ADVERSE_FACET_TYPES = frozenset(
    {
        "PROHIBITED_CLAUSE",
        "NOI_DUNG_BAT_BUOC",
        "DOI_CHIEU_CO_DIEU_KIEN",
        "CONTRACT_CONTENT",
    }
)


def _extract_violated_predicate_cue(
    criterion: dict[str, Any], knowledge: KnowledgeSnapshot | None
) -> str:
    """Extract concise adverse rule predicate from pinned VIOLATED decision rules."""
    rules = getattr(knowledge, "tables", None)
    if not isinstance(rules, Mapping):
        return ""
    cid = criterion.get("tieu_chi_id")
    for row in rules.get("quy_tac_quyet_dinh", ()):
        if row.get("tieu_chi_id") == cid and row.get("finding") == "VIOLATED":
            cond = row.get("dieu_kien_json")
            pred = str(cond.get("predicate") or "").strip() if isinstance(cond, dict) else ""
            if not pred:
                return ""
            if "ví dụ" in pred.casefold():
                idx = pred.casefold().find("ví dụ")
                return pred[idx : idx + 180].strip()
            cleaned = _VIOLATED_PREDICATE_PREFIX_RE.sub("", pred).strip()
            return cleaned[:180].strip()
    return ""


def adverse_facet_query(
    criterion: dict[str, Any], knowledge: KnowledgeSnapshot | None = None
) -> str | None:
    """Build a dedicated exception/restriction search query from pinned rule & topic."""
    lkt = criterion.get("loai_kiem_tra")
    pred_cue = _extract_violated_predicate_cue(criterion, knowledge)
    if not pred_cue and lkt not in _ADVERSE_FACET_TYPES:
        return None
    topic = parent_topic(criterion, knowledge)
    primary = search_query(criterion)
    parts: list[str] = []
    if pred_cue:
        parts.append(pred_cue)
    if topic and fold(topic) not in fold(pred_cue):
        parts.append(topic)
    if not pred_cue:
        parts.append(primary[:120])
    parts.append(_EXCEPTION_CUES)
    q = " ".join(p for p in parts if p).strip()[:260]
    return q or None


_EFFECTIVE_DATE_PREAMBLE_RE = re.compile(r"^(?:ke\s+)?tu\s+(?:ngay\s+)?\d{1,2}/\d{1,2}/")


def _is_concise_topic(topic: str) -> bool:
    """Short thematic topic labels help scope queries; long decree preambles add noise."""
    cleaned = topic.strip()
    if not cleaned or len(cleaned) > 135:
        return False
    return not _EFFECTIVE_DATE_PREAMBLE_RE.match(fold(cleaned))


def facet_queries(
    criterion: dict[str, Any], knowledge: KnowledgeSnapshot | None = None
) -> list[str]:
    """Return [primary_query] plus at most one operational/adverse query for dual-facet recall."""
    primary = search_query(criterion)
    folded = fold(primary)
    topic = parent_topic(criterion, knowledge)
    concise_topic = topic if _is_concise_topic(topic) else ""
    cue_haystack = fold(f"{concise_topic} {primary}") if concise_topic else folded
    cues: list[str] = []
    if concise_topic and fold(concise_topic) not in folded:
        cues.append(concise_topic)
    for pattern, expansion in _ADVERSE_OPERATIONAL_CUES:
        if re.search(pattern, cue_haystack):
            cues.append(expansion)
    if pred_cue := _extract_violated_predicate_cue(criterion, knowledge):
        cues.append(pred_cue)
    if not cues:
        return [primary]
    secondary = " ".join(cues)[:260].strip()
    return [primary, secondary] if secondary else [primary]


_STRUCTURAL_PART = re.compile(r"^(hợp đồng|đoạn|mở đầu|khoản\s+\S+|điểm\s+\S+|mục\s+\S+)$", re.I)
_HEADING_PREFIX_RE = re.compile(r"^(?:điều|phụ\s+lục|chương|phần)\b", re.I)
_HEADING_CLAUSE_CUT_RE = re.compile(r"(?:\n|\s+1\.\s|\s+a\)\s|\s+trong\s+hợp\s+đồng\s+này\b)", re.I)


def path_context(section_path: str | None) -> str:
    """'Hợp đồng/ĐIỀU 9. BẢO HÀNH NHÀ Ở/Khoản 5' → 'ĐIỀU 9. BẢO HÀNH NHÀ Ở'. Short chunks
    often lack the words of their article title, which carries the topic."""
    parts = [p.strip() for p in (section_path or "").split("/")]
    return " / ".join(p for p in parts if p and not _STRUCTURAL_PART.match(p))


def _extract_article_heading(text: str) -> str:
    """Extract leading 'Điều N. <Title>' or 'PHỤ LỤC ...' heading from an article's first chunk."""
    stripped = text.lstrip()
    if not _HEADING_PREFIX_RE.match(stripped):
        return ""
    cut = _HEADING_CLAUSE_CUT_RE.search(stripped)
    heading = stripped[: cut.start()] if cut else stripped[:120]
    heading = " ".join(heading.split()).strip(" .:-")
    if len(heading) > 120:
        heading = heading[:120].rsplit(" ", 1)[0].strip(" .:-")
    return heading if len(heading.split()) >= 3 else ""


def _contextual_titles(chunks: list[Chunk], paths: Mapping[str, str]) -> dict[str, str]:
    """Propagate each article's real title from chunk 0 onto continuation chunks."""
    titles: dict[str, str] = {}
    run_path: str | None = None
    run_heading: str = ""
    for chunk in chunks:
        sp = paths.get(chunk.doan_id)
        base_title = path_context(sp)
        if not sp or sp != run_path:
            run_path = sp
            run_heading = _extract_article_heading(chunk.noi_dung) if sp else ""
            if base_title:
                titles[chunk.doan_id] = base_title
            continue
        # Continuation chunk inside the same section_path: enrich bare 'Điều N' with its full title.
        if (
            run_heading
            and not _HEADING_PREFIX_RE.match(chunk.noi_dung.lstrip())
            and fold(run_heading) not in fold(base_title)
        ):
            parts = [p.strip() for p in re.split(r"\s*(?:>|/)\s*", sp) if p.strip()]
            parent = " / ".join(parts[:-1]) if len(parts) > 1 else ""
            titles[chunk.doan_id] = f"{parent} / {run_heading}" if parent else run_heading
        elif base_title:
            titles[chunk.doan_id] = base_title
    return titles


def term_coverage(query: str, text: str) -> float:
    """Share of the query's content syllables present in the text."""
    wanted = {t for t in tokenize(query) if "_" not in t}
    return len(wanted & set(tokenize(text))) / len(wanted) if wanted else 0.0


def chunk_index_version(chunks: list[Chunk], prefix: str = RETRIEVAL_VERSION) -> str:
    digest = hashlib.sha256()
    for chunk in sorted(chunks, key=lambda c: c.doan_id):
        digest.update(f"{chunk.doan_id}\0{chunk.noi_dung}\0".encode())
    return f"{prefix}:{digest.hexdigest()[:16]}"


class HybridRetrievalService:
    """Per-criterion retrieval over the whole contract (not only cited sections).

    Each index returns `candidate_k` hits; several indexes are fused with Reciprocal Rank
    Fusion; an optional cross-encoder reorders the best `rerank_k`. NOT_APPLICABLE
    requirements are skipped; UNKNOWN ones with a candidate version pointer are searched.
    A criterion without hits yields no rows: an empty result is never a MISSING finding.

    Selection (`duoc_chon`): with a reranker, the top `select_k` rows whose relevance
    probability reaches `min_rerank_score`; otherwise the top row plus rows within
    `min_relative_score` of the best primary score. In both cases a row also needs
    `min_term_coverage` of the criterion's content syllables (0 disables the check).

    `section_paths(hop_dong_id) -> {doan_id: section_path}` adds the article/annex title to
    the searched text (the dataset README recommends indexing chunks with their path).

    `fact_evidence(hop_dong_id) -> [FactEvidence]` puts the evidence chunks of extracted C02
    fields first when the criterion names that field (see `fact_patterns`); those rows are
    selected and scored `fact=1`. Criteria naming no field keep the search ranking, so
    missing or incomplete step-2 extraction only removes the boost.
    """

    def __init__(
        self,
        indexes: Mapping[str, EvidenceIndex] | None = None,
        reranker: EvidenceReranker | None = None,
        *,
        embedding_model: str | None = None,
        rerank_model: str | None = None,
        top_k: int = 10,
        candidate_k: int = 40,
        rerank_k: int = 24,
        select_k: int = 2,
        min_relative_score: float = 0.85,
        min_rerank_score: float = 0.5,
        min_term_coverage: float = 0.0,
        ensure_top_k: int = 0,
        section_paths: Callable[[str], Mapping[str, str]] | None = None,
        fact_evidence: Callable[[str], list[FactEvidence]] | None = None,
        fact_patterns: Mapping[str, str] | None = None,
        max_fact_chunks: int = 3,
        max_context_chunks: int = 3,
        max_context_chars: int = 6000,
        rerank_criterion_ids: set[str] | None = None,
    ):
        self.indexes = dict(indexes) if indexes else {"bm25": BM25Index()}
        if ensure_top_k < 0:
            raise ValueError("ensure_top_k must be non-negative")
        self.ensure_top_k = ensure_top_k
        self.min_term_coverage = min_term_coverage
        self.section_paths = section_paths
        self.fact_evidence = fact_evidence
        self.fact_patterns = DEFAULT_FACT_PATTERNS if fact_patterns is None else fact_patterns
        self.max_fact_chunks = max_fact_chunks
        self.max_context_chunks, self.max_context_chars = max_context_chunks, max_context_chars
        if max_context_chunks < 0 or max_context_chars < 0:
            raise ValueError("Context limits must be non-negative")
        self.reranker = reranker
        self.rerank_criterion_ids = rerank_criterion_ids
        self.embedding_model, self.rerank_model = embedding_model, rerank_model
        self.top_k, self.candidate_k, self.rerank_k = top_k, candidate_k, rerank_k
        self.select_k = select_k
        self.min_relative_score, self.min_rerank_score = min_relative_score, min_rerank_score
        parts = [
            "BM25_SYLLABLE_BIGRAM" if name == "bm25" else name.upper() for name in self.indexes
        ]
        if len(self.indexes) > 1:
            parts.append("RRF")
        if reranker is not None:
            parts.append("RERANK")
        if section_paths is not None:
            parts.append("PATH")
        if fact_evidence is not None:
            parts.append("FACT")
        if section_paths is not None and max_context_chunks:
            parts.append(f"STRUCTURAL_CONTEXT{max_context_chunks}x{max_context_chars}")
        parts.append("SOURCE_ANCHORS")
        self.retrieval_version = "+".join(parts) + "_V2"

    def ranked(
        self,
        hop_dong_id: str,
        query: str,
        index_version: str,
        chunk_by_id: dict[str, Chunk],
        *,
        top_k: int | None = None,
        extra_queries: list[str] | None = None,
        rerank_query: str | None = None,
        apply_rerank: bool = True,
    ) -> list[tuple[str, dict[str, float | None]]]:
        """(doan_id, scores) in final order, at most top_k."""
        limit = self.top_k if top_k is None else top_k
        scores: dict[str, dict[str, float | None]] = {}
        fused: dict[str, float] = {}
        queries = [(query, 1.0)] + [(q, 0.7) for q in (extra_queries or []) if q and q != query]
        for name, index in self.indexes.items():
            for q_text, weight in queries:
                for rank, hit in enumerate(
                    index.search(hop_dong_id, q_text, self.candidate_k, index_version), start=1
                ):
                    prev = scores.setdefault(hit.doan_id, {}).get(name)
                    cand_score = round(hit.score, 6)
                    if prev is None or cand_score > prev:
                        scores[hit.doan_id][name] = cand_score
                    fused[hit.doan_id] = fused.get(hit.doan_id, 0.0) + weight / (RRF_K + rank)
        if len(self.indexes) > 1 or len(queries) > 1:
            for doan_id, value in fused.items():
                scores[doan_id]["rrf"] = round(value, 6)
            order = sorted(fused, key=lambda d: (-fused[d], d))
        else:
            [name] = self.indexes
            order = sorted(scores, key=lambda d: (-(scores[d][name] or 0.0), d))
        if self.reranker is not None and apply_rerank and order:
            head = order[: self.rerank_k]
            reranked = self.reranker.rank(
                rerank_query or query, [chunk_by_id[d] for d in head], index_version
            )
            rerank_rank: dict[str, int] = {}
            for r_idx, hit in enumerate(reranked, start=1):
                scores[hit.doan_id]["rerank"] = round(hit.score, 6)
                rerank_rank[hit.doan_id] = r_idx
            if getattr(self.reranker, "is_neural", False):
                pre_rank = {d: idx for idx, d in enumerate(head, start=1)}
                fallback_rank = len(head) + 1
                for d in head:
                    pre_norm = 16.0 / (15.0 + pre_rank[d])
                    rr_norm = 16.0 / (15.0 + rerank_rank.get(d, fallback_rank))
                    blended = (
                        0.40 * (scores[d].get("rerank") or 0.0) + 0.35 * pre_norm + 0.25 * rr_norm
                    )
                    scores[d]["blended"] = round(blended, 6)
                order = (
                    sorted(head, key=lambda d: (-(scores[d].get("blended") or 0.0), d))
                    + order[self.rerank_k :]
                )
            else:
                order = [hit.doan_id for hit in reranked] + order[self.rerank_k :]
        return [(doan_id, scores[doan_id]) for doan_id in order[:limit]]

    def with_facts(
        self,
        query: str,
        rows: list[tuple[str, dict[str, float | None]]],
        facts: list[FactEvidence],
        *,
        criterion_id: str | None = None,
        top_k: int | None = None,
        max_facts: int | None = None,
    ) -> list[tuple[str, dict[str, float | None]]]:
        """Matching field evidence first (search scores kept when the chunk was also found)."""
        limit = self.top_k if top_k is None else top_k
        fact_limit = self.max_fact_chunks if max_facts is None else max_facts
        promoted = matching_chunks(
            query, facts, self.fact_patterns, fact_limit, criterion_id=criterion_id
        )
        if not promoted:
            return rows
        found = dict(rows)
        head = [(doan_id, {**found.get(doan_id, {}), "fact": 1.0}) for doan_id, _ in promoted]
        ids = {doan_id for doan_id, _ in promoted}
        return (head + [row for row in rows if row[0] not in ids])[:limit]

    def selected(
        self,
        rank: int,
        row: dict[str, float | None],
        best: dict,
        *,
        apply_rerank: bool = True,
        search_rank: int | None = None,
    ) -> bool:
        if (
            row.get("fact")
            or row.get("topic_anchor")
            or row.get("parent_context")
            or row.get("internal_reference_context")
            or row.get("defined_term_context")
        ):
            return True
        eff_rank = rank if search_rank is None else search_rank
        if eff_rank > self.select_k or (row.get("term_coverage") or 0.0) < self.min_term_coverage:
            return False
        if self.reranker is not None and apply_rerank:
            score = max(row.get("rerank") or 0.0, row.get("blended") or 0.0)
            return score >= self.min_rerank_score or (eff_rank <= self.ensure_top_k and score > 0.0)
        [name] = self.indexes if len(self.indexes) == 1 else ["rrf"]
        top = best.get(name) or 0.0
        return eff_rank == 1 or (row.get(name) or 0.0) >= self.min_relative_score * top

    def _inject_adverse_facet(
        self,
        hop_dong_id: str,
        index_version: str,
        rows: list[tuple[str, dict[str, float | None]]],
        criterion: dict[str, Any],
        knowledge: KnowledgeSnapshot,
        effective_top_k: int,
    ) -> list[tuple[str, dict[str, float | None]]]:
        """Inject up to 1 unseen exception/adverse candidate into slot 6 without altering top 5."""
        if effective_top_k <= 5:
            return rows
        adv_q = adverse_facet_query(criterion, knowledge)
        if not adv_q:
            return rows
        bm25 = self.indexes.get("bm25")
        if bm25 is None:
            return rows
        top5_ids = {d for d, _ in rows[:5]}
        hits = bm25.search(hop_dong_id, adv_q, max(10, self.top_k), index_version)
        picked = next((h for h in hits if h.score > 0 and h.doan_id not in top5_ids), None)
        if picked is None:
            return rows
        smap = dict(rows)
        adv_scores = {**smap.get(picked.doan_id, {}), "adverse_facet": round(picked.score, 6)}
        rest = [r for r in rows[5:] if r[0] != picked.doan_id]
        return (rows[:5] + [(picked.doan_id, adv_scores)] + rest)[:effective_top_k]

    def retrieve(
        self,
        context: Context,
        requirements: list[ApplicableRequirement],
        chunks: list[Chunk],
        knowledge: KnowledgeSnapshot,
    ) -> list[RetrievalEvidence]:
        contracts = {c.hop_dong_id for c in chunks}
        if len(contracts) > 1:
            raise ValueError(f"Chunks from several contracts: {sorted(contracts)}")
        if any(r.ca_id != context.ca_id for r in requirements):
            raise ValueError("Requirements of another case")
        if not chunks:
            return []
        hop_dong_id = contracts.pop()
        source_chunks = chunks
        paths = {}
        if self.section_paths is not None:
            paths = self.section_paths(hop_dong_id)
            titles = _contextual_titles(chunks, paths)
            # Searched text only: rows still point at the original chunk by doan_id.
            chunks = [
                c.model_copy(update={"noi_dung": f"{title}\n{c.noi_dung}"})
                if (title := titles.get(c.doan_id))
                else c
                for c in chunks
            ]
        index_version = chunk_index_version(chunks, self.retrieval_version)
        for index in self.indexes.values():
            index.index(hop_dong_id, chunks, index_version)
        all_queries = [
            q
            for requirement in requirements
            if requirement.applicability_status != "NOT_APPLICABLE"
            for criterion in knowledge.criteria_for(requirement.requirement_version_id)
            for q in facet_queries(criterion, knowledge)
            if q
        ]
        if all_queries:
            for index in self.indexes.values():
                if hasattr(index, "prewarm_queries"):
                    index.prewarm_queries(all_queries)
        if os.environ.get("LEGAL_CHECKER_ML_LOW_VRAM") == "1":
            release_models()
        chunk_by_id = {c.doan_id: c for c in chunks}
        # Only evidence chunks of this contract can be promoted.
        facts = [
            FactEvidence(f.ten_truong, tuple(d for d in f.doan_ids if d in chunk_by_id))
            for f in (self.fact_evidence(hop_dong_id) if self.fact_evidence else [])
        ]

        evidence = []
        for requirement in requirements:
            if requirement.applicability_status == "NOT_APPLICABLE":
                continue
            for criterion in knowledge.criteria_for(requirement.requirement_version_id):
                criterion_id = criterion["tieu_chi_id"]
                effective_top_k = (
                    max(self.top_k, 10)
                    if criterion.get("loai_kiem_tra") == "PROHIBITED_CLAUSE"
                    or criterion_id.startswith("TC_MODEL01_")
                    else self.top_k
                )
                apply_rerank = (
                    requirement.confirmed
                    and (
                        self.rerank_criterion_ids is None
                        or criterion_id in self.rerank_criterion_ids
                    )
                ) or not getattr(self.reranker, "is_neural", False)
                is_neural_rerank = getattr(self.reranker, "is_neural", False) and apply_rerank
                topic = parent_topic(criterion, knowledge)
                queries = facet_queries(criterion, knowledge)
                query = queries[0]
                extra_queries = queries[1:]
                rerank_text = (
                    f"{topic}. {query}" if topic and fold(topic) not in fold(query) else query
                )
                anchor_query = f"{topic} {query}".strip() if topic else query
                if is_neural_rerank:
                    rows = self.ranked(
                        hop_dong_id,
                        query,
                        index_version,
                        chunk_by_id,
                        top_k=effective_top_k,
                        extra_queries=extra_queries,
                        rerank_query=rerank_text,
                        apply_rerank=True,
                    )
                    anchored = anchored_chunks(anchor_query, source_chunks, limit=2)
                    found = dict(rows)
                    high_neural = [
                        (d, s)
                        for d, s in rows
                        if (s.get("rerank") or 0.0) >= 0.80 and d not in anchored
                    ][:2]
                    hn_ids = {d for d, _ in high_neural}
                    rows = (
                        high_neural
                        + [(k, {**found.get(k, {}), "topic_anchor": 1.0}) for k in anchored]
                        + [(d, s) for d, s in rows if d not in anchored and d not in hn_ids]
                    )[:effective_top_k]
                    rows = self.with_facts(
                        query,
                        rows,
                        facts,
                        criterion_id=criterion_id,
                        top_k=effective_top_k,
                        max_facts=min(self.max_fact_chunks, 2),
                    )
                    for doan_id, scores in rows:
                        scores["term_coverage"] = round(
                            term_coverage(query, chunk_by_id[doan_id].noi_dung), 4
                        )
                    best = next((s for _, s in rows if not s.get("fact")), {})
                    primary_ids = [d for d, _ in rows[: min(self.select_k, 5)]]
                    expanded = context_chunks(
                        source_chunks,
                        paths,
                        primary_ids,
                        max_chunks=3,
                        max_chars=self.max_context_chars,
                    )
                    if expanded:
                        smap = dict(rows)
                        ref_items = [
                            (d, {**smap.get(d, {}), **sc})
                            for d, sc in expanded.items()
                            if sc.get("internal_reference_context")
                        ]
                        top5_ids = {d for d, _ in rows[:5]}
                        new_refs = [r for r in ref_items if r[0] not in top5_ids][:2]
                        if new_refs:
                            new_ref_ids = {r[0] for r in new_refs}
                            rows = (
                                rows[:5]
                                + new_refs
                                + [r for r in rows[5:] if r[0] not in new_ref_ids]
                            )[:effective_top_k]
                        parent_items = [
                            (d, {**smap.get(d, {}), **sc})
                            for d, sc in expanded.items()
                            if (sc.get("parent_context") or sc.get("defined_term_context"))
                            and d not in {x[0] for x in rows[:6]}
                        ]
                        if parent_items:
                            p_item = parent_items[0]
                            rows = (
                                rows[:6] + [p_item] + [r for r in rows[6:] if r[0] != p_item[0]]
                            )[:effective_top_k]
                    rows = self._inject_adverse_facet(
                        hop_dong_id, index_version, rows, criterion, knowledge, effective_top_k
                    )
                    selected_rows = []
                    unselected_rows = []
                    for rank, (doan_id, scores) in enumerate(rows, start=1):
                        is_sel = (
                            (
                                rank <= max(self.select_k, 7)
                                and (
                                    bool(
                                        scores.get("fact")
                                        or scores.get("topic_anchor")
                                        or scores.get("internal_reference_context")
                                        or scores.get("defined_term_context")
                                        or scores.get("adverse_facet")
                                    )
                                    or self.selected(
                                        rank, scores, best, apply_rerank=True, search_rank=rank
                                    )
                                )
                            )
                            or bool(scores.get("internal_reference_context") and rank <= 6)
                            or bool(
                                (scores.get("parent_context") or scores.get("defined_term_context"))
                                and rank <= 7
                            )
                        )
                        if is_sel:
                            selected_rows.append((doan_id, scores, True))
                        else:
                            unselected_rows.append((doan_id, scores, False))
                    ordered = (selected_rows + unselected_rows)[:effective_top_k]
                else:
                    rows = self.ranked(
                        hop_dong_id,
                        query,
                        index_version,
                        chunk_by_id,
                        top_k=effective_top_k,
                        extra_queries=extra_queries,
                        rerank_query=rerank_text,
                        apply_rerank=apply_rerank,
                    )
                    # Paths are search features, not original headings. Testing an anchored
                    # heading against a path-prefixed index view silently misses that heading.
                    anchored = anchored_chunks(anchor_query, source_chunks)
                    found = dict(rows)
                    rows = [
                        (key, {**found.get(key, {}), "topic_anchor": 1.0}) for key in anchored
                    ] + [row for row in rows if row[0] not in anchored]
                    rows = rows[:effective_top_k]
                    rows = self.with_facts(
                        query,
                        rows,
                        facts,
                        criterion_id=criterion_id,
                        top_k=effective_top_k,
                    )
                    for doan_id, scores in rows:
                        scores["term_coverage"] = round(
                            term_coverage(query, chunk_by_id[doan_id].noi_dung), 4
                        )
                    best = next((s for _, s in rows if not s.get("fact")), {})
                    primary = []
                    search_rank = 0
                    for rank, (d, scores) in enumerate(rows, 1):
                        pinned = bool(
                            scores.get("fact")
                            or scores.get("topic_anchor")
                            or scores.get("parent_context")
                            or scores.get("internal_reference_context")
                            or scores.get("defined_term_context")
                        )
                        if not pinned:
                            search_rank += 1
                        if self.selected(
                            rank, scores, best, apply_rerank=apply_rerank, search_rank=search_rank
                        ):
                            primary.append(d)
                    expanded = context_chunks(
                        source_chunks,
                        paths,
                        primary,
                        max_chunks=self.max_context_chunks,
                        max_chars=self.max_context_chars,
                    )
                    if expanded:
                        scores_by_id = dict(rows)
                        promoted = [
                            (d, {**scores_by_id.get(d, {}), **scores})
                            for d, scores in expanded.items()
                        ]
                        rows = (
                            [(d, s) for d, s in rows if d in primary]
                            + promoted
                            + [(d, s) for d, s in rows if d not in primary and d not in expanded]
                        )[:effective_top_k]
                    # Ensure duoc_chon=True rows occupy top thu_hang positions before unselected.
                    selected_rows = []
                    unselected_rows = []
                    search_rank = 0
                    for rank, (doan_id, scores) in enumerate(rows, start=1):
                        pinned = bool(
                            scores.get("fact")
                            or scores.get("topic_anchor")
                            or scores.get("parent_context")
                            or scores.get("internal_reference_context")
                            or scores.get("defined_term_context")
                        )
                        if not pinned:
                            search_rank += 1
                        if self.selected(
                            rank, scores, best, apply_rerank=apply_rerank, search_rank=search_rank
                        ):
                            selected_rows.append((doan_id, scores, True))
                        else:
                            unselected_rows.append((doan_id, scores, False))
                    ordered = (selected_rows + unselected_rows)[:effective_top_k]
                for rank, (doan_id, scores, is_selected) in enumerate(ordered, start=1):
                    evidence.append(
                        RetrievalEvidence(
                            truy_xuat_id=retrieval_id(
                                requirement.yeu_cau_ca_id, criterion["tieu_chi_id"], rank
                            ),
                            yeu_cau_ca_id=requirement.yeu_cau_ca_id,
                            tieu_chi_id=criterion["tieu_chi_id"],
                            doan_id=doan_id,
                            giai_doan="FINAL",
                            scores=scores,
                            thu_hang=rank,
                            duoc_chon=is_selected,
                            query_text=criterion["noi_dung"],
                            retrieval_version=self.retrieval_version,
                            embedding_model=self.embedding_model,
                            index_version=index_version,
                            rerank_model=self.rerank_model,
                            lan_chay_id=context.run_id,
                        )
                    )
        return evidence


class LexicalRetrievalService(HybridRetrievalService):
    """BM25 only: no ML dependencies, the default baseline.

    Selection requires half of the criterion's content syllables and, for the second row,
    70% of the best score. On the 70-target DEV relevance set (scripts/eval_retrieval_
    goldset.py) this selected a directly relevant chunk for 43/60 targets with 77% of
    selected rows relevant, the best balance among the coverage/select_k/ratio settings tried.
    Dense/reranked services keep coverage off; they match meaning, not shared words.
    """

    def __init__(self, index: EvidenceIndex | None = None, **options):
        options.setdefault("min_term_coverage", 0.5)
        options.setdefault("min_relative_score", 0.7)
        super().__init__({"bm25": index or BM25Index()}, None, **options)


def semantic_retrieval_service(
    embedding_model: str | None = None,
    rerank_model: str | None = None,
    cache_dir=None,
    rerank: bool = True,
    dense: bool = True,
    **options,
) -> HybridRetrievalService:
    """BM25 (+ dense embeddings fused with RRF) (+ cross-encoder reranking)."""
    from legal_checker.modules.retrieval.embedding import DEFAULT_EMBEDDING_MODEL, EmbeddingIndex
    from legal_checker.modules.retrieval.reranker import DEFAULT_RERANK_MODEL, CrossEncoderReranker

    indexes: dict[str, EvidenceIndex] = {"bm25": BM25Index()}
    embedding_model = (embedding_model or DEFAULT_EMBEDDING_MODEL) if dense else None
    if embedding_model:
        indexes["vector"] = EmbeddingIndex(embedding_model, cache_dir=cache_dir)
    rerank_model = (rerank_model or DEFAULT_RERANK_MODEL) if rerank else None
    return HybridRetrievalService(
        indexes,
        CrossEncoderReranker(rerank_model, cache_dir=cache_dir) if rerank_model else None,
        embedding_model=embedding_model,
        rerank_model=rerank_model,
        **options,
    )
