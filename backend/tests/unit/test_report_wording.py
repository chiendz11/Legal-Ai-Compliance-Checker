"""The PDF/Word files say the same thing as the web, in Vietnamese, without changing a result."""

import re
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
from legal_checker.modules.reports import wording
from legal_checker.modules.reports.document import quotes
from legal_checker.modules.reports.exporter import report_document
from legal_checker.modules.reports.legal_basis import ReportNames
from legal_checker.shared.contracts.aggregation import RequirementResult
from legal_checker.shared.contracts.reasoning import CriterionResult
from legal_checker.shared.contracts.temporal import ApplicableRequirement
from test_report_export import minimal_report

WEB = Path(__file__).parents[3] / "frontend" / "src" / "shared"


def web_table(source: str, name: str) -> dict[str, str]:
    block = re.search(rf"^  {name}: {{\n(.*?)^  }},", source, re.M | re.S).group(1)
    return dict(re.findall(r'^\s+(\w+): \{ text: "([^"]+)"', block, re.M))


@pytest.mark.parametrize("kind", sorted(wording.LABELS))
def test_labels_are_the_ones_the_web_shows(kind):
    source = (WEB / "labels.ts").read_text(encoding="utf-8")
    assert web_table(source, kind) == wording.LABELS[kind]


def test_field_and_value_names_are_the_ones_the_web_shows():
    fields = (WEB / "fieldLabels.ts").read_text(encoding="utf-8")
    assert dict(re.findall(r'^  "?([\w.]+)"?: "([^"]+)"', fields, re.M)) == wording.FIELD_LABELS
    values = (WEB / "profileValues.ts").read_text(encoding="utf-8")
    table = values[values.index("VALUE_LABELS") : values.index("const DATE_FIELDS")]
    web = dict(re.findall(r'\b([A-Z][A-Z_]+): "([^"]+)"', table))
    assert web == {k: v for names in wording.VALUE_LABELS.values() for k, v in names.items()}


def test_unknown_codes_are_never_hidden():
    assert wording.label("criterion", "NEW_CODE") == "NEW_CODE"
    assert wording.label("no_such_kind", "X") == "X"
    assert wording.vi_date("không rõ") == "không rõ"


def test_profile_values_are_words_dates_and_amounts():
    rows = dict(
        wording.profile_rows(
            {
                "ngay_giao_ket": "2024-02-24",
                "ngay_giao_ket_raw": "2024-02-24",
                "gia_tri_hop_dong": 2103400000,
                "don_vi_tien": "VND",
                "la_nha_xay_moi": False,
                "tinh_trang_tai_san": "CO_SAN",
                "he_phap_luat": "LUAT_KHAC",
                "dien_tich": 68.5,
                "la_nha_o_xa_hoi": None,
            }
        )
    )
    assert rows == {
        "Ngày ký hợp đồng": "24/02/2024",
        "Giá bán": "2.103.400.000 đồng",
        "Là nhà xây mới": "Không",
        "Tình trạng tài sản": "Nhà có sẵn",
        "Luật điều chỉnh": "Luat khac",
        "Diện tích sử dụng căn hộ (m²)": "68,5",
        "Là nhà ở xã hội": "chưa có",
    }


def criterion(finding="UNKNOWN", reason=None, **kwargs):
    return SimpleNamespace(
        finding=finding,
        excluded=kwargs.pop("excluded", False),
        exclusion_reason=kwargs.pop("exclusion_reason", None),
        uncertainty_reason=reason,
        **kwargs,
    )


GATES = "; Criterion local_applicability is not MATCH; Unresolved gate: source_verified"


@pytest.mark.parametrize(
    "reason,expected",
    [
        (
            "Cannot accept a finding: Requirement applicability/scope/version is not confirmed",
            "Chưa xác nhận được quy định này áp dụng cho hợp đồng.",
        ),
        (
            "Cannot accept a finding: Provider uncertainty: Đã đạt giới hạn số criterion được gọi "
            "AI trong lần này." + GATES,
            "Đã hết lượt gọi AI trong lần chạy này.",
        ),
        (
            "Cannot accept a finding: Semantic predicate has not been reviewed: Chưa đủ căn cứ "
            "kết luận SATISFIED hoặc VIOLATED." + GATES,
            "AI chưa kết luận được: Chưa đủ căn cứ kết luận đáp ứng hoặc vi phạm.",
        ),
        ("Numeric facts have not been verified", "Chưa kết luận được vì thiếu thông tin."),
    ],
)
def test_engine_traces_become_one_vietnamese_reason(reason, expected):
    assert wording.criterion_reason(criterion(reason=reason), "") == expected


def test_an_ai_proposal_is_labelled_as_not_accepted():
    reason = (
        "Cannot accept a finding: Semantic predicate has not been reviewed (AI proposed "
        "SATISFIED): Giá bán đã ghi rõ." + GATES
    )
    text = wording.criterion_reason(criterion(reason=reason), "")
    assert "Gợi ý của AI, chưa được chấp nhận: Đáp ứng. Giá bán đã ghi rõ." in text


def test_exclusion_never_reads_as_fulfilled():
    row = criterion(excluded=True, exclusion_reason="REVIEW_SCOPE_EXCLUDED: execution evidence")
    assert "Không được coi là đã đáp ứng" in wording.criterion_reason(row, "")


def test_a_finding_keeps_its_explanation():
    row = criterion("VIOLATED")
    text = wording.criterion_reason(row, "[MACHINE_DRAFT_REVIEW] Mức phạt 15% vượt quá 12%.")
    assert text == "Mức phạt 15% vượt quá 12%."
    english = wording.criterion_reason(criterion("SATISFIED"), "Literal payment method")
    assert "Literal payment method" in english  # reference data: kept, not dropped


def test_advice_keeps_its_parts_without_the_repeated_list():
    text = wording.recommendation_text(
        "Yêu cầu hồ sơ để làm rõ đúng tiêu chí: Giá bán. Hồ sơ cần: phụ lục giá.\n"
        "Thông tin cần làm rõ: Unresolved gate: source_verified\n"
        "Nội dung tham chiếu để đối chiếu khi áp dụng:\n- Giá bán.\n- phụ lục giá\n"
        "Chưa tạo câu sửa gợi ý: cần bổ sung dữ kiện MACHINE_DRAFT_REVIEW.\n"
        "Kiểm tra sau khắc phục: Đối chiếu phụ lục."
    )
    assert text.splitlines() == [
        "Giá bán. Hồ sơ cần: phụ lục giá.",
        "Dự thảo gợi ý: chưa soạn được câu sửa vì thiếu dữ kiện từ hợp đồng; "
        "luật sư soạn trực tiếp.",
        "Kiểm tra sau khắc phục: Đối chiếu phụ lục.",
    ]


def test_laws_are_named_once_and_unknown_ids_stay_visible():
    document = {"so_hieu": "91/2015/QH13", "ten_van_ban": "Bộ luật Dân sự"}
    names = ReportNames(
        legal={
            "PV": {"kind": "REQUIREMENT_VERSION", "title": "Phạt", "document": document},
            "ART": {"kind": "ARTICLE", "title": "Điều 418", "document": document},
            "VB": {"kind": "DOCUMENT", "title": "BLDS", "document": document},
            "VB2": {
                "kind": "DOCUMENT",
                "title": "Luật Nhà ở",
                "verification": "CHUA_XAC_MINH",
                "document": {"so_hieu": "27/2023/QH15", "ten_van_ban": "Luật Nhà ở"},
            },
        }
    )
    assert names.laws(["PV", "ART", "VB"]) == ["Điều 418, 91/2015/QH13"]
    assert names.laws(["PV", "VB"]) == ["91/2015/QH13 – Bộ luật Dân sự"]
    assert names.laws(["VB2", "GONE"]) == ["27/2023/QH15 – Luật Nhà ở (chưa duyệt)", "GONE"]


def test_lines_of_one_passage_are_read_as_one_quote():
    def span(passage, text, start):
        return SimpleNamespace(
            doan_id=passage, trich_dan=text, ky_tu_bat_dau=start, ky_tu_ket_thuc=start + len(text)
        )

    rows = quotes(
        [span("HD_DOAN_ab_0116", "Bên Bán \n", 5), span("HD_DOAN_ab_0116", "bàn giao", 14)]
    )
    assert rows == [("Bên Bán bàn giao", "Trích hợp đồng, đoạn 116")]
    apart = quotes([span("HD_DOAN_ab_0116", "Bên Bán", 5), span("HD_DOAN_ab_0116", "giao", 40)])
    assert len(apart) == 2


def test_a_report_reads_without_codes_and_is_not_changed():
    report = minimal_report()
    content = report.report_json
    content.applicable_legal_scope = [
        ApplicableRequirement(
            yeu_cau_ca_id="CA_TEST_FAM_A",
            ca_id="CA_TEST",
            requirement_id="FAM_A",
            requirement_version_id="PV_A",
            scope_status="MATCH",
            version_status="RESOLVED",
            applicability_status="CONFIRMED",
            loai_moc="SIGNING",
            moc_ap_dung=date(2024, 2, 24),
            phien_ban_id="D",
        )
    ]
    content.compliance.requirement_results = [
        RequirementResult(
            tuan_thu_id="R",
            yeu_cau_ca_id="CA_TEST_FAM_A",
            status="NON_COMPLIANT",
            so_tieu_chi_ap_dung=1,
            so_tieu_chi_da_danh_gia=1,
            so_unknown=0,
            rule_version="RULE",
            giai_thich="At least one applicable mandatory criterion is VIOLATED",
            coverage_complete=False,
            requirement_snapshot_json={},
        )
    ]
    content.compliance.criterion_results = [
        CriterionResult(
            ket_qua_id="C",
            ca_id="CA_TEST",
            yeu_cau_ca_id="CA_TEST_FAM_A",
            tieu_chi_id="TC_A",
            finding="VIOLATED",
            giai_thich="Mức phạt vượt quá mức cho phép.",
            mandatory=True,
            gates={
                "evidence_validated": True,
                "source_verified": True,
                "scope_confirmed": True,
                "version_resolved": True,
                "exceptions_resolved": True,
            },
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
    ]
    before = report.model_dump(mode="json")
    names = ReportNames(
        requirements={"FAM_A": "Phạt vi phạm"},
        legal={"ART_146": {"kind": "ARTICLE", "title": "Điều 146", "document": None}},
    )
    blocks = report_document(report, None, names).blocks
    assert ("heading", 3, "[Không đạt] Phạt vi phạm") in blocks
    text = str(blocks)
    assert "Vi phạm: Mức phạt vượt quá mức cho phép." in text
    assert ("quote", "phạt 15%", "Trích hợp đồng, đoạn 7") in blocks
    assert "Ký kết: 24/02/2024" in text
    assert not re.search(r"NON_COMPLIANT|VIOLATED|FAM_A|TC_A|C0\d|MATCH|SIGNING|ART_146", text)
    assert report.model_dump(mode="json") == before
