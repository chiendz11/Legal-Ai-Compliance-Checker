"""Group A step 2: C02 profile extraction with evidence, conflicts and unknowns."""

import json
from datetime import date
from decimal import Decimal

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
    assert (
        _facts(diff_profile)["ten_ben_ban"].gia_tri_chuan_json == "CÔNG TY TNHH ABC KHÁC"
    )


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
