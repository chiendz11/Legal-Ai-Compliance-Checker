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
    assert sum(1 for r in train_recs if r["metadata"]["finding"] == "SATISFIED") <= 1200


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


def test_multitask_balance_respects_fdr_and_adverse_caps():
    records = []
    for i in range(420):
        records.append(
            {
                "messages": [],
                "metadata": {
                    "case_id": f"CF_{i % 10}",
                    "group_id": f"G_T_{i % 5}",
                    "criterion_id": f"FDR_{i}",
                    "task": "fdr",
                    "finding": "FDR_PRESENT",
                },
            }
        )
    for i in range(260):
        records.append(
            {
                "messages": [],
                "metadata": {
                    "case_id": f"CA_{i % 10}",
                    "group_id": f"G_T_{i % 5}",
                    "criterion_id": f"ADV_{i}",
                    "task": "adverse",
                    "finding": "ADVERSE_SUPPORTED" if i % 2 == 0 else "ADVERSE_UNSUPPORTED",
                },
            }
        )
    train_recs, eval_recs = balance_and_split_records(records, eval_groups={"G_EVAL"})
    assert eval_recs == []
    assert sum(1 for r in train_recs if r["metadata"]["finding"] == "FDR_PRESENT") == 350
    assert sum(1 for r in train_recs if r["metadata"]["task"] == "adverse") == 260
