"""Vietnamese wording of stored codes and engine notes, for the PDF and Word exports.

This mirrors what the web shows (frontend/src/shared/labels.ts, fieldLabels.ts, profileValues.ts
and features/reports/explain.ts), so a file and the screen say the same thing. It only words what
is stored: no status is recomputed, and a code without a label stays visible as it is.
tests/unit/test_report_wording.py fails when a label table and its web counterpart differ.
"""

import re
from datetime import date, datetime, timedelta, timezone
from typing import Any

from legal_checker.modules.reports.assessment_status import (
    criterion_display_status,
    requirement_display_status,
)

LABELS: dict[str, dict[str, str]] = {
    "requirement": {
        "OUTSIDE_REVIEW_SCOPE": "Ngoài phạm vi rà soát dự thảo",
        "NOT_TRIGGERED": "Không phát sinh điều kiện",
        "COMPLIANT": "Đạt",
        "PARTIAL": "Đạt một phần",
        "NON_COMPLIANT": "Không đạt",
        "INSUFFICIENT": "Chưa kết luận được",
    },
    "criterion": {
        "OUTSIDE_REVIEW_SCOPE": "Ngoài phạm vi rà soát dự thảo",
        "EXCLUDED": "Không áp dụng theo điều kiện",
        "SATISFIED": "Đáp ứng",
        "MISSING": "Thiếu nội dung",
        "VIOLATED": "Vi phạm",
        "UNKNOWN": "Chưa xác định",
    },
    "citation": {
        "VALID": "Hợp lệ",
        "STALE": "Hết hiệu lực / bị thay thế",
        "INVALID": "Không hợp lệ",
        "UNKNOWN": "Chưa xác minh",
    },
    "severity": {
        "LOW": "Thấp",
        "MEDIUM": "Trung bình",
        "HIGH": "Cao",
        "CRITICAL": "Nghiêm trọng",
        "REVIEW_REQUIRED": "Cần luật sư xem xét",
    },
    "reportStatus": {
        "DRAFT": "Báo cáo sơ bộ",
        "REVIEW_REQUIRED": "Chờ duyệt",
        "PUBLISHED": "Đã phát hành",
    },
    "review": {
        "PENDING": "Chưa rà soát",
        "IN_REVIEW": "Đang rà soát",
        "APPROVED": "Đã duyệt",
    },
    "reasonCode": {
        "IN_FORCE_AT_DATE": "Văn bản đang có hiệu lực tại ngày ký kết",
        "REPLACED_BEFORE_DATE": "Văn bản đã bị thay thế trước ngày ký kết",
        "EXPIRED_BEFORE_DATE": "Văn bản đã hết hiệu lực trước ngày ký kết",
        "NOT_YET_IN_FORCE_AT_DATE": "Văn bản chưa có hiệu lực tại ngày ký kết",
        "RELEVANT_DATE_UNKNOWN": "Chưa rõ ngày ký kết để xác minh hiệu lực",
        "EFFECTIVE_DATE_UNKNOWN": "Chưa xác định được ngày hiệu lực",
        "CATALOG_NUMBER_MATCH": "Khớp số hiệu trong danh mục luật",
        "CATALOG_TITLE_YEAR_MATCH": "Khớp tên luật và năm ban hành",
        "CONTRACT_NUMBER_ANCHOR_MATCH": "Liên kết theo mỏ neo số hiệu trong hợp đồng",
        "NAME_ONLY_VERSION_IDENTITY_AMBIGUOUS": (
            "Chỉ nêu tên văn bản, chưa đủ thông tin xác định phiên bản"
        ),
        "NUMBER_IDENTITY_TEMPORAL_DOMAIN_REVIEW_PENDING": (
            "Chưa xác minh được số hiệu, hiệu lực và lĩnh vực của văn bản"
        ),
        "NUMBER_NOT_IN_CATALOG": "Số hiệu chưa có trong danh mục luật",
        "NUMBER_TITLE_MISMATCH": "Tên văn bản không khớp với số hiệu",
        "NUMBER_YEAR_MISMATCH": "Năm ban hành không khớp với số hiệu",
        "MULTIPLE_CATALOG_CANDIDATES": "Trùng lặp nhiều văn bản trong danh mục",
    },
    "docStatus": {
        "HISTORICAL": "Hết hiệu lực (đã có luật mới thay thế)",
        "HISTORICAL_CAN_XAC_MINH_NGAY_HET_HIEU_LUC": (
            "Hết hiệu lực (ngày hết hiệu lực cần xác minh)"
        ),
        "CURRENT": "Đang có hiệu lực hiện hành",
        "AMENDED_PARTIAL": "Đang có hiệu lực (đã sửa đổi một phần)",
        "CHUA_XAC_MINH_TOAN_BO_SUA_DOI": "Đang hiệu lực (cần rà soát sửa đổi)",
        "BAN_HOP_NHAT_KHONG_TAO_HIEU_LUC_MOI": "Văn bản hợp nhất (tra cứu)",
        "SOURCE_CHECKED": "Đã kiểm tra nguồn",
        "CURRENT_CHECKED_METADATA": "Đang có hiệu lực hiện hành",
        "CURRENT_CORE_LIST_CHECKED": "Đang có hiệu lực (danh mục chuẩn)",
    },
    "actionType": {
        "SUA_DOI_DIEU_KHOAN": "Sửa đổi điều khoản",
        "BO_SUNG_DIEU_KHOAN": "Bổ sung điều khoản",
        "ADD": "Bổ sung điều khoản",
        "AMEND_OR_PERFORM_CORRECTIVE_ACTION": "Sửa điều khoản hoặc khắc phục",
        "THAY_THE_CAN_CU": "Cập nhật căn cứ pháp luật",
        "VERIFY": "Xác minh thực tế",
        "VERIFY_REFERENCE": "Xác minh viện dẫn pháp luật",
        "REQUEST_EVIDENCE": "Yêu cầu bổ sung tài liệu",
        "REQUEST_VERIFICATION": "Yêu cầu xác minh",
        "THOA_THUAN_LAI": "Thỏa thuận lại điều khoản",
    },
    "scope": {
        "MATCH": "Thuộc phạm vi",
        "NO_MATCH": "Ngoài phạm vi",
        "UNKNOWN": "Chưa rõ phạm vi",
    },
    "version": {
        "RESOLVED": "Đã chọn điều luật",
        "UNKNOWN": "Chưa chọn được điều luật",
    },
    "applicability": {
        "CONFIRMED": "Có áp dụng",
        "NOT_APPLICABLE": "Không áp dụng",
        "UNKNOWN": "Chưa rõ",
    },
    "markerType": {
        "SIGNING": "Ký kết",
        "TEMPLATE_USE": "Sử dụng hợp đồng mẫu",
        "DEPOSIT_AGREEMENT": "Thỏa thuận đặt cọc",
        "EXPECTED_HANDOVER": "Dự kiến bàn giao",
        "COLLECTION": "Thu tiền",
        "PRE_HANDOVER_COLLECTION": "Thu tiền trước bàn giao",
        "PRE_CERTIFICATE_COLLECTION": "Thu tiền trước khi cấp giấy chứng nhận",
    },
}

NO_DATA = "chưa có"

FIELD_LABELS = {
    "loai_hop_dong_id": "Loại hợp đồng",
    "doi_tuong": "Đối tượng mua bán",
    "linh_vuc": "Lĩnh vực",
    "he_phap_luat": "Luật điều chỉnh",
    "muc_dich_giao_dich": "Mục đích giao dịch",
    "ngay_giao_ket": "Ngày ký hợp đồng",
    "ngay_giao_ket_raw": "Ngày ký (nguyên văn)",
    "do_chinh_xac_ngay": "Độ chính xác ngày",
    "trang_thai_ngay": "Trạng thái ngày",
    "loai_moc_ap_dung": "Loại mốc áp dụng",
    "ngay_hieu_luc_hop_dong": "Ngày hợp đồng có hiệu lực",
    "ngay_ban_giao_du_kien": "Ngày bàn giao dự kiến",
    "quan_he_chu_the": "Quan hệ giữa các bên",
    "ben_ban_co_von_nuoc_ngoai": "Bên bán có vốn nước ngoài",
    "ben_ban_la_chu_dau_tu": "Bên bán là chủ đầu tư",
    "transition.future_sale_eligible_before_20240801": "Dự án đủ điều kiện bán trước 01/08/2024",
    "ben_ban_la_ca_nhan": "Bên bán là cá nhân",
    "ben_mua_la_ca_nhan": "Bên mua là cá nhân",
    "gia_tri_hop_dong": "Giá bán",
    "don_vi_tien": "Đơn vị tiền",
    "tinh_trang_tai_san": "Tình trạng tài sản",
    "la_nha_o_xa_hoi": "Là nhà ở xã hội",
    "la_hop_dong_theo_mau": "Dùng hợp đồng mẫu",
    "la_nha_xay_moi": "Là nhà xây mới",
    "che_do_giao_dich": "Hình thức giao dịch",
    "muc_dich_su_dung_can_ho": "Mục đích sử dụng căn hộ",
    "dien_tich": "Diện tích sử dụng căn hộ (m²)",
    "gross_area_m2": "Diện tích sàn xây dựng căn hộ (m²)",
    "land_area_m2": "Diện tích thửa đất (m²)",
    "document_stage": "Trạng thái tài liệu",
    "warranty_subject": "Đối tượng bảo hành",
    "warranty_months": "Thời hạn bảo hành (tháng)",
    "loai_chu_the": "Tư cách các bên",
    "la_chu_the_kinh_doanh": "Bên bán là chủ thể kinh doanh bất động sản",
    "la_giao_dich_dien_tu": "Giao dịch điện tử",
    "can_danh_gia_trong_tai": "Điều khoản trọng tài",
    "co_thoa_thuan_trong_tai": "Có thỏa thuận trọng tài",
    "co_thoa_thuan_dat_coc": "Có thỏa thuận đặt cọc",
}

VALUE_LABELS = {
    "loai_hop_dong_id": {
        "MB_CAN_HO_CHUNG_CU": "Mua bán căn hộ chung cư",
        "MB_BAT_DONG_SAN": "Mua bán bất động sản",
        "MB_HOP_DONG_MUA_BAN": "Hợp đồng mua bán",
    },
    "doi_tuong": {"NHA_O": "Nhà ở"},
    "linh_vuc": {"NHA_O": "Nhà ở"},
    "he_phap_luat": {"VIET_NAM": "Pháp luật Việt Nam"},
    "muc_dich_giao_dich": {
        "TIEU_DUNG_KHONG_THUONG_MAI": "Mua để sử dụng (tiêu dùng, không kinh doanh)",
        "KINH_DOANH": "Mua để kinh doanh",
    },
    "quan_he_chu_the": {"DOANH_NGHIEP_VA_CA_NHAN": "Doanh nghiệp bán cho cá nhân"},
    "tinh_trang_tai_san": {
        "HINH_THANH_TRONG_TUONG_LAI": "Nhà hình thành trong tương lai (chưa xây xong)",
        "CO_SAN": "Nhà có sẵn",
        "DA_HOAN_THANH": "Nhà đã hoàn thành",
    },
    "che_do_giao_dich": {
        "KINH_DOANH_BDS": "Kinh doanh bất động sản (chủ đầu tư bán)",
        "LUAT_NHA_O": "Mua bán nhà ở thông thường (Luật Nhà ở)",
        "BAN_LAI_CA_NHAN": "Cá nhân bán lại",
        "NOXH": "Nhà ở xã hội",
    },
    "muc_dich_su_dung_can_ho": {"DE_O": "Để ở"},
    "loai_moc_ap_dung": {
        "NGAY_GIAO_KET": "Ngày ký hợp đồng",
        "NGAY_HIEU_LUC": "Ngày hợp đồng có hiệu lực",
        "NGAY_SU_KIEN": "Ngày phát sinh sự kiện",
        "TEMPLATE_USE": "Ngày sử dụng hợp đồng mẫu",
    },
    "do_chinh_xac_ngay": {"DAY": "Theo ngày", "MONTH": "Theo tháng", "YEAR": "Chỉ biết năm"},
    "trang_thai_ngay": {
        "EXTRACTED": "Đọc từ hợp đồng",
        "SYNTHETIC_SOURCE_EXTRACTED": "Đọc từ dữ liệu mẫu",
    },
}

# What a reviewer may edit: target kind, then its fields (frontend ReviewWorkbench KINDS).
REVIEW_TARGETS: dict[str, tuple[str, dict[str, tuple[str, str | None]]]] = {
    "ket_qua_tuan_thu": ("Kết luận quy định", {"status": ("Trạng thái", "requirement")}),
    "ket_qua_tieu_chi": (
        "Điểm kiểm tra",
        {"finding": ("Kết quả", "criterion"), "giai_thich": ("Giải thích", None)},
    ),
    "phat_hien_vien_dan": (
        "Viện dẫn",
        {"status": ("Trạng thái", "citation"), "ly_do": ("Lý do", None)},
    ),
    "ket_qua_rui_ro": (
        "Rủi ro",
        {"severity": ("Mức độ", "severity"), "giai_thich": ("Giải thích", None)},
    ),
    "khuyen_nghi_danh_gia": (
        "Khuyến nghị",
        {"uu_tien": ("Ưu tiên", "severity"), "noi_dung": ("Nội dung", None)},
    ),
}


def label(kind: str, code: Any) -> str:
    """The wording of one stored code; an unknown code is shown as it is, never hidden."""
    if code is None:
        return NO_DATA
    return LABELS.get(kind, {}).get(str(code), str(code))


def vi_date(value: Any) -> str:
    """2024-08-01 -> 01/08/2024; anything else is returned as it is."""
    if value is None:
        return NO_DATA
    if isinstance(value, date):
        return value.strftime("%d/%m/%Y")
    match = re.match(r"^(\d{4})-(\d{2})-(\d{2})", str(value))
    return "/".join(reversed(match.groups())) if match else str(value)


_VIETNAM = timezone(timedelta(hours=7))


def vi_time(value: Any) -> str:
    """An ISO timestamp on the reader's clock: 03/11/2026 15:30 (giờ Việt Nam)."""
    if value is None:
        return NO_DATA
    try:
        moment = datetime.fromisoformat(str(value))
    except ValueError:
        return str(value)
    if moment.tzinfo is None:  # no zone recorded: shown as written
        return moment.strftime("%d/%m/%Y %H:%M")
    return moment.astimezone(_VIETNAM).strftime("%d/%m/%Y %H:%M") + " (giờ Việt Nam)"


def _humanise(code: str) -> str:
    return code.replace("_", " ").strip().lower().capitalize()


def field_label(name: str) -> str:
    return FIELD_LABELS.get(name) or _humanise(name)


def _number(value: float | int) -> str:
    whole, _, rest = f"{value:,}".partition(".")
    return whole.replace(",", ".") + (f",{rest}" if rest.strip("0") else "")


def profile_rows(profile: dict[str, Any]) -> list[list[str]]:
    """Contract facts as words, dates and amounts. The unit is written with the amount."""
    rows = []
    for name, value in profile.items():
        if name == "don_vi_tien" or (name == "ngay_giao_ket_raw" and profile.get("ngay_giao_ket")):
            continue
        if value is None or value == "UNKNOWN":
            text = NO_DATA
        elif isinstance(value, bool):
            text = "Có" if value else "Không"
        elif name == "gia_tri_hop_dong":
            unit = profile.get("don_vi_tien")
            try:
                number = float(value)
                amount = _number(int(number) if number.is_integer() else number)
            except (TypeError, ValueError):
                amount = str(value)
            text = f"{amount} {'đồng' if unit in (None, 'VND') else unit}"
        elif isinstance(value, str):
            known = VALUE_LABELS.get(name)
            if known is None:
                text = vi_date(value)
            else:
                coded = re.fullmatch(r"[A-Z0-9_]+", value)
                text = known.get(value) or (_humanise(value) if coded else value)
        elif isinstance(value, int | float):
            text = _number(value)
        else:
            text = str(value)
        rows.append([field_label(name), text])
    return rows


# --- Engine notes -----------------------------------------------------------------------------

_VIETNAMESE = re.compile(
    "[ăâđêôơưàáạảãèéẹẻẽìíịỉĩòóọỏõùúụủũỳýỵỷỹấầẩẫậắằẳẵặếềểễệốồổỗộớờởỡợứừửữự]", re.I
)
_ENGINE_TRACE = re.compile(
    r"Cannot accept a finding|Unresolved gate|Provider uncertainty|Requirement applicability"
    r"|Criterion (?:local_applicability|requires)|^(?:INSUFFICIENT|UNKNOWN):|\b[a-z]+_[a-z_]+="
)
_NOT_CONCLUDABLE = re.compile("Không gọi AI: điểm kiểm tra này cần dữ kiện")
_REVIEW_PREFIX = re.compile(
    r"^Nội dung (?:điều khoản )?cần chuyên viên pháp chế rà soát trực tiếp:\s*"
)
# Working terms the AI copies from its instructions into Vietnamese sentences.
_BORROWED_WORDS = {
    "SATISFIED": "đáp ứng",
    "VIOLATED": "vi phạm",
    "MISSING": "thiếu nội dung",
    "UNKNOWN": "chưa xác định",
    "DRAFT_REVIEW": "rà soát dự thảo",
    "local_applicability": "điều kiện áp dụng riêng",
    "predicate": "điều kiện",
    "criterion": "điểm kiểm tra",
    "rule": "quy tắc",
    "gate": "điều kiện",
    "PRESENT": "có",
    "ABSENT": "không có",
    "evidence": "đoạn trích",
    "interpretation_notes": "ghi chú áp dụng",
    "placeholder": "ô trống",
}
_BORROWED = re.compile(r"\b(?:" + "|".join(_BORROWED_WORDS) + r")\b")


# "Q3", "Q9–Q10", "các đoạn Q24 và Q27": numbers of the quotes the AI was given.
_QUOTE_LABELS = re.compile(
    r"(^|.\s*)(?:các (?:dòng|đoạn|trích đoạn) )?\bQ\d+(?:\s*[–-]\s*Q?\d+)?"
    r"(?:(?:, | và )Q\d+(?:\s*[–-]\s*Q?\d+)?)*",
    re.IGNORECASE,
)


def strip_engine_marks(text: str) -> str:
    text = re.sub(r"Conclusion target:[^.]*\.\s*", "", text)
    text = re.sub(r"\[(?:MACHINE_DRAFT_REVIEW|BACKEND_LANGUAGE_CHECK)\]\s*", "", text)

    def contract(match: re.Match[str]) -> str:
        starts = re.search(r"^$|[.:;]\s*$", match[1])
        return f"{match[1]}{'Hợp đồng' if starts else 'hợp đồng'}"

    return _QUOTE_LABELS.sub(contract, text).strip()


def _plain_words(text: str) -> str:
    """Vietnamese for working terms inside a Vietnamese sentence; other text is left alone."""
    if not _VIETNAMESE.search(text):
        return text
    return _BORROWED.sub(lambda m: _BORROWED_WORDS[m.group()], text)


# Names of the engine's own risk signals ("PAYMENT_GCN_CONFLICT").
_SIGNAL_CODE = r"[A-Z][A-Z0-9]+(?:_[A-Z0-9]+)+"
# "…, phù hợp tín hiệu A_B/C_D và trái giới hạn" -> "…, trái giới hạn".
_SIGNAL_ASIDE = re.compile(
    r",?\s*(?:phù hợp|khớp)(?: với)?(?: các)? (?:tín hiệu|dấu hiệu)(?: rủi ro)?\s+"
    rf"{_SIGNAL_CODE}(?:\s*[/,]\s*{_SIGNAL_CODE})*(\s+và(?=\s))?"
)
# A clause in which the AI only reports on its own inputs, or says something else changes nothing.
_ASIDE = re.compile(
    r"fact[ _]?sheet|risk[ _]signal|interpretation_notes|placeholder"
    r"|(?:ô trống|chỗ trống|tín hiệu|dấu hiệu|rủi ro|mâu thuẫn|dữ kiện)[^.;]*"
    r"không (?:liên quan|làm (?:thay )?đổi|ảnh hưởng)"
    r"|không (?:thấy|có) mâu thuẫn|xác nhận điểm này|phù hợp với trích dẫn"
    r"|^(?:tín hiệu|dấu hiệu)[^.;]*(?:củng cố|hỗ trợ đối chiếu)"
    r"|^phạm vi (?:áp dụng|tiêu dùng)[^,;]*(?:phù hợp|khớp)$",
    re.I,
)
_ENGINE_WORDS = re.compile(
    r"\b(?:finding|gate|requirement|criterion|VIOLATED|MISSING|UNKNOWN|HIGH|MEDIUM|LOW"
    r"|quy_tac\w*|TC_[A-Z0-9_]+)\b"
)
# The reader's word for a working term (plainText.ts keeps the same list).
_READER_WORDS = [
    (re.compile(rf"\s*\b{_SIGNAL_CODE}\b"), ""),
    (re.compile(r"\b(?:document[ _])?fact[ _]?sheet\b", re.I), "thông tin trích từ hợp đồng"),
    (re.compile(r"\b(?:document[ _])?risk[ _]signals?\b", re.I), "dấu hiệu rủi ro"),
    (re.compile(r"\binterpretation_notes\b"), "ghi chú áp dụng"),
    (re.compile(r"\bplaceholder\b", re.I), "ô trống"),
    (re.compile(r"\bscope\b", re.I), "phạm vi"),
    (re.compile(r"\btín hiệu\b"), "dấu hiệu"),
    (re.compile(r"\bTín hiệu\b"), "Dấu hiệu"),
    (re.compile(r"\bGCN\b"), "Giấy chứng nhận"),
    (re.compile(r"\bVND\b"), "đồng"),
]
# The AI's words for the rule it was given; in its own advice they keep their everyday sense.
_RULE_WORDS = [
    (re.compile(r"\bmệnh đề\b"), "nội dung"),
    (re.compile(r"\bMệnh đề\b"), "Nội dung"),
    (re.compile(r"\btiêu chí\b"), "quy định"),
    (re.compile(r"\bTiêu chí\b"), "Quy định"),
]


def reader_words(text: str, rule: bool = True) -> str:
    for term, word in _READER_WORDS + (_RULE_WORDS if rule else []):
        text = term.sub(word, text)
    return text


def _tidy(note: str) -> str:
    """Chunk labels (D16) and "batch" mean nothing to a reader."""
    note = re.sub(r"\s+(?:tại|ở|trong|theo)\s+D\d+(?!\w)", "", note)
    note = re.sub(r"\bD\d+(?!\w)", "một đoạn hợp đồng", note)
    return re.sub(
        r"\b(b)atch\b(?: này\b)?",
        lambda m: "Phần này" if m[1] == "B" else "phần này",
        note,
        flags=re.IGNORECASE,
    )


def _readable(text: str) -> bool:
    return bool(text and _VIETNAMESE.search(text) and not _ENGINE_WORDS.search(text))


# The AI ends the explanation of a violated check with one sentence on how to fix the clause
# (llm_observations.INSTRUCTIONS); a contract read in parts joins its notes with ".; ".
_FIX = re.compile(r"\s*Gợi ý sửa:\s*(.*?)(?=\.;\s|;\s+(?:Batch|Chunk|Các chunk)\b|$)", re.S)


def reader_fix(text: str | None) -> str | None:
    """How the AI proposes to fix the clause, apart from what it found (plainText.ts readerFix)."""
    found = _FIX.search(strip_engine_marks(text or ""))
    fix = reader_words(_tidy(found[1]), rule=False).strip().rstrip(".") if found else ""
    return f"{fix[0].upper()}{fix[1:]}." if _readable(fix) else None


def reader_note(text: str | None) -> str | None:
    """What the contract says about one check, for a reader who is not a lawyer.

    The stored explanation without the clauses about the AI's own inputs and without its working
    terms. A contract read in parts leaves one note per part, joined by ".; "; the first one
    states the finding. None when nothing readable is left (plainText.ts readerNote).
    """
    stated = _FIX.sub("", strip_engine_marks(text or ""))
    parts = re.split(r"\.;\s+|;\s+(?=(?:Batch|Chunk|Các chunk)\b)", stated)
    note = next((p for p in parts if _readable(p) and not _ENGINE_TRACE.search(p)), None)
    if not note:
        return None
    said = re.sub(r"\s*theo interpretation_notes\b", "", _tidy(note), flags=re.I)
    said = _SIGNAL_ASIDE.sub(lambda m: "," if m[1] else "", said)
    sentences: list[str] = []
    pieces = re.split(r"(?<=[.!?])\s+", said)
    joined: list[str] = []
    for piece in pieces:  # a sentence starts with a capital letter
        if joined and not piece[:1].isupper():
            joined[-1] += " " + piece
        else:
            joined.append(piece)
    for sentence in joined:
        kept: list[str] = []
        dropped = False
        for clause in re.split(r";\s+", sentence.rstrip(". \n")):
            # A short clause after a dropped one has lost its subject.
            orphan = dropped and clause[:1].islower() and len(clause.split()) <= 6
            if _ASIDE.search(clause) or orphan:
                dropped = True
            else:
                dropped = False
                kept.append(clause)
        line = reader_words("; ".join(kept)).strip()
        if not sentences:  # the sentence "Tuy nhiên" answered may have been about the AI's inputs
            line = re.sub(r"^Tuy nhiên,\s*", "", line)
        if _readable(line):
            sentences.append(line[0].upper() + line[1:] + ".")
    return " ".join(sentences[:3]) or None


def first_note(text: str | None) -> str | None:
    """The note that states a finding, for a reader who needs one sentence; None if English."""
    notes = _notes(text or "")
    return notes[0] if notes and _VIETNAMESE.search(notes[0]) else None


def reading_notes(text: str) -> str:
    """Notes left by each batch of a long contract, once each and without batch labels."""
    return " ".join(_notes(text))


def _notes(text: str) -> list[str]:
    notes: list[str] = []
    for part in re.split(r";\s+", strip_engine_marks(text)):
        if _ENGINE_TRACE.search(part):
            continue
        note = re.sub(
            r"\b(?:document[ _])?fact[ _]sheet\b",
            "thông tin trích từ hợp đồng",
            _tidy(part),
            flags=re.I,
        )
        note = re.sub(r"\b(?:document[ _])?risk[ _]signals?\b", "tín hiệu rủi ro", note, flags=re.I)
        note = _plain_words(note).strip()
        if len(note) > 1:
            note = note[0].upper() + note[1:]
            note = note.rstrip(". \n") + "."
            if note not in notes:
                notes.append(note)
    return notes


def _exclusion_reason(raw: str) -> str:
    if raw.startswith("REVIEW_SCOPE_EXCLUDED:"):
        return (
            "Cần giấy tờ về việc ký kết, thu tiền, bàn giao hoặc hồ sơ bên ngoài nên chưa được "
            "đánh giá. Không được coi là đã đáp ứng."
        )
    if re.match(r"C05 (?:NOT_APPLICABLE|scope exclusion):", raw):
        return "Quy định này không áp dụng cho hợp đồng theo thông tin đọc được."
    if raw.startswith("Optional mechanism verified as not selected"):
        return "Hợp đồng không chọn cơ chế tùy chọn này nên quy định không áp dụng."
    # "Criterion local NO_MATCH: <POLICY_CODE>: <Vietnamese sentence>"
    raw = re.sub(r"^(?:Criterion local NO_MATCH:\s*)?(?:[A-Z][A-Z0-9_]+:\s*)*", "", raw)
    return reading_notes(raw) if _VIETNAMESE.search(raw) else "Không áp dụng cho hợp đồng này."


# The start of compliance.state_form.MESSAGE.
_STATE_FORM = "Câu này giữ nguyên theo hợp đồng mẫu của Nhà nước"


def _unknown_reason(raw: str) -> str:
    """Why a check has no conclusion: the first, most basic cause in the stored trace."""
    if disagreement := re.search(r"(?:Hai|Các) lần hỏi AI[^;]*", raw):
        return _plain_words(disagreement.group().strip())
    if _STATE_FORM in raw:
        what = "thiếu điều khoản" if "là thiếu điều khoản" in raw else "vi phạm"
        return f"{_STATE_FORM} (Mẫu Ia, Nghị định 96/2024/NĐ-CP) nên không kết luận là {what}."
    if re.search(r"applicability/scope/version is not confirmed", raw, re.I):
        return "Chưa xác nhận được quy định này áp dụng cho hợp đồng."
    if re.search(r"offline|NO_LLM_CALL", raw, re.I):
        return "Chưa chạy AI để đọc nội dung hợp đồng."
    if re.search(r"giới hạn số criterion|CALL_LIMIT", raw, re.I):
        return "Đã hết lượt gọi AI trong lần chạy này."
    if _NOT_CONCLUDABLE.search(raw):
        return "Cần luật sư xác minh dữ kiện trước khi kết luận."
    if re.search(r"selected FINAL", raw, re.I):
        return "Không tìm thấy đoạn hợp đồng liên quan để kiểm tra."
    if "QUOTA_EXHAUSTED" in raw:
        return "Không gọi được AI: tài khoản AI đã hết hạn mức."
    if "lỗi API" in raw:
        return "Không gọi được AI do lỗi kết nối tới nhà cung cấp."
    if "MODEL_DISAGREEMENT" in raw:
        return "Các lần hỏi AI cho kết quả khác nhau nên chưa kết luận."
    if "TEMPLATE_PLACEHOLDER" in raw:
        return "Đoạn hợp đồng liên quan còn chỗ trống chưa điền nên chưa kết luận."
    if re.search(r"QUOTE_(?:OFFSET_)?MISMATCH|AMBIGUOUS_QUOTE", raw):
        return "AI đưa trích dẫn không khớp nguyên văn hợp đồng nên kết luận bị loại."
    if open_points := re.search(r"Cần làm rõ: ([^;]+)", raw):
        return f"Cần làm rõ: {reading_notes(open_points.group(1))}"
    reviewed = re.search(
        r"Semantic predicate has not been reviewed( \(AI proposed \w+\))?:\s*(.+)", raw, re.S
    )
    if reviewed and not reviewed.group(1):
        if notes := reading_notes(reviewed.group(2)):
            return f"AI chưa kết luận được: {notes}"
    if "AI còn liệt kê điều kiện chưa rõ" in raw:
        return "AI còn nêu điều kiện chưa rõ nên chưa kết luận."
    if re.search(r"case facts|local_applicability", raw, re.I):
        return "Chỉ áp dụng khi có điều kiện phát sinh cụ thể; điều kiện đó chưa được xác minh."
    if _VIETNAMESE.search(raw) and (notes := reading_notes(_REVIEW_PREFIX.sub("", raw))):
        return notes
    return "Chưa kết luận được vì thiếu thông tin."


def _ai_suggestion(raw: str) -> str | None:
    """What the AI proposed but the backend did not accept: a hint, labelled as one."""
    if _STATE_FORM in raw:
        return None
    found = re.search(r"\(AI proposed (SATISFIED|VIOLATED|MISSING)\):\s*([^;]+)", raw) or re.search(
        r"AI suggestion \(not accepted\): (SATISFIED|VIOLATED|MISSING) \| (.+)$", raw
    )
    if not found:
        return None
    text = reading_notes(found.group(2))
    return f"Gợi ý của AI, chưa được chấp nhận: {label('criterion', found.group(1))}. {text}"


def criterion_reason(criterion: Any, explanation: str) -> str:
    """One check's reason in Vietnamese; `explanation` is the presented text of the result."""
    if criterion.excluded:
        return _exclusion_reason((criterion.exclusion_reason or "").strip())
    if criterion.finding == "UNKNOWN":
        raw = (criterion.uncertainty_reason or "").strip() or explanation
        return " ".join(part for part in (_unknown_reason(raw), _ai_suggestion(raw)) if part)
    # Reference data may explain a finding in English only; that stays visible.
    return reading_notes(explanation) or strip_engine_marks(explanation)


_MISSING_FIELD = re.compile(r"\b(?:any\()?([a-z][a-z_]+)\)?=\[?None\b")


def _names(fields: list[str]) -> str:
    return ", ".join(field_label(name) for name in dict.fromkeys(fields))


def _lacking_fields(scope: str) -> tuple[bool, list[str]]:
    """Contract facts a scope trace found empty, and whether they are about the parties."""
    lacking = [name for name in _MISSING_FIELD.findall(scope) if name != "loai_chu_the"]
    party = re.search(r"party capacity not confirmed(?: by ([^;]*))?", scope, re.I)
    if party:
        checks = re.findall(r"([\w.]+)=('[^']*'|None)", party.group(1) or "")
        lacking = [n.split(".")[-1] for n, value in checks if value == "None"] + lacking
    return party is not None, list(dict.fromkeys(lacking))


# catalog_policy.py: an older project may stay under the laws replaced on 01/08/2024.
_TRANSITION_FACT = re.compile(r"transition fact required: transition\.(\w+)")
_OLDER_PROJECT = "eligible stock: separate case review"


def applicability_reason(row: Any) -> str:
    """Why a requirement is not confirmed to apply (frontend explainApplicable)."""
    scope, version = row.reason.get("scope", ""), row.reason.get("version", "")
    if row.applicability_status == "NOT_APPLICABLE":
        return "Không áp dụng cho hợp đồng này."
    if row.scope_status == "UNKNOWN":
        party, lacking = _lacking_fields(scope)
        if party:
            return "Chưa đủ thông tin để xác nhận quy định này áp dụng cho các bên" + (
                f"; còn thiếu: {_names(lacking)}." if lacking else "."
            )
        if lacking:
            return "Chưa biết có áp dụng không vì hợp đồng chưa cho biết: " + _names(lacking) + "."
    elif row.version_status == "UNKNOWN":
        if re.search(r"marker type unverified", version, re.I):
            return "Chưa xác định được quy định này tính theo mốc thời gian nào."
        if transition := _TRANSITION_FACT.search(version):
            return f"Còn thiếu thông tin: {open_question(transition.group(1))}."
        if _OLDER_PROJECT in version:
            return (
                "Dự án đủ điều kiện bán trước 01/08/2024 nên luật sư cần xác định "
                "theo luật cũ hay luật mới."
            )
        if unknown := re.search(r"\b([A-Z_]+) date unknown", version):
            marker = label("markerType", unknown.group(1)).lower()
            return f"Hợp đồng không ghi rõ ngày {marker} nên chưa chọn được điều luật."
    return "Chưa xác nhận được quy định này có áp dụng hay không."


def requirement_reason(requirement: Any, applicable: Any) -> str:
    """One sentence under a requirement: how far it was checked, or why it has no result."""
    if requirement_display_status(requirement) != "INSUFFICIENT":
        concluded = max(0, requirement.so_tieu_chi_da_danh_gia - requirement.so_unknown)
        return f"{concluded}/{requirement.so_tieu_chi_ap_dung} điểm kiểm tra có kết luận."
    if applicable is not None and applicable.applicability_status != "CONFIRMED":
        return applicability_reason(applicable)
    if requirement.so_unknown:
        return f"{requirement.so_unknown} điểm kiểm tra chưa có kết luận."
    return "Chưa đủ bằng chứng để kết luận."


# Who can settle a requirement without a conclusion (frontend SimpleReport: FROM_CONTRACT,
# FROM_REVIEWER, the rest).
CONTRACT, REVIEWER, SYSTEM = "CONTRACT", "REVIEWER", "SYSTEM"
# Missing contract facts as the question the contract leaves open (SimpleReport OPEN_QUESTIONS).
OPEN_QUESTIONS = {
    "la_nha_o_xa_hoi": "căn hộ có phải nhà ở xã hội không",
    "la_nha_xay_moi": "căn hộ có phải nhà xây mới không",
    "la_giao_dich_dien_tu": "hợp đồng có được giao kết bằng phương thức điện tử không",
    "la_hop_dong_theo_mau": "có dùng hợp đồng theo mẫu không",
    "co_thoa_thuan_trong_tai": "có thỏa thuận trọng tài không",
    "co_thoa_thuan_dat_coc": "có thỏa thuận đặt cọc không",
    "ben_ban_co_von_nuoc_ngoai": "bên bán có vốn nước ngoài không",
    "tinh_trang_tai_san": "nhà có sẵn hay hình thành trong tương lai",
    "future_sale_eligible_before_20240801": "dự án đã đủ điều kiện bán trước 01/08/2024 chưa",
    "housing_social_process_before_20240801": "nhà ở xã hội đã triển khai trước 01/08/2024 chưa",
}


def open_question(name: str) -> str:
    return OPEN_QUESTIONS.get(name) or field_label(name).lower()


def ai_failed(criterion: Any) -> bool:
    """The AI service refused or failed, so nothing was read (explain.ts aiFailed)."""
    return criterion.model_version == "UNAVAILABLE_PROVIDER_MODEL" and bool(
        re.search(r"lỗi API|QUOTA_EXHAUSTED", criterion.uncertainty_reason or "")
    )


def _ai_calls(criteria: list[Any]) -> tuple[int, int]:
    """How many checks the AI service failed on, and how many the AI read."""
    read = sum(
        not re.match(r"NO_LLM|BACKEND_|UNAVAILABLE_", c.model_version or "") for c in criteria
    )
    return sum(map(ai_failed, criteria)), read


def ai_broken(criteria: list[Any]) -> bool:
    """Mostly failed calls: the contract was not read and the report has no conclusion to give."""
    failed, read = _ai_calls(criteria)
    return failed > read


def ai_unused(criteria: list[Any]) -> bool:
    """No criterion was read by the AI (explain.ts notRead)."""
    return bool(criteria) and all(
        re.match(r"NO_LLM|BACKEND_|UNAVAILABLE_", c.model_version or "") for c in criteria
    )


SCAN_INCOMPLETE = (
    "AI chưa đọc hết hợp đồng trong lần phân tích này, nên một số quy định chưa được xem. Nên "
    "phân tích lại."
)


def scan_incomplete(content: Any) -> bool:
    """The whole-contract scan stopped early, or the AI service failed on more than 5% of the
    checks (explain.ts scanIncomplete)."""
    failed, read = _ai_calls(content.compliance.criterion_results)
    return 20 * failed > failed + read or any(
        isinstance(d, dict) and d.get("step") == "FULL_DOCUMENT_REVIEW"
        for d in (content.audit or {}).get("diagnostics") or []
    )


def who_can_settle(applicable: Any, criteria: list[Any]) -> tuple[str, list[str]]:
    """Who can settle an inconclusive requirement, and the contract facts it lacks.

    Same order of causes as the web (explain.ts explainRequirement).
    """
    if applicable is not None and applicable.applicability_status != "CONFIRMED":
        scope, version = applicable.reason.get("scope", ""), applicable.reason.get("version", "")
        if applicable.applicability_status == "NOT_APPLICABLE":
            return SYSTEM, []
        if applicable.scope_status == "UNKNOWN":
            party, lacking = _lacking_fields(scope)
            if party or lacking:
                return CONTRACT, lacking
        elif applicable.version_status == "UNKNOWN":
            if re.search(r"marker type unverified", version, re.I):
                return SYSTEM, []
            if transition := _TRANSITION_FACT.search(version):
                return CONTRACT, [transition.group(1)]
            if _OLDER_PROJECT in version:
                return REVIEWER, []
            if re.search(r"\b[A-Z_]+ date unknown", version):
                return CONTRACT, []
    if not criteria:
        return SYSTEM, []
    if any(c.model_version != "NO_LLM_CALL" and not ai_failed(c) for c in criteria):
        return REVIEWER, []  # read by the AI without a conclusion
    if any(map(ai_failed, criteria)):
        return SYSTEM, []
    trace = "\n".join(c.uncertainty_reason or "" for c in criteria)
    if re.search(r"offline|giới hạn|CALL_LIMIT", trace, re.I):
        return SYSTEM, []
    if _NOT_CONCLUDABLE.search(trace):
        return REVIEWER, []
    return (CONTRACT if re.search(r"selected FINAL", trace, re.I) else SYSTEM), []


def criterion_status(criterion: Any) -> str:
    return label("criterion", criterion_display_status(criterion))


def requirement_status(requirement: Any) -> str:
    return label("requirement", requirement_display_status(requirement))


# The action label before the text already says this is a request.
_REQUEST_PREFIX = re.compile(r"^Yêu cầu hồ sơ để làm rõ đúng tiêu chí:\s*")
_REFERENCE_BLOCK = "Nội dung tham chiếu để đối chiếu khi áp dụng"
_UNBOUND_DRAFT = "Chưa tạo câu sửa gợi ý"


def recommendation_text(text: str) -> str:
    """Advice without engine traces and without the parts that only repeat other sections.

    As on the web (recommendation.ts), "Thông tin cần làm rõ" is left out: it restates the
    reason already given under the check.
    """
    lines, in_reference = [], False
    for line in text.splitlines():
        line = line.strip()
        if line.startswith(_REFERENCE_BLOCK):
            in_reference = True
            continue
        if in_reference and line.startswith("-"):
            continue
        in_reference = False
        if line.startswith("Thông tin cần làm rõ:"):
            continue
        if line.startswith(_UNBOUND_DRAFT):
            line = (
                "Dự thảo gợi ý: chưa soạn được câu sửa vì thiếu dữ kiện từ hợp đồng; "
                "luật sư soạn trực tiếp."
            )
        line = _REQUEST_PREFIX.sub("", strip_engine_marks(line).replace("[DỰ THẢO] ", ""))
        if _ENGINE_TRACE.search(line):
            kept = [p for p in re.split(r";\s+", line) if not _ENGINE_TRACE.search(p)]
            line = "; ".join(kept).strip()
        if line:
            lines.append(_plain_words(line))
    return "\n".join(lines)


# The labelled parts a recommendation template strings together (recommendation.ts LABELS).
_ADVICE_PARTS = (
    "Yêu cầu hồ sơ để làm rõ đúng tiêu chí",
    "Yêu cầu bổ sung thông tin còn thiếu",
    "Các nội dung cần đối chiếu/bổ sung",
    "Hồ sơ cần",
    "Hồ sơ liên quan",
    "Thông tin cần làm rõ",
    _REFERENCE_BLOCK,
    "Dự thảo gợi ý",
    _UNBOUND_DRAFT,
    "Bằng chứng cần lưu",
    "Kiểm tra sau khắc phục",
)
_ADVICE_SPLIT = re.compile("(" + "|".join(map(re.escape, _ADVICE_PARTS)) + "):")
# Actions that ask for a check, not a change to the contract.
_CHECKS = {"VERIFY", "VERIFY_REFERENCE", "REQUEST_VERIFICATION", "REQUEST_EVIDENCE"}


def _first_sentence(text: str) -> str:
    clean = re.sub(r"\s+", " ", text).strip()
    return re.split(r"\.(?:\s|$)", clean, maxsplit=1)[0].rstrip(". ") + "."


def _lower_first(text: str) -> str:
    return _plain_words(text[:1].lower() + text[1:])


def recommended_action(kind: str, text: str) -> str:
    """The one thing to do, as the web words it (recommendation.ts recommendedAction)."""
    text = strip_engine_marks(text).replace("[DỰ THẢO] ", "")
    pieces = _ADVICE_SPLIT.split(text)
    parts = dict(zip(pieces[1::2], (p.strip() for p in pieces[2::2]), strict=True))
    if kind in _CHECKS:
        for name in (
            "Hồ sơ liên quan",
            "Các nội dung cần đối chiếu/bổ sung",
            "Yêu cầu bổ sung thông tin còn thiếu",
        ):
            if parts.get(name):
                return "Kiểm tra trong hợp đồng: " + _lower_first(_first_sentence(parts[name]))
        asked = parts.get("Hồ sơ cần") or parts.get("Yêu cầu hồ sơ để làm rõ đúng tiêu chí")
        if asked:
            asked = re.sub(r"^Chỉ kiểm tra\s+", "", asked, flags=re.I)
            return "Kiểm tra hợp đồng có nội dung: " + _lower_first(_first_sentence(asked))
    sentences = re.split(r"(?<=\.)\s+", text)
    readable = " ".join(s for s in sentences if not _ENGINE_TRACE.search(s)).strip()
    return _plain_words(_first_sentence(readable or text))


def risk_consequence(risk: Any) -> str | None:
    """What can go wrong: the first sentence of the catalogue's description (plainText.ts)."""
    first = re.split(r"(?<=\.)\s+", str(risk.risk_snapshot.get("mo_ta") or ""))[0]
    clean = strip_engine_marks(first)
    if not _VIETNAMESE.search(clean) or re.search(r"\bTC_[A-Z0-9_]+|\bquy_tac", clean):
        return None
    return _plain_words(clean)


def risk_title(risk: Any) -> str:
    snapshot = risk.risk_snapshot
    if snapshot.get("ten_rui_ro"):
        return str(snapshot["ten_rui_ro"])
    if snapshot.get("mo_ta"):
        return risk_consequence(risk) or str(snapshot["mo_ta"])
    if risk.rui_ro_id == "RR_CITATION_UNKNOWN":
        return "Viện dẫn pháp lý chưa xác định rõ phiên bản hiệu lực"
    if "VIOLATED" in risk.rui_ro_id:
        return "Phát hiện có dấu hiệu không tuân thủ quy định pháp luật"
    if "UNKNOWN" in risk.rui_ro_id:
        return "Cần xác minh và làm rõ điều khoản hợp đồng"
    return risk.rui_ro_id


def review_value(kind: str, field: str, value: Any) -> str:
    title, code_kind = REVIEW_TARGETS.get(kind, ("", {}))[1].get(field, (field, None))
    return f"{title}: {label(code_kind, value) if code_kind else value}"
