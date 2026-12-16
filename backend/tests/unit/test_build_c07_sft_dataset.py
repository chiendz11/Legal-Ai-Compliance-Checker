"""Offline unit tests for clean DEV C07 SFT dataset builder."""

import json
import sys
from pathlib import Path

from legal_checker.modules.compliance.adverse_evidence import SupportCheck

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.build_c07_sft_dataset import (  # noqa: E402
    HOLDOUT_CASE_IDS,
    CaseOracleRecorder,
    _fdr_oracle_matrix_from_schema,
    balance_and_split_records,
    build_semantic_target,
    resolve_fdr_criterion_ids,
    select_clean_dev_cases,
    shard_cases,
)


def test_select_clean_dev_cases_keeps_disjoint_groups_and_prioritizes_rare():
    rows = []
    for g in range(1, 11):
        gid = f"G_{g:02d}"
        rows.append(
            {
                "case_id": f"CA_{g}_A",
                "group_id": gid,
                "rare_count": 1,
                "source_sha256": "a",
                "pdf": "a.pdf",
                "criteria_map": {},
            }
        )
        rows.append(
            {
                "case_id": f"CA_{g}_B",
                "group_id": gid,
                "rare_count": 10 if g <= 4 else 2,
                "source_sha256": "b",
                "pdf": "b.pdf",
                "criteria_map": {},
            }
        )
    selected, train_groups, eval_groups = select_clean_dev_cases(
        rows, per_group=1, eval_groups=2, extra_rare_cases=2, seed=42
    )
    assert not (train_groups & eval_groups)
    assert len(eval_groups) == 2
    assert len(train_groups) == 8
    assert len(selected) == 12
    assert {r["case_id"] for r in selected}.isdisjoint(HOLDOUT_CASE_IDS)


def test_build_semantic_target_aligns_quotes_and_rejects_ungrounded_satisfied():
    payload = {
        "criterion": {"tieu_chi_id": "TC_01"},
        "selected_contract_evidence": [
            {"doan_id": "D1", "page_start": 3, "page_end": 3},
        ],
        "quote_catalog": [
            {
                "doan_id": "D1",
                "quotes": [
                    {
                        "quote_id": "Q1",
                        "text": "Bên Bán không được tự ý thay đổi giá bán căn hộ đã thỏa thuận.",
                    }
                ],
            }
        ],
        "external_registry_metadata_only": [
            {"bang_chung_id": "DOCREVIEW_001", "external_alias": "E1"}
        ],
    }
    satisfied_gold = {
        "disposition": "ASSESSED",
        "finding": "SATISFIED",
        "reason": "Hợp đồng quy định rõ Bên Bán không tự ý thay đổi giá.",
        "evidence": [{"page": 3, "quote": "Bên Bán không được tự ý thay đổi giá bán căn hộ"}],
    }
    res = build_semantic_target(payload, satisfied_gold)
    assert res is not None
    assert res["proposed_finding"] == "SATISFIED"
    assert res["missing_conditions"] == []
    assert res["evidence"][0]["quote_id"] == "Q1"
    assert res["evidence"][0]["trich_dan"] == ""
    assert res["evidence"][0]["ky_tu_bat_dau"] is None
    assert "Gợi ý sửa:" not in res["giai_thich"]

    violated_gold = {
        "disposition": "ASSESSED",
        "finding": "VIOLATED",
        "reason": "Điều khoản cho phép Bên Bán tự ý thay đổi giá bán căn hộ.",
        "evidence": [{"page": 3, "quote": "Bên Bán không được tự ý thay đổi giá bán căn hộ"}],
    }
    res_vio = build_semantic_target(
        {
            **payload,
            "decision_rules": {
                "SATISFIED": {"conditions": {"predicate": "Không tự ý tăng giá bán căn hộ"}}
            },
        },
        violated_gold,
    )
    assert res_vio is not None
    assert res_vio["proposed_finding"] == "VIOLATED"
    assert res_vio["missing_conditions"] == []
    assert "Gợi ý sửa:" in res_vio["giai_thich"]

    # Compact ORDERED_QUOTE_LINES_V1 shape: [[quote_id, text], [None, "..."]]
    compact_payload = {
        **payload,
        "quote_catalog": [
            {
                "doan_id": "D1",
                "quotes": [
                    [None, "\n"],
                    ["Q1", "Bên Bán không được tự ý thay đổi giá bán căn hộ đã thỏa thuận."],
                ],
            }
        ],
    }
    res_compact = build_semantic_target(compact_payload, satisfied_gold)
    assert res_compact is not None
    assert res_compact["evidence"][0]["quote_id"] == "Q1"
    assert res_compact["evidence"][0]["trich_dan"] == ""

    ungrounded = {
        "disposition": "ASSESSED",
        "finding": "VIOLATED",
        "reason": "Điều khoản không có trong ngữ cảnh.",
        "evidence": [{"page": 99, "quote": "Một câu hoàn toàn khác không xuất hiện trong D1"}],
    }
    assert build_semantic_target(payload, ungrounded) is None

    missing_gold = {
        "disposition": "ASSESSED",
        "finding": "MISSING",
        "reason": "Thiếu nội dung kỳ hạn tiền gửi trong toàn bộ hợp đồng.",
        "evidence": [],
    }
    res_missing = build_semantic_target(payload, missing_gold)
    assert res_missing is not None
    assert res_missing["external_evidence_ids"] == ["E1"]
    assert res_missing["missing_conditions"] == [missing_gold["reason"]]


def test_balance_and_split_records_keeps_all_rare_and_caps_majority():
    records = []
    for i in range(5):
        records.append(
            {
                "messages": [],
                "metadata": {
                    "case_id": f"C_{i}",
                    "group_id": "G_EVAL" if i == 0 else f"G_T_{i}",
                    "criterion_id": f"K_{i}",
                    "finding": "SATISFIED",
                },
            }
        )
    # Build 2000 SATISFIED + 100 VIOLATED + 50 MISSING in train
    big_records = list(records[:1])
    for idx in range(2000):
        big_records.append(
            {
                "messages": [],
                "metadata": {
                    "case_id": f"CS_{idx % 20}",
                    "group_id": "G_TRAIN",
                    "criterion_id": f"CR_{idx % 40}",
                    "finding": "SATISFIED",
                },
            }
        )
    for idx in range(100):
        big_records.append(
            {
                "messages": [],
                "metadata": {
                    "case_id": f"CV_{idx % 10}",
                    "group_id": "G_TRAIN",
                    "criterion_id": f"CRV_{idx % 10}",
                    "finding": "VIOLATED",
                },
            }
        )
    for idx in range(50):
        big_records.append(
            {
                "messages": [],
                "metadata": {
                    "case_id": f"CM_{idx % 5}",
                    "group_id": "G_TRAIN",
                    "criterion_id": f"CRM_{idx % 5}",
                    "finding": "MISSING",
                },
            }
        )
    train_recs, eval_recs = balance_and_split_records(big_records, eval_groups={"G_EVAL"})
    assert len(eval_recs) == 1
    assert sum(1 for r in train_recs if r["metadata"]["finding"] == "VIOLATED") == 100
    assert sum(1 for r in train_recs if r["metadata"]["finding"] == "MISSING") == 50
    assert sum(1 for r in train_recs if r["metadata"]["finding"] == "SATISFIED") <= 1400


def test_fdr_oracle_matrix_and_adverse_recorder():
    lookup = {
        "by_text": {
            "ben ban khong duoc cham dut trai phep": [("TC_PROHIB", "PROHIBITED_CLAUSE")],
            "phai ghi ro dien tich thong thuy": [("TC_MAND_OK", "NOI_DUNG_BAT_BUOC")],
            "phai ghi ro thoi han ban giao": [("TC_MAND_MISS", "NOI_DUNG_BAT_BUOC")],
        },
        "cond_by_text": {
            "co thoa thuan phat vi pham hop dong giua cac ben": ["TC_PV_DS418_01"],
        },
    }
    criteria_map = {
        "TC_PROHIB": {
            "disposition": "ASSESSED",
            "finding": "VIOLATED",
            "reason": "Bên Bán tự ý chấm dứt không cần điều kiện.",
            "evidence": [{"page": 2, "quote": "Bên Bán có quyền đơn phương chấm dứt ngay lập tức"}],
        },
        "TC_MAND_OK": {
            "disposition": "ASSESSED",
            "finding": "SATISFIED",
            "reason": "Có diện tích thông thủy 75 m2.",
            "evidence": [{"page": 2, "quote": "Diện tích thông thủy căn hộ là 75 m2"}],
        },
        "TC_MAND_MISS": {
            "disposition": "ASSESSED",
            "finding": "MISSING",
            "reason": "Thiếu thời hạn bàn giao.",
            "evidence": [],
        },
        "TC_PV_DS418_01": {
            "disposition": "ASSESSED",
            "finding": "SATISFIED",
            "reason": "Có điều khoản phạt vi phạm.",
            "evidence": [{"page": 2, "quote": "Phạt vi phạm 8% giá trị phần nghĩa vụ bị vi phạm"}],
        },
    }
    assert resolve_fdr_criterion_ids(
        {"meaning": "PROHIBITED_CLAUSE", "criterion": "Bên bán không được chấm dứt trái phép"},
        lookup,
    ) == ["TC_PROHIB"]

    fdr_payload = {
        "batch_id": "B1",
        "chunks": [
            {
                "chunk_alias": "D1",
                "page_start": 2,
                "page_end": 2,
                "text": (
                    "Bên Bán có quyền đơn phương chấm dứt ngay lập tức. "
                    "Diện tích thông thủy căn hộ là 75 m2. "
                    "Phạt vi phạm 8% giá trị phần nghĩa vụ bị vi phạm."
                ),
            }
        ],
        "criteria": [
            {
                "criterion_alias": "C1",
                "meaning": "PROHIBITED_CLAUSE",
                "criterion": "Bên bán không được chấm dứt trái phép",
            },
            {
                "criterion_alias": "C2",
                "meaning": "MANDATORY_CONTENT",
                "criterion": "Phải ghi rõ diện tích thông thủy",
            },
            {
                "criterion_alias": "C3",
                "meaning": "MANDATORY_CONTENT",
                "criterion": "Phải ghi rõ thời hạn bàn giao",
            },
            {
                "criterion_alias": "C4",
                "meaning": "LOCAL_CONDITION",
                "criterion": "Có thỏa thuận phạt vi phạm hợp đồng giữa các bên.",
            },
        ],
    }
    matrix, all_ok = _fdr_oracle_matrix_from_schema(
        fdr_payload, {}, criteria_map, criterion_lookup=lookup
    )
    assert all_ok is True
    assert matrix["reviewed_chunks"] == ["D1"]
    by_alias = {c["criterion_alias"]: c for c in matrix["checks"]}
    assert by_alias["C1"]["assessment"] == "PRESENT"
    assert by_alias["C2"]["assessment"] == "PRESENT"
    assert by_alias["C3"]["assessment"] == "ABSENT"
    assert by_alias["C4"]["assessment"] == "PRESENT"

    rec = CaseOracleRecorder(
        case_id="CA_TEST",
        group_id="G_TEST",
        criteria_map=criteria_map,
        criterion_lookup=lookup,
    )
    rec.complete(
        None,
        instructions="FDR",
        payload=fdr_payload,
        schema={"type": "object"},
        prompt_version="C07_FULL_DOCUMENT_REVIEW_V10",
        schema_version="DOCUMENT_REVIEW_V1",
    )
    adv_ok = rec.complete(
        None,
        instructions="ADV",
        payload={"criterion": {"tieu_chi_id": "TC_PROHIB"}, "quotes": {"E1": {"doan_id": "D1"}}},
        schema=SupportCheck.model_json_schema(),
        prompt_version="C07_ADVERSE_EVIDENCE_V1",
        schema_version="C07_ADVERSE_EVIDENCE_V1",
    )
    assert json.loads(adv_ok.content)["verdict"] == "SUPPORTED"
    # Synthetic negative from SATISFIED PROHIBITED_CLAUSE
    sat_prohib_criteria = {
        "TC_SAT_P": {
            "disposition": "ASSESSED",
            "finding": "SATISFIED",
            "reason": "Điều khoản hoàn toàn hợp pháp.",
            "evidence": [{"page": 1, "quote": "Phạt chậm nộp áp dụng đều cho hai bên"}],
        }
    }
    rec2 = CaseOracleRecorder(
        case_id="CA_TEST2",
        group_id="G_TEST2",
        criteria_map=sat_prohib_criteria,
        criterion_lookup=lookup,
    )
    rec2.complete(
        None,
        instructions="SEM",
        payload={
            "criterion": {"tieu_chi_id": "TC_SAT_P", "loai_kiem_tra": "PROHIBITED_CLAUSE"},
            "decision_rules": {"VIOLATED": {"predicate": "Cấm thu quá mức"}},
            "selected_contract_evidence": [{"doan_id": "D1", "page_start": 1, "page_end": 1}],
            "quote_catalog": [
                {
                    "doan_id": "D1",
                    "quotes": [["Q1", "Phạt chậm nộp áp dụng đều cho hai bên"]],
                }
            ],
        },
        schema={"type": "object"},
        prompt_version="C07_SEMANTIC_V22",
        schema_version="SEM",
    )
    assert [r["metadata"]["finding"] for r in rec.records] == ["FDR_PRESENT", "ADVERSE_SUPPORTED"]
    assert [r["metadata"]["finding"] for r in rec2.records] == ["SATISFIED", "ADVERSE_UNSUPPORTED"]
    adv_payload_rec2 = json.loads(rec2.records[1]["messages"][1]["content"])
    assert "Điều khoản hoàn toàn hợp pháp." not in adv_payload_rec2["proposed_explanation"]


def test_fdr_oracle_marks_unknown_as_uncertain_not_absent():
    lookup = {
        "by_text": {
            "ben ban khong duoc cham dut trai phep": [("TC_PROHIB_UNK", "PROHIBITED_CLAUSE")],
            "phai ghi ro dien tich so huu rieng": [("TC_MAND_UNK", "NOI_DUNG_BAT_BUOC")],
        },
        "cond_by_text": {},
    }
    criteria_map = {
        "TC_PROHIB_UNK": {
            "disposition": "ASSESSED",
            "finding": "UNKNOWN",
            "reason": "Điều khoản có ngoại lệ chưa rõ phạm vi lỗi bên bán.",
            "evidence": [
                {"page": 2, "quote": "Bên Bán không chịu trách nhiệm nếu bên mua chậm thanh toán"}
            ],
        },
        "TC_MAND_UNK": {
            "disposition": "ASSESSED",
            "finding": "UNKNOWN",
            "reason": "Có đề cập sở hữu riêng nhưng thiếu diện tích cụ thể.",
            "evidence": [
                {"page": 2, "quote": "Phần sở hữu riêng của bên bán gồm các khu vực để trống"}
            ],
        },
    }
    fdr_payload = {
        "batch_id": "B1",
        "chunks": [
            {
                "chunk_alias": "D1",
                "page_start": 2,
                "page_end": 2,
                "text": (
                    "Bên Bán không chịu trách nhiệm nếu bên mua chậm thanh toán. "
                    "Phần sở hữu riêng của bên bán gồm các khu vực để trống."
                ),
            }
        ],
        "criteria": [
            {
                "criterion_alias": "C1",
                "meaning": "PROHIBITED_CLAUSE",
                "criterion": "Bên bán không được chấm dứt trái phép",
            },
            {
                "criterion_alias": "C2",
                "meaning": "MANDATORY_CONTENT",
                "criterion": "Phải ghi rõ diện tích sở hữu riêng",
            },
        ],
    }
    matrix, all_ok = _fdr_oracle_matrix_from_schema(
        fdr_payload, {}, criteria_map, criterion_lookup=lookup
    )
    assert all_ok is True
    by_alias = {c["criterion_alias"]: c for c in matrix["checks"]}
    assert by_alias["C1"]["assessment"] == "UNCERTAIN"
    assert by_alias["C1"]["candidate_chunk_aliases"] == []
    assert by_alias["C2"]["assessment"] == "UNCERTAIN"
    assert by_alias["C2"]["candidate_chunk_aliases"] == []


def test_adverse_synthetic_negative_covers_all_types_without_leakage():
    criteria_map = {
        "TC_COND_SAT": {
            "disposition": "ASSESSED",
            "finding": "SATISFIED",
            "reason": "Hợp đồng tuân thủ đúng thời hạn thông báo 30 ngày.",
            "evidence": [{"page": 1, "quote": "Thông báo trước ít nhất 30 ngày"}],
        },
        "TC_MAND_UNK": {
            "disposition": "ASSESSED",
            "finding": "UNKNOWN",
            "reason": "Điều 5 có đề cập nhưng mức phạt để trống.",
            "evidence": [{"page": 1, "quote": "Mức phạt áp dụng là ..."}],
        },
    }
    rec = CaseOracleRecorder(case_id="CA_SYN", group_id="G_SYN", criteria_map=criteria_map)
    rec.complete(
        None,
        instructions="SEM",
        payload={
            "criterion": {
                "tieu_chi_id": "TC_COND_SAT",
                "loai_kiem_tra": "DOI_CHIEU_CO_DIEU_KIEN",
                "noi_dung": "Thời hạn thông báo bàn giao",
            },
            "decision_rules": {
                "VIOLATED": {"conditions": {"predicate": "Cấm thông báo dưới 15 ngày"}}
            },
            "selected_contract_evidence": [{"doan_id": "D1", "page_start": 1, "page_end": 1}],
            "quote_catalog": [
                {"doan_id": "D1", "quotes": [["Q1", "Thông báo trước ít nhất 30 ngày"]]}
            ],
        },
        schema={"type": "object"},
        prompt_version="C07_SEMANTIC_V22",
        schema_version="SEM",
    )
    rec.complete(
        None,
        instructions="SEM",
        payload={
            "criterion": {
                "tieu_chi_id": "TC_MAND_UNK",
                "loai_kiem_tra": "NOI_DUNG_BAT_BUOC",
                "noi_dung": "Phải ghi rõ mức phạt",
            },
            "decision_rules": {"VIOLATED": {"predicate": "Mức phạt trái quy định"}},
            "selected_contract_evidence": [{"doan_id": "D1", "page_start": 1, "page_end": 1}],
            "quote_catalog": [{"doan_id": "D1", "quotes": [["Q1", "Mức phạt áp dụng là ..."]]}],
        },
        schema={"type": "object"},
        prompt_version="C07_SEMANTIC_V22",
        schema_version="SEM",
    )
    assert [r["metadata"]["finding"] for r in rec.records] == [
        "SATISFIED",
        "ADVERSE_UNSUPPORTED",
        "UNKNOWN",
        "ADVERSE_UNCERTAIN",
    ]
    assert rec.records[1]["metadata"]["loai_kiem_tra"] == "DOI_CHIEU_CO_DIEU_KIEN"
    assert rec.records[3]["metadata"]["loai_kiem_tra"] == "NOI_DUNG_BAT_BUOC"
    p_unsup = json.loads(rec.records[1]["messages"][1]["content"])
    p_unc = json.loads(rec.records[3]["messages"][1]["content"])
    sat_reason = "Hợp đồng tuân thủ đúng thời hạn thông báo 30 ngày"
    assert sat_reason not in p_unsup["proposed_explanation"]
    assert "Cấm thông báo dưới 15 ngày" in p_unsup["proposed_explanation"]
    assert "Điều 5 có đề cập nhưng mức phạt để trống" not in p_unc["proposed_explanation"]


def test_multitask_balance_respects_fdr_and_adverse_caps():
    records = []
    for i in range(500):
        records.append(
            {
                "messages": [],
                "metadata": {
                    "case_id": f"CF_{i % 10}",
                    "group_id": f"G_T_{i % 25}",
                    "criterion_id": f"FDR_{i}",
                    "loai_kiem_tra": "FDR",
                    "task": "fdr",
                    "finding": "FDR_PRESENT",
                },
            }
        )
    for i in range(600):
        lbl = (
            "ADVERSE_SUPPORTED"
            if i % 3 == 0
            else ("ADVERSE_UNSUPPORTED" if i % 3 == 1 else "ADVERSE_UNCERTAIN")
        )
        records.append(
            {
                "messages": [],
                "metadata": {
                    "case_id": f"CA_{i % 10}",
                    "group_id": f"G_T_{i % 5}",
                    "criterion_id": f"ADV_{i}",
                    "loai_kiem_tra": "DOI_CHIEU_CO_DIEU_KIEN",
                    "task": "adverse",
                    "finding": lbl,
                },
            }
        )
    for i in range(320):
        records.append(
            {
                "messages": [],
                "metadata": {
                    "case_id": f"CV_{i % 10}",
                    "group_id": f"G_T_{i % 5}",
                    "criterion_id": f"VIO_{i}",
                    "loai_kiem_tra": "PROHIBITED_CLAUSE",
                    "task": "semantic",
                    "finding": "VIOLATED",
                },
            }
        )
    train_recs, eval_recs = balance_and_split_records(records, eval_groups={"G_EVAL"})
    assert eval_recs == []
    assert sum(1 for r in train_recs if r["metadata"]["finding"] == "FDR_PRESENT") == 420
    assert sum(1 for r in train_recs if r["metadata"]["finding"] == "ADVERSE_SUPPORTED") == 200
    assert sum(1 for r in train_recs if r["metadata"]["finding"] == "ADVERSE_UNSUPPORTED") == 200
    assert sum(1 for r in train_recs if r["metadata"]["finding"] == "ADVERSE_UNCERTAIN") == 120
    assert sum(1 for r in train_recs if r["metadata"]["finding"] == "VIOLATED") == 320


def test_reasoning_first_key_order_and_risk_scan_oracle():
    from legal_checker.modules.compliance.document_risk_scan import DocumentRiskScanBatch
    from legal_checker.modules.compliance.llm_contracts import SemanticProposal

    sem_keys = list(SemanticProposal.model_json_schema()["properties"].keys())
    assert sem_keys.index("giai_thich") < sem_keys.index("proposed_finding")
    adv_keys = list(SupportCheck.model_json_schema()["properties"].keys())
    assert adv_keys.index("explanation") < adv_keys.index("verdict")
    risk_keys = list(
        DocumentRiskScanBatch.model_json_schema()["$defs"]["RiskClauseItem"]["properties"].keys()
    )
    assert risk_keys.index("summary") < risk_keys.index("topic") < risk_keys.index("risk_kind")

    criteria_map = {
        "TC_BH": {
            "disposition": "ASSESSED",
            "finding": "VIOLATED",
            "reason": "Miễn trừ trách nhiệm bảo hành đối với lỗi bên thứ ba.",
            "evidence": [
                {"page": 5, "quote": "Bên Bán không chịu trách nhiệm bảo hành đối với bên thứ ba"}
            ],
        }
    }
    lookup = {
        "by_text": {},
        "by_id": {
            "TC_BH": {
                "tieu_chi_id": "TC_BH",
                "noi_dung": "Không được miễn trừ nghĩa vụ bảo hành nhà chung cư 60 tháng.",
                "loai_kiem_tra": "PROHIBITED_CLAUSE",
            }
        },
        "cond_by_text": {},
    }
    rec = CaseOracleRecorder(
        case_id="CA_RS",
        group_id="G_RS",
        criteria_map=criteria_map,
        criterion_lookup=lookup,
    )
    resp = rec.complete(
        None,
        instructions="RISK",
        payload={
            "batch_id": "R1",
            "chunks": [
                {
                    "chunk_alias": "D1",
                    "page_start": 5,
                    "page_end": 5,
                    "text": "Điều 9.7 Bên Bán không chịu trách nhiệm bảo hành đối với bên thứ ba.",
                }
            ],
        },
        schema=DocumentRiskScanBatch.model_json_schema(),
        prompt_version="C07_DOC_RISK_SCAN_V1",
        schema_version="DOCUMENT_RISK_SCAN_V1",
    )
    parsed = json.loads(resp.content)
    DocumentRiskScanBatch.model_validate(parsed)
    assert len(parsed["flagged_clauses"]) == 1
    assert parsed["flagged_clauses"][0]["chunk_alias"] == "D1"
    assert parsed["flagged_clauses"][0]["risk_kind"] == "EXEMPTION_OR_LIMITATION"
    assert [r["metadata"]["task"] for r in rec.records] == ["risk_scan"]
    assert [r["metadata"]["finding"] for r in rec.records] == ["RISK_SCAN_NONEMPTY"]


def test_build_semantic_target_enriches_checked_conditions_from_payload():
    payload = {
        "criterion": {
            "tieu_chi_id": "TC_PREC_01",
            "loai_kiem_tra": "DOI_CHIEU_CO_DIEU_KIEN",
            "noi_dung": "Mức phạt vi phạm hợp đồng không vượt quá ngưỡng luật định.",
        },
        "decision_rules": {
            "SATISFIED": {"conditions": {"predicate": "Mức phạt từ 8% trở xuống"}},
            "VIOLATED": {"conditions": {"predicate": "Mức phạt vượt quá 8%"}},
        },
        "cross_clause_consistency_signals": [
            {"type": "PENALTY_RATE_CONFLICT"},
            {"type": "DOCUMENT_PRECEDENCE_RULE"},
        ],
        "document_risk_signals": [{"risk_kind": "CONFLICT_OR_OVERRIDE", "doan_id": "D2"}],
        "selected_contract_evidence": [{"doan_id": "D2", "page_start": 9, "page_end": 9}],
        "quote_catalog": [
            {"doan_id": "D2", "quotes": [["Q1", "Phụ lục quy định mức phạt vi phạm là 15%."]]}
        ],
    }
    gold = {
        "disposition": "ASSESSED",
        "finding": "VIOLATED",
        "reason": "Phụ lục ưu tiên áp dụng quy định mức phạt 15% vượt trần 8%.",
        "evidence": [{"page": 9, "quote": "Phụ lục quy định mức phạt vi phạm là 15%"}],
    }
    res = build_semantic_target(payload, gold)
    assert res is not None
    assert len(res["checked_conditions"]) == 4
    joined = " | ".join(res["checked_conditions"])
    assert "TC_PREC_01 (DOI_CHIEU_CO_DIEU_KIEN)" in joined
    assert "Mức phạt vượt quá 8%" in joined
    assert "PENALTY_RATE_CONFLICT" in joined
    assert "Q1@D2" in joined


def test_shard_cases_partitions_disjointly_and_covers_all_selected():
    import pytest

    selected = [{"case_id": f"CA_{i:03d}"} for i in range(10)]
    shards = [shard_cases(selected, 3, w) for w in range(3)]
    seen_indices = [idx for s in shards for idx, _ in s]
    seen_ids = [c["case_id"] for s in shards for _, c in s]
    assert sorted(seen_indices) == list(range(1, 11))
    assert set(seen_ids) == {c["case_id"] for c in selected}
    assert len(seen_ids) == 10
    assert [c["case_id"] for _, c in shards[0]] == ["CA_000", "CA_003", "CA_006", "CA_009"]

    with pytest.raises(ValueError):
        shard_cases(selected, 0, 0)
    with pytest.raises(ValueError):
        shard_cases(selected, 3, 3)


def test_prohibited_clause_satisfied_masks_fdr_shortcut():
    from scripts.rebalance_c07_sft_dataset import to_evidence_first_record

    criteria_map = {
        "TC_PROHIB_01": {
            "disposition": "ASSESSED",
            "finding": "SATISFIED",
            "reason": "Điều khoản ghi rõ bên bán chịu trách nhiệm bảo hành theo luật định.",
            "evidence": [
                {"page": 1, "quote": "Bên Bán bảo hành căn hộ tối thiểu 60 tháng theo luật."}
            ],
        }
    }
    masked_count = 0
    for i in range(20):
        rec = CaseOracleRecorder(
            case_id=f"CA_MASK_{i:02d}",
            group_id=f"G_MASK_{i:02d}",
            criteria_map=criteria_map,
            include_multitask=False,
        )
        rec.complete(
            None,
            instructions="SEM",
            payload={
                "criterion": {"tieu_chi_id": "TC_PROHIB_01", "loai_kiem_tra": "PROHIBITED_CLAUSE"},
                "decision_rules": {"VIOLATED": {"predicate": "Cấm miễn trừ bảo hành"}},
                "selected_contract_evidence": [{"doan_id": "D1", "page_start": 1, "page_end": 1}],
                "quote_catalog": [
                    {
                        "doan_id": "D1",
                        "quotes": [["Q1", "Bên Bán bảo hành căn hộ tối thiểu 60 tháng theo luật."]],
                    }
                ],
                "backend_verification": {
                    "whole_contract_read": True,
                    "prohibited_clause_found": False,
                    "gates": {"coverage_complete": True, "absence_verified": True},
                    "facts": {"condition_review_assessment": "ABSENT"},
                },
            },
            schema={"type": "object", "properties": {"evidence": {}, "proposed_finding": {}}},
            prompt_version="C07_SEMANTIC_V22",
            schema_version="SEM",
        )
        user_payload = json.loads(rec.records[0]["messages"][1]["content"])
        bv = user_payload["backend_verification"]
        if "prohibited_clause_found" not in bv:
            masked_count += 1
            assert bv["gates"]["absence_verified"] is False
            assert bv["facts"]["condition_review_assessment"] in {"PRESENT", "UNCERTAIN"}

        # Also verify cached record masking via to_evidence_first_record.
        cached = {
            "messages": [
                {
                    "role": "system",
                    "content": "the requested schema:\n{}\nDo not include any explanation",
                },
                {
                    "role": "user",
                    "content": json.dumps(
                        {
                            "backend_verification": {
                                "whole_contract_read": True,
                                "prohibited_clause_found": False,
                                "facts": {"condition_review_assessment": "ABSENT"},
                            }
                        },
                        ensure_ascii=False,
                    ),
                },
                {
                    "role": "assistant",
                    "content": json.dumps({"proposed_finding": "SATISFIED", "evidence": []}),
                },
            ],
            "metadata": {
                "case_id": f"CA_MASK_{i:02d}",
                "criterion_id": "TC_PROHIB_01",
                "loai_kiem_tra": "PROHIBITED_CLAUSE",
                "task": "semantic",
                "finding": "SATISFIED",
            },
        }
        rewritten = to_evidence_first_record(cached)
        rewritten_bv = json.loads(rewritten["messages"][1]["content"])["backend_verification"]
        assert ("prohibited_clause_found" not in rewritten_bv) == (
            "prohibited_clause_found" not in bv
        )

    assert 8 <= masked_count <= 17


def test_synthetic_adverse_resolves_full_evidence_and_natural_prose():
    criteria_map = {
        "TC_PV_99": {
            "disposition": "ASSESSED",
            "finding": "SATISFIED",
            "reason": "Điều khoản hoàn trả đầy đủ tiền cọc khi bên bán vi phạm.",
            "evidence": [{"page": 2, "quote": "Bên Bán hoàn trả 100% tiền cọc nếu chậm bàn giao."}],
        }
    }
    rec = CaseOracleRecorder(
        case_id="CA_ADV_PROSE",
        group_id="G_ADV_PROSE",
        criteria_map=criteria_map,
    )
    rec.complete(
        None,
        instructions="SEM",
        payload={
            "criterion": {
                "tieu_chi_id": "TC_PV_99",
                "loai_kiem_tra": "PROHIBITED_CLAUSE",
                "noi_dung": "Không được tước quyền đòi lại tiền cọc của bên mua.",
            },
            "decision_rules": {"VIOLATED": {"predicate": "Cấm giữ lại tiền cọc trái luật"}},
            "cross_clause_consistency_signals": [{"type": "DEPOSIT_REFUND_CONSISTENT"}],
            "document_risk_signals": [{"risk_kind": "PENALTY_CAP", "doan_id": "D1"}],
            "selected_contract_evidence": [
                {"doan_id": "D1", "page_start": 2, "page_end": 2, "section_path": "Điều 5.2"}
            ],
            "quote_catalog": [
                {
                    "doan_id": "D1",
                    "quotes": [["Q1", "Bên Bán hoàn trả 100% tiền cọc nếu chậm bàn giao."]],
                }
            ],
        },
        schema={"type": "object"},
        prompt_version="C07_SEMANTIC_V22",
        schema_version="SEM",
    )
    assert [r["metadata"]["finding"] for r in rec.records] == ["SATISFIED", "ADVERSE_UNSUPPORTED"]
    sem_asst = json.loads(rec.records[0]["messages"][2]["content"])
    assert sem_asst["evidence"][0]["trich_dan"] == ""

    adv_payload = json.loads(rec.records[1]["messages"][1]["content"])
    assert "quote_id" not in adv_payload["quotes"]["E1"]
    assert (
        adv_payload["quotes"]["E1"]["trich_dan"]
        == "Bên Bán hoàn trả 100% tiền cọc nếu chậm bàn giao."
    )
    assert adv_payload["quotes"]["E1"]["ky_tu_bat_dau"] == 0
    assert adv_payload["cross_clause_consistency_signals"] == [
        {"type": "DEPOSIT_REFUND_CONSISTENT"}
    ]
    assert adv_payload["document_risk_signals"] == [{"risk_kind": "PENALTY_CAP", "doan_id": "D1"}]
    assert "Cấm giữ lại tiền cọc trái luật" in adv_payload["proposed_explanation"]
    assert "TC_PV_" not in adv_payload["proposed_explanation"]
    assert "D1" not in adv_payload["proposed_explanation"]
    assert "E1" not in adv_payload["proposed_explanation"]


def test_rebalance_group_dedup_and_hard_negative_priority():
    from scripts.rebalance_c07_sft_dataset import balance_token_filtered_v32

    rows = []
    # Build 4 distinct template groups x 3 near-duplicate cases each (12 rows for 1 criterion).
    # G0..G2 have high-signal hard negatives; G3 is easy boilerplate.
    for gid_idx in range(4):
        for var_idx in range(3):
            is_hard = gid_idx < 3
            user_json = (
                json.dumps(
                    {
                        "document_risk_signals": [{"risk_kind": "OVERRIDE", "doan_id": "D1"}],
                        "cross_clause_consistency_signals": [{"type": "CHECK"}],
                    },
                    ensure_ascii=False,
                )
                if is_hard
                else json.dumps({"document_risk_signals": []}, ensure_ascii=False)
            )
            text_row = (
                f"<|im_start|>user\n{user_json}<|im_end|>\n<|im_start|>assistant\n{{}}<|im_end|>"
            )
            rows.append(
                {
                    "text": text_row,
                    "token_len": 1000,
                    "metadata": {
                        "case_id": f"CA_{gid_idx}_{var_idx}",
                        "group_id": f"G_{gid_idx}",
                        "criterion_id": "TC_X",
                        "loai_kiem_tra": "NOI_DUNG_BAT_BUOC",
                        "task": "semantic",
                        "finding": "SATISFIED",
                    },
                }
            )
    kept = balance_token_filtered_v32(
        rows,
        caps=(("SATISFIED", 4, "lkt_criterion"),),
        seed=42,
        prioritize_dense_fdr=True,
    )
    assert len(kept) == 4
    # Must draw 1 case from each unique group_id before repeating any group_id.
    assert len({r["metadata"]["group_id"] for r in kept}) == 4
    hard_selected = sum(1 for r in kept if r["metadata"]["group_id"] != "G_3")
    assert hard_selected == 3


def test_build_onpolicy_adverse_record_from_fp():
    from scripts.build_c07_dpo_pairs import build_onpolicy_adverse_record_from_fp

    semantic_rec = {
        "messages": [
            {"role": "system", "content": "SYS"},
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "criterion": {
                            "tieu_chi_id": "TC_PV_77",
                            "loai_kiem_tra": "PROHIBITED_CLAUSE",
                            "noi_dung": "Không được đơn phương chấm dứt trái luật.",
                        },
                        "decision_rules": {
                            "VIOLATED": {"predicate": "Cấm đơn phương chấm dứt không lý do"}
                        },
                        "document_risk_signals": [{"risk_kind": "TERM_CHECK", "doan_id": "D1"}],
                        "selected_contract_evidence": [
                            {"doan_id": "D1", "section_path": "Điều 11"}
                        ],
                        "quote_catalog": [
                            {
                                "doan_id": "D1",
                                "quotes": [
                                    [
                                        "Q1",
                                        "Bên Bán chỉ được chấm dứt khi Bên Mua vi phạm.",
                                    ]
                                ],
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
            },
            {
                "role": "assistant",
                "content": json.dumps(
                    {
                        "evidence": [
                            {
                                "doan_id": "D1",
                                "quote_id": "Q1",
                                "trich_dan": "",
                                "ky_tu_bat_dau": None,
                            }
                        ],
                        "giai_thich": "Điều khoản phù hợp quy định BLDS.",
                        "proposed_finding": "SATISFIED",
                    },
                    ensure_ascii=False,
                ),
            },
        ],
        "metadata": {
            "case_id": "CA_FP_01",
            "group_id": "G_FP_01",
            "criterion_id": "TC_PV_77",
            "loai_kiem_tra": "PROHIBITED_CLAUSE",
            "task": "semantic",
            "finding": "SATISFIED",
        },
    }
    rejected_json = json.dumps(
        {
            "tieu_chi_id": "TC_PV_77",
            "evidence": [
                {"doan_id": "D1", "quote_id": "Q1", "trich_dan": "", "ky_tu_bat_dau": None}
            ],
            "external_evidence_ids": [],
            "checked_conditions": ["Kiểm tra"],
            "missing_conditions": [],
            "giai_thich": "Cho phép Bên Bán chấm dứt hợp đồng. Gợi ý sửa: Bỏ quyền này.",
            "proposed_finding": "VIOLATED",
            "verification_requirements": [],
            "candidate_facts": [],
        },
        ensure_ascii=False,
    )
    adv_rec = build_onpolicy_adverse_record_from_fp(semantic_rec, rejected_json)
    assert adv_rec is not None
    assert adv_rec["metadata"]["finding"] == "ADVERSE_UNSUPPORTED"
    assert adv_rec["metadata"]["source"] == "onpolicy_semantic_fp"
    adv_user = json.loads(adv_rec["messages"][1]["content"])
    assert adv_user["proposed_explanation"] == "Cho phép Bên Bán chấm dứt hợp đồng."
    assert "Gợi ý sửa:" not in adv_user["proposed_explanation"]
    assert "quote_id" not in adv_user["quotes"]["E1"]
    assert adv_user["quotes"]["E1"]["trich_dan"] == "Bên Bán chỉ được chấm dứt khi Bên Mua vi phạm."
    assert adv_user["document_risk_signals"] == [{"risk_kind": "TERM_CHECK", "doan_id": "D1"}]
    adv_asst = json.loads(adv_rec["messages"][2]["content"])
    SupportCheck.model_validate(adv_asst)
    assert adv_asst["verdict"] == "UNSUPPORTED"
