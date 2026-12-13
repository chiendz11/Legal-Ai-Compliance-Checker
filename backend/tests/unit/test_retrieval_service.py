from datetime import date
from types import SimpleNamespace

import pytest
from legal_checker.modules.retrieval.fact_evidence import FactEvidence, matching_chunks
from legal_checker.modules.retrieval.indexer import BM25Index, tokenize
from legal_checker.modules.retrieval.retriever import SearchCandidate
from legal_checker.modules.retrieval.service import (
    HybridRetrievalService,
    LexicalRetrievalService,
    path_context,
)
from legal_checker.shared.contracts.common import Context
from legal_checker.shared.contracts.document_intelligence import Chunk
from legal_checker.shared.contracts.temporal import ApplicableRequirement

CONTEXT = Context(
    ca_id="CA_T1",
    phien_ban_id="V_TEST",
    rule_version="R_TEST",
    legal_knowledge_version="K_TEST",
    knowledge_snapshot_sha256="0" * 64,
    run_id="CA_T1_B_DEV_001",
    trace_id="CA_T1_TRACE",
)
CHUNKS = [
    Chunk(
        doan_id="C1",
        hop_dong_id="HD_T1",
        noi_dung="Giá bán căn hộ là 2.000.000.000 VND",
        page_start=1,
        page_end=1,
    ),
    Chunk(
        doan_id="C2",
        hop_dong_id="HD_T1",
        noi_dung="Thời hạn bảo hành căn hộ là 60 tháng kể từ ngày nghiệm thu",
        page_start=2,
        page_end=2,
    ),
    Chunk(
        doan_id="C3",
        hop_dong_id="HD_T1",
        noi_dung="Kinh phí bảo trì bằng 2% giá bán",
        page_start=3,
        page_end=3,
    ),
    Chunk(
        doan_id="C4",
        hop_dong_id="HD_T1",
        noi_dung="Các bên ký tên dưới đây",
        page_start=4,
        page_end=4,
    ),
]
CRITERIA = {
    "PV_1": [
        {"tieu_chi_id": "TC_WARRANTY", "noi_dung": "Thời hạn bảo hành tối thiểu 60 tháng"},
        {"tieu_chi_id": "TC_NOTHING", "noi_dung": "Thỏa thuận trọng tài quốc tế"},
    ]
}
KNOWLEDGE = SimpleNamespace(criteria_for=lambda version_id: CRITERIA.get(version_id, []))


def requirement(status="CONFIRMED", version_id="PV_1", family="FAM_X"):
    confirmed = status == "CONFIRMED"
    return ApplicableRequirement(
        yeu_cau_ca_id=f"CA_T1_{family}",
        ca_id="CA_T1",
        requirement_id=family,
        requirement_version_id=version_id,
        scope_status="MATCH" if status != "NOT_APPLICABLE" else "NO_MATCH",
        version_status="RESOLVED" if confirmed else "UNKNOWN",
        applicability_status=status,
        moc_ap_dung=date(2020, 1, 1) if confirmed else None,
        phien_ban_id="V_TEST",
    )


def test_tokenize_keeps_vietnamese_syllables_and_bigrams():
    tokens = tokenize("Thời hạn Bảo hành")
    assert {"thời", "hạn", "bảo", "hành", "bảo_hành", "thời_hạn"} <= set(tokens)


def test_explicit_trading_conditions_time_precedes_house_rule_fallback():
    from legal_checker.modules.retrieval.anchors import anchored_chunks

    chunks = [
        CHUNKS[0].model_copy(
            update={
                "doan_id": "HOUSE",
                "noi_dung": "Bản nội quy này có hiệu lực từ ngày ký ban hành.",
            }
        ),
        CHUNKS[0].model_copy(
            update={
                "doan_id": "GTC",
                "noi_dung": "Thời điểm áp dụng điều kiện giao dịch chung: Từ ngày 2017-02-16.",
            }
        ),
    ]
    assert (
        anchored_chunks("Điều kiện giao dịch chung phải xác định rõ thời điểm áp dụng.", chunks)[0]
        == "GTC"
    )


def test_best_chunk_ranks_first_and_ids_follow_convention():
    rows = LexicalRetrievalService().retrieve(CONTEXT, [requirement()], CHUNKS, KNOWLEDGE)
    warranty = [r for r in rows if r.tieu_chi_id == "TC_WARRANTY"]
    assert warranty[0].doan_id == "C2"
    assert warranty[0].thu_hang == 1 and warranty[0].duoc_chon
    assert warranty[0].truy_xuat_id == "CA_T1_FAM_X/TC_WARRANTY/R1"
    assert warranty[0].query_text == "Thời hạn bảo hành tối thiểu 60 tháng"
    assert warranty[0].lan_chay_id == CONTEXT.run_id
    assert [r.thu_hang for r in warranty] == list(range(1, len(warranty) + 1))


def test_criterion_without_hits_yields_no_rows_not_a_finding():
    rows = LexicalRetrievalService().retrieve(CONTEXT, [requirement()], CHUNKS, KNOWLEDGE)
    assert not [r for r in rows if r.tieu_chi_id == "TC_NOTHING"]


def test_not_applicable_is_skipped_and_unknown_with_pointer_is_searched():
    service = LexicalRetrievalService()
    assert service.retrieve(CONTEXT, [requirement("NOT_APPLICABLE")], CHUNKS, KNOWLEDGE) == []
    unknown = service.retrieve(CONTEXT, [requirement("UNKNOWN")], CHUNKS, KNOWLEDGE)
    assert {r.tieu_chi_id for r in unknown} == {"TC_WARRANTY"}


def test_chunks_of_another_contract_are_rejected():
    foreign = Chunk(
        doan_id="X1", hop_dong_id="HD_OTHER", noi_dung="bảo hành", page_start=1, page_end=1
    )
    with pytest.raises(ValueError, match="several contracts"):
        LexicalRetrievalService().retrieve(CONTEXT, [requirement()], [*CHUNKS, foreign], KNOWLEDGE)
    with pytest.raises(ValueError, match="another contract"):
        BM25Index().index("HD_T1", [foreign], "v")


class FixedIndex:
    """Stand-in dense index returning a fixed ranking."""

    def __init__(self, order):
        self.order = order

    def index(self, hop_dong_id, chunks, index_version):
        pass

    def search(self, hop_dong_id, query, limit, index_version):
        return [
            SearchCandidate(d, 1.0 - i / 10, index_version)
            for i, d in enumerate(self.order[:limit])
        ]


class FixedReranker:
    def __init__(self, scores):
        self.scores = scores

    def rank(self, query, chunks, index_version=""):
        ranked = sorted(chunks, key=lambda c: -self.scores.get(c.doan_id, 0.0))
        return [SearchCandidate(c.doan_id, self.scores.get(c.doan_id, 0.0), "") for c in ranked]


def test_hybrid_fuses_indexes_and_reranker_decides_order_and_selection():
    service = HybridRetrievalService(
        {"bm25": BM25Index(), "vector": FixedIndex(["C3", "C2"])},
        FixedReranker({"C2": 0.9, "C3": 0.7, "C1": 0.1}),
        embedding_model="test-embedding",
        rerank_model="test-reranker",
    )
    rows = service.retrieve(CONTEXT, [requirement()], CHUNKS, KNOWLEDGE)
    warranty = [r for r in rows if r.tieu_chi_id == "TC_WARRANTY"]
    assert [r.doan_id for r in warranty[:2]] == ["C2", "C3"]
    assert {"bm25", "vector", "rrf", "rerank"} <= warranty[0].scores.keys()
    assert [r.duoc_chon for r in warranty[:2]] == [True, True]
    assert warranty[0].embedding_model == "test-embedding"
    assert warranty[0].rerank_model == "test-reranker"
    assert warranty[0].retrieval_version == (
        "BM25_SYLLABLE_BIGRAM+VECTOR+RRF+RERANK+SOURCE_ANCHORS_V2"
    )
    # The dense index alone surfaces C3 for a criterion BM25 cannot match.
    nothing = [r for r in rows if r.tieu_chi_id == "TC_NOTHING"]
    assert nothing and not any(r.duoc_chon for r in nothing if r.scores["rerank"] < 0.5)


def test_path_context_keeps_titles_and_drops_structural_parts():
    path = "Hợp đồng/ĐIỀU 9. BẢO HÀNH NHÀ Ở/Khoản 5/Điểm a"
    assert path_context(path) == "ĐIỀU 9. BẢO HÀNH NHÀ Ở"
    assert path_context("Hợp đồng/Đoạn") == ""
    assert path_context(None) == ""


def test_article_title_lets_a_chunk_without_the_keyword_be_found():
    chunks = [
        Chunk(
            doan_id="D1",
            hop_dong_id="HD_T1",
            noi_dung="Khung, cột, dầm, sàn trong 60 tháng",
            page_start=1,
            page_end=1,
        ),
        Chunk(
            doan_id="D2",
            hop_dong_id="HD_T1",
            noi_dung="Các bên ký tên dưới đây",
            page_start=2,
            page_end=2,
        ),
    ]
    paths = {"D1": "Hợp đồng/ĐIỀU 9. BẢO HÀNH NHÀ Ở/Khoản 2"}
    criteria = {"PV_1": [{"tieu_chi_id": "TC_W", "noi_dung": "Nội dung bảo hành nhà ở"}]}
    knowledge = SimpleNamespace(criteria_for=lambda v: criteria.get(v, []))
    without = LexicalRetrievalService().retrieve(CONTEXT, [requirement()], chunks, knowledge)
    assert not without
    rows = LexicalRetrievalService(section_paths=lambda hop_dong_id: paths).retrieve(
        CONTEXT, [requirement()], chunks, knowledge
    )
    assert rows[0].doan_id == "D1" and rows[0].duoc_chon
    assert "+PATH+STRUCTURAL_CONTEXT" in rows[0].retrieval_version


def test_low_term_coverage_is_ranked_but_not_selected():
    rows = LexicalRetrievalService(min_term_coverage=0.9).retrieve(
        CONTEXT, [requirement()], CHUNKS, KNOWLEDGE
    )
    warranty = [r for r in rows if r.tieu_chi_id == "TC_WARRANTY"]
    assert warranty and warranty[0].scores["term_coverage"] < 0.9
    assert not any(r.duoc_chon for r in warranty)


def test_field_evidence_is_promoted_only_for_criteria_naming_the_field():
    facts = [
        FactEvidence("gia_tri_hop_dong", ("C1",)),
        FactEvidence("warranty_months", ("C2",)),
        FactEvidence("dien_thoai_ben_mua", ("X_OTHER_CONTRACT",)),
    ]
    criteria = {
        "PV_1": [
            {
                "tieu_chi_id": "TC_CAP",
                "noi_dung": "Lần thanh toán đầu không quá 30% giá trị hợp đồng",
            },
            {"tieu_chi_id": "TC_BAN", "noi_dung": "Không được đơn phương thay đổi hợp đồng"},
            {"tieu_chi_id": "TC_PHONE", "noi_dung": "Có số điện thoại các bên"},
        ]
    }
    knowledge = SimpleNamespace(criteria_for=lambda v: criteria.get(v, []))
    service = LexicalRetrievalService(fact_evidence=lambda hop_dong_id: facts)
    rows = service.retrieve(CONTEXT, [requirement()], CHUNKS, knowledge)
    cap = [r for r in rows if r.tieu_chi_id == "TC_CAP"]
    assert cap[0].doan_id == "C1" and cap[0].scores["fact"] == 1.0 and cap[0].duoc_chon
    assert service.retrieval_version.endswith("+FACT+SOURCE_ANCHORS_V2")
    # "hợp đồng" alone must not pull the contract-value line into a prohibition criterion.
    assert not any(r.scores.get("fact") for r in rows if r.tieu_chi_id == "TC_BAN")
    # Evidence of another contract is never promoted.
    assert not any(r.doan_id == "X_OTHER_CONTRACT" for r in rows)


def test_fact_patterns_reject_known_false_friends():
    facts = [
        FactEvidence("phuong_thuc_thanh_toan", ("P",)),
        FactEvidence("gia_tri_hop_dong", ("G",)),
        FactEvidence("tang_toa", ("T",)),
        FactEvidence("dien_tich_thong_thuy", ("D",)),
    ]
    assert matching_chunks("Phương thức giải quyết tranh chấp.", facts) == []
    assert matching_chunks("Bên bán tự tăng giá bán căn hộ", facts) == [("G", "gia_tri_hop_dong")]
    assert matching_chunks("ký hiệu/số căn, tầng, tòa/khối", facts) == [("T", "tang_toa")]
    assert matching_chunks("tối thiểu diện tích căn hộ", facts) == [("D", "dien_tich_thong_thuy")]


def test_index_is_scoped_by_contract_and_version():
    index = BM25Index()
    index.index("HD_T1", CHUNKS, "v1")
    with pytest.raises(KeyError):
        index.search("HD_T1", "bảo hành", 5, "v2")


def test_explicit_topic_anchors_find_payment_times_and_written_installments():
    from legal_checker.modules.retrieval.anchors import anchored_chunks
    from legal_checker.shared.contracts.document_intelligence import Chunk

    chunks = [
        Chunk(
            doan_id="TIME",
            hop_dong_id="HD",
            noi_dung="Tiến độ thanh toán gồm nhiều đợt.",
            page_start=1,
            page_end=1,
        ),
        Chunk(
            doan_id="TITLE",
            hop_dong_id="HD",
            noi_dung="HỢP ĐỒNG MUA BÁN CĂN HỘ",
            page_start=2,
            page_end=2,
        ),
    ]
    assert "TIME" in anchored_chunks("Phải thỏa thuận thời gian thanh toán", chunks)
    assert "TITLE" in anchored_chunks("Mua trả chậm, trả dần phải lập thành văn bản", chunks)
    assert not anchored_chunks("Số tài khoản bảo trì", chunks)


def test_warranty_remedy_anchor_selects_clause_instead_of_a_price_fact():
    from legal_checker.modules.retrieval.anchors import anchored_chunks

    chunks = [
        Chunk(
            doan_id="W",
            hop_dong_id="HD",
            noi_dung=(
                "Hợp đồng > Chương II > Điều 9. Bảo hành\n"
                "Bên mua có quyền yêu cầu sửa chữa miễn phí."
            ),
            page_start=2,
            page_end=2,
        ),
        Chunk(
            doan_id="P",
            hop_dong_id="HD",
            noi_dung="Giá bán căn hộ: 2000000000 VND",
            page_start=1,
            page_end=1,
        ),
    ]
    assert anchored_chunks(
        "Xét quyền sửa chữa miễn phí, giảm giá, đổi vật hoặc hoàn tiền", chunks
    ) == ["W"]


def test_field_aliases_cover_source_wording_without_promoting_unrelated_fields():
    from legal_checker.modules.retrieval.fact_evidence import FactEvidence, matching_chunks

    samples = [
        ("Hợp đồng phải ghi giá mua bán căn hộ", "gia_ban"),
        ("Hợp đồng phải mô tả đặc điểm của căn hộ giao dịch", "ma_can_ho"),
        ("Xác định thời hạn giao", "ngay_ban_giao_du_kien"),
        ("Hợp đồng phải xác định thời điểm có hiệu lực", "ngay_hieu_luc_hop_dong"),
        ("Hợp đồng phải ghi ngày, tháng, năm ký kết", "ngay_giao_ket"),
    ]
    for query, field in samples:
        assert matching_chunks(query, [FactEvidence(field, ("EXACT",))])[0][0] == "EXACT"
    assert (
        matching_chunks(
            "Không được đơn phương thay đổi hợp đồng", [FactEvidence("gia_ban", ("PRICE",))]
        )
        == []
    )


def test_description_evidence_does_not_let_repeated_code_starve_floor_and_area():
    facts = [
        FactEvidence("ma_can_ho", ("CODE1", "CODE2", "CODE3")),
        FactEvidence("tang_toa", ("FLOOR",)),
        FactEvidence("dien_tich", ("AREA",)),
    ]
    assert {d for d, _ in matching_chunks("Mô tả đặc điểm của căn hộ giao dịch", facts)} == {
        "CODE1",
        "FLOOR",
        "AREA",
    }


def test_warranty_criterion_promotes_its_facts_without_repeating_the_topic():
    key = "TC_PV_DS446_02"
    text = "Xác định thời hạn và mốc bắt đầu khi bên mua có nghĩa vụ nhận vật"
    facts = [FactEvidence("warranty_months", ("C2", "FOREIGN"))]
    assert matching_chunks(text, facts) == []
    assert matching_chunks(text, facts, criterion_id=key)[0] == ("C2", "warranty_months")
    knowledge = SimpleNamespace(criteria_for=lambda _: [{"tieu_chi_id": key, "noi_dung": text}])
    rows = LexicalRetrievalService(fact_evidence=lambda _: facts).retrieve(
        CONTEXT, [requirement()], CHUNKS, knowledge
    )
    assert rows[0].doan_id == "C2" and rows[0].duoc_chon
    assert rows[0].scores["fact"] == 1.0
    assert all(row.doan_id != "FOREIGN" for row in rows)


def test_general_terms_retrieval_reaches_incorporation_and_effective_clause():
    from legal_checker.modules.retrieval.anchors import anchored_chunks

    chunks = [
        CHUNKS[0].model_copy(
            update={
                "doan_id": "RULES",
                "noi_dung": (
                    "Bản nội quy này có hiệu lực kể từ ngày Chủ đầu tư ký ban hành. "
                    "Bản nội quy là một phần không thể tách rời của Hợp đồng."
                ),
            }
        ),
        CHUNKS[0].model_copy(
            update={
                "doan_id": "CONTRACT",
                "noi_dung": (
                    "ĐIỀU 20. NGÀY HIỆU LỰC VÀ SỐ BẢN CỦA HỢP ĐỒNG\n"
                    "Các phụ lục có hiệu lực thi hành đối với hai Bên."
                ),
            }
        ),
        CHUNKS[0],
    ]
    assert anchored_chunks(
        "Điều kiện giao dịch chung phải xác định rõ thời điểm áp dụng", chunks
    ) == ["RULES", "CONTRACT"]
    assert anchored_chunks("Thời hạn bảo hành nhà ở", chunks) == []


def test_delivery_default_retrieval_selects_handover_not_payment_schedule():
    from legal_checker.modules.retrieval.anchors import anchored_chunks

    chunks = [
        CHUNKS[0],
        CHUNKS[1].model_copy(
            update={
                "doan_id": "HANDOVER",
                "noi_dung": "ĐIỀU 8. GIAO NHẬN CĂN HỘ\nBên bán bàn giao căn hộ cho bên mua.",
            }
        ),
    ]
    assert anchored_chunks("Địa điểm giao tài sản khi không thỏa thuận", chunks) == ["HANDOVER"]
    assert anchored_chunks("Phương thức giao tài sản và giao nhiều đợt", chunks) == ["HANDOVER"]
    assert anchored_chunks("Phương thức thanh toán nhiều đợt", chunks) == []


def test_source_heading_is_anchored_even_when_index_text_has_a_parent_path():
    chunks = [
        CHUNKS[0].model_copy(
            update={
                "doan_id": "NOTICE",
                "noi_dung": "ĐIỀU 16. THÔNG BÁO\nPhương thức giao trực tiếp, Fax và thư.",
            }
        ),
        CHUNKS[0].model_copy(
            update={
                "doan_id": "HANDOVER",
                "noi_dung": (
                    "ĐIỀU 8. GIAO NHẬN CĂN HỘ\nBên mua trực tiếp kiểm tra và nhận bàn giao căn hộ."
                ),
            }
        ),
    ]
    knowledge = SimpleNamespace(
        criteria_for=lambda _: [
            {
                "tieu_chi_id": "TC_DELIVERY",
                "noi_dung": "Xác định phương thức giao và các đợt giao đã thỏa thuận",
            }
        ]
    )
    service = LexicalRetrievalService(
        section_paths=lambda _: {
            "HANDOVER": "Hợp đồng/ĐIỀU 8. GIAO NHẬN CĂN HỘ/Khoản 1",
            "NOTICE": "Hợp đồng/ĐIỀU 16. THÔNG BÁO/Khoản 3",
        }
    )
    rows = service.retrieve(CONTEXT, [requirement()], chunks, knowledge)
    handover = next(r for r in rows if r.doan_id == "HANDOVER")
    assert handover.duoc_chon and handover.scores["topic_anchor"] == 1.0
    assert "SOURCE_ANCHORS_V2" in handover.retrieval_version


def test_ownership_and_risk_cues_preserve_both_parts_of_the_clause():
    from legal_checker.modules.retrieval.anchors import anchored_chunks

    chunks = [
        CHUNKS[0].model_copy(
            update={
                "doan_id": "OWNERSHIP",
                "noi_dung": (
                    "Quyền sở hữu căn hộ vẫn thuộc bên bán cho tới khi bên mua thanh toán đủ."
                ),
            }
        ),
        CHUNKS[0].model_copy(
            update={
                "doan_id": "RISK",
                "noi_dung": "Kể từ thời điểm bàn giao, bên mua được sử dụng và chịu rủi ro.",
            }
        ),
    ]
    assert set(anchored_chunks("Xác định bảo lưu sở hữu và phân bổ rủi ro", chunks)) == {
        "OWNERSHIP",
        "RISK",
    }


def test_retrieval_mode_settings_and_integrated_source_wiring(monkeypatch, tmp_path):
    from pathlib import Path

    from legal_checker.core.config import Settings
    from legal_checker.workflows import integrated

    monkeypatch.delenv("RETRIEVAL_MODE", raising=False)
    monkeypatch.delenv("RETRIEVAL_MIN_RERANK_SCORE", raising=False)
    default_settings = Settings.from_env()
    assert default_settings.retrieval_mode == "lexical"
    assert default_settings.retrieval_min_rerank_score == 0.15

    monkeypatch.setenv("RETRIEVAL_MODE", "bm25_rerank")
    monkeypatch.setenv("RETRIEVAL_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("RETRIEVAL_MIN_RERANK_SCORE", "0.2")
    custom_settings = Settings.from_env()
    assert custom_settings.retrieval_mode == "bm25_rerank"
    assert custom_settings.retrieval_cache_dir == Path(tmp_path / "cache")
    assert custom_settings.retrieval_min_rerank_score == 0.2

    src_lex = integrated.IntegratedModulesSource("postgresql://unused", cases=None)
    lex = src_lex._build_retrieval_service(lambda _: {}, lambda _: [])
    assert isinstance(lex, LexicalRetrievalService)
    assert lex.select_k == 4
    assert lex.min_term_coverage == 0.30
    assert lex.min_relative_score == 0.55

    calls = []
    released = []
    unloaded = []

    def fake_semantic(**kw):
        calls.append(kw)
        return SimpleNamespace(retrieve=lambda *args: ["OK"])

    monkeypatch.setattr(integrated, "semantic_retrieval_service", fake_semantic)
    monkeypatch.setattr(integrated, "release_models", lambda: released.append(True))
    monkeypatch.setattr(integrated, "unload_ollama_models", lambda url, **kw: unloaded.append(url))

    for mode, expect_dense, expect_rerank in (
        ("hybrid", True, False),
        ("bm25_rerank", False, True),
        ("rerank", True, True),
    ):
        src = integrated.IntegratedModulesSource(
            "postgresql://unused",
            cases=None,
            retrieval_mode=mode,
            retrieval_cache_dir=tmp_path,
            retrieval_min_rerank_score=0.25,
            ollama_base_url="http://127.0.0.1:11434",
        )
        svc = src._build_retrieval_service(lambda _: {}, lambda _: [])
        assert calls[-1]["dense"] is expect_dense
        assert calls[-1]["rerank"] is expect_rerank
        assert calls[-1]["select_k"] == (9 if expect_rerank else 4)
        assert calls[-1]["ensure_top_k"] == (2 if expect_rerank else 0)
        assert svc.retrieve(CONTEXT, [], [], KNOWLEDGE) == ["OK"]
        assert unloaded[-1] == "http://127.0.0.1:11434"
        assert len(unloaded) == len(calls)
        assert len(released) == len(calls)

    bad = integrated.IntegratedModulesSource(
        "postgresql://unused", cases=None, retrieval_mode="invalid_mode"
    )
    with pytest.raises(ValueError, match="Unknown RETRIEVAL_MODE"):
        bad._build_retrieval_service(lambda _: {}, lambda _: [])


def test_ensure_top_k_prevents_zero_selection_in_reranker_mode():
    def warranty_selected(service):
        rows = service.retrieve(CONTEXT, [requirement()], CHUNKS, KNOWLEDGE)
        return [r.doan_id for r in rows if r.tieu_chi_id == "TC_WARRANTY" and r.duoc_chon]

    low = HybridRetrievalService(
        {"bm25": BM25Index()},
        FixedReranker({"C2": 0.10, "C3": 0.05, "C1": 0.0, "C4": 0.0}),
        select_k=4,
        min_rerank_score=0.25,
        ensure_top_k=1,
    )
    assert warranty_selected(low) == ["C2"]

    zero_score = HybridRetrievalService(
        {"bm25": BM25Index()},
        FixedReranker({"C2": 0.0, "C3": 0.0, "C1": 0.0, "C4": 0.0}),
        select_k=4,
        min_rerank_score=0.25,
        ensure_top_k=1,
    )
    assert warranty_selected(zero_score) == []

    default_off = HybridRetrievalService(
        {"bm25": BM25Index()},
        FixedReranker({"C2": 0.10, "C3": 0.05, "C1": 0.0, "C4": 0.0}),
        select_k=4,
        min_rerank_score=0.25,
    )
    assert warranty_selected(default_off) == []


def test_dynamic_top_k_expands_prohibited_clause_and_tc_model01():
    chunks = [
        Chunk(
            doan_id=f"C{i}",
            hop_dong_id="HD_T1",
            noi_dung=f"Điều khoản điều chỉnh giá bán và thanh toán lần {i}.",
            page_start=i,
            page_end=i,
        )
        for i in range(1, 11)
    ]
    knowledge = SimpleNamespace(
        criteria_for=lambda v: [
            {
                "tieu_chi_id": "TC_PROHIB",
                "loai_kiem_tra": "PROHIBITED_CLAUSE",
                "noi_dung": "Cấm điều chỉnh giá bán bất hợp lý",
            },
            {
                "tieu_chi_id": "TC_MODEL01_01",
                "loai_kiem_tra": "CONTRACT_CONTENT",
                "noi_dung": "Điều khoản giá bán thanh toán",
            },
            {
                "tieu_chi_id": "TC_STD",
                "loai_kiem_tra": "CONTRACT_CONTENT",
                "noi_dung": "Điều khoản giá bán thanh toán",
            },
        ]
    )
    rows = LexicalRetrievalService(top_k=4, select_k=4).retrieve(
        CONTEXT, [requirement()], chunks, knowledge
    )
    by_tc = {
        tc: [r for r in rows if r.tieu_chi_id == tc]
        for tc in ("TC_PROHIB", "TC_MODEL01_01", "TC_STD")
    }
    assert len(by_tc["TC_PROHIB"]) == 10
    assert len(by_tc["TC_MODEL01_01"]) == 10
    assert len(by_tc["TC_STD"]) == 4


def test_cross_encoder_reranker_disk_cache_avoids_second_model_load(monkeypatch, tmp_path):
    from legal_checker.modules.retrieval import reranker as reranker_mod

    load_calls = []

    class FakeModel:
        activation_fn = type("Identity", (), {})()

        def predict(self, pairs, batch_size=32, show_progress_bar=False):
            return [2.0 if "bảo hành" in c else -1.0 for _, c in pairs]

    monkeypatch.setattr(
        reranker_mod, "load_model", lambda *a, **kw: load_calls.append(a) or FakeModel()
    )
    chunks = CHUNKS[:2]

    first = reranker_mod.CrossEncoderReranker(cache_dir=tmp_path)
    out1 = first.rank("Thời hạn bảo hành", chunks)
    assert len(load_calls) == 1
    assert out1[0].doan_id == "C2"
    assert 0.0 < out1[0].score <= 1.0

    # New instance hitting the same cache_dir must read from disk without calling load_model.
    second = reranker_mod.CrossEncoderReranker(cache_dir=tmp_path)
    out2 = second.rank("Thời hạn bảo hành", chunks)
    assert len(load_calls) == 1
    assert [(c.doan_id, c.score) for c in out2] == [(c.doan_id, c.score) for c in out1]


def test_parent_topic_enriches_relative_civil_code_criterion_while_keeping_query_text():
    from legal_checker.modules.retrieval.service import facet_queries, parent_topic

    knowledge = SimpleNamespace(
        versions={"PV_DS442": {"requirement_id": "REQ_DS442"}},
        tables={
            "yeu_cau_phap_ly": [
                {
                    "requirement_id": "REQ_DS442",
                    "ten_nhom_yeu_cau": "Chi phí vận chuyển và chuyển quyền",
                }
            ]
        },
        criteria_for=lambda v: (
            [
                {
                    "tieu_chi_id": "TC_PV_DS442_02",
                    "requirement_version_id": "PV_DS442",
                    "noi_dung": "Khi thiếu thỏa thuận phải xét lần lượt các căn cứ khoản 2-4.",
                }
            ]
            if v == "PV_DS442"
            else []
        ),
    )
    crit = knowledge.criteria_for("PV_DS442")[0]
    assert parent_topic(crit, knowledge) == "Chi phí vận chuyển và chuyển quyền"
    queries = facet_queries(crit, knowledge)
    assert queries[0] == crit["noi_dung"]
    assert "chi phí vận chuyển" in queries[1].lower()
    assert "lệ phí trước bạ" in queries[1].lower()

    chunks = [
        CHUNKS[0].model_copy(
            update={
                "doan_id": "TAX",
                "noi_dung": "Bên mua nộp lệ phí trước bạ và các khoản phí cấp giấy chứng nhận.",
            }
        ),
        CHUNKS[3],
    ]
    rows = LexicalRetrievalService().retrieve(
        CONTEXT, [requirement(version_id="PV_DS442", family="REQ_DS442")], chunks, knowledge
    )
    assert rows[0].doan_id == "TAX" and rows[0].duoc_chon
    assert rows[0].query_text == crit["noi_dung"]


def test_retrieval_low_vram_env_overrides_per_model_device_and_batch_size(monkeypatch):
    import sys
    import types

    from legal_checker.modules.retrieval import embedding as emb_mod
    from legal_checker.modules.retrieval import reranker as reranker_mod

    monkeypatch.setenv("LEGAL_CHECKER_EMBED_DEVICE", "cpu")
    monkeypatch.setenv("LEGAL_CHECKER_RERANK_DEVICE", "cuda")
    monkeypatch.setenv("LEGAL_CHECKER_ML_FP16", "1")
    monkeypatch.setenv("LEGAL_CHECKER_ML_BATCH_SIZE", "8")
    monkeypatch.setattr(emb_mod, "_MODELS", {})

    calls = []

    class FakeBackbone:
        def __init__(self):
            self.halved = False
            self.moved_to = None

        def half(self):
            self.halved = True
            return self

        def to(self, device):
            self.moved_to = device
            return self

    class FakeST(FakeBackbone):
        def __init__(self, name, device=None, model_kwargs=None):
            super().__init__()
            calls.append(("st", name, device, model_kwargs))
            self.max_seq_length = 0

    class FakeCE:
        def __init__(self, name, device=None, max_length=None, model_kwargs=None):
            calls.append(("ce", name, device, max_length, model_kwargs))
            self.model = FakeBackbone()
            self.moved_to = None

        def to(self, device):
            self.moved_to = device
            return self

    fake_st_mod = types.ModuleType("sentence_transformers")
    fake_st_mod.SentenceTransformer = FakeST
    fake_st_mod.CrossEncoder = FakeCE
    fake_torch_mod = types.ModuleType("torch")
    fake_torch_mod.float16 = "float16"
    fake_torch_mod.cuda = SimpleNamespace(is_available=lambda: False)
    monkeypatch.setitem(sys.modules, "sentence_transformers", fake_st_mod)
    monkeypatch.setitem(sys.modules, "torch", fake_torch_mod)

    emb_idx = emb_mod.EmbeddingIndex(model_name="fake/emb")
    reranker = reranker_mod.CrossEncoderReranker(model_name="fake/rerank")
    assert emb_idx.batch_size == 8
    assert reranker.batch_size == 8

    st_model = emb_idx.model
    ce_model = emb_mod.load_model("rerank", "fake/rerank", None, 512)
    assert calls[0] == ("st", "fake/emb", "cpu", None)
    assert st_model.halved is False
    assert calls[1] == ("ce", "fake/rerank", "cuda", 512, {"torch_dtype": fake_torch_mod.float16})
    assert ce_model.model.halved is False


def test_hybrid_retrieval_rerank_criterion_ids_filter():
    reranked_queries = []

    class FakeReranker:
        is_neural = True

        def rank(self, query, chunks, index_version=""):
            reranked_queries.append(query)
            return [
                SearchCandidate(c.doan_id, 0.9 - i * 0.1, index_version)
                for i, c in enumerate(chunks)
            ]

    local_knowledge = SimpleNamespace(
        criteria_for=lambda _v: [
            {"tieu_chi_id": "TC_WARRANTY", "noi_dung": "Thời hạn bảo hành tối thiểu 60 tháng"},
            {"tieu_chi_id": "TC_PRICE", "noi_dung": "Giá bán căn hộ bằng đồng Việt Nam"},
        ]
    )
    svc = HybridRetrievalService(
        {"bm25": BM25Index()},
        FakeReranker(),
        rerank_criterion_ids={"TC_WARRANTY"},
        min_rerank_score=0.05,
        select_k=2,
    )
    rows = svc.retrieve(CONTEXT, [requirement()], CHUNKS, local_knowledge)
    assert len(reranked_queries) == 1
    assert "bảo hành" in reranked_queries[0].lower()
    by_tc = {}
    for row in rows:
        by_tc.setdefault(row.tieu_chi_id, []).append(row)
    assert "TC_WARRANTY" in by_tc
    assert "TC_PRICE" in by_tc
    assert any("rerank" in r.scores for r in by_tc["TC_WARRANTY"])
    assert all("rerank" not in r.scores for r in by_tc["TC_PRICE"])


def test_embedding_index_prewarm_queries_batches_once_and_caches(monkeypatch, tmp_path):
    np = pytest.importorskip("numpy")
    from legal_checker.modules.retrieval import embedding as emb_mod

    idx = emb_mod.EmbeddingIndex(model_name="fake/bge-m3", cache_dir=tmp_path)
    encode_calls = []

    def fake_encode(texts):
        encode_calls.append(list(texts))
        return np.ones((len(texts), 4), dtype="float32")

    monkeypatch.setattr(idx, "encode", fake_encode)
    idx.index(CHUNKS[0].hop_dong_id, CHUNKS[:2], "v1")
    encode_calls.clear()

    idx.prewarm_queries(["Query one", "Query two", "Query one"])
    assert len(encode_calls) == 1
    assert encode_calls[0] == ["Query one", "Query two"]

    # search() and a fresh EmbeddingIndex pointing to cache_dir must hit cache without re-encoding
    res1 = idx.search(CHUNKS[0].hop_dong_id, "Query one", 2, "v1")
    assert len(res1) == 2
    assert len(encode_calls) == 1

    idx2 = emb_mod.EmbeddingIndex(model_name="fake/bge-m3", cache_dir=tmp_path)
    monkeypatch.setattr(idx2, "encode", fake_encode)
    idx2.index(CHUNKS[0].hop_dong_id, CHUNKS[:2], "v1")
    idx2.prewarm_queries(["Query one", "Query two"])
    res2 = idx2.search(CHUNKS[0].hop_dong_id, "Query two", 2, "v1")
    assert len(res2) == 2
    assert len(encode_calls) == 1


def test_embedding_index_reuses_content_cache_across_contract_ids(monkeypatch, tmp_path):
    np = pytest.importorskip("numpy")
    from legal_checker.modules.retrieval import embedding as emb_mod
    from legal_checker.shared.contracts.document_intelligence import Chunk

    idx = emb_mod.EmbeddingIndex(model_name="fake/bge-m3", cache_dir=tmp_path)
    encode_calls = []

    def fake_encode(texts):
        encode_calls.append(list(texts))
        return np.ones((len(texts), 4), dtype="float32")

    monkeypatch.setattr(idx, "encode", fake_encode)
    idx.index(CHUNKS[0].hop_dong_id, CHUNKS[:2], "v1")
    assert len(encode_calls) == 1
    npz_files = list(tmp_path.rglob("content_*.npz"))
    assert len(npz_files) == 1

    # Re-uploading identical chunks under a brand new hop_dong_id hits the content cache
    reloaded = [
        Chunk(
            doan_id=f"HD_REUPLOAD_DOAN_{i}",
            hop_dong_id="HD_REUPLOAD",
            page_start=c.page_start,
            page_end=c.page_end,
            noi_dung=c.noi_dung,
        )
        for i, c in enumerate(CHUNKS[:2], start=1)
    ]
    idx2 = emb_mod.EmbeddingIndex(model_name="fake/bge-m3", cache_dir=tmp_path)
    monkeypatch.setattr(idx2, "encode", fake_encode)
    idx2.index("HD_REUPLOAD", reloaded, "v1")
    assert len(encode_calls) == 1
    assert idx2._indexes[("HD_REUPLOAD", "v1")][0] == [c.doan_id for c in reloaded]


def test_reranker_merges_concurrent_disk_cache_entries(monkeypatch, tmp_path):
    import hashlib
    import json

    from legal_checker.modules.retrieval import reranker as rerank_mod

    class FakeCrossEncoder:
        def predict(self, pairs, batch_size=32, show_progress_bar=False):
            return [0.9 for _ in pairs]

    monkeypatch.setattr(rerank_mod, "load_model", lambda *args, **kwargs: FakeCrossEncoder())
    rr = rerank_mod.CrossEncoderReranker(model_name="fake/reranker", cache_dir=tmp_path)

    query = "Kiểm tra điều khoản thanh toán"
    # Pre-seed one chunk hash from another concurrent worker into the shared cache file
    other_chunk_hash = hashlib.sha256(b"chunk from another worker").hexdigest()[:24]
    model_hash = hashlib.sha256(f"{rr.model_name}\0{rr.max_length}".encode()).hexdigest()[:12]
    q_hash = hashlib.sha256(query.encode()).hexdigest()[:24]
    c_path = tmp_path / f"rerank_{model_hash}" / f"{q_hash}.json"
    c_path.parent.mkdir(parents=True, exist_ok=True)
    c_path.write_text(json.dumps({other_chunk_hash: 0.42}), encoding="utf-8")

    # Simulate stale _mem_cache before disk write happened, or direct rank on new chunks
    rr._mem_cache[q_hash] = {}
    rr.rank(query, CHUNKS[:2], "v1")
    saved = json.loads(c_path.read_text(encoding="utf-8"))
    assert other_chunk_hash in saved
    assert saved[other_chunk_hash] == 0.42
    for ch in CHUNKS[:2]:
        ch_hash = hashlib.sha256(ch.noi_dung.encode()).hexdigest()[:24]
        assert ch_hash in saved


def test_adverse_facet_query_and_slot6_injection_preserve_top5():
    from legal_checker.modules.retrieval.service import (
        HybridRetrievalService,
        adverse_facet_query,
        facet_queries,
    )
    from legal_checker.shared.contracts.document_intelligence import Chunk

    chunks = [
        Chunk(
            doan_id=f"C{i}",
            hop_dong_id="HD_ADV",
            page_start=i,
            page_end=i,
            noi_dung=f"Điều {i}. Thời hạn bảo hành nhà ở chung cư tối thiểu 60 tháng.",
        )
        for i in range(1, 7)
    ] + [
        Chunk(
            doan_id="C_TRAP",
            hop_dong_id="HD_ADV",
            page_start=9,
            page_end=9,
            noi_dung=(
                "Điều 9.8 Miễn trừ trách nhiệm bảo hành đối với lỗi bên thứ ba "
                "hoặc báo chậm 5 ngày."
            ),
        )
    ]

    knowledge = SimpleNamespace(
        versions={"PV_BH": {"requirement_id": "REQ_BH"}},
        tables={
            "yeu_cau_phap_ly": [{"requirement_id": "REQ_BH", "ten_nhom_yeu_cau": "Bảo hành nhà ở"}],
            "quy_tac_quyet_dinh": [
                {
                    "tieu_chi_id": "TC_BH",
                    "finding": "VIOLATED",
                    "dieu_kien_json": {
                        "predicate": (
                            "Hợp đồng có điều khoản miễn trừ trách nhiệm bảo hành "
                            "đối với lỗi bên thứ ba."
                        )
                    },
                }
            ],
        },
        criteria_for=lambda v: [
            {
                "tieu_chi_id": "TC_BH",
                "requirement_version_id": "PV_BH",
                "loai_kiem_tra": "DOI_CHIEU_CO_DIEU_KIEN",
                "noi_dung": "Thời hạn bảo hành nhà ở chung cư tối thiểu 60 tháng.",
            }
        ],
    )
    crit = knowledge.criteria_for("PV_BH")[0]
    fq = facet_queries(crit, knowledge)
    assert len(fq) == 2
    assert "miễn trừ trách nhiệm bảo hành" in fq[1].lower()
    adv_q = adverse_facet_query(crit, knowledge)
    assert adv_q is not None and "miễn trừ" in adv_q.lower()

    class FakeReranker:
        is_neural = True

        def rank(self, query, cands, index_version=""):
            # Intentionally score C1..C5 top and push C_TRAP below top 5
            scored = []
            for ch in cands:
                sc = 0.9 if ch.doan_id in {"C1", "C2", "C3", "C4", "C5"} else 0.2
                scored.append(SimpleNamespace(doan_id=ch.doan_id, score=sc))
            scored.sort(key=lambda x: (-x.score, x.doan_id))
            return scored

    svc = HybridRetrievalService(
        reranker=FakeReranker(),
        top_k=10,
        select_k=7,
        min_rerank_score=0.1,
    )
    rows = svc.retrieve(
        CONTEXT,
        [requirement(version_id="PV_BH", family="REQ_BH")],
        chunks,
        knowledge,
    )
    top5 = [r.doan_id for r in rows[:5]]
    assert top5 == ["C1", "C2", "C3", "C4", "C5"]
    trap_row = next(r for r in rows if r.doan_id == "C_TRAP")
    assert trap_row.thu_hang == 6
    assert trap_row.duoc_chon is True
    assert "adverse_facet" in trap_row.scores


def test_rank_calibrated_neural_blending_prevents_sigmoid_cliff_demotion():
    """Strong lexical/RRF top-1 stays ahead of weak tail hits when reranker compresses logits."""
    chunks = [
        Chunk(
            doan_id="C_LEX_TOP",
            hop_dong_id="HD_T1",
            noi_dung="Thời hạn bảo hành căn hộ chung cư tối thiểu 60 tháng kể từ ngày nghiệm thu.",
            page_start=1,
            page_end=1,
        ),
        *[
            Chunk(
                doan_id=f"C_FILL_{i}",
                hop_dong_id="HD_T1",
                noi_dung=f"Điều {i}. Quy định bảo hành công trình nhà ở và thời hạn bảo hành.",
                page_start=i + 1,
                page_end=i + 1,
            )
            for i in range(1, 7)
        ],
        Chunk(
            doan_id="C_WEAK_TAIL",
            hop_dong_id="HD_T1",
            noi_dung="Điều khoản khác nhắc tới bảo hành thiết bị phụ trợ.",
            page_start=8,
            page_end=8,
        ),
    ]

    class CompressedReranker:
        is_neural = True

        def rank(self, query, cands, index_version=""):
            # Simulate compressed sigmoid on a long/multi-clause chunk (C_LEX_TOP = 0.02 vs 0.15)
            scores_map = {"C_WEAK_TAIL": 0.15, "C_LEX_TOP": 0.02}
            ordered = sorted(cands, key=lambda c: (-scores_map.get(c.doan_id, 0.01), c.doan_id))
            return [
                SearchCandidate(c.doan_id, scores_map.get(c.doan_id, 0.01), index_version)
                for c in ordered
            ]

    svc = HybridRetrievalService(reranker=CompressedReranker(), top_k=8, select_k=5)
    rows = svc.retrieve(CONTEXT, [requirement()], chunks, KNOWLEDGE)
    warranty = [r for r in rows if r.tieu_chi_id == "TC_WARRANTY"]
    assert warranty[0].doan_id == "C_LEX_TOP"
    assert warranty[0].scores["blended"] > warranty[1].scores["blended"]


def test_article_topic_heading_anchor_and_concise_topic_filter():
    from legal_checker.modules.retrieval.anchors import anchored_chunks
    from legal_checker.modules.retrieval.service import _is_concise_topic, facet_queries

    chunks = [
        CHUNKS[0].model_copy(
            update={"doan_id": "ART_19", "noi_dung": "Điều 19. Hiệu lực của hợp đồng."}
        ),
        CHUNKS[0].model_copy(
            update={
                "doan_id": "ART_14",
                "noi_dung": "Điều 14. Sự kiện bất khả kháng\n1. Các bên thỏa thuận...",
            }
        ),
    ]
    q = (
        "Nội dung hợp đồng đối chiếu đúng Điều 14. Sự kiện bất khả kháng của Mẫu số 01; "
        "phải kiểm các khoản/điểm."
    )
    assert anchored_chunks(q, chunks) == ["ART_14"]

    knowledge = SimpleNamespace(
        versions={"PV_M": {"requirement_id": "REQ_M"}},
        tables={
            "yeu_cau_phap_ly": [
                {
                    "requirement_id": "REQ_M",
                    "ten_nhom_yeu_cau": (
                        "Từ 01/03/2022, hợp đồng mua bán/thuê mua căn hộ chung cư thuộc phạm vi "
                        "Nghị định 02/2022/NĐ-CP phải được lập theo Mẫu số 01 ban hành kèm theo."
                    ),
                }
            ],
            "quy_tac_quyet_dinh": [],
        },
    )
    crit = {
        "tieu_chi_id": "TC_M14",
        "requirement_version_id": "PV_M",
        "noi_dung": q,
        "can_cu_cu_the": "02/2022/NĐ-CP; Phụ lục Mẫu số 01, Điều 14",
    }
    fq = facet_queries(crit, knowledge)
    assert fq == [q]  # long decree preamble and bare statute citation do not pollute RRF
    assert not _is_concise_topic("Từ ngày 15/10/2026, áp dụng quy định mẫu hợp đồng")
    assert _is_concise_topic("Bảo hành căn hộ chung cư")


def test_bm25_tokenize_preserves_legal_percentages():
    tokens = tokenize("Thanh toán không vượt quá 95% giá bán và kinh phí bảo trì 2,5%")
    assert "95%" in tokens
    assert "2.5%" in tokens


def test_contextual_heading_propagation_enriches_continuation_chunks():
    from legal_checker.modules.retrieval.service import _contextual_titles

    chunks = [
        Chunk(
            doan_id="A9_0",
            hop_dong_id="HD_T1",
            noi_dung="Điều 9. Bảo hành nhà ở\n1. Thời hạn bảo hành tối thiểu 60 tháng.",
            page_start=1,
            page_end=1,
        ),
        Chunk(
            doan_id="A9_1",
            hop_dong_id="HD_T1",
            noi_dung="c) Trường hợp hư hỏng do sự kiện bất khả kháng không thuộc phạm vi.",
            page_start=2,
            page_end=2,
        ),
        Chunk(
            doan_id="A10_0",
            hop_dong_id="HD_T1",
            noi_dung="Điều 10. Chuyển giao quyền và nghĩa vụ\n1. Bên mua có quyền chuyển nhượng.",
            page_start=3,
            page_end=3,
        ),
    ]
    paths = {"A9_0": "Điều 9", "A9_1": "Điều 9", "A10_0": "Điều 10"}
    titles = _contextual_titles(chunks, paths)
    assert titles["A9_0"] == "Điều 9"
    assert titles["A9_1"] == "Điều 9. Bảo hành nhà ở"
    assert titles["A10_0"] == "Điều 10"
