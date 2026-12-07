"""Production-grade unit tests for v3.2 fixes and token-first SFT re-balancer."""

from __future__ import annotations

import json
import sys
import unicodedata
from pathlib import Path
from types import SimpleNamespace

import pytest
from legal_checker.modules.compliance.document_risk_scan import DocumentRiskMap, FlaggedClause
from legal_checker.modules.compliance.llm_contracts import SemanticProposal
from legal_checker.modules.compliance.llm_observations import _numeric_proposal, _whitespace_quote
from legal_checker.modules.documents.chunker import ChunkRecord
from legal_checker.modules.documents.profile_extractor import extract_profile

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.rebalance_c07_sft_dataset import (  # noqa: E402
    EVIDENCE_FIRST_SEMANTIC_KEYS,
    HOLDOUT_CASE_IDS,
    dump_safe_jsonl_line,
    load_jsonl_lines,
    rebalance_from_raw_cases,
    to_evidence_first_record,
)


def _mock_numeric_inputs():
    package = {
        "criterion": {"tieu_chi_id": "TC_PV_HYC049_02"},
        "decision_rules": {
            "SATISFIED": {
                "conditions": {
                    "numeric_rule": {
                        "warranty_min_months": "60",
                        "scope": "NEW_PROJECT",
                        "start": "COMPLETION_AND_ACCEPTANCE_INTO_USE",
                    }
                },
                "issues": [],
            }
        },
        "conflicting_c02_facts": [],
        "cross_clause_consistency_signals": [],
    }
    selected = {
        "D1": SimpleNamespace(
            doan_id="D1",
            noi_dung=(
                "Thời hạn bảo hành nhà chung cư là 60 tháng kể từ khi hoàn thành "
                "xây dựng và nghiệm thu đưa vào sử dụng."
            ),
        )
    }
    verification = SimpleNamespace(
        facts_verified=True,
        local_applicability="MATCH",
        gates=SimpleNamespace(
            scope_confirmed=True,
            version_resolved=True,
            source_verified=True,
            exceptions_resolved=True,
            evidence_conflict=False,
        ),
        facts={
            "evaluation_target": "CONTRACT_CONTENT",
            "warranty_months": "60",
            "warranty_unit": "MONTH",
            "numeric_scope": "NEW_PROJECT",
            "warranty_start": "COMPLETION_AND_ACCEPTANCE_INTO_USE",
        },
        external_excerpts=[],
    )
    return package, selected, verification


def test_numeric_proposal_defers_on_conflict_gate_or_scoped_conflicts():
    package, selected, verification = _mock_numeric_inputs()

    # Clean case with only a DOCUMENT_PRECEDENCE_RULE signal still resolves deterministically.
    package["cross_clause_consistency_signals"] = [{"type": "DOCUMENT_PRECEDENCE_RULE"}]
    prop = _numeric_proposal(package, selected, verification)
    assert prop is not None
    assert prop.proposed_finding == "SATISFIED"

    # Active C02 fact conflict must defer to semantic review (never rubber-stamp SATISFIED).
    pkg_conflict = {
        **package,
        "conflicting_c02_facts": [{"ten_truong": "gia_ban", "values": [1, 2]}],
    }
    assert _numeric_proposal(pkg_conflict, selected, verification) is None

    # Active cross-clause conflict signal must also defer to semantic review.
    pkg_sig = {**package, "cross_clause_consistency_signals": [{"type": "PAYMENT_GCN_CONFLICT"}]}
    assert _numeric_proposal(pkg_sig, selected, verification) is None

    # Explicit verification conflict gate must defer to semantic review.
    verification.gates.evidence_conflict = True
    assert _numeric_proposal(package, selected, verification) is None


def test_whitespace_quote_lossless_nfc_and_typographic_without_fuzzy():
    # Source contains NFD Vietnamese diacritics, curly quotes, en-dash, and zero-width space.
    nfd_word = unicodedata.normalize("NFD", "Điều 5")
    src = f"Mở đầu. {nfd_word} – “Phạt vi\u200b phạm 10%” theo thỏa thuận. Kết thúc."
    nfc_quote = 'Điều 5 - "Phạt vi phạm 10%"'

    span = _whitespace_quote(src, nfc_quote)
    assert span is not None
    start, end = span
    extracted = src[start:end]
    assert "10%" in extracted
    assert extracted.startswith(nfd_word)

    # Zero fuzzy matching: altering a single digit or word MUST be rejected!
    assert _whitespace_quote(src, 'Điều 5 - "Phạt vi phạm 15%"') is None
    assert _whitespace_quote(src, 'Điều 5 - "Phạt vi phạm 10% tối đa"') is None

    # Ambiguous duplicate quote MUST be rejected.
    dup = "Phạt 10% và Phạt 10%."
    assert _whitespace_quote(dup, "Phạt 10%") is None


def test_risk_routing_requires_lexical_grounding_within_explicit_topic():
    flagged = [
        FlaggedClause(
            doan_id="D_CUT",
            page_start=5,
            page_end=5,
            chunk_order=5,
            summary="Điều 5.1(d) cho phép cắt điện nước khi vi phạm nội quy.",
            topic="LIABILITY_AND_EXEMPTION",
            risk_kind="UNILATERAL_POWER",
        ),
        FlaggedClause(
            doan_id="D_CONFLICT",
            page_start=8,
            page_end=8,
            chunk_order=8,
            summary="Phụ lục thay thế điều khoản thanh toán đợt cuối.",
            topic="LIABILITY_AND_EXEMPTION",
            risk_kind="CONFLICT_OR_OVERRIDE",
        ),
        FlaggedClause(
            doan_id="D_RENOV",
            page_start=12,
            page_end=12,
            chunk_order=12,
            summary="Miễn trừ trách nhiệm đối với thiệt hại từ sửa chữa cải tạo của bên mua.",
            topic="LIABILITY_AND_EXEMPTION",
            risk_kind="EXEMPTION_OR_LIMITATION",
        ),
    ]
    risk_map = DocumentRiskMap(flagged=flagged, model_versions=["M"], calls=1, diagnostic={})
    knowledge = SimpleNamespace(
        versions={"PV_1": {"requirement_id": "REQ_1"}},
        tables={
            "yeu_cau_phap_ly": [
                {"requirement_id": "REQ_1", "ten_nhom_yeu_cau": "Trách nhiệm và miễn trừ"},
            ],
            "quy_tac_quyet_dinh": [],
        },
        criteria_for=lambda _v: [
            {
                "tieu_chi_id": "TC_UNRELATED",
                "requirement_version_id": "PV_1",
                "loai_kiem_tra": "DOI_CHIEU_CO_DIEU_KIEN",
                "noi_dung": "Bảo đảm quyền sở hữu tài sản không bị tranh chấp bởi bên thứ ba.",
            },
            {
                "tieu_chi_id": "TC_MATCH",
                "requirement_version_id": "PV_1",
                "loai_kiem_tra": "PROHIBITED_CLAUSE",
                "noi_dung": "Không được miễn trừ trách nhiệm bồi thường thiệt hại.",
            },
        ],
    )
    reqs = [
        SimpleNamespace(
            yeu_cau_ca_id="YC_1", version_status="RESOLVED", requirement_version_id="PV_1"
        )
    ]
    cands, sigs = risk_map.match_criteria(reqs, knowledge)
    # Zero-overlap criterion must NOT receive unrelated utility-cut / renovation clauses.
    assert "TC_UNRELATED" not in sigs
    assert ("YC_1", "TC_UNRELATED") not in cands
    # Lexically grounded criterion receives the matching exemption clause.
    assert "TC_MATCH" in sigs
    assert "D_RENOV" in cands[("YC_1", "TC_MATCH")]


def test_profile_extractor_residential_purpose_and_commercial_exclusion():
    res_text = (
        "HỢP ĐỒNG MUA BÁN CĂN HỘ CHUNG CƯ\n"
        "BÊN BÁN: CÔNG TY TNHH BẤT ĐỘNG SẢN ABC\n"
        "Họ tên bên mua: Nguyễn Văn A\n"
        "Bên Mua sử dụng căn hộ vào mục đích để ở theo đúng thiết kế được duyệt."
    )
    res_chunks = [
        ChunkRecord(
            doan_id="D1",
            hop_dong_id="HD_RES",
            thu_tu=1,
            section_path="Dieu 1",
            page_start=1,
            page_end=1,
            global_start=0,
            global_end=len(res_text),
            noi_dung=res_text,
            sha256="1" * 64,
        )
    ]
    res_profile = extract_profile(res_chunks, hop_dong_id="HD_RES", version="1.0")
    assert res_profile.profile.muc_dich_su_dung_can_ho == "DE_O"
    assert res_profile.profile.muc_dich_giao_dich == "TIEU_DUNG_KHONG_THUONG_MAI"

    # Statutory Vietnamese Law on Housing definition ("nhằm mục đích để ở") must also resolve.
    stat_text = (
        "HỢP ĐỒNG MUA BÁN CĂN HỘ CHUNG CƯ\n"
        "BÊN BÁN: CÔNG TY TNHH BẤT ĐỘNG SẢN ABC\n"
        "Họ tên bên mua: Lê Văn C\n"
        "Căn hộ là không gian khép kín theo thiết kế đã được phê duyệt nhằm mục đích để ở."
    )
    stat_chunks = [
        ChunkRecord(
            doan_id="D1",
            hop_dong_id="HD_STAT",
            thu_tu=1,
            section_path="Dieu 1",
            page_start=1,
            page_end=1,
            global_start=0,
            global_end=len(stat_text),
            noi_dung=stat_text,
            sha256="3" * 64,
        )
    ]
    stat_profile = extract_profile(stat_chunks, hop_dong_id="HD_STAT", version="1.0")
    assert stat_profile.profile.muc_dich_su_dung_can_ho == "DE_O"
    assert stat_profile.profile.muc_dich_giao_dich == "TIEU_DUNG_KHONG_THUONG_MAI"

    comm_text = (
        "HỢP ĐỒNG MUA BÁN CĂN HỘ\n"
        "BÊN BÁN: CÔNG TY TNHH BẤT ĐỘNG SẢN ABC\n"
        "Họ tên bên mua: Trần Văn B\n"
        "Mục đích sử dụng Căn hộ: văn phòng và kinh doanh dịch vụ, không dùng để ở."
    )
    comm_chunks = [
        ChunkRecord(
            doan_id="D1",
            hop_dong_id="HD_COMM",
            thu_tu=1,
            section_path="Dieu 1",
            page_start=1,
            page_end=1,
            global_start=0,
            global_end=len(comm_text),
            noi_dung=comm_text,
            sha256="2" * 64,
        )
    ]
    comm_profile = extract_profile(comm_chunks, hop_dong_id="HD_COMM", version="1.0")
    assert comm_profile.profile.muc_dich_su_dung_can_ho is None
    assert comm_profile.profile.muc_dich_giao_dich is None


def test_rebalance_from_raw_cases_token_first_replenishes_and_blocks_leakage(tmp_path):
    ds_dir = tmp_path / "dataset_v3"
    raw_dir = ds_dir / "raw_cases"
    raw_dir.mkdir(parents=True)

    manifest = {
        "holdout_case_ids": sorted(HOLDOUT_CASE_IDS),
        "holdout_group_ids": ["G_HOLD"],
        "train": {"groups": ["G1", "G2"], "cases": ["CA_T1", "CA_T2"]},
        "eval": {"groups": ["G_EVAL"], "cases": ["CA_E1"]},
    }
    (ds_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    # Include U+2028 line separator + mix of over-budget (>100 tok) and eligible (<=100 tok) rows.
    train_rows = []
    for i in range(10):
        # First 5 are too long (150 words), next 5 fit (20 words) -> token-first must keep all 5!
        body = ("word " * 150) if i < 5 else ("short\u2028text " * 10)
        train_rows.append(
            {
                "messages": [
                    {"role": "system", "content": "sys"},
                    {"role": "user", "content": body},
                    {
                        "role": "assistant",
                        "content": '{"giai_thich":"ok","proposed_finding":"SATISFIED"}',
                    },
                ],
                "metadata": {
                    "case_id": "CA_T1",
                    "group_id": "G1",
                    "task": "semantic",
                    "finding": "SATISFIED",
                    "loai_kiem_tra": "NOI_DUNG_BAT_BUOC",
                    "criterion_id": f"TC_{i % 2}",
                },
            }
        )
    for i in range(3):
        train_rows.append(
            {
                "messages": [
                    {"role": "system", "content": "sys"},
                    {"role": "user", "content": "short adverse prompt"},
                    {
                        "role": "assistant",
                        "content": '{"explanation":"ok","verdict":"UNSUPPORTED"}',
                    },
                ],
                "metadata": {
                    "case_id": "CA_T2",
                    "group_id": "G2",
                    "task": "adverse",
                    "finding": "ADVERSE_UNSUPPORTED",
                    "loai_kiem_tra": "PROHIBITED_CLAUSE",
                    "criterion_id": f"TC_A{i}",
                },
            }
        )
    eval_rows = [
        {
            "messages": [
                {"role": "system", "content": "sys"},
                {"role": "user", "content": "short eval prompt"},
                {
                    "role": "assistant",
                    "content": '{"giai_thich":"ok","proposed_finding":"VIOLATED"}',
                },
            ],
            "metadata": {
                "case_id": "CA_E1",
                "group_id": "G_EVAL",
                "task": "semantic",
                "finding": "VIOLATED",
                "loai_kiem_tra": "PROHIBITED_CLAUSE",
                "criterion_id": "TC_E",
            },
        }
    ]

    (raw_dir / "CA_T1.jsonl").write_text(
        "\n".join(dump_safe_jsonl_line(r) for r in train_rows) + "\n", encoding="utf-8"
    )
    (raw_dir / "CA_E1.jsonl").write_text(
        "\n".join(dump_safe_jsonl_line(r) for r in eval_rows) + "\n", encoding="utf-8"
    )

    out_dir = tmp_path / "ready"
    report = rebalance_from_raw_cases(
        dataset_dir=ds_dir,
        output_dir=out_dir,
        render_fn=lambda msgs: (
            "<|im_start|>user\n"
            + msgs[1]["content"]
            + "\n<|im_start|>assistant\n<think>\n\n</think>\n"
            + msgs[2]["content"]
        ),
        count_tokens_batch_fn=lambda texts: [len(t.split()) for t in texts],
        max_seq_length=100,
        caps=(("SATISFIED", 4, "lkt_criterion"), ("ADVERSE_UNSUPPORTED", 3, "lkt_criterion")),
        seed=42,
    )
    assert report["dropped_train_gt_max_seq"] == {"SATISFIED": 5}
    # Because filtering ran BEFORE capping, SATISFIED still hit its full cap of 4!
    assert report["train_label_counts"] == {"SATISFIED": 4, "ADVERSE_UNSUPPORTED": 3}
    assert report["eval_label_counts"] == {"VIOLATED": 1}
    # Verify serialized ready JSONL loads cleanly even with splitlines() (U+2028 escaped!).
    loaded = load_jsonl_lines(out_dir / "v3_train_ready.jsonl")
    assert len(loaded) == 7
    assert len((out_dir / "v3_train_ready.jsonl").read_text(encoding="utf-8").splitlines()) == 7

    # Leakage guard: injecting a holdout case MUST raise ValueError.
    holdout_meta = {**eval_rows[0]["metadata"], "case_id": "CA360_056", "group_id": "G_HOLD"}
    (raw_dir / "CA360_056.jsonl").write_text(
        dump_safe_jsonl_line({"messages": eval_rows[0]["messages"], "metadata": holdout_meta})
        + "\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Leakage error"):
        rebalance_from_raw_cases(
            dataset_dir=ds_dir,
            output_dir=out_dir,
            render_fn=lambda msgs: msgs[1]["content"],
            count_tokens_batch_fn=lambda texts: [10 for _ in texts],
        )


def test_evidence_first_schema_and_sft_reordering():
    schema = SemanticProposal.model_json_schema()
    assert tuple(schema["properties"].keys()) == EVIDENCE_FIRST_SEMANTIC_KEYS

    old_schema = {
        "properties": {
            "tieu_chi_id": {"type": "string"},
            "giai_thich": {"type": "string"},
            "checked_conditions": {"type": "array"},
            "missing_conditions": {"type": "array"},
            "proposed_finding": {"type": "string"},
            "verification_requirements": {"type": "array"},
            "evidence": {"type": "array"},
            "external_evidence_ids": {"type": "array"},
            "candidate_facts": {"type": "array"},
        },
        "required": [
            "tieu_chi_id",
            "giai_thich",
            "checked_conditions",
            "missing_conditions",
            "proposed_finding",
            "verification_requirements",
            "evidence",
            "external_evidence_ids",
            "candidate_facts",
        ],
    }
    sys_msg = (
        "Rules.\n\nYou MUST return ONLY a valid JSON object strictly matching "
        f"the requested schema:\n{json.dumps(old_schema)}\n"
        "Do not include any explanation or markdown formatting."
    )
    old_asst = {
        "tieu_chi_id": "TC_1",
        "giai_thich": "Co dieu khoan.",
        "checked_conditions": ["C1"],
        "missing_conditions": [],
        "proposed_finding": "SATISFIED",
        "verification_requirements": [],
        "evidence": [{"doan_id": "D1", "trich_dan": "abc", "ky_tu_bat_dau": 0, "quote_id": "Q1"}],
        "external_evidence_ids": [],
        "candidate_facts": [],
    }
    rec = {
        "messages": [
            {"role": "system", "content": sys_msg},
            {"role": "user", "content": "{}"},
            {"role": "assistant", "content": json.dumps(old_asst)},
        ],
        "metadata": {"task": "semantic", "finding": "SATISFIED"},
    }
    out = to_evidence_first_record(rec)
    parsed_asst = json.loads(out["messages"][2]["content"])
    assert tuple(parsed_asst.keys()) == EVIDENCE_FIRST_SEMANTIC_KEYS
    SemanticProposal.model_validate(parsed_asst)

    # Embedded system schema must also be reordered to evidence-first.
    new_sys = out["messages"][0]["content"]
    raw_sch = new_sys.split("the requested schema:\n", 1)[1].split(
        "\nDo not include any explanation", 1
    )[0]
    parsed_sch = json.loads(raw_sch)
    assert tuple(parsed_sch["properties"].keys()) == EVIDENCE_FIRST_SEMANTIC_KEYS
    assert tuple(parsed_sch["required"]) == EVIDENCE_FIRST_SEMANTIC_KEYS


def test_consistency_signal_scope_isolation_and_placeholder_detection():
    from legal_checker.modules.compliance.consistency_context import (
        _criterion_matches_signal,
        _detect_selected_placeholders,
    )

    # PAYMENT_GCN_CONFLICT must NOT bleed into area-tolerance, delivery-cost, or handover-refusal.
    assert _criterion_matches_signal("PAYMENT_GCN_CONFLICT", "Lịch thanh toán trước cấp GCN")
    assert not _criterion_matches_signal(
        "PAYMENT_GCN_CONFLICT", "Tỷ lệ sai lệch diện tích thông thủy của căn hộ"
    )
    assert not _criterion_matches_signal(
        "PAYMENT_GCN_CONFLICT", "Chi phí vận chuyển và chi phí giao nhận tài sản"
    )
    assert not _criterion_matches_signal(
        "PAYMENT_GCN_CONFLICT", "Quyền từ chối nhận căn hộ khi chưa đủ điều kiện"
    )

    # LOCATION_OR_JURISDICTION_CONFLICT must NOT fire on every criterion mentioning "căn hộ".
    assert _criterion_matches_signal(
        "LOCATION_OR_JURISDICTION_CONFLICT", "Địa điểm dự án và thửa đất"
    )
    assert not _criterion_matches_signal(
        "LOCATION_OR_JURISDICTION_CONFLICT", "Nội dung đầy đủ về quyền bảo hành căn hộ"
    )

    # TIMELINE_CONFLICT must NOT bleed into warranty term ("thời hạn bảo hành") or late payment.
    assert _criterion_matches_signal("TIMELINE_CONFLICT", "Thời hạn bàn giao căn hộ dự kiến")
    assert not _criterion_matches_signal(
        "TIMELINE_CONFLICT", "Thời hạn bảo hành nhà chung cư tối thiểu 60 tháng"
    )

    # Unfilled placeholder detection in selected chunks.
    selected = {
        "D1": SimpleNamespace(
            doan_id="D1",
            page_start=3,
            noi_dung="Điều 8.2: Số ngày chậm bàn giao tối đa: [●] ngày.\nMức phạt: ...... %.",
        ),
        "D2": SimpleNamespace(
            doan_id="D2",
            page_start=4,
            noi_dung="Điều 9.1: Thời hạn bảo hành là 60 tháng kể từ ngày nghiệm thu.",
        ),
    }
    hits = _detect_selected_placeholders(selected)
    assert len(hits) == 2
    assert all(h["doan_id"] == "D1" for h in hits)


def test_dpo_select_best_rejected_prefers_valid_json_wrong_verdict():
    from scripts.build_c07_dpo_pairs import select_best_rejected

    good = json.dumps({"proposed_finding": "UNKNOWN", "evidence": [], "giai_thich": "Thiếu."})
    wrong = json.dumps({"proposed_finding": "SATISFIED", "evidence": [], "giai_thich": "Đủ."})
    broken = "{not valid json"

    rej, trans = select_best_rejected("semantic", "UNKNOWN", [broken, good, wrong])
    assert rej == wrong
    assert trans == "UNKNOWN->SATISFIED"

    # All correct -> no DPO pair emitted.
    rej2, trans2 = select_best_rejected("semantic", "UNKNOWN", [good, good])
    assert rej2 is None
    assert trans2 == "ALL_CORRECT"


def test_dpo_rpo_decoupled_gradient_exact_equivalence():
    torch = pytest.importorskip("torch")
    from scripts.train_c07_dpo import dpo_rpo_loss

    pc = torch.tensor(-42.5, requires_grad=True)
    pr = torch.tensor(-40.2, requires_grad=True)
    beta, rpo_alpha, clen = 0.1, 0.2, 250
    rc, rr = -43.0, -41.0

    loss, margin, hit = dpo_rpo_loss(pc, pr, rc, rr, clen, beta=beta, rpo_alpha=rpo_alpha)
    loss.backward()
    g_pc_exact, g_pr_exact = float(pc.grad.item()), float(pr.grad.item())

    s_val = float(torch.sigmoid(torch.tensor(-margin)).item())
    w_chosen = -(beta * s_val) - (rpo_alpha / clen)
    w_rejected = beta * s_val

    assert abs(g_pc_exact - w_chosen) < 1e-6
    assert abs(g_pr_exact - w_rejected) < 1e-6
    assert hit in (0.0, 1.0)


def test_detect_selected_placeholders_skips_toc_and_signature_boilerplate():
    from legal_checker.modules.compliance.consistency_context import _detect_selected_placeholders

    selected = {
        "D1": SimpleNamespace(
            doan_id="D1",
            page_start=1,
            noi_dung=(
                "Điều 1. Giải thích từ ngữ ..................... 3\n"
                "Đại diện Bên bán: .........................\n"
                "Họ và tên: ................................\n"
                "Ký, ghi rõ họ tên: ......................\n"
                "Điều 12.1: Tỷ lệ phạt vi phạm hợp đồng: ...... %.\n"
                "Điều 19.1: Hợp đồng có hiệu lực kể từ ngày [●].\n"
            ),
        )
    }
    hits = _detect_selected_placeholders(selected)
    quotes = [h["quote"] for h in hits]
    assert len(hits) == 2
    assert any("phạt vi phạm" in q for q in quotes)
    assert any("hiệu lực" in q for q in quotes)
    assert not any("Giải thích từ ngữ" in q or "Đại diện" in q or "Họ và tên" in q for q in quotes)


def test_compact_package_preserves_unfilled_placeholders_and_unattached():
    from legal_checker.modules.compliance.llm_observations import _compact_source_view

    pkg = {
        "criterion": {"tieu_chi_id": "TC_TEST_01"},
        "document_structure_summary": {
            "top_sections": ["Dieu 1"],
            "unattached_referenced_documents": ["Phụ lục 02"],
            "unfilled_placeholders_in_selected_chunks": [
                {"doan_id": "D1", "page_start": 2, "quote": "Mức phạt: ...... %"}
            ],
        },
    }
    compact = _compact_source_view(pkg, {})
    dss = compact["document_structure_summary"]
    assert dss["unattached_referenced_documents"] == ["Phụ lục 02"]
    assert len(dss["unfilled_placeholders_in_selected_chunks"]) == 1

    # Also preserved when ONLY unfilled_placeholders_in_selected_chunks is present.
    pkg_only_ph = {
        "criterion": {"tieu_chi_id": "TC_TEST_02"},
        "document_structure_summary": {
            "top_sections": ["Dieu 1"],
            "unattached_referenced_documents": [],
            "unfilled_placeholders_in_selected_chunks": [
                {"doan_id": "D2", "page_start": 3, "quote": "Ngày hiệu lực: [●]"}
            ],
        },
    }
    compact2 = _compact_source_view(pkg_only_ph, {})
    assert "unfilled_placeholders_in_selected_chunks" in compact2["document_structure_summary"]
    assert "unattached_referenced_documents" not in compact2["document_structure_summary"]


def test_pdf_typography_extraction_and_profile_facts_grounding():
    pymupdf = pytest.importorskip("pymupdf")
    from legal_checker.modules.documents.chunker import chunk_document
    from legal_checker.modules.documents.parser import PdfTextReader
    from legal_checker.modules.documents.profile_extractor import extract_profile

    def _make_pdf(font_size: float, rgb: tuple[float, float, float]) -> bytes:
        doc = pymupdf.open()
        page = doc.new_page()
        page.insert_text(
            (72, 72),
            "HOP DONG MUA BAN CAN HO CHUNG CU\n"
            "Dieu 1. Gia ban can ho va tien do thanh toan theo quy dinh phap luat.\n"
            "Dieu 2. Quyen va nghia vu cua Ben Ban va Ben Mua trong giao dich nha o.",
            fontsize=font_size,
            color=rgb,
        )
        data = doc.tobytes()
        doc.close()
        return data

    # High-contrast 13pt black-on-white PDF
    dark_pdf = _make_pdf(13.0, (0.0, 0.0, 0.0))
    doc_dark = PdfTextReader().extract(dark_pdf, "application/pdf")
    assert doc_dark.typography is not None
    assert doc_dark.typography.body_min_font_size_pt >= 12.5
    assert doc_dark.typography.median_font_size_pt >= 12.5
    assert doc_dark.typography.contrast_ok is True
    assert doc_dark.typography.contrast_p05_ratio >= 20.0

    chunks = chunk_document(doc_dark, hop_dong_id="HD_TYPO", version="v1", max_chars=3000)
    prof = extract_profile(
        chunks, hop_dong_id="HD_TYPO", version="v1", typography=doc_dark.typography
    )
    facts_by_name = {f.ten_truong: f for f in prof.facts}
    ev_by_id = {e.bang_chung_id: e for e in prof.evidence}
    chunk_by_id = {c.doan_id: c for c in chunks}
    assert facts_by_name["pdf_text_background_contrast_ok"].gia_tri_chuan_json is True
    assert float(facts_by_name["pdf_body_min_font_size_pt"].gia_tri_chuan_json) >= 12.5
    for fname in (
        "pdf_body_min_font_size_pt",
        "pdf_median_font_size_pt",
        "pdf_text_background_contrast_ratio",
        "pdf_text_background_contrast_ok",
    ):
        fact = facts_by_name[fname]
        assert fact.evidence_ids
        ev = ev_by_id[fact.evidence_ids[0]]
        ch = chunk_by_id[ev.doan_id]
        assert ch.noi_dung[ev.ky_tu_bat_dau : ev.ky_tu_ket_thuc] == ev.trich_dan

    # Low-contrast light-gray 10pt PDF
    faint_pdf = _make_pdf(10.0, (0.8, 0.8, 0.8))
    doc_faint = PdfTextReader().extract(faint_pdf, "application/pdf")
    assert doc_faint.typography is not None
    assert doc_faint.typography.body_min_font_size_pt <= 10.5
    assert doc_faint.typography.contrast_ok is False
    assert doc_faint.typography.contrast_p05_ratio < 4.5


def test_source_verifier_has_no_hardcoded_warranty_criterion_id():
    import inspect

    from legal_checker.modules.compliance import source_verifier

    assert "TC_PV_HYC053_01" not in inspect.getsource(source_verifier)


def test_bind_maintenance_ratio_2024_schema_and_deposit_price_schema_driven():
    from legal_checker.modules.compliance.numeric_rules import evaluate_numeric_for_criterion
    from legal_checker.modules.compliance.source_bindings import (
        bind_deposit_price,
        bind_maintenance_ratio,
    )

    # 1. 2024 Housing Law maintenance schema (separate_from_sale_price=True, schema-driven!)
    nr_2024 = {
        "scope": "DEVELOPER_SALE_MULTIPLE_OWNERS_NEW_RULES",
        "maintenance_ratio": "0.02",
        "separate_from_sale_price": True,
    }
    knowledge_2024 = SimpleNamespace(
        decision=lambda cid, f: {
            "quy_tac_id": "R24",
            "tieu_chi_id": cid,
            "finding": f,
            "rule_version": "V24",
            "dieu_kien_json": {
                "enabled": True,
                "predicate": "2%",
                "gate": {},
                "numeric_rule": nr_2024,
            },
        }
    )
    rec = SimpleNamespace(
        facts={"assessment_mode": "DRAFT_REVIEW", "contract_source_sha256": "a" * 64},
        gates=SimpleNamespace(evidence_conflict=False),
    )
    sources = {
        "gia_ban": ({"so_tien": "2000000000", "don_vi": "VND"}, []),
        "maintenance_amount": (
            "40000000",
            [SimpleNamespace(trich_dan="Kinh phí bảo trì 40000000 VND nộp ngoài giá bán căn hộ.")],
        ),
        "maintenance_percent": ("2", []),
        "maintenance_base_reference": ("STATED_SALE_PRICE", []),
    }
    bind_maintenance_ratio(rec, {"tieu_chi_id": "TC_ANY_NEW_LAW"}, sources, knowledge_2024)
    assert evaluate_numeric_for_criterion(nr_2024, rec.facts, facts_verified=True) is True

    # 2. DEPOSIT_PRICE schema-driven binding
    nr_dep = {
        "denominator": "sale_price",
        "deposit_lte_ratio": "0.05",
        "eligible_before_collection": True,
    }
    knowledge_dep = SimpleNamespace(
        decision=lambda cid, f: {
            "quy_tac_id": "RD",
            "tieu_chi_id": cid,
            "finding": f,
            "rule_version": "VD",
            "dieu_kien_json": {
                "enabled": True,
                "predicate": "price",
                "gate": {},
                "numeric_rule": nr_dep,
            },
        }
    )
    rec_dep = SimpleNamespace(
        facts={"assessment_mode": "DRAFT_REVIEW", "contract_source_sha256": "b" * 64},
        gates=SimpleNamespace(evidence_conflict=False),
    )
    bind_deposit_price(
        rec_dep,
        {"tieu_chi_id": "TC_APT_DEPOSIT_PRICE", "pham_vi_kiem_tra": "CONTRACT_TEXT"},
        {"gia_ban": ({"so_tien": "2000000000", "don_vi": "VND"}, [])},
        knowledge_dep,
    )
    assert evaluate_numeric_for_criterion(nr_dep, rec_dep.facts, facts_verified=True) is True


def test_extract_payment_schedule_signal_detects_cap_breaches_and_passes_compliant():
    from legal_checker.modules.compliance.consistency_context import (
        _criterion_matches_signal,
        _extract_payment_schedule_signal,
    )

    compliant_chunks = [
        SimpleNamespace(
            doan_id="C1",
            page_start=3,
            noi_dung=(
                "Đợt 1: thanh toán 30% giá trị hợp đồng khi ký hợp đồng.\n"
                "Đợt 2: thanh toán 20% giá trị hợp đồng khi đổ sàn tầng 5.\n"
                "Đợt 3: thanh toán 20% giá trị hợp đồng khi cất nóc.\n"
                "Đợt 4: thanh toán 25% giá trị hợp đồng khi nhận bàn giao căn hộ.\n"
                "Đợt 5: thanh toán 5% giá trị hợp đồng khi được cấp Giấy chứng nhận.\n"
            ),
        )
    ]
    assert _extract_payment_schedule_signal(compliant_chunks) is None

    breach_chunks = [
        SimpleNamespace(
            doan_id="C2",
            page_start=4,
            noi_dung=(
                "Đợt 1: thanh toán 35% giá trị hợp đồng khi ký hợp đồng.\n"
                "Đợt 2: thanh toán 40% giá trị hợp đồng khi cất nóc.\n"
                "Đợt 3: thanh toán 25% giá trị hợp đồng khi nhận bàn giao căn hộ.\n"
            ),
        )
    ]
    sig = _extract_payment_schedule_signal(breach_chunks)
    assert sig is not None
    assert sig["type"] == "PAYMENT_SCHEDULE_CAP_EXCEEDED"
    assert "35%" in sig["detail"]
    assert "75%" in sig["detail"]
    assert "100%" in sig["detail"]
    assert _criterion_matches_signal(
        "PAYMENT_SCHEDULE_CAP_EXCEEDED",
        "Phần giá trị còn lại chỉ đến hạn thanh toán khi cấp Giấy chứng nhận.",
    )
    assert not _criterion_matches_signal(
        "PAYMENT_SCHEDULE_CAP_EXCEEDED",
        "Thời hạn bảo hành nhà chung cư tối thiểu 60 tháng.",
    )


def test_prohibited_clause_receives_same_topic_unfair_risk_without_literal_overlap():
    from legal_checker.modules.compliance.document_risk_scan import (
        DocumentRiskMap,
        FlaggedClause,
    )

    flagged = [
        FlaggedClause(
            doan_id="D_CUT",
            page_start=8,
            page_end=8,
            chunk_order=8,
            summary="Bên Bán được ngừng cung cấp điện, nước nếu Bên Mua chậm đóng phí.",
            topic="PENALTY_AND_TERMINATION",
            risk_kind="PROHIBITED_OR_UNFAIR",
        ),
        FlaggedClause(
            doan_id="D_BLANK",
            page_start=9,
            page_end=9,
            chunk_order=9,
            summary="Ô trống tiến độ thanh toán chưa điền ngày.",
            topic="PENALTY_AND_TERMINATION",
            risk_kind="INCOMPLETE_OR_BLANK",
        ),
        FlaggedClause(
            doan_id="D_ARB",
            page_start=10,
            page_end=10,
            chunk_order=10,
            summary="Mọi tranh chấp giải quyết tại trọng tài thương mại ở nước ngoài.",
            topic="PENALTY_AND_TERMINATION",
            risk_kind="PROHIBITED_OR_UNFAIR",
        ),
    ]
    risk_map = DocumentRiskMap(flagged=flagged, model_versions=["M"], calls=1, diagnostic={})
    knowledge = SimpleNamespace(
        versions={"PV_1": {"requirement_id": "REQ_1"}},
        tables={
            "yeu_cau_phap_ly": [
                {"requirement_id": "REQ_1", "ten_nhom_yeu_cau": "Bảo vệ quyền lợi người tiêu dùng"},
            ],
            "quy_tac_quyet_dinh": [],
        },
        criteria_for=lambda _v: [
            {
                "tieu_chi_id": "TC_IMBALANCE",
                "requirement_version_id": "PV_1",
                "loai_kiem_tra": "PROHIBITED_CLAUSE",
                "noi_dung": "Không có điều khoản gây mất cân bằng về quyền và nghĩa vụ của NTD.",
            },
            {
                "tieu_chi_id": "TC_CONTENT_ONLY",
                "requirement_version_id": "PV_1",
                "loai_kiem_tra": "NOI_DUNG_BAT_BUOC",
                "noi_dung": "Ghi rõ địa chỉ trụ sở và mã số thuế của các bên.",
            },
        ],
    )
    reqs = [
        SimpleNamespace(
            yeu_cau_ca_id="YC_1", version_status="RESOLVED", requirement_version_id="PV_1"
        )
    ]
    cands, sigs = risk_map.match_criteria(reqs, knowledge)
    # Abstract PROHIBITED_CLAUSE receives same-topic PROHIBITED_OR_UNFAIR without literal overlap.
    assert "D_CUT" in cands[("YC_1", "TC_IMBALANCE")]
    # Disjoint arbitration subtopic and INCOMPLETE_OR_BLANK remain blocked.
    assert "D_ARB" not in cands[("YC_1", "TC_IMBALANCE")]
    assert "D_BLANK" not in cands[("YC_1", "TC_IMBALANCE")]
    # Non-PROHIBITED_CLAUSE still requires lexical grounding.
    assert "TC_CONTENT_ONLY" not in sigs


def test_pre_gcn_full_payment_multiline_signal_and_adverse_retrieval_cues():
    from legal_checker.modules.compliance.consistency_context import (
        _build_doc_index,
        _criterion_matches_signal,
    )
    from legal_checker.modules.retrieval.service import facet_queries

    chunks = [
        SimpleNamespace(
            doan_id="D_GCN",
            page_start=12,
            section_path="Điều 5",
            noi_dung=(
                "o) Trường hợp Bên mua được coi như tự nguyện đi làm\n"
                "Giấy chứng nhận hoặc có đơn yêu cầu tự thực hiện thủ tục đề nghị cấp\n"
                "Giấy chứng nhận, Bên bán chỉ cung cấp hồ sơ khi Bên mua đã thanh toán\n"
                "đủ 100% giá bán căn hộ."
            ),
        )
    ]
    doc_index = _build_doc_index(chunks, {})
    sig_types = {s["type"] for s in doc_index["signals"]}
    assert "PRE_GCN_FULL_PAYMENT_CONDITION" in sig_types
    assert _criterion_matches_signal(
        "PRE_GCN_FULL_PAYMENT_CONDITION",
        "Không thu quá 95% giá trị hợp đồng khi chưa được cấp Giấy chứng nhận.",
    )
    assert _criterion_matches_signal(
        "PRE_GCN_FULL_PAYMENT_CONDITION",
        "Không buộc người tiêu dùng tuân thủ nghĩa vụ ngay cả khi bên bán "
        "không hoàn thành nghĩa vụ.",
    )

    qs = facet_queries(
        {
            "tieu_chi_id": "TC_TEST",
            "noi_dung": "Không được quy định chế tài bất lợi hơn cho người tiêu dùng.",
            "loai_kiem_tra": "PROHIBITED_CLAUSE",
        }
    )
    assert len(qs) == 2
    assert "ngừng cung cấp điện nước" in qs[1]


def test_adverse_evidence_instructions_allow_general_consumer_prohibited_scope():
    from legal_checker.modules.compliance.adverse_evidence import INSTRUCTIONS as ADV_INSTR
    from legal_checker.modules.compliance.llm_observations import INSTRUCTIONS as OBS_INSTR

    assert "KHÔNG trả UNSUPPORTED" in ADV_INSTR
    assert "PRE_GCN_FULL_PAYMENT_CONDITION" in OBS_INSTR
    assert "không dùng UNKNOWN thay cho VIOLATED" in OBS_INSTR
    assert "Mẫu 01 NĐ 02/2022" in OBS_INSTR


def test_bind_maintenance_ratio_blocks_vat_inclusive_sale_price():
    from legal_checker.modules.compliance.source_bindings import bind_maintenance_ratio

    nr_2014 = {
        "scope": "DEVELOPER_SALE_MULTIPLE_OWNERS",
        "denominator": "apartment_value",
        "maintenance_ratio": "0.02",
    }
    knowledge = SimpleNamespace(
        decision=lambda cid, f: {
            "quy_tac_id": "R14",
            "tieu_chi_id": cid,
            "finding": f,
            "rule_version": "V14",
            "dieu_kien_json": {
                "enabled": True,
                "predicate": "2%",
                "gate": {},
                "numeric_rule": nr_2014,
            },
        }
    )
    rec = SimpleNamespace(
        facts={"assessment_mode": "DRAFT_REVIEW", "contract_source_sha256": "c" * 64},
        gates=SimpleNamespace(evidence_conflict=False),
    )
    vat_sources = {
        "gia_ban": (
            {"so_tien": "1996800000", "don_vi": "VND"},
            [
                SimpleNamespace(
                    trich_dan="Tổng giá bán căn hộ đã bao gồm thuế GTGT: 1.996.800.000 VND"
                )
            ],
        ),
        "maintenance_amount": (
            "39936000",
            [SimpleNamespace(trich_dan="Kinh phí bảo trì 39.936.000 VND.")],
        ),
        "maintenance_percent": ("2", []),
        "maintenance_base_reference": ("STATED_SALE_PRICE", []),
    }
    bind_maintenance_ratio(rec, {"tieu_chi_id": "TC_MAINT_VAT"}, vat_sources, knowledge)
    assert "apartment_value" not in rec.facts
    assert "VAT-exclusive" in rec.facts.get("numeric_binding_issue", "")
