"""The client's short file: same conclusion as the web, with the lawyer's edits beside it."""

import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from legal_checker.modules.reports import wording
from legal_checker.modules.reports.exporter import export_report
from legal_checker.modules.reports.legal_basis import ReportNames
from legal_checker.modules.reports.reviewed import reviewed_content
from legal_checker.modules.reports.summary import Cover, sale_notice, summary_document
from legal_checker.shared.contracts.aggregation import RequirementResult
from legal_checker.shared.contracts.reasoning import CriterionResult
from legal_checker.shared.contracts.recommendation import Recommendation
from legal_checker.shared.contracts.risk import RiskResult
from test_report_export import minimal_report

GATES = {
    "evidence_validated": True,
    "source_verified": True,
    "scope_confirmed": True,
    "version_resolved": True,
    "exceptions_resolved": True,
}


def requirement(key: str, status: str) -> RequirementResult:
    return RequirementResult(
        tuan_thu_id=f"R_{key}",
        yeu_cau_ca_id=f"CA_TEST_{key}",
        status=status,
        so_tieu_chi_ap_dung=1,
        so_tieu_chi_da_danh_gia=1,
        so_unknown=int(status == "INSUFFICIENT"),
        rule_version="RULE",
        giai_thich="x",
        coverage_complete=False,
        requirement_snapshot_json={"requirement_version": {"noi_dung": f"Quy định {key}"}},
    )


def failed_check() -> CriterionResult:
    return CriterionResult(
        ket_qua_id="C",
        ca_id="CA_TEST",
        yeu_cau_ca_id="CA_TEST_A",
        tieu_chi_id="TC_A",
        finding="VIOLATED",
        giai_thich="Mức phạt 15% vượt quá 12%; Batch này không có phụ lục.",
        mandatory=True,
        gates=GATES,
        lan_chay_id="RUN",
        legal_basis_ids=["ART_146"],
        evidence=[
            {
                "doan_id": "HD_DOAN_ab_0007",
                "trich_dan": "phạt 15%",
                "ky_tu_bat_dau": 0,
                "ky_tu_ket_thuc": 8,
            }
        ],
        prompt_version="P",
        model_version="M",
        tieu_chi_snapshot_json={"noi_dung": "Mức phạt không quá 12%."},
    )


def report_with_a_violation(review=None):
    report = minimal_report()
    content = report.report_json
    content.compliance.requirement_results = [
        requirement("B", "COMPLIANT"),
        requirement("C", "INSUFFICIENT"),
        requirement("A", "NON_COMPLIANT"),
    ]
    content.compliance.criterion_results = [failed_check()]
    content.risks.compliance = [
        RiskResult(
            ket_qua_rui_ro_id="RISK",
            ca_id="CA_TEST",
            risk_type="COMPLIANCE",
            rui_ro_id="RR",
            severity="HIGH",
            source={"ket_qua_tieu_chi_id": "C"},
            quy_tac_id="Q",
            giai_thich="x",
            risk_snapshot={"mo_ta": "Bên mua có thể phải trả mức phạt quá cao. Engine note."},
            rule_snapshot_json={},
            evidence_ids=[],
            legal_basis_ids=[],
        )
    ]
    content.recommendations = [
        Recommendation.model_validate(
            {
                "khuyen_nghi_ca_id": "K",
                "ket_qua_rui_ro_id": "RISK",
                "khuyen_nghi_id": "KN",
                "loai_hanh_dong": "AMEND",
                "uu_tien": "HIGH",
                "noi_dung": "Sửa mức phạt về tối đa 12%. Hồ sơ cần: phụ lục.",
                "dieu_kien_snapshot": {},
                "template_snapshot_json": {},
                "evidence_ids": [],
                "legal_basis_ids": [],
                "rule_version": "RULE",
                "knowledge_snapshot_sha256": "a" * 64,
                "review_status": "PENDING",
            }
        )
    ]
    if review:
        content.audit["review"] = {"effective": review}
    return report


NAMES = ReportNames(legal={"ART_146": {"kind": "ARTICLE", "title": "Điều 146", "document": None}})


def blocks(report, **kwargs):
    return summary_document(report, None, NAMES, **kwargs).blocks


def facts(report):
    return [(b[1], b[2]) for b in blocks(report) if b[0] == "fact"]


def test_the_short_file_says_what_is_wrong_and_what_to_do():
    report = report_with_a_violation()
    before = report.model_dump(mode="json")
    found = blocks(report, cover=Cover("Hợp đồng căn hộ.pdf"))
    assert ("fact", "Hợp đồng", "Hợp đồng căn hộ.pdf") in found
    assert ("heading", 2, "Hợp đồng có 1 điểm cần xem lại") in found
    assert ("table", ["Cần xem lại", "Đạt", "Chưa kết luận được"], [["1", "1", "1"]]) in found
    assert ("heading", 3, "1. Quy định A") in found
    assert ("quote", "phạt 15%", "Trích hợp đồng, đoạn 7") in found
    assert facts(report)[1:] == [
        ("Nhận định", "Có dấu hiệu trái quy định"),
        ("Ưu tiên xử lý", "Cao"),
        ("Quy định yêu cầu", "Mức phạt không quá 12%."),
        ("Trong hợp đồng", "Mức phạt 15% vượt quá 12%."),
        ("Rủi ro có thể gặp", "Bên mua có thể phải trả mức phạt quá cao."),
        ("Căn cứ", "Điều 146"),
        ("Nên làm", "Sửa mức phạt về tối đa 12%."),
    ]
    text = str(found)
    assert "BÁO CÁO SƠ BỘ" in text  # a draft is marked in the short file too
    assert "Quy định B" not in text and "Quy định C" not in text  # only counted
    assert report.model_dump(mode="json") == before


def test_a_fix_written_for_the_clause_replaces_the_general_advice():
    report = report_with_a_violation()
    check = report.report_json.compliance.criterion_results[0]
    check.giai_thich = "Mức phạt 15% vượt quá 12%. Gợi ý sửa: sửa Điều 12 về mức phạt tối đa 12%."
    assert facts(report)[4:] == [
        ("Trong hợp đồng", "Mức phạt 15% vượt quá 12%."),
        ("Gợi ý sửa", "Sửa Điều 12 về mức phạt tối đa 12%."),
        ("Rủi ro có thể gặp", "Bên mua có thể phải trả mức phạt quá cao."),
        ("Căn cứ", "Điều 146"),
    ]


def test_the_reader_is_told_when_the_whole_contract_scan_did_not_finish():
    report = report_with_a_violation()
    assert wording.SCAN_INCOMPLETE not in str(blocks(report))
    report.report_json.audit["diagnostics"] = [
        {"module": "C07", "code": "INVALID_RESPONSE_JSON", "step": "FULL_DOCUMENT_REVIEW"}
    ]
    assert wording.SCAN_INCOMPLETE in str(blocks(report))


def test_the_reader_is_told_when_the_ai_service_failed_on_part_of_the_contract():
    failed = check("Không phân tích được criterion: lỗi API QUOTA_EXHAUSTED.", FAILED)

    def told(failures, read):
        rows = [failed] * failures + [check("", "gpt")] * read
        compliance = SimpleNamespace(criterion_results=rows)
        return wording.scan_incomplete(SimpleNamespace(compliance=compliance, audit={}))

    assert told(73, 120)
    assert not told(1, 200)  # one lost answer does not call for a new run
    assert not told(0, 0)


def test_a_lawyers_edit_replaces_the_machine_result():
    review = {
        "ket_qua_tuan_thu": {"R_A": {"status": "PARTIAL"}, "R_C": {"status": "COMPLIANT"}},
        "ket_qua_tieu_chi": {"C": {"giai_thich": "Mức phạt cần giảm."}},
        "khuyen_nghi_danh_gia": {"K": {"noi_dung": "Giảm còn 8%."}},
    }
    report = report_with_a_violation(review)
    before = report.model_dump(mode="json")
    rows = facts(report)
    assert ("Luật sư chỉnh sửa", "Trạng thái: Đạt một phần") in rows
    assert ("Trong hợp đồng", "Mức phạt cần giảm.") in rows
    assert ("Nên làm", "Giảm còn 8%. (luật sư chỉnh sửa)") in rows
    found = blocks(report)
    assert "Luật sư đã chỉnh sửa 4 nội dung" in str(found)
    assert ("table", ["Cần xem lại", "Đạt", "Chưa kết luận được"], [["1", "2", "0"]]) in found
    assert report.model_dump(mode="json") == before  # the machine result stays in the report
    # An edit on a result the file does not list is still shown, by its name.
    assert (
        "table",
        ["Nội dung", "Sau chỉnh sửa"],
        [["Kết luận quy định: Quy định C", "Trạng thái: Đạt"]],
    ) in found


def test_a_point_the_lawyer_found_compliant_is_no_longer_a_point():
    """Its machine risk goes with it; overturning the failed check alone keeps the rule open."""
    found = blocks(report_with_a_violation({"ket_qua_tuan_thu": {"R_A": {"status": "COMPLIANT"}}}))
    assert ("table", ["Cần xem lại", "Đạt", "Chưa kết luận được"], [["0", "2", "1"]]) in found
    report = report_with_a_violation({"ket_qua_tieu_chi": {"C": {"finding": "SATISFIED"}}})
    assert reviewed_content(report.report_json).risks.compliance == []
    assert ("heading", 2, "Hợp đồng có 1 điểm cần xem lại") in blocks(report)


def test_the_lawyers_note_is_shown_only_when_given():
    report = report_with_a_violation()
    assert "Ý kiến của luật sư" not in str(blocks(report))
    noted = blocks(report, cover=Cover(lawyer_note="Nên đàm phán lại mức phạt."))
    assert ("paragraph", "Nên đàm phán lại mức phạt.", False) in noted


def test_an_empty_report_and_one_without_problems_do_not_claim_success():
    assert "Chưa có kết quả kiểm tra" in str(blocks(minimal_report()))
    report = minimal_report()
    report.report_json.compliance.requirement_results = [requirement("C", "INSUFFICIENT")]
    text = str(blocks(report))
    assert "Chưa đủ cơ sở để kết luận" in text
    assert "không có nghĩa là hợp đồng an toàn" in text
    # Few answers stay "not enough", whatever those answers are; most answers may say more.
    rows = report.report_json.compliance.requirement_results
    rows += [requirement("A", "COMPLIANT")]
    assert "Mới kết luận được 1 trong 2 quy định" in str(blocks(report))
    rows += [requirement("B", "COMPLIANT")]
    assert "Chưa thấy vấn đề trong phần đã kiểm tra" in str(blocks(report))


def test_a_run_the_ai_could_not_read_gives_no_conclusion():
    failed = check("Không phân tích được criterion: lỗi API AUTHENTICATION.", FAILED)
    assert wording.ai_broken([failed, check("", "BACKEND_LANGUAGE_CHECK_V1")])
    assert not wording.ai_broken([failed, check("", "gpt"), check("", "gpt")])
    # Another reason to have no model name (a rejected answer) is not a service failure.
    assert not wording.ai_broken([check("QUOTE_MISMATCH", FAILED)])
    assert wording.who_can_settle(None, [failed]) == (wording.SYSTEM, [])


@pytest.mark.parametrize("fmt,magic", [("pdf", b"%PDF"), ("docx", b"PK")])
def test_the_short_file_renders(fmt, magic):
    pytest.importorskip("fpdf" if fmt == "pdf" else "docx")
    data = export_report(report_with_a_violation(), fmt, None, NAMES, summary=Cover("a.pdf"))
    assert data.startswith(magic)


def test_open_questions_are_the_ones_the_web_asks():
    web = Path(__file__).parents[3] / "frontend/src/features/reports/explain.ts"
    source = web.read_text(encoding="utf-8")
    table = source[source.index("OPEN_QUESTIONS") : source.index("export const openQuestion")]
    assert dict(re.findall(r'^  (\w+): "([^"]+)"', table, re.M)) == wording.OPEN_QUESTIONS


FAILED = "UNAVAILABLE_PROVIDER_MODEL"


def scope(**kwargs):
    row = {"applicability_status": "UNKNOWN", "scope_status": "MATCH", "version_status": "RESOLVED"}
    return SimpleNamespace(**{**row, "reason": {}, **kwargs})


def check(reason, model="NO_LLM_CALL"):
    return SimpleNamespace(uncertainty_reason=reason, model_version=model)


@pytest.mark.parametrize(
    "applicable,criteria,expected",
    [
        (
            scope(scope_status="UNKNOWN", reason={"scope": "la_nha_xay_moi=None vs EQ true"}),
            [],
            (wording.CONTRACT, ["la_nha_xay_moi"]),
        ),
        (
            scope(
                scope_status="UNKNOWN",
                reason={"scope": "party capacity not confirmed by a.ben_ban='CO', b.ben_mua=None"},
            ),
            [],
            (wording.CONTRACT, ["ben_mua"]),
        ),
        (
            scope(version_status="UNKNOWN", reason={"version": "marker type unverified"}),
            [check("offline")],
            (wording.SYSTEM, []),
        ),
        (
            scope(
                version_status="UNKNOWN",
                reason={
                    "version": "transition fact required: "
                    "transition.future_sale_eligible_before_20240801 (Article 83(5))"
                },
            ),
            [],
            (wording.CONTRACT, ["future_sale_eligible_before_20240801"]),
        ),
        (
            scope(
                version_status="UNKNOWN",
                reason={"version": "Article 83(5) eligible stock: separate case review required"},
            ),
            [],
            (wording.REVIEWER, []),
        ),
        (None, [check("", "gpt")], (wording.REVIEWER, [])),
        (None, [check("No selected FINAL evidence")], (wording.CONTRACT, [])),
        (None, [check("Đã đạt giới hạn số criterion")], (wording.SYSTEM, [])),
        (None, [], (wording.SYSTEM, [])),
    ],
)
def test_who_can_settle_what_is_left_open(applicable, criteria, expected):
    assert wording.who_can_settle(applicable, criteria) == expected


@pytest.mark.parametrize(
    "kind,text,expected",
    [
        ("ADD", "Bổ sung số tài khoản. Bằng chứng cần lưu: phụ lục.", "Bổ sung số tài khoản."),
        (
            "REQUEST_VERIFICATION",
            "Yêu cầu hồ sơ để làm rõ đúng tiêu chí: Giá bán. Hồ sơ cần: Chỉ kiểm tra Phụ lục giá.\n"
            "Thông tin cần làm rõ: Unresolved gate: source_verified",
            "Kiểm tra hợp đồng có nội dung: phụ lục giá.",
        ),
    ],
)
def test_advice_is_one_line(kind, text, expected):
    assert wording.recommended_action(kind, text) == expected


@pytest.mark.parametrize(
    "value,expected",
    [
        (False, "Chưa, theo Văn bản số 1/SXD ngày 01/03/2026"),
        (True, "Đã, theo Văn bản số 1/SXD ngày 01/03/2026"),
        (
            ["2023-01-01", "2026-03-01"],
            "Chưa rõ, ngày của các văn bản trong hợp đồng không khớp nhau",
        ),
    ],
)
def test_the_report_names_the_sale_notice_that_decides_the_law(value, expected):
    name = "transition.future_sale_eligible_before_20240801"
    fact = SimpleNamespace(
        ten_truong=name, gia_tri_chuan_json=value, gia_tri_raw="Văn bản số 1/SXD ngày 01/03/2026"
    )
    assert sale_notice(SimpleNamespace(facts=[fact])) == expected
    assert sale_notice(SimpleNamespace(facts=[])) is None
    assert wording.field_label(name) == "Dự án đủ điều kiện bán trước 01/08/2024"
