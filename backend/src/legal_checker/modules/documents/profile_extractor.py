"""C02 profile extraction from document text (quy tắc, chưa dùng LLM).

Hai lớp:
1. Trường ghi tường minh dạng "Nhãn: giá trị" (trang thông tin giao dịch, chỗ điền trong
   thân hợp đồng). Mỗi lần xuất hiện là một ứng viên kèm quote/offset trong chunk.
   Nhiều ứng viên khác giá trị → CONFLICT, giữ cả hai, không tự chọn.
   Ngày ký còn được nhận từ câu ký kết ("Hôm nay, ngày 01 tháng 11 năm 2026") của hợp
   đồng thật; câu đó là một ứng viên nữa của cùng trường, cùng quy tắc CONFLICT.
2. Phân loại theo mã danh mục (loại hợp đồng, tình trạng tài sản...) từ dấu hiệu trong
   văn bản. Đây là suy luận theo quy tắc nên luôn ở trạng thái chờ review.

Không có bằng chứng thì trường để None. Không suy ra ngày đầy đủ từ một trường chỉ có năm.
"""

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from legal_checker.modules.documents.chunker import ChunkRecord
from legal_checker.modules.documents.parser import DocumentTypography
from legal_checker.modules.documents.payment_schedule import read_payment_schedule
from legal_checker.shared.contracts.document_intelligence import (
    PAPER_COPIES,
    SALE_ELIGIBILITY_FACT,
    SALE_NOTICE_DATE,
    ContractProfile,
    ExtractedFact,
    ProfileEvidence,
    ProfileFields,
    ProfileSubject,
    ProfileTimeMarker,
)

PROFILE_EXTRACTOR_VERSION = "rules-v16"
LITERAL = "LABEL_REGEX"
PHRASE = "PHRASE_REGEX"  # giá trị ghi nguyên văn trong câu (không có nhãn "X:")
DERIVED = "RULE_DERIVED"
PAYMENT_SCHEDULE = "PAYMENT_SCHEDULE_V1"  # cộng từ các đợt thanh toán
EXTRACTED = "EXTRACTED"
REVIEW_PENDING = "DERIVED_REVIEW_PENDING"
CONFLICT = "CONFLICT"


@dataclass(frozen=True)
class Span:
    """Một đoạn bằng chứng nằm trọn trong một chunk."""

    chunk: ChunkRecord
    start: int
    end: int

    @property
    def quote(self) -> str:
        return self.chunk.noi_dung[self.start : self.end]


@dataclass
class Candidate:
    name: str
    value: object  # giá trị chuẩn hóa (date, Decimal, str, int, bool)
    raw: str
    span: Span
    method: str = LITERAL


@dataclass
class _Builder:
    """Tạo fact và bằng chứng. Mỗi bằng chứng thuộc đúng một fact (bảng bang_chung_truong
    có cột trich_xuat_id), nên cùng một câu làm bằng chứng cho hai fact sẽ có hai bản."""

    hop_dong_id: str
    version: str
    facts: list[ExtractedFact] = field(default_factory=list)
    evidence: list[ProfileEvidence] = field(default_factory=list)

    def fact(
        self,
        name: str,
        value: object,
        spans: Sequence[Span],
        *,
        status: str,
        method: str,
        raw: str | None = None,
    ) -> str:
        fact_id = f"{self.hop_dong_id}_TX_{self.version}_{name}"
        evidence_ids = []
        for i, span in enumerate(spans, start=1):
            evidence_id = f"{fact_id}_BC{i}"
            evidence_ids.append(evidence_id)
            self.evidence.append(
                ProfileEvidence(
                    bang_chung_id=evidence_id,
                    doan_id=span.chunk.doan_id,
                    trich_dan=span.quote,
                    ky_tu_bat_dau=span.start,
                    ky_tu_ket_thuc=span.end,
                )
            )
        self.facts.append(
            ExtractedFact(
                trich_xuat_id=fact_id,
                ten_truong=name,
                gia_tri_raw=raw if raw is not None else (spans[0].quote if spans else None),
                gia_tri_chuan_json=_json(value),
                trang_thai=status,
                phuong_phap=method,
                human_verified=False,
                evidence_ids=evidence_ids,
            )
        )
        return fact_id


def _json(value: object) -> object:
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, list):
        return [_json(v) for v in value]
    if isinstance(value, dict):
        return {k: _json(v) for k, v in value.items()}
    return value


def _canonical(value: object) -> str:
    return json.dumps(_json(value), sort_keys=True, ensure_ascii=False)


# ---------------------------------------------------------------- parse values

_DATE_ISO = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})$")
_DATE_VN = re.compile(r"^(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})$")
_MONEY = re.compile(r"^(?P<so>\d{1,3}(?:[.,]\d{3})+|\d+)\s*(?P<tien>VND|VNĐ|đồng|USD)?", re.I)
_NUMBER = re.compile(r"^\d+(?:[.,]\d+)?")


def _parse_date(text: str) -> date | None:
    text = text.strip().rstrip(".;,")
    if m := _DATE_ISO.match(text):
        y, mo, d = map(int, m.groups())
    elif m := _DATE_VN.match(text):
        d, mo, y = map(int, m.groups())
    else:
        return None
    try:
        return date(y, mo, d)
    except ValueError:
        return None


def _parse_year(text: str) -> int | None:
    text = text.strip().rstrip(".;,")
    return int(text) if re.fullmatch(r"(19|20)\d{2}", text) else None


def _parse_money(text: str) -> dict[str, object] | None:
    m = _MONEY.match(text.strip())
    if not m:
        return None
    unit = (m.group("tien") or "VND").upper().replace("VNĐ", "VND").replace("ĐỒNG", "VND")
    return {"so_tien": Decimal(re.sub(r"[.,]", "", m.group("so"))), "don_vi": unit}


def _parse_number(text: str) -> Decimal | None:
    m = _NUMBER.match(text.strip())
    return Decimal(m.group(0).replace(",", ".")) if m else None


_BLANK_BRACKET_LABEL_RE = re.compile(
    r"^\[(?:[●○•._*\s-]*|(?:địa\s*chỉ|tên|số|ngày|tháng|năm|thông\s*tin|điền|ghi|chưa)[^\]]*)\]$",
    flags=re.I,
)


def _is_blank_placeholder(value: str) -> bool:
    """Trả True nếu giá trị chỉ là ô mẫu để trống hoặc nhãn hướng dẫn chưa điền."""
    return bool(
        re.fullmatch(
            r"[:.…_\[\]*●○•\s-]+|:\s*\[[^\]]*\]",
            value,
            flags=re.I,
        )
        or _BLANK_BRACKET_LABEL_RE.fullmatch(value)
    )


def _parse_text(text: str) -> str | None:
    value = text.strip().rstrip(".;,").strip()
    # Ô mẫu để trống ("……", "....", "[●]", "[Tên Dự án]", "[Địa chỉ bên bán]") không phải giá trị.
    if not value or _is_blank_placeholder(value):
        return None
    return value


def _parse_rep_name(text: str) -> str | None:
    cleaned = re.sub(r"\s*\(nhân vật giả lập\)\s*$", "", text.strip(), flags=re.I)
    return _parse_text(cleaned)


def _parse_map_sheet(text: str) -> str | None:
    val = _parse_text(text)
    if val and ("cấp bởi" in val.casefold() or len(val) > 40):
        return None
    return val


def _parse_payment_method(text: str) -> str | None:
    val = _parse_text(text)
    if val and ("hoặc" in val.casefold() or len(val) > 45):
        return None
    return val


def _parse_bool(text: str) -> bool | None:
    value = text.strip().casefold()
    if value in {"có", "co", "true", "yes"}:
        return True
    if value in {"không", "khong", "false", "no"}:
        return False
    return None


# Nhãn ở đầu dòng → (tên fact, hàm chuẩn hóa).
_LABELS: tuple[tuple[str, str, Callable[[str], object]], ...] = (
    ("ngay_giao_ket", r"Ngày giao kết", _parse_date),
    ("ngay_ky_nam", r"Ngày ký \(năm\)", _parse_year),
    ("ngay_ban_giao_du_kien", r"Ngày bàn giao dự kiến", _parse_date),
    ("gia_ban", r"Giá bán căn hộ[^:\n]*", _parse_money),
    ("don_gia", r"Đơn giá[^:\n]*", _parse_money),
    ("ten_ben_ban", r"Tên bên bán", _parse_text),
    ("ten_ben_mua", r"Họ tên bên mua", _parse_text),
    ("dai_dien_ben_ban", r"(?:Người đại diện|Đại diện) bên bán", _parse_rep_name),
    ("buyer_identity", r"Mã định danh bên mua", _parse_text),
    ("buyer_birth", r"Ngày sinh bên mua", _parse_date),
    ("buyer_phone", r"Điện thoại bên mua", _parse_text),
    ("buyer_email", r"Email bên mua", _parse_text),
    ("project_name", r"Dự án", _parse_text),
    ("ma_can_ho", r"(?:Mã căn hộ|Căn hộ)", _parse_text),
    ("tang_toa", r"Tầng / Tòa", _parse_text),
    ("dien_tich", r"Diện tích(?: sử dụng)?", _parse_number),
    ("gross_area_m2", r"Diện tích sàn xây dựng căn hộ", _parse_number),
    ("document_stage", r"Trạng thái", _parse_text),
    ("so_hop_dong", r"Số hợp đồng", _parse_text),
    ("phuong_thuc_thanh_toan", r"Phương thức thanh toán", _parse_payment_method),
    ("purchase_bank", r"Ngân hàng nhận tiền mua nhà", _parse_text),
    ("purchase_account", r"Tài khoản nhận tiền mua nhà", _parse_text),
    ("la_nha_o_xa_hoi", r"Là nhà ở xã hội", _parse_bool),
    ("ben_ban_co_von_nuoc_ngoai", r"Bên bán có vốn nước ngoài", _parse_bool),
    ("la_giao_dich_dien_tu", r"Là giao dịch điện tử", _parse_bool),
    ("co_thoa_thuan_trong_tai", r"Có thỏa thuận trọng tài", _parse_bool),
    ("la_hop_dong_theo_mau", r"Là hợp đồng theo mẫu", _parse_bool),
    ("co_thoa_thuan_dat_coc", r"Có thỏa thuận đặt cọc", _parse_bool),
    ("dia_chi_ben_ban", r"Địa chỉ(?: trụ sở| liên hệ)? bên bán", _parse_text),
    ("dia_chi_ben_mua", r"Địa chỉ(?: liên hệ)? bên mua", _parse_text),
    ("land_address", r"Vị trí thửa đất", _parse_text),
    ("land_parcel_no", r"Số thửa đất", _parse_text),
    ("land_map_sheet", r"Tờ bản đồ số", _parse_map_sheet),
    ("land_area_m2", r"Diện tích thửa đất", _parse_number),
    ("maintenance_amount", r"Số tiền kinh phí bảo trì", _parse_number),
    ("maintenance_percent", r"Tỷ lệ kinh phí bảo trì", _parse_number),
    (
        "maintenance_account_number",
        r"(?i:(?:số[ \t]+)?tài[ \t]+khoản[ \t]+bảo[ \t]+trì)",
        _parse_text,
    ),
    (
        "maintenance_account_holder",
        r"(?i:(?:tên|chủ)[ \t]+tài[ \t]+khoản[ \t]+bảo[ \t]+trì)",
        _parse_text,
    ),
    (
        "maintenance_bank",
        r"(?i:ngân[ \t]+hàng[ \t]+tài[ \t]+khoản[ \t]+bảo[ \t]+trì|"
        r"tổ[ \t]+chức[ \t]+tín[ \t]+dụng[ \t]+mở[ \t]+tài[ \t]+khoản[ \t]+bảo[ \t]+trì)",
        _parse_text,
    ),
    ("warranty_start_date", r"Ngày bắt đầu bảo hành", _parse_date),
    ("acceptance_date", r"Ngày nghiệm thu hoàn thành đưa vào sử dụng", _parse_date),
    ("ngay_hieu_luc_hop_dong", r"Ngày hiệu lực hợp đồng", _parse_date),
    ("COLLECTION", r"Ngày thu tiền thực tế", _parse_date),
    ("PRE_HANDOVER_COLLECTION", r"Ngày thu tiền trước bàn giao", _parse_date),
    ("PRE_CERTIFICATE_COLLECTION", r"Ngày thu tiền trước cấp giấy chứng nhận", _parse_date),
    ("TEMPLATE_USE", r"Ngày sử dụng hợp đồng theo mẫu", _parse_date),
)
_LABEL_RES = tuple(
    (name, re.compile(rf"^[ \t]*{label}[ \t]*:[ \t]*(?P<value>[^\n]*?)[ \t]*$", re.M), parse)
    for name, label, parse in _LABELS
)


def _label_candidates(chunks: Sequence[ChunkRecord]) -> dict[str, list[Candidate]]:
    found: dict[str, list[Candidate]] = {}
    for chunk in chunks:
        for name, pattern, parse in _LABEL_RES:
            for m in pattern.finditer(chunk.noi_dung):
                value = parse(m.group("value"))
                if value is None:
                    continue
                start = m.start() + len(m.group(0)) - len(m.group(0).lstrip())
                span = Span(chunk, start, m.end())
                found.setdefault(name, []).append(Candidate(name, value, m.group("value"), span))
    return found


# Câu ký kết trong thân hợp đồng thật (không có nhãn "Ngày giao kết:"):
#   "Hôm nay, ngày 01 tháng 11 năm 2026, tại ..." / "Hôm nay là ngày 01/11/2026"
#   "Hợp đồng này được lập/ký/ký kết/giao kết (vào) ngày 01 tháng 11 năm 2026"
# Chỉ nhận hai mở đầu này: "được ký ngày ..." đứng một mình hay gặp khi viện dẫn hợp đồng,
# văn bản khác, và dòng "Hà Nội, ngày ..." chỉ là ngày soạn thảo. Mẫu trống ("ngày ....
# tháng .... năm 20...") không có chữ số nên không khớp.
_SIGNING_OPENING = (
    r"(?:Hôm\s+nay(?:\s+là)?"
    r"|Hợp\s+đồng\s+này\s+(?:đã\s+)?được\s+(?:lập|ký\s+kết|ký|giao\s+kết)(?:\s+vào)?)"
)
_SIGNING_PROSE = re.compile(
    _SIGNING_OPENING + r"[ \t,:]*(?P<raw>ngày\s+(?:"
    r"(?P<d>\d{1,2})\s+tháng\s+(?P<m>\d{1,2})\s+năm\s+(?P<y>\d{4})"
    r"|(?P<dmy>\d{1,2}[/.-]\d{1,2}[/.-]\d{4})))",
    re.I,
)


def _signing_phrase_candidates(chunks: Sequence[ChunkRecord]) -> list[Candidate]:
    found = []
    for chunk in chunks:
        for m in _SIGNING_PROSE.finditer(chunk.noi_dung):
            if m.group("dmy"):
                value = _parse_date(m.group("dmy"))
            else:
                try:
                    value = date(int(m.group("y")), int(m.group("m")), int(m.group("d")))
                except ValueError:
                    value = None
            if value is None:
                continue
            raw = " ".join(m.group("raw").split())
            span = Span(chunk, m.start(), m.end())
            found.append(Candidate("ngay_giao_ket", value, raw, span, PHRASE))
    return found


def _account_continuations(chunks: Sequence[ChunkRecord]) -> list[Candidate]:
    """Join a wrapped account field only up to the next explicit account label.

    Do not borrow another paragraph, cross a heading/footer, or scan unbounded text.
    The full original span is retained even when its canonical value joins lines.
    """
    fields = {"maintenance_account_number", "maintenance_account_holder", "maintenance_bank"}
    result = []
    stop = re.compile(r"^(?:Điều\s+\d+|Trang\s+\d+|DỰ THẢO|Thông tin|Không|Ghi chú|Đây là)", re.I)
    for chunk in chunks:
        matches = sorted(
            (
                (m.start(), name, m)
                for name, pattern, _ in _LABEL_RES
                if name in fields
                for m in pattern.finditer(chunk.noi_dung)
            ),
            key=lambda row: row[0],
        )
        for (_, name, match), (next_start, _, _) in zip(matches, matches[1:], strict=False):
            continuation = chunk.noi_dung[match.end() : next_start].strip()
            if not continuation:
                continue
            lines = continuation.splitlines()
            if len(lines) > 3 or any(
                not line.strip() or ":" in line or stop.match(line.strip()) for line in lines
            ):
                continue
            end = next_start
            while end > match.end() and chunk.noi_dung[end - 1].isspace():
                end -= 1
            raw = chunk.noi_dung[match.start("value") : end]
            if len(raw) > 512:
                continue
            value = _parse_text(" ".join(raw.split()))
            if value is not None:
                start = match.start() + len(match.group(0)) - len(match.group(0).lstrip())
                result.append(Candidate(name, value, raw, Span(chunk, start, end)))
    return result


def _drop_truncated(candidates: list[Candidate]) -> list[Candidate]:
    """Bỏ ứng viên chữ bị cắt do xuống dòng trong ô hẹp ("Đinh" so với "Đinh Tường Nam")."""
    texts = [c.value for c in candidates if isinstance(c.value, str)]
    return [
        c
        for c in candidates
        if not isinstance(c.value, str)
        or not any(t != c.value and t.startswith(c.value + " ") for t in texts)
    ]


def _method(candidates: Sequence[Candidate]) -> str:
    """Nhãn tường minh là bằng chứng mạnh nhất; có ứng viên từ câu thì ghi PHRASE."""
    return LITERAL if all(c.method == LITERAL for c in candidates) else PHRASE


def _resolve(builder: _Builder, name: str, candidates: list[Candidate]) -> object | None:
    """1 giá trị → EXTRACTED; nhiều giá trị khác nhau → CONFLICT (trả None, giữ ứng viên)."""
    candidates = _drop_truncated(candidates)
    if not candidates:
        return None
    distinct: dict[str, object] = {}
    for c in candidates:
        distinct.setdefault(_canonical(c.value), c.value)
    spans = [c.span for c in candidates]
    method = _method(candidates)
    if len(distinct) == 1:
        value = candidates[0].value
        builder.fact(name, value, spans, status=EXTRACTED, method=method)
        return value
    ordered = [distinct[k] for k in sorted(distinct)]
    builder.fact(name, ordered, spans, status=CONFLICT, method=method, raw=None)
    return None


# ---------------------------------------------------------------- derived signals


def _find(chunks: Sequence[ChunkRecord], pattern: re.Pattern[str]) -> Span | None:
    for chunk in chunks:
        if m := pattern.search(chunk.noi_dung):
            return Span(chunk, m.start(), m.end())
    return None


_TITLE = re.compile(
    r"HỢP\s+ĐỒNG\s+MUA\s+BÁN\s+(?:CĂN\s+HỘ(?:\s+CHUNG\s+CƯ)?|NHÀ\s+Ở(?:\s+XÃ\s+HỘI)?)"
    r"(?![^\n]*\.{4,})"
)
_FUTURE = re.compile(r"hình\s+thành\s+trong\s+tương\s+lai", re.I)
_NEW_BUILDING = re.compile(
    r"hình\s+thành\s+trong\s+tương\s+lai"
    r"|nhà\s+chung\s+cư\s+do\s+(?:Bên\s+Bán|Chủ\s+đầu\s+tư)\s+đầu\s+tư\s+xây\s+dựng"
    r"|nghiệm\s+thu\s+hoàn\s+thành\s+đưa\s+nhà\s+ở\s+vào\s+sử\s+dụng",
    re.I,
)
_PURPOSE_HOME = re.compile(
    r"M(?:ụ|u\s*/)c\s+đích\s+sử\s+d(?:ụ|u\s*/)ng(?:\s+(?:Căn\s+[Hh]ộ|nhà\s+ở))?\s*:\s*"
    r"(?:chỉ\s+)?(?:[Dd]ùng\s+)?(?:để\s+ở|làm\s+nhà\s+ở)"
    r"|Sử\s+d(?:ụ|u\s*/)ng\s+(?:Căn\s+hộ|nhà\s+ở)[^.\n;]{0,45}"
    r"(?:đúng\s+m(?:ụ|u\s*/)c\s+đích\s+|vào\s+m(?:ụ|u\s*/)c\s+đích\s+|chỉ\s+)?(?:để\s+ở|làm\s+nhà\s+ở)"
    r"|m(?:ụ|u\s*/)c\s+đích\s+sử\s+d(?:ụ|u\s*/)ng[^.\n;]{0,65}(?:để\s+ở|làm\s+nhà\s+ở)"
    r"|(?:căn\s+hộ|nhà\s+ở)\s+(?:được\s+)?(?:dùng|sử\s+d(?:ụ|u\s*/)ng)\s+"
    r"(?:vào\s+m(?:ụ|u\s*/)c\s+đích\s+|chỉ\s+)?(?:để\s+ở|làm\s+nhà\s+ở)"
    r"|phục\s+vụ\s+(?:m(?:ụ|u\s*/)c\s+đích|nhu\s+cầu)\s+(?:sinh\s+hoạt\s+)?để\s+ở"
    r"|nhằm\s+m(?:ụ|u\s*/)c\s+đích\s+(?:sinh\s+hoạt\s+)?để\s+ở",
    re.I,
)
_PURPOSE_NON_RESIDENTIAL = re.compile(
    r"không\s+(?:được\s+)?(?:dùng|sử\s+d(?:ụ|u\s*/)ng)\s+(?:vào\s+m(?:ụ|u\s*/)c\s+đích\s+)?để\s+ở"
    r"|m(?:ụ|u\s*/)c\s+đích\s+sử\s+d(?:ụ|u\s*/)ng(?:\s+(?:Căn\s+[Hh]ộ|nhà\s+ở))?\s*:\s*"
    r"(?:kinh\s+doanh|thương\s+mại|văn\s+phòng|officetel|lưu\s+trú\s+du\s+lịch)",
    re.I,
)
_VN_LAW = re.compile(r"pháp luật Việt Nam|CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM", re.I)
_REAL_ESTATE_LAW = re.compile(r"Luật\s+Kinh\s+doanh\s+bất\s+động\s+sản", re.I)
_SELLER_IS_INVESTOR = re.compile(
    r"“Chủ đầu tư”,\s*“Bên Bán”|“Bên Bán”,\s*“Chủ đầu tư”"
    r"|nhà\s+chung\s+cư\s+do\s+(?:Bên\s+Bán|Chủ\s+đầu\s+tư)\s+đầu\s+tư\s+xây\s+dựng"
    r"|do\s+Bên\s+Bán\s+làm\s+chủ\s+đầu\s+tư"
    # Only the seller itself: "Dự án do Công ty X làm chủ đầu tư" names some company, which
    # _find_named_investor compares with the seller's name instead.
    r"|Bên\s+Bán[^.\n]{0,60}?làm\s+(?:đồng\s+|Liên\s+danh\s+)?chủ\s+đầu\s+tư"
    r"|“Chủ\s+đầu\s+tư\s*”\s+là\s+Công\s+ty"
    r"|Chủ\s+đầu\s+tư\s*:"
    r"|công\s+nhận\s+chủ\s+đầu\s+tư"
    r"|Chủ\s+đầu\s+tư[^\n()]{0,40}\(sau đây gọi tắt là[^)]*Bên\s+Bán\)"
    r"|Bên\s+Bán\s+là\s+Chủ\s+đầu\s+tư"
    r"|do\s+Bên\s+Bán\s+là\s+chủ\s+đầu\s+tư",
    re.I,
)
_INVESTOR_HOUSE_RULES = re.compile(
    r"Ngày\s+Chủ\s+đầu\s+tư\s+ban\s+hành\s+nội\s+quy",
    re.I,
)
# "Dự án ... do Công ty Cổ phần X làm chủ đầu tư": khớp khi X đúng là tên bên bán.
_NAMED_INVESTOR = re.compile(
    r"do\s+(?P<name>(?:(?:Tổng\s+)?Công\s+ty|Tập\s+đoàn)\s[^“”]{3,150}?)"
    r"\s+(?:làm|là)\s+chủ\s+đầu\s+tư",
    re.I,
)
# Tiêu đề hợp đồng nói rõ là nhà ở xã hội: yêu cầu chỉ dành cho nhà ở thương mại bị loại.
_SOCIAL_HOUSING_TITLE = re.compile(r"HỢP ĐỒNG (?:MUA BÁN|THUÊ MUA) NHÀ Ở XÃ HỘI")
# The recital that the authority accepted this form contract: the contract is one.
_REGISTERED_FORM = re.compile(
    r"(?:thông\s+báo|quyết\s+định|văn\s+bản|công\s+văn)\s+số[^;]{0,200}?"
    r"(?:chấp\s+(?:nhận|thuận)|hoàn\s+thành)\s+(?:việc\s+)?đăng\s+ký\s+(?:lại\s+)?"
    r"hợp\s+đồng\s+theo\s+mẫu",
    re.I,
)
_WARRANTY_APPENDIX_SUPERSEDES = re.compile(
    r"Điều\s+khoản\s+bảo\s+hành\s+nhà\s+ở\s+của\s+phụ\s+lục\s+này\s+thay\s+thế\s+thời\s+hạn\s+bảo\s+hành\s+nhà\s+ở",
    re.I,
)
_WARRANTY_APPENDIX_LABEL = re.compile(
    r"^[ \t]*Thời\s+hạn\s+bảo\s+hành\s+nhà\s+ở[ \t]*:[ \t]*(?P<months>\d{1,3})\s*tháng",
    re.I | re.M,
)
# Tiêu đề "BÊN BÁN" ở đầu dòng, có thể có số thứ tự thường/La Mã ("1.", "I.") hoặc nhãn
# "BÊN A:" / "Bên A:" phía trước ("I. BÊN A: BÊN BÁN NHÀ Ở ...").
# Tên công ty có thể nằm ngay sau trên cùng dòng ("BÊN BÁN: CÔNG TY ...").
_SELLER_HEADING = re.compile(
    r"^[ \t]*(?:(?:\d+|[IVX]+)\.[ \t]*)?(?:(?:BÊN|Bên)[ \t]+[AB][ \t]*:[ \t]*)?BÊN BÁN\b",
    re.M,
)
_PARTY_SECTION_STOP = re.compile(
    r"^[ \t]*(?:(?:\d+|[IVX]+)\.[ \t]*)?(?:BÊN MUA|HAI BÊN|XÉT RẰNG|ĐIỀU\s+1)\b",
    re.I | re.M,
)
_PARTY_ADDRESS_LINE = re.compile(
    r"^[ \t]*(?:[-•*+][ \t]*)?Địa\s+chỉ(?:\s+trụ\s+sở(?:\s+chính)?|\s+liên\s+hệ)?"
    r"[ \t]*:[ \t]*(?P<value>[^\n]*?)[ \t]*$",
    re.I | re.M,
)


# "Địa chỉ trụ sở:" with the address on the line below. The line must look like an address (a
# place name after a comma) and not be the next label ("Điện thoại: ...").
_ADDRESS_BELOW = re.compile(
    r"\n[ \t]*(?P<value>(?=[^\n]*,[^\n]*\b(?:Phường|Xã|Quận|Huyện|Thị|Thành\s+phố|TP|Tỉnh)\b)"
    r"[^:\n_…\[]+?)[ \t]*(?=\n|$)",
    re.I,
)


def _party_block_address_candidates(
    chunks: Sequence[ChunkRecord], existing: Sequence[Candidate]
) -> list[Candidate]:
    """Capture explicit `- Địa chỉ: ...` lines inside the BÊN BÁN header block."""
    seen_spans = {(c.span.chunk.doan_id, c.span.start, c.span.end) for c in existing}
    found: list[Candidate] = []
    in_seller_section = False
    lines_remaining = 0
    for chunk in chunks:
        text = chunk.noi_dung
        if not in_seller_section:
            heading = _SELLER_HEADING.search(text)
            if not heading:
                continue
            in_seller_section = True
            lines_remaining = 25
            scan_start = heading.end()
        else:
            scan_start = 0
        stop_match = _PARTY_SECTION_STOP.search(text, scan_start)
        stop_pos = stop_match.start() if stop_match else len(text)
        window_end = scan_start
        while window_end < stop_pos and lines_remaining > 0:
            nxt = text.find("\n", window_end + 1)
            if nxt == -1 or nxt >= stop_pos:
                window_end = stop_pos
                lines_remaining -= 1
                break
            window_end = nxt
            lines_remaining -= 1
        for match in _PARTY_ADDRESS_LINE.finditer(text, scan_start, window_end):
            written, end = match.group("value"), match.end()
            if not written and (below := _ADDRESS_BELOW.match(text, end, window_end)):
                written, end = below.group("value"), below.end()
            value = _parse_text(written)
            if value is None:
                continue
            start = match.start() + len(match.group(0)) - len(match.group(0).lstrip())
            key = (chunk.doan_id, start, end)
            if any(
                k[0] == chunk.doan_id and not (end <= k[1] or start >= k[2]) for k in seen_spans
            ):
                continue
            seen_spans.add(key)
            found.append(
                Candidate(
                    "dia_chi_ben_ban",
                    value,
                    written,
                    Span(chunk, start, end),
                )
            )
        if stop_match is not None or lines_remaining <= 0:
            in_seller_section = False
    return found


# Dòng tiếp theo toàn chữ in hoa, ngắn: phần tên công ty bị xuống dòng.
_NAME_CONTINUATION = re.compile(r"\n[ \t]*([A-ZÀ-Ỹ][A-ZÀ-Ỹ \t()&.-]{0,40}?)[ \t]*(?=\n|$)")
# Tên tổ chức ở bất kỳ đâu trong dòng: "TỔNG CÔNG TY ...", "- Công ty: CÔNG TY CỔ PHẦN ...",
# "Tên Công ty: Công ty Cổ phần HBI". "Công ty:" (nhãn) không khớp vì sau đó là dấu hai chấm.
_ORG_NAME = re.compile(
    r"(?P<name>(?:TỔNG[ \t]+)?CÔNG[ \t]+TY[^\n]*"
    r"|(?:Tổng[ \t]+)?Công[ \t]+[Tt]y[ \t]+(?:[A-ZĐ]|cổ phần|trách nhiệm|TNHH)[^\n]*)"
)
_SELLER_WINDOW_LINES = 4

# The buyer's own block: "II. BÊN MUA NHÀ Ở (sau đây gọi tắt là Bên mua)", "BÊN MUA (Bên B): Ông X".
_BUYER_HEADING = re.compile(
    r"^[ \t]*(?:(?:\d+|[IVX]+)[./]+[ \t]*)?(?:(?:BÊN|Bên)[ \t]+[AB2][ \t]*:[ \t]*)?BÊN MUA\b"
    r"(?P<rest>[^\n]*)",
    re.M,
)
_BUYER_BLOCK_END = re.compile(
    r"^[ \t]*(?:[-•*+][ \t]*)?(?:(?:\d+|[IVX]+)[./]+[ \t]*)?"
    r"(?:BÊN BÁN|HAI BÊN|CÁC BÊN|XÉT RẰNG|ĐIỀU\s+\d+)\b",
    re.I | re.M,
)
_BUYER_WINDOW_LINES = 10
# The State form (Mẫu Ia, Nghị định 96/2024) writes "Tên tổ chức, cá nhân"; others "Ông/Bà".
_BUYER_NAME_LINE = re.compile(
    r"^[ \t]*(?:[-•*+][ \t]*)?(?:\d+(?:\.\d+)*[./]*[ \t]*)?"
    r"(?P<label>Tên[ \t]+(?:tổ[ \t]+chức,?[ \t]*(?:/[ \t]*)?)?cá[ \t]+nhân|Họ[ \t]+(?:và[ \t]+)?tên"
    r"|Ông[ \t]*[/(][ \t]*Bà[ \t]*\)?|(?=(?:Ông|Bà)[ \t]+\w))"
    r"[ \t]*:?[ \t]*(?P<value>[^\n]+)",
    re.I | re.M,
)
_HONORIFIC = re.compile(r"(?:Ông|Bà)(?![ \t]*[/(])[ \t]*:?[ \t]+", re.I)
_PERSON_NAME_END = re.compile(
    r"[ \t]{3,}|[,;:(–]|[ \t]-[ \t]|\.(?=\s|$)"
    r"|[ \t]+(?=(?:Sinh|Ngày|Năm|CCCD|CMND|Căn[ \t]+cước|Số|sau[ \t]+đây|và|là)\b)",
    re.I,
)
_NOT_A_PERSON = re.compile(
    r"công\s+ty|doanh\s+nghiệp|tập\s+đoàn|ngân\s+hàng|hợp\s+tác|tổ\s+chức|trung\s+tâm"
    r"|trường|viện|quỹ|chi\s+nhánh|văn\s+phòng",
    re.I,
)
_PERSONAL_ID = re.compile(
    r"(?:CCCD|CMND|căn\s+cước(?:\s+công\s+dân)?|chứng\s+minh\s+nhân\s+dân|hộ\s+chiếu)"
    r"[^\n\d]{0,30}(?:\d[ \t]?){8,12}",
    re.I,
)

# "thời hạn bảo hành căn hộ và nhà chung cư là 60 (sáu mươi) tháng".
_BUILDING_NAME = r"(?:nhà\s+ở|căn\s+hộ|nhà\s+chung\s+cư)"
_WARRANTY = re.compile(
    r"(?:[Tt]hời\s+(?:gian|hạn)\s+)?bảo\s+hành\s+"
    + _BUILDING_NAME
    + r"(?:\s*(?:,|và)\s*"
    + _BUILDING_NAME
    + r"){0,2}\s*(?:là|:)?\s*(?P<months>\d{1,3})\s*(?:\([^()\d]{2,30}\)\s*)?tháng",
    re.I,
)
_WARRANTY_START = re.compile(
    r"(?:(?:tính|kể)\s+từ|Mốc\s+bắt\s+đầu\s+bảo\s+hành\s*:\s*Từ)"
    r"[^.;]{0,130}nghiệm\s+thu[^.;]{0,90}đưa\s+(?:[^.;]{1,30}\s)?vào\s+sử\s+dụng",
    re.I,
)
# "60 tháng", "60 (sáu mươi) tháng", "sáu mươi (60) tháng"; not "ngày 25 tháng 11".
_MONTHS = re.compile(
    r"(?<!\d)(?P<months>\d{1,3})\)?\s*(?:\([^()\d]{2,30}\)\s*)?tháng(?!\s*\d|\s+năm)", re.I
)
_BUILDING_WORDS = re.compile(r"nhà\s+ở|căn\s+hộ|(?:nhà|tòa|toà)\s+(?:chung\s+cư|nhà)", re.I)
_CLAUSE_END = re.compile(r";|\.(?=\s|$)")
_WARRANTY_OTHER_SUBJECT = re.compile(
    r"vật\s+liệu|nội\s+thất|kiến\s+trúc|hoàn\s+thiện|thang\s+máy|"
    r"(?:đối\s+với|bảo\s+hành)\s+(?:về\s+)?(?:các\s+)?(?:trang\s+)?thiết\s+bị",
    re.I,
)
_WARRANTY_CARVE_OUT = re.compile(r"\b(?:riêng|còn|trừ|ngoại\s+trừ|và\s+(?:theo|đối))\b", re.I)
_MAINTENANCE_ACCOUNT = re.compile(
    r"Tài\s+khoản\s+bảo\s+trì(?:\s+giả\s+lập)?\s*:\s*(?P<number>[^;\n]+);\s*"
    r"tên\s+tài\s+khoản\s+(?P<holder>[^;\n]+);\s*tổ\s+chức\s+tín\s+dụng\s+(?P<bank>[^.\n]+)",
    re.I,
)


_COMMON_ORG_ABBR = {
    "cp": ("co", "phan"),
    "tnhh": ("trach", "nhiem", "huu", "han"),
    "mtv": ("mot", "thanh", "vien"),
    "tm": ("thuong", "mai"),
    "dl": ("du", "lich"),
    "xd": ("xay", "dung"),
    "dt": ("dau", "tu"),
    "bds": ("bat", "dong", "san"),
    "pt": ("phat", "trien"),
    "dv": ("dich", "vu"),
}


def _folded_words(text: str) -> list[str]:
    cleaned = re.sub(r"[^\w\s]", " ", _canonical(text).casefold())
    # Strip Vietnamese diacritics via unicodedata so "lịch"/"Lịch" and initials match cleanly.
    import unicodedata

    nfkd = unicodedata.normalize("NFD", cleaned)
    ascii_text = "".join(ch for ch in nfkd if unicodedata.category(ch) != "Mn")
    ascii_text = ascii_text.replace("đ", "d")
    return [w for w in ascii_text.split() if w]


def _is_shortened_org_name_of(short_name: str, full_name: str) -> bool:
    """True when an annex/short label is strictly an abbreviated prefix of the full legal name."""
    short_tokens = _folded_words(short_name)
    full_tokens = _folded_words(full_name)
    if not short_tokens or len(full_tokens) <= len(short_tokens):
        return False
    fi = 0
    for tok in short_tokens:
        if tok in _COMMON_ORG_ABBR:
            expanded = _COMMON_ORG_ABBR[tok]
            if tuple(full_tokens[fi : fi + len(expanded)]) == expanded:
                fi += len(expanded)
                continue
        if fi < len(full_tokens) and full_tokens[fi] == tok:
            fi += 1
            continue
        # Match multi-letter initialism (e.g. "tmdl" -> ["thuong", "mai", "du", "lich"]).
        if (
            len(tok) >= 2
            and fi + len(tok) <= len(full_tokens)
            and all(full_tokens[fi + k].startswith(ch) for k, ch in enumerate(tok))
        ):
            fi += len(tok)
            continue
        return False
    return fi < len(full_tokens) or len(" ".join(full_tokens)) > len(" ".join(short_tokens))


def _find_seller(chunks: Sequence[ChunkRecord]) -> tuple[str, Span] | None:
    """Tên tổ chức ngay sau tiêu đề "BÊN BÁN" (cùng dòng hoặc vài dòng sau)."""
    for chunk in chunks:
        text = chunk.noi_dung
        for heading in _SELLER_HEADING.finditer(text):
            window_end = heading.end()
            for _ in range(_SELLER_WINDOW_LINES):
                nxt = text.find("\n", window_end + 1)
                window_end = len(text) if nxt == -1 else nxt
            m = _ORG_NAME.search(text, heading.end(), window_end)
            if not m:
                continue
            start = m.start("name")
            end = start + len(m.group("name").rstrip(" \t:;,"))
            cont = _NAME_CONTINUATION.match(text, m.end())
            if cont and m.group("name").isupper() and cont.group(1).isupper():
                end = cont.end(1)  # "... CAO ỐC" + "THIÊN LONG"
            return " ".join(text[start:end].split()), Span(chunk, start, end)
    return None


def _find_buyer(chunks: Sequence[ChunkRecord]) -> Candidate | None:
    """The private person named in the BÊN MUA block; an organisation or a blank form gives none.

    The name alone does not say who the buyer is ("Tên tổ chức, cá nhân: ..."), so the block must
    also address them as Ông/Bà, label the line as a person's, or give a personal identity number.
    """
    for chunk in chunks:
        text = chunk.noi_dung
        for heading in _BUYER_HEADING.finditer(text):
            end = heading.end()
            for _ in range(_BUYER_WINDOW_LINES):
                nxt = text.find("\n", end + 1)
                end = len(text) if nxt == -1 else nxt
            if stop := _BUYER_BLOCK_END.search(text, heading.end(), end):
                end = stop.start()
            # "BÊN MUA: Ông X" on the heading itself, else the first line that names someone.
            rest = heading.start("rest")
            colon = text.find(":", rest, heading.end())
            places = [(colon + 1, heading.end(), "")] if colon != -1 else []
            places += [
                (m.start("value"), m.end("value"), m.group("label"))
                for m in _BUYER_NAME_LINE.finditer(text, heading.end(), end)
            ]
            for start, stop_at, label in places:
                if _ORG_NAME.search(text, heading.end("rest") - len(heading["rest"]), stop_at):
                    break  # the buyer is a company; a person named after it only represents it
                line = text[start:stop_at]
                start += len(line) - len(line.lstrip())
                honorific = _HONORIFIC.match(text, start, stop_at)
                first = honorific.end() if honorific else start
                cut = _PERSON_NAME_END.search(text, first, stop_at)
                last = cut.start() if cut else stop_at
                name = " ".join(text[first:last].split())
                words = name.split()
                if not 2 <= len(words) <= 6 or _NOT_A_PERSON.search(name):
                    continue
                if not all(w.isalpha() and w[0].isupper() for w in words):
                    continue
                if not (
                    honorific
                    or re.match(r"Họ|Ông", label, re.I)
                    or _PERSONAL_ID.search(text, stop_at, end)
                ):
                    continue
                if re.search(r"chức\s+vụ|đại\s+diện", text[last:stop_at], re.I):
                    continue
                last = first + len(text[first:last].rstrip())
                return Candidate("ten_ben_mua", name, text[first:last], Span(chunk, first, last))
    return None


def _plain_name(text: str) -> str:
    return " ".join(text.replace("–", "-").split()).casefold().rstrip(" .,;:")


def _same_party(a: str, b: str) -> bool:
    """Equal names, or one cut short by a line break (at least five words in common)."""
    a, b = _plain_name(a), _plain_name(b)
    short, long = sorted((a, b), key=len)
    return a == b or (len(short.split()) >= 5 and long.startswith(short))


def _find_named_investor(chunks: Sequence[ChunkRecord], seller_name: str) -> Span | None:
    """The contract names the seller itself as the project's investor."""
    for chunk in chunks:
        for m in _NAMED_INVESTOR.finditer(chunk.noi_dung):
            if _same_party(m.group("name"), seller_name):
                return Span(chunk, m.start(), m.end())
    return None


# ---------------------------------------------------------------- main


# Văn bản của Sở Xây dựng thông báo nhà hình thành trong tương lai đủ điều kiện được bán:
# "Văn bản số 8678/SXD-PTĐT ngày 18 tháng 03 năm 2026 của Sở Xây dựng ... về việc thông báo
# điều kiện bán ...". Ngày phải là ngày của chính văn bản đó: giữa hai phần không có ngày khác,
# không sang mục khác (dấu ";") và không phải câu phủ định.
_SAME_NOTICE = r"(?:(?!ngày\s*\d|(?:chưa|không)\s+đủ)[^;])"
_SALE_NOTICE = re.compile(
    r"(?P<van_ban>(?:văn\s+bản(?!\s+sau)|thông\s+báo|công\s+văn)" + _SAME_NOTICE + r"{0,120}?"
    r"ngày\s*(?P<d>\d{1,2})\s*(?:[/.-]|tháng)\s*(?P<m>\d{1,2})\s*(?:[/.-]|năm)\s*(?P<y>20\d\d))"
    + _SAME_NOTICE
    + r"{0,250}?điều\s+kiện\s+(?:(?:được|để|đưa)\s+)*(?:bán|vào\s+kinh\s+doanh)(?!\w)",
    re.I,
)
# Mẫu Ia, Điều 2 khoản 5 nêu điều kiện trước, văn bản sau: "đã đủ điều kiện đưa vào kinh doanh
# theo văn bản số 5001/SXD-QLN ngày 15/09/2026 của Sở Xây dựng".
_SALE_NOTICE_AFTER = re.compile(
    r"(?<!chưa )(?<!không )đủ\s+điều\s+kiện\s+(?:(?:được|để|đưa)\s+)*(?:bán|vào\s+kinh\s+doanh)"
    r"(?!\w)\s*,?\s*(?:theo|tại|nêu\s+tại|căn\s+cứ)\s+"
    r"(?P<van_ban>(?:văn\s+bản|thông\s+báo|công\s+văn)" + _SAME_NOTICE + r"{0,120}?"
    r"ngày\s*(?P<d>\d{1,2})\s*(?:[/.-]|tháng)\s*(?P<m>\d{1,2})\s*(?:[/.-]|năm)\s*(?P<y>20\d\d))"
    r"(?:\s+của\s+Sở\s+Xây\s+dựng)?",
    re.I,
)
_CONSTRUCTION_DEPARTMENT = re.compile(r"SXD|Sở\s+Xây\s+dựng", re.I)
_NEW_LAW_FROM = date(2024, 8, 1)


def _building_warranty_periods(chunks: Sequence[ChunkRecord]) -> list[Candidate]:
    """Warranty months of the building, counted from acceptance into use.

    Materials and equipment follow the manufacturer's term, so a period that names them is
    left out rather than read as the building's.
    """
    found = []
    for chunk in chunks:
        text = chunk.noi_dung
        for match in _MONTHS.finditer(text):
            before = text[max(0, match.start() - 220) : match.start()]
            lead = _CLAUSE_END.split(before)[-1]
            tail = _CLAUSE_END.split(text[match.end() : match.end() + 200])[0]
            own_tail = _WARRANTY_CARVE_OUT.split(tail)[0]
            if (
                not re.search(r"nghiệm\s+thu", lead + own_tail, re.I)
                or not re.search(r"bảo\s+hành", text[max(0, match.start() - 700) :][:900], re.I)
                or re.search(r"hội\s+nghị", lead + tail, re.I)
                or _WARRANTY_OTHER_SUBJECT.search(lead[-70:] + " " + own_tail)
            ):
                continue
            start = match.start() - len(lead.lstrip())
            found.append(
                Candidate(
                    "warranty_months",
                    Decimal(match["months"]),
                    match["months"],
                    Span(chunk, start, match.end() + len(own_tail.rstrip())),
                )
            )
    return found


# "Kinh phí bảo trì … bằng 2% giá bán", "… là khoản tiền 2% giá trị căn hộ". The share the seller
# pays for its own area ("Nộp kinh phí bảo trì 2% … phần diện tích … của Bên bán") is another one.
_MAINTENANCE_SHARE = re.compile(
    r"phí\s+bảo\s+trì[^.;%]{0,90}?(?:bằng|khoản\s+tiền|tương\s+đương)\s+(?:bằng\s+)?"
    r"(?P<share>\d{1,2}(?:[.,]\d{1,2})?)\s*(?:%|\([^()\d]{2,30}\)\s*%)"
    r"(?:\s*\([^()\d]{2,30}\))?\s+(?:giá|tổng\s+giá)",
    re.I,
)


def _maintenance_shares(chunks: Sequence[ChunkRecord]) -> list[Candidate]:
    """Every share of the price the contract calls the upkeep fee; two shares are a conflict."""
    return [
        Candidate(
            "maintenance_stated_percent",
            Decimal(format(Decimal(m["share"].replace(",", ".")).normalize(), "f")),
            m["share"],
            Span(chunk, m.start(), m.end()),
        )
        for chunk in chunks
        for m in _MAINTENANCE_SHARE.finditer(chunk.noi_dung)
    ]


_SENTENCE = re.compile(r"[^.;\n]+(?:\n(?!\s*(?:\n|\d{1,2}[.)]|[a-zđ]\)|[-•+]))[^.;\n]+)*")
# How long the seller gives itself to file for the buyer's certificate, counted from handover.
# Days until the authority issues it, or counted from another event, are something else.
_FILING_DAYS = re.compile(
    r"(?P<days>\d{1,3})\s*(?:\([^()]{2,40}\)\s*\d{0,2}\s*)?"  # "50 (năm mươi)24": a footnote mark
    r"(?P<unit>ngày(?:\s+làm\s+việc)?|tháng)\s*,?\s*"
    r"(?:kể\s+)?(?:từ|sau)\s+(?:khi\s+|ngày\s+|thời\s+điểm\s+)?(?:(?:Bên\s+bán|Bên\s+mua|hai\s+bên"
    r"|ký|biên\s+bản|hoàn\s+thành|việc|nhận)\s+){0,4}bàn\s+giao(?!\s+(?:hồ\s+sơ|giấy))",
    re.I,
)
_FILES = re.compile(
    r"(?:nộp|làm|hoàn\s+(?:thành|tất)|thực\s+hiện|tiến\s+hành)\s+(?:đầy\s+đủ\s+|việc\s+|các\s+)?"
    r"(?:hồ\s+sơ|thủ\s+tục)[^.;]{0,80}?(?:cấp|làm)\s+(?:Giấy\s+chứng\s+nhận|GCN|sổ\s+hồng)",
    re.I,
)
_BUYER_ACTS = re.compile(
    r"Bên\s+mua\s+(?:tự|phải|sẽ|có\s+(?:trách\s+nhiệm|nghĩa\s+vụ)|nộp|làm|thực\s+hiện)", re.I
)
_UNLESS = re.compile(r"trừ\s+(?:khi|trường\s+hợp)[^,.;]*", re.I)


def _trimmed(chunk: ChunkRecord, sentence: re.Match[str]) -> Span:
    text = sentence.group()
    start = sentence.start() + len(text) - len(text.lstrip())
    return Span(chunk, start, sentence.start() + len(text.rstrip()))


def _certificate_filing_days(chunks: Sequence[ChunkRecord]) -> list[Candidate]:
    """Calendar days after handover within which the seller files for the certificate."""
    found = []
    for chunk in chunks:
        for sentence in _SENTENCE.finditer(chunk.noi_dung):
            text = _UNLESS.sub("", sentence.group())
            match = _FILING_DAYS.search(text)
            # A list of the seller's duties need not repeat "Bên bán" in each line.
            if match is None or not _FILES.search(text) or _BUYER_ACTS.search(text):
                continue
            days, unit = int(match["days"]), " ".join(match["unit"].lower().split())
            if unit == "tháng":
                days *= 30
            elif unit != "ngày":
                days = days * 7 // 5
            found.append(
                Candidate(
                    "certificate_filing_days",
                    Decimal(days),
                    match["days"],
                    _trimmed(chunk, sentence),
                )
            )
    return found


# Mẫu Ia, Điều 10 khoản 2: the seller charges nothing for confirming a transfer of the contract.
_PAYS = r"(?:nộp|trả|thanh\s+toán|đóng|chịu)\b"
_TRANSFER_FEE = r"(?<!chi\s)phí\s+(?:\S+\s+){0,4}?chuyển\s+nhượng"
_TRANSFER_FEE_TO_SELLER = re.compile(
    rf"Bên\s+mua\b[^.;]{{0,60}}?{_PAYS}[^.;]{{0,40}}?\bcho\s+Bên\s+bán[^.;]{{0,60}}?{_TRANSFER_FEE}"
    rf"|Bên\s+mua\b[^.;]{{0,60}}?{_PAYS}[^.;]{{0,40}}?{_TRANSFER_FEE}[^.;]{{0,80}}?\bcho\s+Bên\s+bán"
    rf"|Bên\s+bán\b[^.;]{{0,40}}?\bthu\b[^.;]{{0,40}}?{_TRANSFER_FEE}"
    r"|(?:khi|muốn|trường\s+hợp|nếu|để)\b[^.;]{0,60}?chuyển\s+nhượng\s+(?:lại\s+)?hợp\s+đồng[^.;]{0,80}?"
    rf"Bên\s+mua\b[^.;]{{0,30}}?{_PAYS}[^.;]{{0,30}}?\bcho\s+Bên\s+bán[^.;]{{0,30}}?"
    r"(?:(?<!chi\s)phí\b|\d\s*%|\d\s*(?:đồng|VND))",
    re.I,
)
# Taxes, upkeep and late payments are also due around a transfer, and are no fee for it.
_OTHER_CHARGE = re.compile(
    r"thuế|lệ\s+phí|nhà\s+nước|quản\s+lý|bảo\s+trì|dịch\s+vụ|lãi|phạt|đợt|còn\s+(?:lại|thiếu|nợ)",
    re.I,
)
_NOT_CHARGED = re.compile(
    rf"(?:không|chưa)\s+(?:\S+\s+){{0,3}}?(?:thu\b|{_PAYS})|miễn\s+(?:\S+\s+)?phí", re.I
)


def _transfer_fee(chunks: Sequence[ChunkRecord]) -> Span | None:
    """The sentence by which the seller charges for a transfer of the contract."""
    for chunk in chunks:
        for sentence in _SENTENCE.finditer(chunk.noi_dung):
            text = sentence.group()
            if (
                _TRANSFER_FEE_TO_SELLER.search(text)
                and not _OTHER_CHARGE.search(text)
                and not _NOT_CHARGED.search(text)
            ):
                return _trimmed(chunk, sentence)
    return None


_DEPOSIT = re.compile(r"đặt\s+cọc|tiền\s+cọc|khoản\s+cọc", re.I)
_NO_DEPOSIT = re.compile(
    r"(?:chưa|không)\s+(?:phải\s+|thu\s+|nhận\s+|nộp\s+|có\s+)?(?:bất\s+kỳ\s+)?"
    r"(?:khoản\s+(?:tiền\s+)?)?(?:đặt\s+)?cọc[^.;\n]{0,80}",
    re.I,
)
_DEPOSIT_INCLUDED = re.compile(
    r"(?:đã\s+)?(?:bao\s+gồm|gồm)\s+(?:cả\s+)?(?:số\s+|khoản\s+)?(?:tiền\s+)?(?:đặt\s+)?cọc", re.I
)


# The buyer keeps the bank guarantee: chosen outright, or the seller owes the letter.
_GUARANTEE_KEPT = re.compile(
    r"Bên\s+mua\s+(?:đã\s+)?(?:lựa\s+)?chọn\s+(?:việc\s+)?có\s+(?:thư\s+)?bảo\s+lãnh"
    r"|(?:chuyển|gửi|cung\s+cấp|bàn\s+giao|giao)\s+(?:bản\s+(?:gốc|chính)\s+)?thư\s+bảo\s+lãnh"
    r"[^.;]{0,80}?\bcho\s+Bên\s+mua",
    re.I,
)
_GUARANTEE_REFUSED = re.compile(
    r"(?:không\s+(?:có|cần|yêu\s+cầu|lựa\s+chọn|nhận)|từ\s+chối|miễn)\s+"
    r"(?:việc\s+)?(?:có\s+)?(?:thư\s+)?bảo\s+lãnh",
    re.I,
)


# The choice itself, either way, exists only under Điều 26 khoản 3.
_GUARANTEE_CHOICE = re.compile(
    r"Bên\s+mua\s+(?:đã\s+)?(?:lựa\s+)?chọn\s+(?:việc\s+)?(?:không\s+)?có\s+bảo\s+lãnh", re.I
)
_SOCIAL_HOUSING_WORDS = re.compile(r"nhà\s+ở\s+xã\s+hội|\bNOXH\b", re.I)


def _guarantee_kept(chunks: Sequence[ChunkRecord]) -> Span | None:
    """The clause by which the buyer keeps the guarantee, unless another clause refuses it."""
    return None if _find(chunks, _GUARANTEE_REFUSED) else _find(chunks, _GUARANTEE_KEPT)


def _payment_schedule(b: _Builder, chunks: Sequence[ChunkRecord]) -> None:
    """Shares of the price falling due first, before handover and before the certificate.

    Added up from the numbered instalments. A total the contract states differently is a
    conflict, not a choice made here.
    """
    schedule = read_payment_schedule(chunks)
    if schedule is None:
        return

    def spans(rows) -> list[Span]:
        return [Span(row.chunk, row.start, row.end) for row in rows]

    first = schedule.instalments[0]
    b.fact(
        "payment_first_percent",
        first.percent,
        spans([first]),
        status=EXTRACTED,
        method=PAYMENT_SCHEDULE,
    )
    none_paid = _find(chunks, _NO_DEPOSIT)
    if _DEPOSIT_INCLUDED.search(first.quote) or _find(chunks, _DEPOSIT) is None:
        none_paid = none_paid or spans([first])[0]
    if none_paid:
        b.fact(
            "payment_deposit_extra_percent",
            Decimal(0),
            [none_paid],
            status=EXTRACTED,
            method=PAYMENT_SCHEDULE,
        )
    for name, part in (
        ("payment_before_handover_percent", schedule.before_handover),
        ("payment_before_certificate_percent", schedule.before_certificate),
    ):
        if part is None:
            continue
        evidence = spans(part.rows)
        if part.stated:
            evidence.append(Span(*part.stated[1:]))
        b.fact(
            name,
            [part.percent, part.stated[0]] if part.conflicts else part.percent,
            evidence,
            status=CONFLICT if part.conflicts else EXTRACTED,
            method=PAYMENT_SCHEDULE,
            raw=str(part.percent),
        )


def _sale_notices(chunks: Sequence[ChunkRecord]) -> list[tuple[date, str, Span]]:
    """Ngày, phần nêu văn bản và đoạn trích của từng thông báo, sớm nhất trước."""
    found = []
    for chunk in chunks:
        for m in (
            *_SALE_NOTICE.finditer(chunk.noi_dung),
            *_SALE_NOTICE_AFTER.finditer(chunk.noi_dung),
        ):
            if not _CONSTRUCTION_DEPARTMENT.search(m.group()):
                continue
            try:
                day = date(int(m["y"]), int(m["m"]), int(m["d"]))
            except ValueError:
                continue
            found.append((day, " ".join(m["van_ban"].split()), Span(chunk, m.start(), m.end())))
    return sorted(found, key=lambda row: row[0])


def _sale_eligibility(b: _Builder, chunks: Sequence[ChunkRecord], signing: date | None) -> None:
    """Dự án đã đủ điều kiện bán trước 01/08/2024 chưa, đọc từ ngày của thông báo.

    Không có thông báo thì không có fact. Thông báo ở cả hai phía của mốc, hoặc ký sau ngày
    hợp đồng, là mâu thuẫn chứ không chọn hộ.
    """
    notices = _sale_notices(chunks)
    if not notices:
        return
    before = {day < _NEW_LAW_FROM for day, _, _ in notices}
    clear = len(before) == 1 and (signing is None or notices[-1][0] <= signing)
    b.fact(
        SALE_ELIGIBILITY_FACT,
        before.pop() if clear else [day for day, _, _ in notices],
        [span for _, _, span in notices],
        status=REVIEW_PENDING if clear else CONFLICT,
        method=SALE_NOTICE_DATE,
        raw=notices[0][1],
    )


# The closing clause of a contract signed on paper: "lập thành 04 bản ..., Bên Mua giữ 01 bản".
_PAPER_COPIES = re.compile(
    r"lập\s+thành\s+(?:[^\W\d_]+\s+)?\(?\d{1,2}\)?(?:\s*\([^)]{1,20}\))?\s+bản\b"
    r"(?:\s+gốc\b|[^.;]{0,160}?\bgiữ\b)",
    re.I,
)
_SIGNED_ONLINE = re.compile(
    r"chữ\s+ký\s+(?:số|điện\s+tử)\b|\bký\s+điện\s+tử\b|"
    r"(?:hợp\s+đồng|giao\s+dịch|phương\s+(?:thức|tiện))\s+điện\s+tử\b",
    re.I,
)


def _paper_contract(chunks: Sequence[ChunkRecord]) -> Span | None:
    """Câu cho thấy hợp đồng lập bằng bản giấy; có nhắc ký điện tử thì không kết luận hộ."""
    if _find(chunks, _SIGNED_ONLINE):
        return None
    return _find(chunks, _PAPER_COPIES)


def extract_profile(
    chunks: Sequence[ChunkRecord],
    *,
    hop_dong_id: str,
    version: str,
    complete_draft_source: bool = False,
    typography: DocumentTypography | None = None,
) -> ContractProfile:
    b = _Builder(hop_dong_id, version)
    found = _label_candidates(chunks)
    if phrases := _signing_phrase_candidates(chunks):
        found.setdefault("ngay_giao_ket", []).extend(phrases)
    profile: dict[str, object] = {}

    def set_field(name: str, value: object, spans: Sequence[Span], method: str) -> None:
        if value is None or not spans:
            return
        profile[name] = value
        status = EXTRACTED if method in (LITERAL, PHRASE) else REVIEW_PENDING
        b.fact(f"profile.{name}", value, spans, status=status, method=method)

    # --- 1. Trường tường minh
    signing = _resolve(b, "ngay_giao_ket", found.get("ngay_giao_ket", []))
    year_only = _resolve(b, "ngay_ky_nam", found.get("ngay_ky_nam", []))
    handover = _resolve(b, "ngay_ban_giao_du_kien", found.get("ngay_ban_giao_du_kien", []))
    price = _resolve(b, "gia_ban", found.get("gia_ban", []))
    for name in (
        "don_gia",
        "dai_dien_ben_ban",
        "ma_can_ho",
        "tang_toa",
        "dien_tich",
        "gross_area_m2",
    ):
        _resolve(b, name, found.get(name, []))
    stages = [c for c in found.get("document_stage", []) if "DRAFT_REVIEW" in c.raw]
    for candidate in stages:
        candidate.value = "DRAFT_REVIEW"
    _resolve(b, "document_stage", stages)
    _resolve(b, "so_hop_dong", found.get("so_hop_dong", []))
    _resolve(b, "phuong_thuc_thanh_toan", found.get("phuong_thuc_thanh_toan", []))
    project_candidates = found.get("project_name", [])
    unbulleted_projects = [
        c for c in project_candidates if not c.span.quote.lstrip().startswith("-")
    ]
    appendix_projects = [c for c in unbulleted_projects if "(giả lập)" in str(c.value).casefold()]
    _resolve(
        b,
        "project_name",
        appendix_projects or unbulleted_projects or project_candidates,
    )
    seller_block_addresses = _party_block_address_candidates(
        chunks, found.get("dia_chi_ben_ban", [])
    )
    if seller_block_addresses:
        found.setdefault("dia_chi_ben_ban", []).extend(seller_block_addresses)
    for name in (
        "dia_chi_ben_ban",
        "dia_chi_ben_mua",
        "buyer_identity",
        "buyer_birth",
        "buyer_phone",
        "buyer_email",
        "purchase_bank",
        "purchase_account",
        "land_address",
        "land_parcel_no",
        "land_map_sheet",
        "land_area_m2",
        "maintenance_amount",
        "maintenance_percent",
        "warranty_start_date",
        "acceptance_date",
    ):
        _resolve(b, name, found.get(name, []))
    if not found.get("ten_ben_mua") and (named_buyer := _find_buyer(chunks)):
        found["ten_ben_mua"] = [named_buyer]
    buyer = _resolve(b, "ten_ben_mua", found.get("ten_ben_mua", []))
    for name in (
        "la_nha_o_xa_hoi",
        "ben_ban_co_von_nuoc_ngoai",
        "la_giao_dich_dien_tu",
        "co_thoa_thuan_trong_tai",
        "co_thoa_thuan_dat_coc",
        "la_hop_dong_theo_mau",
        "ngay_hieu_luc_hop_dong",
    ):
        value = _resolve(b, name, found.get(name, []))
        if value is not None:
            set_field(name, value, [c.span for c in found[name]], LITERAL)
    # A source-limited draft observation, never a statement about other agreements.
    # The caller supplies completeness from persisted C01 + physical read coverage.
    text = "\n".join(c.noi_dung for c in chunks)
    court = re.compile(
        r"(?:(?:một\s+trong\s+(?:hai|các)|các|hai)\s+bên|tranh\s+chấp)[^.?!]{0,200}"
        r"(?:yêu\s+cầu|lựa\s+chọn|chọn|đưa\s+(?:tranh\s+chấp\s+|vụ\s+(?:việc|tranh\s+chấp)\s+)?ra|"
        r"khởi\s+kiện\s+(?:tại|ra))\s+"
        r"(?:Tòa|Toà)\s+án(?:\s+nhân\s+dân)?(?:\s+có\s+thẩm\s+quyền)?"
        r"(?:\s+(?:tại|ở)\s+[^.;\n]{2,60})?\s+(?:để\s+)?giải\s+quyết",
        re.I,
    )
    court_span = _find(chunks, court)
    if (
        complete_draft_source
        and court_span
        and "co_thoa_thuan_trong_tai" not in profile
        and not re.search(r"trọng\s+tài", text, re.I)
    ):
        profile["co_thoa_thuan_trong_tai"] = False
        b.fact(
            "profile.co_thoa_thuan_trong_tai",
            False,
            [court_span],
            status=REVIEW_PENDING,
            method="COMPLETE_DRAFT_COURT_ONLY_V1",
        )
    if "la_giao_dich_dien_tu" not in profile and (paper := _paper_contract(chunks)):
        set_field("la_giao_dich_dien_tu", False, [paper], PAPER_COPIES)
    warranty = []
    if _find(chunks, _WARRANTY_APPENDIX_SUPERSEDES) is not None:
        for chunk in chunks:
            for match in _WARRANTY_APPENDIX_LABEL.finditer(chunk.noi_dung):
                warranty.append(
                    Candidate(
                        "warranty_months",
                        Decimal(match["months"]),
                        match["months"],
                        Span(chunk, match.start(), match.end()),
                    )
                )
    if not warranty:
        for chunk in chunks:
            for match in _WARRANTY.finditer(chunk.noi_dung):
                warranty.append(
                    Candidate(
                        "warranty_months",
                        Decimal(match["months"]),
                        match["months"],
                        Span(chunk, match.start(), match.end()),
                    )
                )
        warranty.extend(_building_warranty_periods(chunks))
    months = _resolve(b, "warranty_months", warranty)
    if months is not None:
        spans = [c.span for c in warranty]
        b.fact("warranty_unit", "MONTH", spans, status=EXTRACTED, method=LITERAL)
        if all(_BUILDING_WORDS.search(span.quote) for span in spans):
            b.fact("warranty_subject", "BUILDING", spans, status=EXTRACTED, method=LITERAL)
        # A duration alone does not establish the commencement event.
        if start := _find(chunks, _WARRANTY_START):
            b.fact(
                "warranty_start",
                "COMPLETION_AND_ACCEPTANCE_INTO_USE",
                [start],
                status=EXTRACTED,
                method=LITERAL,
            )

    _resolve(b, "maintenance_stated_percent", _maintenance_shares(chunks))
    _payment_schedule(b, chunks)
    _resolve(b, "certificate_filing_days", _certificate_filing_days(chunks))
    if charged := _transfer_fee(chunks):
        b.fact("transfer_fee_charged", True, [charged], status=EXTRACTED, method=PHRASE)
    if kept := _guarantee_kept(chunks):
        b.fact("guarantee_refused", False, [kept], status=EXTRACTED, method=PHRASE)
    account_candidates = {
        key: list(found.get(key, []))
        for key in (
            "maintenance_account_number",
            "maintenance_account_holder",
            "maintenance_bank",
        )
    }
    for candidate in _account_continuations(chunks):
        # Replace only the truncated view of this exact physical field. A second
        # occurrence with a different value remains a genuine conflict.
        account_candidates[candidate.name] = [
            c
            for c in account_candidates[candidate.name]
            if (c.span.chunk.doan_id, c.span.start)
            != (candidate.span.chunk.doan_id, candidate.span.start)
        ]
        account_candidates[candidate.name].append(candidate)
    for chunk in chunks:
        for match in _MAINTENANCE_ACCOUNT.finditer(chunk.noi_dung):
            for key, group in (
                ("maintenance_account_number", "number"),
                ("maintenance_account_holder", "holder"),
                ("maintenance_bank", "bank"),
            ):
                value = match[group].strip()
                account_candidates[key].append(
                    Candidate(key, value, value, Span(chunk, match.start(), match.end()))
                )
    for key, candidates in account_candidates.items():
        _resolve(b, key, candidates)
    base_link = _find(
        chunks,
        re.compile(r"giá trị căn cứ(?: giả định)? cùng phạm vi\s+giá nêu trên", re.I),
    )
    if base_link:
        b.fact(
            "maintenance_base_reference",
            "STATED_SALE_PRICE",
            [base_link],
            status=EXTRACTED,
            method=LITERAL,
        )

    if signing is not None and (year_only is None or year_only == signing.year):
        spans = [c.span for c in found["ngay_giao_ket"]]
        method = _method(found["ngay_giao_ket"])
        set_field("ngay_giao_ket", signing, spans, method)
        set_field("ngay_giao_ket_raw", found["ngay_giao_ket"][0].raw, spans, method)
        set_field("do_chinh_xac_ngay", "DAY", spans, DERIVED)
        set_field("trang_thai_ngay", EXTRACTED, spans, DERIVED)
        set_field("loai_moc_ap_dung", "NGAY_GIAO_KET", spans, DERIVED)
    elif year_only is not None and signing is None:
        # Chỉ có năm: ghi nhận độ chính xác YEAR, không tự dựng ngày đầy đủ.
        spans = [c.span for c in found["ngay_ky_nam"]]
        set_field("ngay_giao_ket_raw", str(year_only), spans, LITERAL)
        set_field("do_chinh_xac_ngay", "YEAR", spans, DERIVED)
    if handover is not None:
        set_field(
            "ngay_ban_giao_du_kien",
            handover,
            [c.span for c in found["ngay_ban_giao_du_kien"]],
            LITERAL,
        )
    if price is not None:
        amount, unit = price["so_tien"], price["don_vi"]
        spans = [c.span for c in found["gia_ban"]]
        set_field("gia_tri_hop_dong", amount, spans, LITERAL)
        set_field("don_vi_tien", unit, spans, LITERAL)

    # --- 2. Phân loại theo quy tắc
    if title := _find(chunks, _TITLE):
        set_field("loai_hop_dong_id", "MB_CAN_HO_CHUNG_CU", [title], DERIVED)
        set_field("doi_tuong", "NHA_O", [title], DERIVED)
        set_field("linh_vuc", "NHA_O", [title], DERIVED)
        if "la_nha_o_xa_hoi" not in profile and re.search(r"NHÀ\s+Ở\s+XÃ\s+HỘI", title.quote, re.I):
            set_field("la_nha_o_xa_hoi", True, [title], DERIVED)
    if law := _find(chunks, _VN_LAW):
        set_field("he_phap_luat", "VIET_NAM", [law], DERIVED)
    if future := _find(chunks, _FUTURE):
        set_field("tinh_trang_tai_san", "HINH_THANH_TRONG_TUONG_LAI", [future], DERIVED)
        set_field("la_nha_xay_moi", True, [future], DERIVED)
        if signing is None or signing >= _NEW_LAW_FROM:  # ký trước đó thì luôn theo luật cũ
            _sale_eligibility(b, chunks, signing)
    elif new_bldg := _find(chunks, _NEW_BUILDING):
        set_field("la_nha_xay_moi", True, [new_bldg], DERIVED)
    if "la_nha_o_xa_hoi" not in profile and (social := _find(chunks, _SOCIAL_HOUSING_TITLE)):
        set_field("la_nha_o_xa_hoi", True, [social], DERIVED)
    # The bank guarantee for buyers of a future home does not exist for social housing
    # (Luật Kinh doanh bất động sản 2023, Điều 26 khoản 8). Any mention of it leaves this open.
    if (
        "la_nha_o_xa_hoi" not in profile
        and profile.get("tinh_trang_tai_san") == "HINH_THANH_TRONG_TUONG_LAI"
        and (signing is None or signing >= _NEW_LAW_FROM)
        and (choice := _find(chunks, _GUARANTEE_CHOICE) or _guarantee_kept(chunks))
        and _find(chunks, _SOCIAL_HOUSING_WORDS) is None
    ):
        set_field("la_nha_o_xa_hoi", False, [choice], DERIVED)
    if "la_hop_dong_theo_mau" not in profile and (form := _find(chunks, _REGISTERED_FORM)):
        set_field("la_hop_dong_theo_mau", True, [form], DERIVED)

    seller_block = _find_seller(chunks)
    label_candidates = found.get("ten_ben_ban", [])
    if seller_block and label_candidates:
        distinct_labels = {_canonical(c.value) for c in _drop_truncated(label_candidates)}
        if len(distinct_labels) == 1 and _is_shortened_org_name_of(
            str(label_candidates[0].value), seller_block[0]
        ):
            label_candidates = [
                Candidate("ten_ben_ban", seller_block[0], seller_block[1].quote, seller_block[1])
            ]
    seller_from_label = _resolve(b, "ten_ben_ban", label_candidates)
    if seller_from_label is not None and label_candidates:
        seller = (str(seller_from_label), label_candidates[0].span)
    else:
        seller = seller_block
        if seller and not label_candidates:
            b.fact("ten_ben_ban", seller[0], [seller[1]], status=EXTRACTED, method=LITERAL)
    if investor := _find(chunks, _SELLER_IS_INVESTOR):
        set_field("ben_ban_la_chu_dau_tu", True, [investor], DERIVED)
    elif seller and (named := _find_named_investor(chunks, seller[0])):
        set_field("ben_ban_la_chu_dau_tu", True, [seller[1], named], DERIVED)
    buyer_spans = [c.span for c in found.get("ten_ben_mua", [])] if buyer else []
    subjects: list[ProfileSubject] = []
    if seller:
        seller_name, seller_span = seller
        set_field("ben_ban_la_ca_nhan", False, [seller_span], DERIVED)
        subjects.append(
            ProfileSubject(
                chu_the_id=f"{hop_dong_id}_CT_{version}_BEN_BAN",
                vai_tro="BEN_BAN",
                ten_chu_the=seller_name,
                loai_chu_the="DOANH_NGHIEP",
                la_thuong_nhan=True,
                la_chu_the_kinh_doanh=True,
                doan_bang_chung_id=seller_span.chunk.doan_id,
            )
        )
        if profile.get("la_nha_o_xa_hoi") is True:
            social_spans = [seller_span]
            if social_fact_spans := [c.span for c in found.get("la_nha_o_xa_hoi", [])]:
                social_spans.extend(social_fact_spans)
            elif title and re.search(r"NHÀ\s+Ở\s+XÃ\s+HỘI", title.quote, re.I):
                social_spans.append(title)
            set_field("che_do_giao_dich", "NOXH", social_spans, DERIVED)
        elif law_kd := _find(chunks, _REAL_ESTATE_LAW):
            set_field("che_do_giao_dich", "KINH_DOANH_BDS", [seller_span, law_kd], DERIVED)
        # Doanh nghiệp bán căn hộ kèm ngày CĐT ban hành nội quy -> giao dịch sơ cấp.
        if (
            profile.get("loai_hop_dong_id") == "MB_CAN_HO_CHUNG_CU"
            and "ben_ban_la_chu_dau_tu" not in profile
        ):
            if house_rules := _find(chunks, _INVESTOR_HOUSE_RULES):
                set_field("ben_ban_la_chu_dau_tu", True, [seller_span, house_rules], DERIVED)
    if buyer:
        set_field("ben_mua_la_ca_nhan", True, buyer_spans, DERIVED)
        subjects.append(
            ProfileSubject(
                chu_the_id=f"{hop_dong_id}_CT_{version}_BEN_MUA",
                vai_tro="BEN_MUA",
                ten_chu_the=str(buyer),
                loai_chu_the="CA_NHAN",
                la_thuong_nhan=False,
                la_chu_the_kinh_doanh=False,
                doan_bang_chung_id=buyer_spans[0].chunk.doan_id,
            )
        )
    if seller and buyer:
        spans = [seller[1], *buyer_spans]
        set_field("quan_he_chu_the", "DOANH_NGHIEP_VA_CA_NHAN", spans, DERIVED)
    if (purpose := _find(chunks, _PURPOSE_HOME)) is not None and _find(
        chunks, _PURPOSE_NON_RESIDENTIAL
    ) is None:
        set_field("muc_dich_su_dung_can_ho", "DE_O", [purpose], DERIVED)
        if buyer:
            set_field("muc_dich_giao_dich", "TIEU_DUNG_KHONG_THUONG_MAI", [purpose], DERIVED)

    if typography is not None:
        anchor_span = next(
            (
                Span(ch, m.start(), m.end())
                for ch in chunks
                if (m := re.search(r"\S[^\n]{4,120}", ch.noi_dung)) is not None
            ),
            None,
        )
        if anchor_span is not None:
            raw_summary = (
                f"PDF typography ({typography.sampled_chars} chars): "
                f"body_min={typography.body_min_font_size_pt}pt, "
                f"median={typography.median_font_size_pt}pt, "
                f"contrast_p05={typography.contrast_p05_ratio}:1"
            )
            b.fact(
                "pdf_body_min_font_size_pt",
                str(typography.body_min_font_size_pt),
                [anchor_span],
                status=EXTRACTED,
                method="PDF_TYPOGRAPHY",
                raw=raw_summary,
            )
            b.fact(
                "pdf_median_font_size_pt",
                str(typography.median_font_size_pt),
                [anchor_span],
                status=EXTRACTED,
                method="PDF_TYPOGRAPHY",
                raw=raw_summary,
            )
            b.fact(
                "pdf_text_background_contrast_ratio",
                str(typography.contrast_p05_ratio),
                [anchor_span],
                status=EXTRACTED,
                method="PDF_TYPOGRAPHY",
                raw=raw_summary,
            )
            b.fact(
                "pdf_text_background_contrast_ok",
                typography.contrast_ok,
                [anchor_span],
                status=EXTRACTED,
                method="PDF_TYPOGRAPHY",
                raw=raw_summary,
            )

    # --- 3. Mốc thời gian: chỉ mốc có bằng chứng mới được dùng để phân giải
    facts_by_name = {f.ten_truong: f for f in b.facts}
    markers = [
        _marker(hop_dong_id, version, "SIGNING", profile.get("ngay_giao_ket"), facts_by_name),
        _marker(
            hop_dong_id,
            version,
            "EXPECTED_HANDOVER",
            profile.get("ngay_ban_giao_du_kien"),
            facts_by_name,
        ),
    ]
    for kind in (
        "COLLECTION",
        "PRE_HANDOVER_COLLECTION",
        "PRE_CERTIFICATE_COLLECTION",
        "TEMPLATE_USE",
    ):
        day = _resolve(b, kind, found.get(kind, []))
        markers.append(
            ProfileTimeMarker(
                moc_id=f"{hop_dong_id}_MOC_{version}_{kind}",
                loai_moc=kind,
                ngay=day,
                gia_tri_raw=day.isoformat() if day else None,
                do_chinh_xac="DAY" if day else "UNKNOWN",
                trang_thai=EXTRACTED if day else "UNKNOWN",
                duoc_dung_phan_giai=day is not None,
                trich_xuat_id=f"{hop_dong_id}_TX_{version}_{kind}" if day else None,
            )
        )

    return ContractProfile(
        hop_dong_id=hop_dong_id,
        profile=ProfileFields(**profile),
        subjects=subjects,
        time_markers=markers,
        facts=b.facts,
        evidence=b.evidence,
    )


_MARKER_FIELD = {"SIGNING": "ngay_giao_ket", "EXPECTED_HANDOVER": "ngay_ban_giao_du_kien"}


def _marker(hop_dong_id, version, kind, day, facts_by_name) -> ProfileTimeMarker:
    fact = facts_by_name.get(f"profile.{_MARKER_FIELD[kind]}")
    if day is None or fact is None:
        return ProfileTimeMarker(
            moc_id=f"{hop_dong_id}_MOC_{version}_{kind}",
            loai_moc=kind,
            do_chinh_xac="UNKNOWN",
            trang_thai="UNKNOWN",
        )
    return ProfileTimeMarker(
        moc_id=f"{hop_dong_id}_MOC_{version}_{kind}",
        loai_moc=kind,
        gia_tri_raw=fact.gia_tri_raw,
        ngay=day,
        do_chinh_xac="DAY",
        trang_thai=EXTRACTED,
        duoc_dung_phan_giai=True,
        trich_xuat_id=fact.trich_xuat_id,
    )
