"""Vietnamese legal-reference spans in source text, independent of chunk boundaries.

This finder extracts observed text only; catalog identity/effectiveness is C09 work.
"""

import re
from collections import Counter

# Số hiệu văn bản pháp luật: chỉ nhận ký hiệu loại văn bản đã biết, để không bắt nhầm
# số hợp đồng ("070/2017/HDMB"). Vd 91/2015/QH13, 99/2015/NĐ-CP, 02/2016/TT-BXD.
# PDF có thể xuống dòng ngay sau dấu gạch ("99/2015/NĐ-\nCP"): số hiệu chuẩn hóa bỏ khoảng trắng.
_SO_HIEU = re.compile(
    r"\b\d{1,4}/\d{3,4}/"
    r"(?:QH\d{1,2}|UBTVQH\d{0,2}|(?:NĐ|ND|TTLT|TT|QĐ|QD|NQ|PL|CT)"
    r"(?:-[ \t\u00a0]*\n?[ \t\u00a0]*[A-Za-zĐđ0-9]+)*)"
    r"(?![A-Za-zĐđ0-9])"
)
_SUFFIX_LOAI = (
    ("UBTVQH", "Nghị quyết"),
    ("QH", "Luật"),
    ("NĐ", "Nghị định"),
    ("ND", "Nghị định"),
    ("TTLT", "Thông tư liên tịch"),
    ("TT", "Thông tư"),
    ("QĐ", "Quyết định"),
    ("QD", "Quyết định"),
    ("NQ", "Nghị quyết"),
    ("PL", "Pháp lệnh"),
    ("CT", "Chỉ thị"),
)
# Loại văn bản viết hoa chữ đầu ("Luật", "Bộ luật"/"Bộ Luật", "Nghị định"/"Nghị Định"...).
# "luật"/"nghị định" viết thường thường là cách nói chung ("theo quy định của pháp luật").
_LOAI = re.compile(
    r"(?<![A-Za-zÀ-ỹ])(?P<loai>Bộ [Ll]uật|Luật|Nghị [Đđ]ịnh|Thông [Tt]ư liên tịch|"
    r"Thông [Tt]ư|Nghị [Qq]uyết|Quyết [Đđ]ịnh|Pháp [Ll]ệnh)(?![A-Za-zÀ-ỹ])"
)
_LOAI_CHUAN = {
    "bộ luật": "Bộ luật",
    "luật": "Luật",
    "nghị định": "Nghị định",
    "thông tư liên tịch": "Thông tư liên tịch",
    "thông tư": "Thông tư",
    "nghị quyết": "Nghị quyết",
    "quyết định": "Quyết định",
    "pháp lệnh": "Pháp lệnh",
}
# Từ báo hiệu tên văn bản đã kết thúc ("Luật Nhà ở | và theo thỏa thuận").
_STOP_WORDS = frozenset(
    "và để khi về mà thì theo của tại trong đối với như sau trước hiện có được cho các "
    "này đó nêu dựa vào thực phải từ bằng hoặc nhưng do ngày số năm quy đã sẽ nghĩa là trừ "
    "trên dưới hướng liên gồm bao chưa không nếu đến tới cùng hay ra "
    # Đầu dòng tiếp theo là mục mới, không phải phần tên bị xuống dòng.
    "điều khoản điểm bên trang chương mục phụ".split()
)
# Sau "pháp" là cách nói chung ("pháp Luật Việt Nam"), sau "Luật" mà là "sư" là luật sư.
_GENERIC_BEFORE = re.compile(r"pháp\s*$", re.IGNORECASE)
_NOT_A_NAME = frozenset({"sư", "này", "đó", "trên", "nêu", "hiện"})
_MAX_NAME_WORDS = 8
# Tên có thể bị xuống dòng trong PDF ("Luật Kinh\nDoanh Bất Động Sản"): cho phép 1 lần "\n".
_WORD = re.compile(r"(?:[ \t\u00a0]+|[ \t\u00a0]*\n[ \t\u00a0]*)(?P<word>[^\s,.;:()\[\]\"“”‘’]+)")
# Năm sau tên: "Luật Nhà ở 2014", "... năm 2014", "... ngày 25 tháng 11 năm 2014",
# "... ngày 25/11/2014".
_NAM_SAU_TEN = re.compile(
    r"[ \t\u00a0]+(?:năm[ \t\u00a0]+|ngày[ \t\u00a0]+\d{1,2}"
    r"(?:[ \t\u00a0]+tháng[ \t\u00a0]+\d{1,2}[ \t\u00a0]+năm[ \t\u00a0]+|/\d{1,2}/))?"
    r"(?P<nam>(?:19|20)\d{2})(?!\d)"
)
_GAP_TO_SO_HIEU = re.compile(
    r"(?:[ \t\u00a0]+|[ \t\u00a0]*\n[ \t\u00a0]*)?"
    r"(?:số(?:[ \t\u00a0]+|[ \t\u00a0]*\n[ \t\u00a0]*))?"
)
_DYNAMIC_SUFFIX = re.compile(
    r"\s+(?:hiện\s+hành|(?:và\s+)?(?:các\s+)?(?:văn\s+bản\s+)?"
    r"(?:sửa\s+đổi|thay\s+thế)[^.;\n]{0,100}từng\s+thời\s+điểm)",
    re.I,
)
_LOAI_TRUOC_SO_HIEU = re.compile(
    r"(?P<loai>Bộ [Ll]uật|Luật|Nghị [Đđ]ịnh|Thông [Tt]ư liên tịch|Thông [Tt]ư|"
    r"Nghị [Qq]uyết|Quyết [Đđ]ịnh|Pháp [Ll]ệnh)"
    r"(?:[ \t\u00a0]+|[ \t\u00a0]*\n[ \t\u00a0]*)"
    r"(?:số(?:[ \t\u00a0]+|[ \t\u00a0]*\n[ \t\u00a0]*))?$"
)
_DIEU_TRUOC = re.compile(
    r"(?:điểm[ \t\u00a0]+(?P<diem>[a-zđ])[ \t\u00a0,]+)?"
    r"(?:khoản[ \t\u00a0]+(?P<khoan>\d+)[ \t\u00a0,]+)?"
    r"Điều[ \t\u00a0]+(?P<dieu>\d+[a-z]?)[ \t\u00a0,]+(?:của[ \t\u00a0]+)?$",
    re.IGNORECASE,
)
_SEP = r"(?:[ \t\u00a0]+|[ \t\u00a0]*\n[ \t\u00a0]*)"
_LOWER_STATUTE_ALIASES = re.compile(
    rf"(?<![A-Za-zÀ-ỹ])(?P<loai>[Ll]uật)(?P<body_gap>{_SEP})"
    rf"(?P<tail>PCCC|phòng{_SEP}cháy(?:{_SEP}và)?{_SEP}chữa{_SEP}cháy)"
    r"(?![A-Za-zÀ-ỹ])"
)
_SHORT_DECISION = re.compile(
    r"(?<![A-Za-zÀ-ỹ])(?P<loai>Nghị\s+[Đđ]ịnh|Thông\s+[Tt]ư)"
    r"(?:\s+số)?\s+(?P<num>\d{1,4})/(?P<nam>(?:19|20)\d{2})(?![/\d])"
)
_REGULATION_ALIASES = re.compile(
    rf"(?<![A-Za-zÀ-ỹ])[Qq]uy{_SEP}chế{_SEP}quản{_SEP}lý,?{_SEP}sử{_SEP}dụng"
    rf"{_SEP}[Nn]hà{_SEP}[Cc]hung{_SEP}[Cc]ư"
    rf"(?:{_SEP}do{_SEP}Bộ{_SEP}Xây{_SEP}dựng{_SEP}ban{_SEP}hành)?"
    r"(?![A-Za-zÀ-ỹ])"
)
_TECHNICAL_STANDARD = re.compile(
    r"(?<![A-Za-zÀ-ỹ])(?P<prefix>TCVN|QCVN)[ \t\u00a0]+"
    r"(?P<code_num>\d+(?:[-.]\d+)*)[ \t\u00a0]*:[ \t\u00a0]*(?P<nam>(?:19|20)\d{2})"
    r"(?P<issuer>/[A-Za-zĐđ0-9-]+)?(?![A-Za-zÀ-ỹ0-9])"
)


def _loai_tu_so_hieu(so_hieu: str) -> str | None:
    suffix = so_hieu.rsplit("/", 1)[-1]
    for key, loai in _SUFFIX_LOAI:
        if suffix.startswith(key):
            return loai
    return None


def _name_after(
    text: str, loai_end: int, first_lower_ok: bool, barriers: list[tuple[int, int]]
) -> tuple[str, int]:
    """Đọc tên văn bản sau loại: lấy từng từ cho tới từ dừng/dấu câu/xuống dòng."""
    words: list[str] = []
    end = loai_end
    for match in _WORD.finditer(text, loai_end):
        if match.start() != end or len(words) >= _MAX_NAME_WORDS:
            break
        word = match.group("word")
        if any(a <= match.start("word") < b for a, b in barriers):
            break
        if word.lower() in _STOP_WORDS or word[0].isdigit():
            break
        if not words and not (word[0].isupper() or first_lower_ok):
            break
        words.append(word)
        end = match.end()
    if words and words[0].lower() in _NOT_A_NAME:
        return "", loai_end
    return " ".join(words), end


def find_citation_spans(text: str) -> list[dict]:
    # Repeated uppercase running banners are not continuations of a legal title.
    # Keep every source character; these ranges only constrain name interpretation.
    lines = list(re.finditer(r"[^\n]+", text))
    counts = Counter(m[0].strip() for m in lines)
    barriers = [
        (m.start(), m.end())
        for m in lines
        if counts[m[0].strip()] >= 3
        and len(m[0].strip()) >= 12
        and m[0].isupper()
        and re.search(r"\s[-–—]\s", m[0])
    ]
    spans: list[dict] = []
    for m in _SO_HIEU.finditer(text):
        start = m.start()
        before = text[max(0, start - 40) : start]
        loai_m = _LOAI_TRUOC_SO_HIEU.search(before)
        if loai_m:
            start -= len(before) - loai_m.start()
        loai = _LOAI_CHUAN[loai_m.group("loai").lower()] if loai_m else None
        raw_year = int(m.group(0).split("/")[1])
        valid_year = 1945 <= raw_year <= 2100
        spans.append(
            {
                "start": start,
                "end": m.end(),
                "so_hieu": re.sub(r"\s+", "", m.group(0)),
                "loai": loai or _loai_tu_so_hieu(m.group(0)),
                "ten": None,
                "nam": raw_year if valid_year else None,
                "status": "EXTRACTED",
                "rule": "SO_HIEU" if valid_year else "MALFORMED_SO_HIEU",
            }
        )
    for m in _LOAI.finditer(text):
        if _GENERIC_BEFORE.search(text[max(0, m.start() - 10) : m.start()]):
            continue
        loai = _LOAI_CHUAN[m.group("loai").lower()]
        # "Căn cứ Luật bảo vệ người tiêu dùng": tên luật hay viết thường sau chữ "Luật" hoa.
        name, name_end = _name_after(
            text, m.end(), first_lower_ok=loai in ("Luật", "Bộ luật"), barriers=barriers
        )
        # General/defined terms are not titles of a uniquely identifiable statute.
        if re.match(r"^(?:áp\s+dụng|việt\s+nam)(?:\s|$)", name, re.I):
            continue
        if not name:
            if _DIEU_TRUOC.search(text[max(0, m.start() - 60) : m.start()]) and not any(
                s["start"] <= m.start() < s["end"] for s in spans
            ):
                spans.append(
                    dict(
                        start=m.start(),
                        end=m.end(),
                        so_hieu=None,
                        loai=loai,
                        ten=None,
                        nam=None,
                        status="AMBIGUOUS",
                        rule="PARTIAL_TYPE_REFERENCE",
                    )
                )
            continue
        ten = f"{loai} {name}"
        nam_m = _NAM_SAU_TEN.match(text, name_end)
        nam = int(nam_m.group("nam")) if nam_m else None
        end = nam_m.end() if nam_m else name_end
        dynamic = _DYNAMIC_SUFFIX.match(text, end)
        if dynamic:
            end = dynamic.end()
        merged = next(
            (
                s
                for s in spans
                if s["start"] <= m.start() < s["end"]
                or (end <= s["start"] and _GAP_TO_SO_HIEU.fullmatch(text[end : s["start"]]))
            ),
            None,
        )
        if merged:  # "Luật Nhà ở số 65/2014/QH13": gộp tên vào span số hiệu
            merged["start"] = min(merged["start"], m.start())
            merged["loai"] = loai
            merged["ten"] = merged["ten"] or ten
            continue
        luat = loai in ("Luật", "Bộ luật")
        spans.append(
            {
                "start": m.start(),
                "end": end,
                "so_hieu": None,
                "loai": loai,
                "ten": ten,
                "nam": nam,
                "status": "EXTRACTED" if nam and luat else "AMBIGUOUS",
                "rule": "TEN_NAM" if nam else "TEN_ONLY",
            }
        )
    for m in _LOWER_STATUTE_ALIASES.finditer(text):
        if any(s["start"] <= m.start() < s["end"] for s in spans):
            continue
        tail = " ".join(m.group("tail").split())
        spans.append(
            {
                "start": m.start(),
                "end": m.end(),
                "so_hieu": None,
                "loai": "Luật",
                "ten": f"Luật {tail}",
                "nam": None,
                "status": "AMBIGUOUS",
                "rule": "TEN_ONLY",
            }
        )
    for m in _SHORT_DECISION.finditer(text):
        if any(s["start"] <= m.start() < s["end"] for s in spans):
            continue
        loai = _LOAI_CHUAN.get(" ".join(m.group("loai").lower().split()))
        spans.append(
            {
                "start": m.start(),
                "end": m.end(),
                "so_hieu": None,
                "loai": loai,
                "ten": loai,
                "nam": int(m.group("nam")),
                "status": "EXTRACTED",
                "rule": "SHORTHAND_NUMBER",
            }
        )
    for m in _REGULATION_ALIASES.finditer(text):
        if any(not (m.end() <= s["start"] or m.start() >= s["end"]) for s in spans):
            continue
        before_reg = text[max(0, m.start() - 25) : m.start()]
        if re.search(r"ban\s+hành\s*$", before_reg, re.I) and any(
            s["loai"] == "Thông tư" and max(0, m.start() - 25) <= s["end"] <= m.start()
            for s in spans
        ):
            continue
        spans.append(
            {
                "start": m.start(),
                "end": m.end(),
                "so_hieu": None,
                "loai": "Thông tư",
                "ten": "Quy chế quản lý, sử dụng nhà chung cư",
                "nam": None,
                "status": "AMBIGUOUS",
                "rule": "TEN_ONLY",
            }
        )
    for m in _TECHNICAL_STANDARD.finditer(text):
        if any(not (m.end() <= s["start"] or m.start() >= s["end"]) for s in spans):
            continue
        prefix = m.group("prefix")
        code_num = m.group("code_num")
        nam = int(m.group("nam"))
        issuer = m.group("issuer") or ""
        spans.append(
            {
                "start": m.start(),
                "end": m.end(),
                "so_hieu": f"{prefix} {code_num}:{nam}{issuer}",
                "loai": prefix,
                "ten": None,
                "nam": nam,
                "status": "EXTRACTED",
                "rule": "TECHNICAL_STANDARD",
            }
        )
    for s in spans:
        window = text[max(0, s["start"] - 70) : s["start"]]
        dieu_m = _DIEU_TRUOC.search(window)
        s["dieu"] = s["khoan"] = s["diem"] = None
        if dieu_m:
            s["start"] -= len(window) - dieu_m.start()
            s.update(dieu_m.groupdict())
    return sorted(spans, key=lambda s: s["start"])
