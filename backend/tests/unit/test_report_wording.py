"""The PDF/Word files say the same thing as the web, in Vietnamese, without changing a result."""

import re
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
from legal_checker.modules.reports import legal_basis, wording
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
        (
            "Cannot accept a finding: Semantic predicate has not been reviewed: Giá đã ghi trong "
            "phụ lục; Cần làm rõ: Chưa điền số tiền thuế giá trị gia tăng." + GATES,
            "Cần làm rõ: Chưa điền số tiền thuế giá trị gia tăng.",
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
    housing = {"so_hieu": "27/2023/QH15", "ten_van_ban": "Luật Nhà ở"}

    def row(kind, title, source, **more):
        row = {"kind": kind, "title": title, "document": source, **more}
        return {**row, "label": legal_basis._label(row, source)}

    names = ReportNames(
        legal={
            "PV": row("REQUIREMENT_VERSION", "Phạt", document),
            "ART": row("ARTICLE", "Điều 418", document),
            "VB": row("DOCUMENT", "BLDS", document),
            "VB2": row("DOCUMENT", "Luật Nhà ở", housing, verification="CHUA_XAC_MINH"),
        }
    )
    assert names.laws(["PV", "ART", "VB"]) == ["Điều 418, Bộ luật Dân sự 2015"]
    assert names.laws(["PV", "VB"]) == ["Bộ luật Dân sự 2015"]
    assert names.laws(["VB2", "GONE"]) == ["Luật Nhà ở 2023 (chưa duyệt)", "GONE"]


@pytest.mark.parametrize(
    ("number", "title", "name"),
    [
        ("29/2023/QH15", "Luật Kinh doanh bất động sản", "Luật Kinh doanh bất động sản 2023"),
        ("96/2024/NĐ-CP", "Nghị định quy định chi tiết", "Nghị định 96/2024/NĐ-CP"),
        ("05/2024/TT-BXD", "Thông tư quy định chi tiết", "Thông tư 05/2024/TT-BXD"),
        ("07/2024/QĐ-TTg", "Danh mục sản phẩm", "Quyết định 07/2024/QĐ-TTg"),
        ("201/2025/QH15", "Nghị quyết thí điểm", "Nghị quyết 201/2025/QH15"),
        ("132/VBHN-VPQH", "Văn bản hợp nhất Luật Nhà ở", "Văn bản hợp nhất 132/VBHN-VPQH"),
        ("Phụ lục I - Mẫu Ia", "Mẫu Ia mua bán nhà ở", "Mẫu Ia mua bán nhà ở"),
        (None, "Văn bản hợp nhất Nghị định 96", "Văn bản hợp nhất Nghị định 96"),
    ],
)
def test_a_law_is_named_the_way_a_reader_knows_it(number, title, name):
    assert legal_basis.reader_name({"so_hieu": number, "ten_van_ban": title}) == name


def test_an_article_of_an_annex_does_not_repeat_the_annex():
    annex = {"so_hieu": "Phụ lục I - Mẫu Ia", "ten_van_ban": "Mẫu Ia mua bán căn hộ"}
    row = {"kind": "ARTICLE", "title": "Phụ lục I, Mẫu Ia, Điều 3", "document": annex}
    assert legal_basis._label(row, annex) == "Điều 3, Mẫu Ia mua bán căn hộ"


def test_the_readers_note_drops_what_the_ai_says_about_its_own_inputs():
    note = wording.reader_note(
        "[MACHINE_DRAFT_REVIEW] Fact sheet khớp thời hạn 60 tháng và mốc hoàn thành, nghiệm thu; "
        "thiết bị theo nhà sản xuất. Tuy nhiên, điều khoản cho phép từ chối bảo hành chỉ vì báo "
        "sau 7 ngày là tín hiệu rủi ro loại trừ trách nhiệm; ô trống về dịch vụ không liên quan, "
        "không thấy mâu thuẫn khác."
    )
    assert note == (
        "Điều khoản cho phép từ chối bảo hành chỉ vì báo sau 7 ngày là dấu hiệu rủi ro loại trừ "
        "trách nhiệm."
    )
    assert (
        wording.reader_note(
            "Lịch buộc trả 5% cuối trước khi nhận GCN, phù hợp tín hiệu PAYMENT_GCN_CONFLICT/"
            "PRE_GCN_FULL_PAYMENT_CONDITION và trái giới hạn bắt buộc. Ô trống khác, dữ kiện fact "
            "sheet và rủi ro ngoài tiêu chí không làm thay đổi kết luận."
        )
        == "Lịch buộc trả 5% cuối trước khi nhận Giấy chứng nhận, trái giới hạn bắt buộc."
    )
    # A contract read in parts: the first part's note states the finding.
    assert (
        wording.reader_note("Chưa nêu thời hạn hợp đồng.; Batch này không nêu thời hạn.")
        == "Chưa nêu thời hạn hợp đồng."
    )
    assert wording.reader_note("Criterion requires fact X=None") is None


def test_quotes_join_lines_of_one_sentence_and_keep_those_the_note_is_about():
    def span(passage, start, end, text):
        return SimpleNamespace(
            doan_id=passage, ky_tu_bat_dau=start, ky_tu_ket_thuc=end, trich_dan=text
        )

    evidence = [
        span("HD_DOAN_0003", 0, 30, "Đã thi công hoàn tất phần móng"),
        span("HD_DOAN_0014", 10, 49, "Nhận Giấy chứng nhận sau khi đã thanh"),
        span("HD_DOAN_0014", 50, 85, "toán đủ 100% tiền mua Căn hộ"),
    ]
    note = "Điều 6 gắn việc nhận Giấy chứng nhận với thanh toán đủ 100%."
    assert quotes(evidence, about=note, limit=2) == [
        (
            "Nhận Giấy chứng nhận sau khi đã thanh toán đủ 100% tiền mua Căn hộ",
            "Trích hợp đồng, đoạn 14",
        )
    ]
    assert len(quotes(evidence)) == 2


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


def test_one_point_shows_a_clause_once_in_its_longest_form():
    from legal_checker.modules.reports.document import distinct_quotes

    short, whole = (
        ("Nhận Giấy chứng nhận sau khi", "c"),
        ("Nhận Giấy chứng nhận sau khi đủ 100%", "c"),
    )
    other = ("Phạt 20% giá bán", "c")
    assert distinct_quotes([[short], [other], [whole]]) == [[whole], [other], []]
    assert distinct_quotes([[whole, other], [short]]) == [[whole, other], []]


def test_the_ais_fix_is_read_apart_from_what_it_found():
    text = (
        "[MACHINE_DRAFT_REVIEW] Điểm đ khoản 1 Điều 6 buộc Bên Mua trả đủ 100% mới được nhận GCN, "
        "trái giới hạn bắt buộc. Gợi ý sửa: sửa điểm đ khoản 1 Điều 6 để Bên Mua chỉ trả 5% cuối "
        "khi đã được cấp GCN.; Batch này không có điều khoản liên quan."
    )
    assert wording.reader_fix(text) == (
        "Sửa điểm đ khoản 1 Điều 6 để Bên Mua chỉ trả 5% cuối khi đã được cấp Giấy chứng nhận."
    )
    assert wording.reader_note(text) == (
        "Điểm đ khoản 1 Điều 6 buộc Bên Mua trả đủ 100% mới được nhận Giấy chứng nhận, trái "
        "giới hạn bắt buộc."
    )
    assert wording.reader_fix("Điều 6 trái giới hạn bắt buộc.") is None
    assert wording.reader_fix("Gợi ý sửa: revise clause 6.") is None
