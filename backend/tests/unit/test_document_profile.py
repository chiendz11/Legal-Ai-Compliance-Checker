"""Group A step 2: C02 profile extraction with evidence, conflicts and unknowns."""

import json
from datetime import date
from decimal import Decimal

import pytest
from legal_checker.modules.documents.chunker import chunk_document
from legal_checker.modules.documents.parser import DocumentPage, DocumentText
from legal_checker.modules.documents.profile_extractor import extract_profile
from legal_checker.shared.contracts.assessment import AssessmentCase, SourceDocument
from legal_checker.shared.contracts.common import DeploymentPin
from legal_checker.shared.contracts.document_intelligence import DocumentIntelligenceResult
from legal_checker.workflows.handoffs import validate_document

HD = "HD_TEST"

BODY = """CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM
HỢP ĐỒNG MUA BÁN CĂN HỘ CHUNG CƯ
Căn cứ Luật Kinh doanh Bất động sản số 66/2014/QH13;
Căn cứ các quy định hiện hành khác của pháp luật Việt Nam;
BÊN BÁN NHÀ Ở (sau đây gọi tắt là Bên Bán):
TỔNG CÔNG TY CỔ PHẦN THƯƠNG MẠI XÂY DỰNG
Mã số doanh nghiệp: 0100203476
ĐIỀU 1. GIẢI THÍCH TỪ NGỮ
1. “Chủ đầu tư”, “Bên Bán” là Tổng Công ty Cổ phần Thương mại Xây dựng.
ĐIỀU 2. ĐẶC ĐIỂM CĂN HỘ
Bảo lãnh trong trường hợp bán nhà ở hình thành trong tương lai.
3. Mục đích sử dụng Căn hộ: Dùng để ở.
"""
APPENDIX = """PHỤ LỤC THÔNG TIN GIAO DỊCH
Ngày giao kết: 2017-02-16
Họ tên bên mua: Phan Gia Trâm
Căn hộ: TEST-A3-121
Diện tích sử dụng: 62.4 m²
Giá bán căn hộ theo phạm vi thuế/phí: 1.996.800.000 VND
Ngày bàn giao dự kiến: 2017-12-30
"""


def _profile(*pages: str):
    document = DocumentText(
        "a" * 64, tuple(DocumentPage(i, t, "TEXT", True) for i, t in enumerate(pages, 1))
    )
    chunks = chunk_document(document, hop_dong_id=HD, version="v")
    return chunks, extract_profile(chunks, hop_dong_id=HD, version="v")


def _facts(profile):
    return {f.ten_truong: f for f in profile.facts}


def test_separate_gross_area_and_declared_stage_keep_exact_source():
    chunks, profile = _profile(
        "Trạng thái: DỰ THẢO CHƯA KÝ (DRAFT_REVIEW).\n"
        "Diện tích sử dụng: 62.4 m²\nDiện tích sàn xây dựng căn hộ: 67.4 m²\n"
        "Diện tích thửa đất: 17000 m²\n"
    )
    facts = _facts(profile)
    assert facts["dien_tich"].gia_tri_chuan_json == "62.4"
    assert facts["gross_area_m2"].gia_tri_chuan_json == "67.4"
    assert facts["land_area_m2"].gia_tri_chuan_json == "17000"
    assert facts["document_stage"].gia_tri_chuan_json == "DRAFT_REVIEW"
    assert not facts["document_stage"].human_verified
    _validate(chunks, profile)


def _validate(chunks, profile):
    case = AssessmentCase(
        ca_id="CA_TEST",
        hop_dong_id=HD,
        source=SourceDocument(
            tep_id="TEP", object_uri="x://HD.pdf", mime_type="application/pdf", sha256="a" * 64
        ),
        assessment_context={"ngay_danh_gia": date(2026, 11, 3)},
        deployment=DeploymentPin(phien_ban_id="P", rule_version="R", legal_knowledge_version="L"),
        tenant_id="T",
        created_by="dev",
    )
    validate_document(
        case,
        DocumentIntelligenceResult(
            contract_profile=profile, chunks=[c.to_contract() for c in chunks], citations=[]
        ),
    )


def test_full_contract_profile_matches_expected_values():
    chunks, result = _profile(BODY, APPENDIX)
    p = result.profile
    assert (p.ngay_giao_ket, p.do_chinh_xac_ngay, p.loai_moc_ap_dung) == (
        date(2017, 2, 16),
        "DAY",
        "NGAY_GIAO_KET",
    )
    assert p.ngay_ban_giao_du_kien == date(2017, 12, 30)
    assert (p.gia_tri_hop_dong, p.don_vi_tien) == (Decimal("1996800000"), "VND")
    assert (p.loai_hop_dong_id, p.doi_tuong, p.he_phap_luat) == (
        "MB_CAN_HO_CHUNG_CU",
        "NHA_O",
        "VIET_NAM",
    )
    assert (p.tinh_trang_tai_san, p.che_do_giao_dich, p.muc_dich_su_dung_can_ho) == (
        "HINH_THANH_TRONG_TUONG_LAI",
        "KINH_DOANH_BDS",
        "DE_O",
    )
    assert (p.ben_ban_la_ca_nhan, p.ben_mua_la_ca_nhan, p.ben_ban_la_chu_dau_tu) == (
        False,
        True,
        True,
    )
    assert p.quan_he_chu_the == "DOANH_NGHIEP_VA_CA_NHAN"
    assert p.ben_ban_co_von_nuoc_ngoai is None  # không có bằng chứng thì không đoán
    assert {(s.vai_tro, s.ten_chu_the) for s in result.subjects} == {
        ("BEN_BAN", "TỔNG CÔNG TY CỔ PHẦN THƯƠNG MẠI XÂY DỰNG"),
        ("BEN_MUA", "Phan Gia Trâm"),
    }
    signing = next(m for m in result.time_markers if m.loai_moc == "SIGNING")
    assert (signing.ngay, signing.duoc_dung_phan_giai) == (date(2017, 2, 16), True)
    _validate(chunks, result)
    json.dumps(result.model_dump(mode="json"))  # ghi được vào cột JSON


def test_every_fact_points_to_an_exact_quote():
    chunks, result = _profile(BODY, APPENDIX)
    text = {c.doan_id: c.noi_dung for c in chunks}
    for evidence in result.evidence:
        quote = text[evidence.doan_id][evidence.ky_tu_bat_dau : evidence.ky_tu_ket_thuc]
        assert quote == evidence.trich_dan
    assert _facts(result)["profile.ngay_giao_ket"].gia_tri_raw == "Ngày giao kết: 2017-02-16"
    assert all(not f.human_verified for f in result.facts)


def test_blank_template_fields_stay_unknown():
    chunks, result = _profile(
        "HỢP ĐỒNG MUA BÁN CĂN HỘ\nNgày giao kết: ……………\nHọ tên bên mua: ..............\n"
    )
    assert result.profile.ngay_giao_ket is None
    assert result.subjects == []
    signing = next(m for m in result.time_markers if m.loai_moc == "SIGNING")
    assert (signing.trang_thai, signing.duoc_dung_phan_giai) == ("UNKNOWN", False)
    _validate(chunks, result)


def test_year_only_signing_date_is_not_turned_into_a_full_date():
    chunks, result = _profile("HỢP ĐỒNG MUA BÁN CĂN HỘ\nNgày ký (năm): 2023\n")
    p = result.profile
    assert p.ngay_giao_ket is None
    assert (p.ngay_giao_ket_raw, p.do_chinh_xac_ngay) == ("2023", "YEAR")
    _validate(chunks, result)


def test_different_prices_are_kept_as_conflict():
    chunks, result = _profile(APPENDIX, "PHỤ LỤC 3\nGiá bán căn hộ: 2.100.000.000 VND\n")
    assert result.profile.gia_tri_hop_dong is None
    fact = _facts(result)["gia_ban"]
    assert fact.trang_thai == "CONFLICT"
    assert len(fact.gia_tri_chuan_json) == 2 and len(fact.evidence_ids) == 2
    _validate(chunks, result)


def test_wrapped_overlay_text_is_not_a_conflict():
    _, result = _profile(APPENDIX, "Họ tên bên mua: Phan\nGia Trâm\n")
    fact = _facts(result)["ten_ben_mua"]
    assert (fact.trang_thai, fact.gia_tri_chuan_json) == ("EXTRACTED", "Phan Gia Trâm")


def test_land_use_purpose_is_not_apartment_purpose():
    _, result = _profile("6. Mục đích sử dụng:\nĐất ở (xây dựng chung cư): 8.368,5 m2\n")
    assert result.profile.muc_dich_su_dung_can_ho is None


def test_seller_name_after_label_prefix_is_found():
    _, result = _profile(
        "BÊN BÁN NHÀ Ở (sau đây gọi tắt là Bên Bán)3:\n"
        "- Công ty: CÔNG TY CỔ PHẦN PHÁT TRIỂN ĐÔ THỊ QUỐC TẾ VIỆT NAM  \n"
        "(viết tắt là “VIDC”)\n",
        "BÊN BÁN NHÀ Ở (BÊN BÁN)\nTên Công ty: Công ty Cổ phần HBI\n",
    )
    (seller,) = [s for s in result.subjects if s.vai_tro == "BEN_BAN"]
    assert seller.ten_chu_the == "CÔNG TY CỔ PHẦN PHÁT TRIỂN ĐÔ THỊ QUỐC TẾ VIỆT NAM"
    assert result.profile.ben_ban_la_ca_nhan is False


def test_seller_heading_with_roman_numeral_or_name_on_same_line():
    _, roman = _profile(
        "I. BÊN BÁN CĂN HỘ CHUNG CƯ (sau đây gọi tắt là “Bên Bán”):\n"
        "CÔNG TY CỔ PHẦN TRUNG THỦY LANCASTER \n"
        "Giấy chứng nhận đăng ký doanh nghiệp số: 0312586710\n"
    )
    _, same_line = _profile(
        "BÊN BÁN: CÔNG TY CỔ PHẦN BẤT ĐỘNG SẢN ĐẦU TƯ VÀ PHÁT TRIỂN CAO ỐC  \n"
        "THIÊN LONG\n"
        "Giấy chứng nhận ĐKDN : 3703021584\n"
    )
    assert [s.ten_chu_the for s in roman.subjects] == ["CÔNG TY CỔ PHẦN TRUNG THỦY LANCASTER"]
    assert [s.ten_chu_the for s in same_line.subjects] == [
        "CÔNG TY CỔ PHẦN BẤT ĐỘNG SẢN ĐẦU TƯ VÀ PHÁT TRIỂN CAO ỐC THIÊN LONG"
    ]


def test_seller_heading_after_party_letter_and_title_case_company():
    _, letter = _profile(
        "I. BÊN A: BÊN BÁN NHÀ Ở (sau đây gọi tắt là Bên Bán): \nCÔNG TY CỔ PHẦN THÀNH PHỐ XANH  \n"
    )
    _, title_case = _profile(
        "I. BÊN BÁN CĂN HỘ CHUNG CƯ (sau đây gọi tắt là Bên bán):\n"
        "- Tên tổ chức, cá nhân: Công Ty TNHH Đầu Tư Xây Dựng Minh Hưng.\n"
    )
    assert [s.ten_chu_the for s in letter.subjects] == ["CÔNG TY CỔ PHẦN THÀNH PHỐ XANH"]
    assert [s.ten_chu_the for s in title_case.subjects] == [
        "Công Ty TNHH Đầu Tư Xây Dựng Minh Hưng."
    ]


SELLER = "I. BÊN BÁN CĂN HỘ (“Bên Bán”):\nCÔNG TY CỔ PHẦN ĐẦU TƯ BẤT ĐỘNG SẢN SIC\n"


@pytest.mark.parametrize(
    "text",
    [
        "“Nhà Chung Cư” là nhà chung cư nơi có Căn Hộ do Bên Bán làm chủ đầu tư.",
        "“Dự Án” là dự án do Công ty Cổ phần Đầu Tư Bất  \nĐộng Sản SIC là chủ đầu tư.",
    ],
)
def test_seller_is_investor_when_the_contract_says_so(text):
    _, result = _profile(SELLER + text)
    assert result.profile.ben_ban_la_chu_dau_tu is True
    assert _facts(result)["profile.ben_ban_la_chu_dau_tu"].evidence_ids


def test_another_company_as_investor_says_nothing_about_the_seller():
    _, result = _profile(SELLER + "“Dự Án” do Công ty Cổ phần Khác Hẳn làm chủ đầu tư.")
    assert result.profile.ben_ban_la_chu_dau_tu is None


def test_social_housing_title_and_home_purpose_variants():
    _, social = _profile("HỢP ĐỒNG MUA BÁN NHÀ Ở XÃ HỘI\nCĂN HỘ CHUNG CƯ CÔNG ĐOÀN\n")
    assert social.profile.la_nha_o_xa_hoi is True
    for line in (
        "Mục đích sử dụng Căn Hộ: chỉ dùng để ở.",
        "e) Mục đích sử dụng Căn Hộ: Dùng làm nhà ở.",
    ):
        _, result = _profile(line)
        assert result.profile.muc_dich_su_dung_can_ho == "DE_O"


def _signing(result):
    return next(m for m in result.time_markers if m.loai_moc == "SIGNING")


def test_signing_date_is_read_from_the_opening_sentence():
    chunks, result = _profile(
        "HỢP ĐỒNG MUA BÁN CĂN HỘ CHUNG CƯ\n"
        "Hôm nay, ngày 01 tháng 11 năm 2026, tại Hà Nội, chúng tôi gồm:\n"
    )
    p = result.profile
    assert (p.ngay_giao_ket, p.do_chinh_xac_ngay, p.loai_moc_ap_dung) == (
        date(2026, 11, 1),
        "DAY",
        "NGAY_GIAO_KET",
    )
    assert p.ngay_giao_ket_raw == "ngày 01 tháng 11 năm 2026"
    fact = _facts(result)["profile.ngay_giao_ket"]
    assert (fact.trang_thai, fact.phuong_phap) == ("EXTRACTED", "PHRASE_REGEX")
    assert fact.gia_tri_raw == "Hôm nay, ngày 01 tháng 11 năm 2026"
    assert (_signing(result).ngay, _signing(result).duoc_dung_phan_giai) == (
        date(2026, 11, 1),
        True,
    )
    _validate(chunks, result)


def test_signing_sentence_variants():
    cases = {
        "Hôm nay là ngày 5/3/2024 tại TP. Hồ Chí Minh": date(2024, 3, 5),
        "Hợp đồng này được lập vào ngày 12 tháng 7 năm 2023": date(2023, 7, 12),
        "Hợp đồng này được ký kết ngày 20\ntháng 01 năm 2022, gồm 10 điều": date(2022, 1, 20),
    }
    for text, expected in cases.items():
        assert _profile(f"HỢP ĐỒNG\n{text}\n")[1].profile.ngay_giao_ket == expected, text


def test_dates_that_are_not_the_signing_sentence_are_ignored():
    for text in (
        "Hà Nội, ngày 01 tháng 11 năm 2026",  # ngày soạn thảo ở đầu văn bản
        "theo Hợp đồng góp vốn được ký ngày 10 tháng 5 năm 2020",  # hợp đồng khác
        "Hôm nay, ngày ..... tháng ..... năm 20.....",  # mẫu trống
        "Hôm nay, ngày 31 tháng 02 năm 2026",  # ngày không tồn tại
    ):
        chunks, result = _profile(f"HỢP ĐỒNG MUA BÁN CĂN HỘ\n{text}\n")
        assert result.profile.ngay_giao_ket is None, text
        assert _signing(result).duoc_dung_phan_giai is False
        _validate(chunks, result)


def test_signing_sentence_agrees_with_label_or_is_a_conflict():
    same = "Hôm nay, ngày 16 tháng 02 năm 2017, tại Hà Nội"
    _, agree = _profile(BODY + same, APPENDIX)
    assert agree.profile.ngay_giao_ket == date(2017, 2, 16)
    assert _facts(agree)["ngay_giao_ket"].evidence_ids[1:]  # nhãn + câu đều là bằng chứng

    _, conflict = _profile(BODY + "Hôm nay, ngày 20 tháng 3 năm 2018", APPENDIX)
    assert conflict.profile.ngay_giao_ket is None
    fact = _facts(conflict)["ngay_giao_ket"]
    assert fact.trang_thai == "CONFLICT"
    assert fact.gia_tri_chuan_json == ["2017-02-16", "2018-03-20"]
    assert _signing(conflict).duoc_dung_phan_giai is False


def test_warranty_duration_and_start_have_literal_source_evidence():
    chunks, result = _profile(
        "Thời gian bảo hành nhà ở là 60 tháng tính từ ngày Bên Bán ký Biên bản "
        "nghiệm thu đưa nhà ở vào sử dụng."
    )
    facts = _facts(result)
    assert facts["warranty_months"].gia_tri_chuan_json == "60"
    assert facts["warranty_unit"].gia_tri_chuan_json == "MONTH"
    assert facts["warranty_start"].gia_tri_chuan_json == "COMPLETION_AND_ACCEPTANCE_INTO_USE"
    _validate(chunks, result)


def test_warranty_conflicts_are_not_silently_resolved():
    _, result = _profile("Bảo hành nhà ở là 60 tháng.", "Bảo hành nhà ở là 36 tháng.")
    assert _facts(result)["warranty_months"].trang_thai == "CONFLICT"
    assert "warranty_unit" not in _facts(result)


def test_event_markers_are_extracted_only_from_explicit_event_labels():
    chunks, result = _profile(
        "Là nhà ở xã hội: Không\nLà giao dịch điện tử: Có\n"
        "Ngày thu tiền thực tế: 2017-02-20\nNgày sử dụng hợp đồng theo mẫu: 2017-02-10\n"
    )
    assert result.profile.la_nha_o_xa_hoi is False
    assert result.profile.la_giao_dich_dien_tu is True
    markers = {x.loai_moc: x for x in result.time_markers}
    assert markers["COLLECTION"].ngay == date(2017, 2, 20)
    assert markers["TEMPLATE_USE"].ngay == date(2017, 2, 10)
    assert markers["SIGNING"].ngay is None
    _validate(chunks, result)


def test_maintenance_account_literals_retain_exact_source():
    chunks, profile = _profile(
        "Tài khoản bảo trì giả lập: TEST-MAINT-001; "
        "tên tài khoản TEST-CHU-DAU-TU; tổ chức tín dụng TEST-BANK.\n"
        "Tài khoản này riêng với tài khoản thu tiền mua căn hộ."
    )
    facts = _facts(profile)
    assert facts["maintenance_account_number"].gia_tri_chuan_json == "TEST-MAINT-001"
    assert facts["maintenance_account_holder"].gia_tri_chuan_json == "TEST-CHU-DAU-TU"
    assert facts["maintenance_bank"].gia_tri_chuan_json == "TEST-BANK"
    for e in profile.evidence:
        chunk = next(c for c in chunks if c.doan_id == e.doan_id)
        assert chunk.noi_dung[e.ky_tu_bat_dau : e.ky_tu_ket_thuc] == e.trich_dan


def test_maintenance_account_three_labels_not_confused_with_sale_payment_account():
    chunks, profile = _profile(
        "Tài khoản thanh toán tiền mua căn hộ: SALE-999\n"
        "Ngân hàng thanh toán tiền mua căn hộ: Ngân hàng bán hàng\n"
        "Tài khoản bảo trì: TEST-MAINT-070\n"
        "Tên tài khoản bảo trì: Công ty Mô Phỏng - kinh phí bảo trì\n"
        "Ngân hàng tài khoản bảo trì: Ngân hàng mô phỏng\n"
    )
    facts = _facts(profile)
    assert facts["maintenance_account_number"].gia_tri_chuan_json == "TEST-MAINT-070"
    assert facts["maintenance_bank"].gia_tri_chuan_json == "Ngân hàng mô phỏng"
    assert all(not f.human_verified for f in facts.values())
    _validate(chunks, profile)


def test_conflicting_maintenance_bank_labels_remain_conflict():
    _, profile = _profile(
        "Ngân hàng tài khoản bảo trì: Ngân hàng A giả lập\n"
        "Ngân hàng tài khoản bảo trì: Ngân hàng B giả lập\n"
    )
    assert _facts(profile)["maintenance_bank"].trang_thai == "CONFLICT"


def test_wrapped_account_holder_retains_full_value_and_exact_span():
    chunks, profile = _profile(
        "Tài khoản bảo trì: TEST-MAINT-001\n"
        "Tên tài khoản bảo trì: CÔNG TY CỔ PHẦN ĐẦU TƯ\n"
        "VÀ PHÁT TRIỂN DỰ ÁN MÔ PHỎNG - kinh phí bảo trì\n"
        "Ngân hàng tài khoản bảo trì: Ngân hàng mô phỏng\n"
    )
    f = _facts(profile)["maintenance_account_holder"]
    assert f.gia_tri_chuan_json == (
        "CÔNG TY CỔ PHẦN ĐẦU TƯ VÀ PHÁT TRIỂN DỰ ÁN MÔ PHỎNG - kinh phí bảo trì"
    )
    assert f.trang_thai == "EXTRACTED"
    _validate(chunks, profile)


def test_account_continuation_does_not_absorb_a_note():
    _, profile = _profile(
        "Tên tài khoản bảo trì: CÔNG TY MÔ PHỎNG\n"
        "Ghi chú: Không phải tài khoản đã mở thực tế.\n"
        "Ngân hàng tài khoản bảo trì: Ngân hàng mô phỏng\n"
    )
    assert _facts(profile)["maintenance_account_holder"].gia_tri_chuan_json == "CÔNG TY MÔ PHỎNG"


def test_justified_pdf_account_label_and_wrapped_value_preserve_literal_evidence():
    chunks, profile = _profile(
        "Tài khoản bảo trì: TEST-MAINT-012\n"
        "Tên  tài  khoản  bảo  trì:  CÔNG  TY  TNHH  MỘT  THÀNH  VIÊN\n"
        "XÂY DỰNG VÀ KINH DOANH NHÀ MÔ PHỎNG - kinh phí bảo trì\n"
        "Ngân hàng tài khoản bảo trì: Ngân hàng mô phỏng\n"
    )
    fact = _facts(profile)["maintenance_account_holder"]
    assert fact.trang_thai == "EXTRACTED"
    assert fact.gia_tri_chuan_json == (
        "CÔNG TY TNHH MỘT THÀNH VIÊN XÂY DỰNG VÀ KINH DOANH NHÀ MÔ PHỎNG - kinh phí bảo trì"
    )
    _validate(chunks, profile)


def test_full_header_seller_name_overrides_abbreviated_appendix_label():
    from legal_checker.modules.documents.chunker import chunk_document
    from legal_checker.modules.documents.parser import DocumentPage, DocumentText
    from legal_checker.modules.documents.profile_extractor import extract_profile

    body = (
        "Bên A: BÊN BÁN NHÀ Ở (sau đây gọi tắt là Bên Bán):\n"
        "Công ty Cổ phần Thương mại Du Lịch Vũng Tàu - Sài Gòn\n"
    )
    appendix = "PHỤ LỤC 01\nTên bên bán: CÔNG TY CỔ PHẦN TM – DL\n"
    doc = DocumentText(
        "a" * 64,
        (DocumentPage(1, body, "TEXT", True), DocumentPage(2, appendix, "TEXT", True)),
    )
    chunks = chunk_document(doc, hop_dong_id=HD, version="v")
    profile = extract_profile(chunks, hop_dong_id=HD, version="v")
    facts = _facts(profile)
    assert (
        facts["ten_ben_ban"].gia_tri_chuan_json
        == "Công ty Cổ phần Thương mại Du Lịch Vũng Tàu - Sài Gòn"
    )
    assert [s.ten_chu_the for s in profile.subjects if s.vai_tro == "BEN_BAN"] == [
        "Công ty Cổ phần Thương mại Du Lịch Vũng Tàu - Sài Gòn"
    ]

    different_doc = DocumentText(
        "a" * 64,
        (
            DocumentPage(1, body, "TEXT", True),
            DocumentPage(2, "PHỤ LỤC 01\nTên bên bán: CÔNG TY TNHH ABC KHÁC\n", "TEXT", True),
        ),
    )
    diff_chunks = chunk_document(different_doc, hop_dong_id=HD, version="v")
    diff_profile = extract_profile(diff_chunks, hop_dong_id=HD, version="v")
    assert _facts(diff_profile)["ten_ben_ban"].gia_tri_chuan_json == "CÔNG TY TNHH ABC KHÁC"


def test_complete_draft_court_only_clause_covers_court_dispatch_variants():
    from legal_checker.modules.documents.chunker import chunk_document
    from legal_checker.modules.documents.parser import DocumentPage, DocumentText
    from legal_checker.modules.documents.profile_extractor import extract_profile

    for text in (
        "Điều 18. Nếu không thương lượng được, một trong Các Bên có quyền đưa tranh chấp ra "
        "tòa án có thẩm quyền để giải quyết.",
        "Điều 18. Một trong hai bên có quyền yêu cầu Tòa án nhân dân có thẩm quyền giải quyết.",
    ):
        doc = DocumentText("a" * 64, (DocumentPage(1, text, "TEXT", True),))
        chunks = chunk_document(doc, hop_dong_id=HD, version="v")
        complete = extract_profile(chunks, hop_dong_id=HD, version="v", complete_draft_source=True)
        assert complete.profile.co_thoa_thuan_trong_tai is False
        fact = _facts(complete)["profile.co_thoa_thuan_trong_tai"]
        assert fact.phuong_phap == "COMPLETE_DRAFT_COURT_ONLY_V1"

        incomplete = extract_profile(
            chunks, hop_dong_id=HD, version="v", complete_draft_source=False
        )
        assert incomplete.profile.co_thoa_thuan_trong_tai is None

    arb = DocumentText(
        "a" * 64,
        (
            DocumentPage(
                1,
                "Một trong hai bên có quyền yêu cầu Tòa án nhân dân giải quyết hoặc trọng tài.",
                "TEXT",
                True,
            ),
        ),
    )
    arb_chunks = chunk_document(arb, hop_dong_id=HD, version="v")
    arb_profile = extract_profile(
        arb_chunks, hop_dong_id=HD, version="v", complete_draft_source=True
    )
    assert arb_profile.profile.co_thoa_thuan_trong_tai is None


def test_profile_extractor_handles_multiline_keywords_placeholders_and_house_rules():
    doc = DocumentText(
        "a" * 64,
        (
            DocumentPage(
                1,
                "HỢP ĐỒNG MUA BÁN CĂN HỘ CHUNG CƯ\n"
                "Căn cứ luật kinh\ndoanh bất động sản số 29/2023/QH15.\n"
                "Địa chỉ bên bán: [●]\n"
                "Địa chỉ bên bán: [Địa chỉ bên bán]\n"
                "Địa chỉ bên bán: Số 185 Đường Mô Phỏng, Hà Nội\n"
                "Địa chỉ bên mua: [Chưa điền]\n"
                "ĐIỀU 2. ĐẶC ĐIỂM NHÀ Ở\n"
                "Mua bán nhà ở hình thành trong tương\nlai theo quy định.\n"
                "Ngày Chủ đầu tư ban hành nội quy quản lý sử dụng nhà chung cư.\n",
                "TEXT",
                True,
            ),
        ),
    )
    chunks = chunk_document(doc, hop_dong_id=HD, version="v")
    profile = extract_profile(chunks, hop_dong_id=HD, version="v")
    facts = _facts(profile)
    assert profile.profile.tinh_trang_tai_san == "HINH_THANH_TRONG_TUONG_LAI"
    assert profile.profile.che_do_giao_dich is None  # no seller entity extracted here
    assert facts["dia_chi_ben_ban"].trang_thai == "EXTRACTED"
    assert facts["dia_chi_ben_ban"].gia_tri_chuan_json == "Số 185 Đường Mô Phỏng, Hà Nội"
    assert "dia_chi_ben_mua" not in facts
    assert profile.profile.ben_ban_la_chu_dau_tu is None
    # Verify real-estate law regex works with newline + seller
    doc_with_seller = DocumentText(
        "a" * 64,
        (
            DocumentPage(
                1,
                "HỢP ĐỒNG MUA BÁN CĂN HỘ CHUNG CƯ\n"
                "Căn cứ luật kinh\ndoanh bất động sản số 29/2023/QH15.\n"
                "Tên bên bán: CÔNG TY CỔ PHẦN MÔ PHỎNG\n",
                "TEXT",
                True,
            ),
        ),
    )
    seller_chunks = chunk_document(doc_with_seller, hop_dong_id=HD, version="v")
    seller_profile = extract_profile(seller_chunks, hop_dong_id=HD, version="v")
    assert seller_profile.profile.che_do_giao_dich == "KINH_DOANH_BDS"
    assert seller_profile.profile.ben_ban_la_chu_dau_tu is None
    # Corporate seller + apartment SPA + investor house rules -> ben_ban_la_chu_dau_tu=True
    doc_investor_house_rules = DocumentText(
        "a" * 64,
        (
            DocumentPage(
                1,
                "HỢP ĐỒNG MUA BÁN CĂN HỘ CHUNG CƯ\n"
                "Tên bên bán: CÔNG TY CỔ PHẦN MÔ PHỎNG\n"
                "Ngày Chủ đầu tư ban hành nội quy quản lý sử dụng nhà chung cư.\n",
                "TEXT",
                True,
            ),
        ),
    )
    investor_chunks = chunk_document(doc_investor_house_rules, hop_dong_id=HD, version="v")
    investor_profile = extract_profile(investor_chunks, hop_dong_id=HD, version="v")
    assert investor_profile.profile.ben_ban_la_ca_nhan is False
    assert investor_profile.profile.ben_ban_la_chu_dau_tu is True


def test_social_housing_label_and_title_do_not_emit_duplicate_fact_ids():
    chunks, result = _profile(
        "HỢP ĐỒNG MUA BÁN NHÀ Ở XÃ HỘI\nLà nhà ở xã hội: Có\nBên bán: CÔNG TY CỔ PHẦN A\n"
    )
    assert result.profile.la_nha_o_xa_hoi is True
    social_facts = [f for f in result.facts if f.ten_truong == "profile.la_nha_o_xa_hoi"]
    assert len(social_facts) == 1
    assert len({f.trich_xuat_id for f in result.facts}) == len(result.facts)
    _validate(chunks, result)


ELIGIBLE = "transition.future_sale_eligible_before_20240801"


def _sale(notice, signed="15/10/2026", asset="nhà ở hình thành trong tương lai"):
    chunks, result = _profile(
        f"HỢP ĐỒNG MUA BÁN CĂN HỘ\nNgày giao kết: {signed}\nCăn hộ là {asset}.\n{notice}"
    )
    _validate(chunks, result)
    return _facts(result).get(ELIGIBLE)


@pytest.mark.parametrize(
    "notice,eligible,raw",
    [
        (
            "- Căn cứ Giấy phép xây dựng số 10/GPXD ngày 30 tháng 6 năm 2025 của Sở Xây dựng;\n"
            "- Các văn bản sau: Văn bản số 8678/SXD-PTĐT ngày 18 tháng 03 năm 2026 của Sở "
            "Xây\n   dựng về việc thông báo điều kiện bán, cho thuê mua nhà ở hình thành trong "
            "tương lai;",
            False,
            "Văn bản số 8678/SXD-PTĐT ngày 18 tháng 03 năm 2026",
        ),
        (
            "Công văn số 6627/SXD-QLN ngày 29/07/2020 về việc đủ điều kiện bán nhà ở;",
            True,
            "Công văn số 6627/SXD-QLN ngày 29/07/2020",
        ),
        (
            "Thông báo của Sở xây dựng ngày 31/07/2024 về việc nhà ở đủ điều kiện được đưa vào "
            "kinh doanh.",
            True,
            "Thông báo của Sở xây dựng ngày 31/07/2024",
        ),
        ("Văn bản số 1/SXD ngày 01/08/2024 về việc đủ điều kiện để bán.", False, None),
    ],
)
def test_sale_notice_date_tells_whether_the_project_could_be_sold_before_the_new_law(
    notice, eligible, raw
):
    fact = _sale(notice)
    assert fact.gia_tri_chuan_json is eligible
    assert (fact.trang_thai, fact.phuong_phap) == ("DERIVED_REVIEW_PENDING", "SALE_NOTICE_DATE")
    assert fact.evidence_ids and not fact.human_verified
    assert raw is None or fact.gia_tri_raw == raw


@pytest.mark.parametrize(
    "notice",
    [
        "Căn hộ đủ điều kiện được bán theo quy định của pháp luật.",  # no document, no date
        "Căn cứ Thông báo số [*] ngày [*] của Sở Xây dựng về việc đủ điều kiện được bán.",
        "Văn bản số 5/SXD ngày 02/03/2026 về việc nhà ở chưa đủ điều kiện bán.",
        "Văn bản số 5/SXD ngày 02/03/2026 về quy hoạch; nhà ở đủ điều kiện bán.",
        "Văn bản số 5/UBND ngày 02/03/2026 về việc nhà ở đủ điều kiện bán.",
        "Văn bản số 5/SXD ngày 31/02/2026 về việc nhà ở đủ điều kiện bán.",
    ],
)
def test_no_sale_notice_means_no_answer(notice):
    assert _sale(notice) is None


def test_sale_notices_that_disagree_are_a_conflict_and_old_contracts_need_none():
    old = "Văn bản số 1/SXD ngày 01/03/2023 về việc đủ điều kiện bán;"
    new = "Văn bản số 2/SXD ngày 01/03/2026 về việc đủ điều kiện bán;"
    assert _sale(f"{old}\n{new}").trang_thai == "CONFLICT"
    assert _sale(new, signed="01/02/2026").trang_thai == "CONFLICT"  # dated after signing
    assert _sale(old, signed="24/02/2024") is None
    assert _sale(new, asset="nhà ở có sẵn") is None


@pytest.mark.parametrize(
    "below,address",
    [
        (
            "Số 8 Mạc Đĩnh Chi, Phường Sài Gòn, Thành phố Hồ Chí Minh\nViệt Nam",
            "Số 8 Mạc Đĩnh Chi, Phường Sài Gòn, Thành phố Hồ Chí Minh",
        ),
        ("Điện thoại: 028 1234, Phường Sài Gòn", None),  # the next label, not an address
        ("________, Phường ______", None),
        ("Tài khoản 8644567979", None),
    ],
)
def test_the_sellers_address_may_be_written_under_its_label(below, address):
    chunks, result = _profile(
        "I. BÊN A: BÊN BÁN NHÀ Ở (sau đây gọi tắt là Bên Bán):\nCÔNG TY CỔ PHẦN THÀNH PHỐ XANH\n"
        f"Địa chỉ trụ sở:  \n{below}\nMã số thuế: 0302419118\nII. BÊN B: BÊN MUA NHÀ Ở:"
    )
    _validate(chunks, result)
    fact = _facts(result).get("dia_chi_ben_ban")
    assert (fact and fact.gia_tri_chuan_json) == address


COPIES = "Hợp đồng này được lập thành 04 (bốn) bản và có giá trị như nhau, Bên Mua giữ 01 bản"


@pytest.mark.parametrize(
    "clause,electronic",
    [
        (f"{COPIES}, Bên Bán giữ 03 bản để lưu trữ.", False),
        ("Hợp đồng được lập thành 04\nbản có giá trị pháp lý như nhau, Bên Mua giữ 01 bản.", False),
        ("Hợp đồng được lập thành tám (08) bản gốc bao gồm bốn (04) bản tiếng Anh.", False),
        (f"{COPIES}. Việc sửa chữa phải đăng ký số lượng người ra vào.", False),
        (f"{COPIES}. Các bên có thể ký bằng chữ ký số.", None),
        (f"{COPIES}. Hợp đồng điện tử có giá trị như bản giấy.", None),
        ("Mọi thông báo phải được lập thành văn bản và gửi qua thư điện tử.", None),
        ("Biên bản được lập thành 02 bản.", None),
    ],
)
def test_the_paper_copies_clause_says_the_contract_is_not_electronic(clause, electronic):
    from legal_checker.modules.applicable_law.scope_resolver import get_field

    chunks, result = _profile(f"HỢP ĐỒNG MUA BÁN CĂN HỘ\nĐiều 19. Hiệu lực\n{clause}")
    _validate(chunks, result)
    assert result.profile.la_giao_dich_dien_tu is electronic
    fact = _facts(result).get("profile.la_giao_dich_dien_tu")
    if electronic is None:
        assert fact is None
        assert get_field(result, "la_giao_dich_dien_tu").value is None
    else:
        assert (fact.trang_thai, fact.phuong_phap) == ("DERIVED_REVIEW_PENDING", "PAPER_COPIES_V1")
        assert fact.evidence_ids and not fact.human_verified
        assert get_field(result, "la_giao_dich_dien_tu").value == "KHONG"


@pytest.mark.parametrize(
    "clause,months",
    [
        ("(a) Bảo hành về kết cấu: 60 (sáu mươi) tháng tính từ ngày Nhà chung cư được", "60"),
        ("Thời gian bảo hành đối với Căn Hộ là sáu mươi (60) tháng kể từ ngày Nhà Chung Cư", "60"),
        ("Thời hạn bảo hành Căn hộ là 36 tháng kể từ ngày nhà ở được", "36"),
    ],
)
def test_building_warranty_is_read_however_the_contract_writes_the_number(clause, months):
    chunks, result = _profile(f"Điều 9. Bảo hành nhà ở\n{clause} nghiệm thu đưa vào sử dụng.")
    _validate(chunks, result)
    facts = _facts(result)
    assert facts["warranty_months"].gia_tri_chuan_json == months
    assert facts["warranty_subject"].gia_tri_chuan_json == "BUILDING"
    assert facts["warranty_start"].gia_tri_chuan_json == "COMPLETION_AND_ACCEPTANCE_INTO_USE"


@pytest.mark.parametrize(
    "clause",
    [
        "Bảo hành thiết bị là 24 tháng kể từ ngày nghiệm thu nhà ở đưa vào sử dụng.",
        "Bảo hành phần nội thất: 12 tháng kể từ ngày nghiệm thu nhà ở đưa vào sử dụng.",
        "Bảo hành nhà ở theo Luật Nhà ở ngày 25 tháng 11 năm 2014, sau khi nghiệm thu.",
        "Bảo hành nhà ở theo quy định. Bên Bán nộp quỹ trong 6 tháng kể từ ngày bàn giao.",
    ],
)
def test_other_periods_are_not_the_building_warranty(clause):
    _, result = _profile(f"Điều 9. Bảo hành nhà ở\n{clause}")
    assert "warranty_months" not in _facts(result)


def test_accepted_form_registration_in_the_recitals_means_a_form_contract():
    _, result = _profile(
        "Căn cứ Thông báo số 6369/TB-SCT ngày 04 tháng 06 năm 2026 của Sở Công thương về việc "
        "chấp nhận đăng ký hợp đồng theo mẫu, điều kiện giao dịch chung;"
    )
    assert result.profile.la_hop_dong_theo_mau is True
    for text in (
        "Hai bên ký một hợp đồng mua bán khác theo mẫu do cơ quan thẩm quyền ban hành.",
        "Quyết định số 02/2012/QĐ-TTg về danh mục hàng hóa phải đăng ký hợp đồng theo mẫu.",
    ):
        assert _profile(text)[1].profile.la_hop_dong_theo_mau is None


_HOME = "\nĐIỀU 1. CĂN HỘ\nMục đích sử dụng căn hộ: để ở."


@pytest.mark.parametrize(
    "block,name",
    [
        (  # Mẫu Ia, Nghị định 96/2024: the label covers organisations too, the ID says who it is
            "II. BÊN MUA NHÀ Ở (sau đây gọi tắt là Bên mua)\n"
            "- Tên tổ chức, cá nhân: Trần Thị Bình\n- Căn cước số: 001000000002, cấp 15/08/2024",
            "Trần Thị Bình",
        ),
        ("BÊN MUA: Ông Nguyễn Văn A, CCCD số 001090000001.", "Nguyễn Văn A"),
        ("BÊN MUA (Bên B): Bà Lê Thị Cúc\nĐịa chỉ: Hà Nội", "Lê Thị Cúc"),
        ("2/. BÊN MUA CĂN HỘ :\n2.1./.Ông/Bà        :Đặng Mai Phương\nCMND :", "Đặng Mai Phương"),
        ("Bên B: BÊN MUA NHÀ Ở:\n- Ông (bà): Vũ Hà     Sinh năm: 1985", "Vũ Hà"),
    ],
)
def test_the_buyer_is_read_from_the_buyers_own_block(block, name):
    _, profile = _profile(block + _HOME)
    assert [s.ten_chu_the for s in profile.subjects if s.vai_tro == "BEN_MUA"] == [name]
    assert profile.profile.ben_mua_la_ca_nhan is True
    assert profile.profile.muc_dich_giao_dich == "TIEU_DUNG_KHONG_THUONG_MAI"
    assert _facts(profile)["ten_ben_mua"].gia_tri_chuan_json == name


@pytest.mark.parametrize(
    "block",
    [
        "BÊN MUA NHÀ Ở:\n- Tên tổ chức, cá nhân: ..................\n- Căn cước số: ........",
        "BÊN MUA NHÀ Ở:\n- Tên tổ chức, cá nhân: Trần Thị Bình\n- Địa chỉ: Hà Nội",  # who is it?
        "BÊN MUA: CÔNG TY CỔ PHẦN MINH HỌA\nÔng: Nguyễn Văn A - Chức vụ: Giám đốc",
        "BÊN MUA NHÀ Ở:\n- Tên tổ chức, cá nhân: Công ty Cổ phần Minh Họa\n"
        "- Đại diện: Ông Nguyễn Văn A, căn cước số 001000000002",
        "BÊN MUA NHÀ Ở:\n- Điện thoại: 0900\nBÊN BÁN:\nÔng Nguyễn Văn A",
        "BÊN MUA NHÀ Ở:\n- Ông/Bà:            Sinh năm:\n- Đại diện bởi Ông: Nguyễn Văn A",
    ],
)
def test_a_blank_form_or_a_company_is_not_read_as_a_private_buyer(block):
    _, profile = _profile(block + _HOME)
    assert profile.profile.ben_mua_la_ca_nhan is None
    assert profile.profile.muc_dich_giao_dich is None


def test_the_state_form_warranty_and_upkeep_wording_are_read():
    _, profile = _profile(
        "HỢP ĐỒNG MUA BÁN CĂN HỘ CHUNG CƯ\n"
        "Thời hạn bảo hành căn hộ và nhà chung cư là 24 (hai mươi bốn) tháng.\n"
        "Kinh phí bảo trì phần sở hữu chung của nhà chung cư bằng 3% giá bán căn hộ.\n"
    )
    facts = _facts(profile)
    assert str(facts["warranty_months"].gia_tri_chuan_json) == "24"
    assert str(facts["maintenance_stated_percent"].gia_tri_chuan_json) == "3"
