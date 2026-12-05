"""Storage and PDF/DOCX/OCR adapters preserve page text and source hashes."""

import hashlib
import io
import logging
import unicodedata
from dataclasses import dataclass
from typing import Literal, Protocol


@dataclass(frozen=True)
class DocumentPage:
    page_number: int
    text: str
    method: Literal["TEXT", "OCR"]
    readable: bool


@dataclass(frozen=True)
class DocumentTypography:
    """Deterministic PDF visual typography & WCAG text-background contrast metrics."""

    body_min_font_size_pt: float
    median_font_size_pt: float
    contrast_p05_ratio: float
    contrast_ok: bool
    sampled_chars: int


@dataclass(frozen=True)
class DocumentText:
    source_sha256: str
    pages: tuple[DocumentPage, ...]
    typography: DocumentTypography | None = None


class DocumentReader(Protocol):
    def extract(self, content: bytes, mime_type: str) -> DocumentText: ...


class UnsupportedDocumentError(ValueError):
    """MIME type has no reader yet (DOCX/OCR are planned)."""


# Trang có ít hơn ngưỡng này ký tự (bỏ khoảng trắng) coi như không đọc được:
# thường là trang scan cần OCR. Trang vẫn được giữ với readable=False.
MIN_READABLE_CHARS = 20
# Font lỗi khiến parser trả "■" hoặc "\ufffd" thay cho chữ có dấu.
# Quá ngưỡng này thì coi trang là không đọc được, không dùng làm evidence.
MAX_GARBLED_RATIO = 0.02
_GARBLED = ("\u25a0", "\ufffd")


def _normalize(text: str) -> str:
    # NFC một lần tại đây: mọi offset/quote phía sau đều tính trên text đã chuẩn hóa.
    return unicodedata.normalize("NFC", text.replace("\r\n", "\n").replace("\r", "\n"))


def _repeated_form_copies(page) -> int:
    """Số Form XObject trên trang cùng vẽ lại một nội dung con.

    Một số PDF (vd bộ dataset khi chèn thông tin giữa trang) chia trang thành nhiều
    khung; mỗi khung chứa *toàn bộ* trang gốc nhưng chỉ hiện phần trong ranh giới (BBox).
    pypdf bỏ qua BBox nên đọc text của trang gốc một lần cho mỗi khung.
    """
    resources = page.get("/Resources")
    xobjects = resources.get_object().get("/XObject") if resources else None
    if not xobjects:
        return 1
    targets: list[int] = []
    for ref in xobjects.get_object().values():
        form = ref.get_object()
        if form.get("/Subtype") != "/Form" or "/Resources" not in form:
            continue
        inner = form["/Resources"].get_object().get("/XObject")
        if inner and len(inner.get_object()) == 1:
            (target,) = inner.get_object().values()
            targets.append(getattr(target, "idnum", id(target)))
    return max((targets.count(t) for t in set(targets)), default=1)


def _drop_repeated_copies(text: str, copies: int) -> str:
    """Bỏ các bản lặp liền nhau ở đầu text: [T, T, ..., T, phần thêm] → [T, phần thêm]."""
    if copies < 2 or not text:
        return text
    # Mẫu dò phải ngắn hơn một bản sao (trang có thể rất ngắn); mỗi vị trí ứng viên
    # đều được kiểm tra lại toàn bộ các bản sao nên mẫu ngắn không gây cắt nhầm.
    probe = text[: min(16, len(text) // copies)]

    period = text.find(probe, 1)
    while period > 0:
        if all(text[i * period : (i + 1) * period] == text[:period] for i in range(copies)):
            return text[:period] + text[copies * period :]
        period = text.find(probe, period + 1)
    return text  # không khớp mẫu lặp: giữ nguyên, không đoán


def _raw_pdf_pages(content: bytes) -> tuple[str, list[str]]:
    """Trả (tên parser + version, text thô từng trang)."""
    from pypdf import PdfReader
    from pypdf import __version__ as pypdf_version

    # pypdf ghi rất nhiều cảnh báo "Skipping broken line" khi bảng font hơi lỗi,
    # dù vẫn đọc được chữ. Chỉ giữ mức ERROR trong lúc đọc, xong thì trả lại như cũ.
    logger = logging.getLogger("pypdf")
    previous_level = logger.level
    logger.setLevel(logging.ERROR)
    try:
        reader = PdfReader(io.BytesIO(content))
        pages = [
            _drop_repeated_copies(page.extract_text() or "", _repeated_form_copies(page))
            for page in reader.pages
        ]
    finally:
        logger.setLevel(previous_level)
    return f"pypdf-{pypdf_version}", pages


def _is_readable(text: str) -> bool:
    visible = "".join(text.split())
    garbled = sum(visible.count(ch) for ch in _GARBLED)
    return len(visible) >= MIN_READABLE_CHARS and garbled <= MAX_GARBLED_RATIO * len(visible)


def _vi_split_glyph_re():
    import re

    return re.compile(
        r"(?:\b(?:ch|gh|kh|ng|ngh|nh|ph|qu|th|tr|[bcdfghklmnpqrstvwxzđ])\s+"
        r"(?:[àáảãạăằắẳẵặâầấẩẫậèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵ]{1,2}"
        r"[a-zàáảãạăằắẳẵặâầấẩẫậđèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵ]{1,4}|ong|inh|anh)\b"
        r"|\b\w*[uư]\s+[ơờớởỡợ][a-z]{0,3}\b"
        r"|\b\w*i\s+[êềếểễệ][a-z]{0,3}\b)",
        re.IGNORECASE,
    )


def _corruption_score(raw: str, normalized: str) -> int:
    """Count split glyphs, orphaned combining marks, kerning gaps, and replacement chars."""
    import re

    return (
        2 * len(re.findall(r"\s[\u0300-\u036f]", raw))
        + 2 * normalized.count("\ufffd")
        + len(_vi_split_glyph_re().findall(normalized))
        + len(re.findall(r"\bm\s+[23]\b", normalized))
        + len(re.findall(r"[A-Za-zÀ-ỹ0-9]\s+[,.;:)]", normalized))
        + len(re.findall(r"[“(]\s+[A-Za-zÀ-ỹ0-9]", normalized))
    )


def _srgb_luminance(color_int: int) -> float:
    """Compute WCAG 2.1 relative luminance from a 24-bit 0xRRGGBB integer color."""

    def _lin(ch: float) -> float:
        return ch / 12.92 if ch <= 0.03928 else ((ch + 0.055) / 1.055) ** 2.4

    r = _lin(((color_int >> 16) & 0xFF) / 255.0)
    g = _lin(((color_int >> 8) & 0xFF) / 255.0)
    b = _lin((color_int & 0xFF) / 255.0)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _weighted_percentile(weighted_values: list[tuple[float, int]], q: float) -> float:
    """Character-weighted percentile for deterministic PDF body typography stats."""
    ordered = sorted(weighted_values, key=lambda item: item[0])
    total = sum(w for _, w in ordered)
    target = total * q
    acc = 0.0
    for val, w in ordered:
        acc += w
        if acc >= target:
            return val
    return ordered[-1][0]


def _extract_pdf_typography(content: bytes) -> DocumentTypography | None:
    """Measure PDF body font size (pt) and WCAG text/background contrast via PyMuPDF."""
    try:
        import pymupdf
    except ImportError:
        return None
    font_weights: list[tuple[float, int]] = []
    contrast_weights: list[tuple[float, int]] = []
    high_contrast_chars = 0
    total_chars = 0
    try:
        with pymupdf.open(stream=content, filetype="pdf") as doc:
            for page in doc:
                info = page.get_text("dict")
                for block in info.get("blocks", ()):
                    if block.get("type") != 0:
                        continue
                    for line in block.get("lines", ()):
                        for span in line.get("spans", ()):
                            text = "".join((span.get("text") or "").split())
                            if len(text) < 2:
                                continue
                            size = float(span.get("size") or 0.0)
                            if size < 4.0:
                                continue
                            n = len(text)
                            color_int = int(span.get("color", 0))
                            lum = _srgb_luminance(color_int)
                            ratio = (1.0 + 0.05) / (lum + 0.05)
                            font_weights.append((size, n))
                            contrast_weights.append((ratio, n))
                            total_chars += n
                            if ratio >= 4.5:
                                high_contrast_chars += n
    except Exception:
        return None
    if total_chars < MIN_READABLE_CHARS or not font_weights:
        return None
    return DocumentTypography(
        body_min_font_size_pt=round(_weighted_percentile(font_weights, 0.05), 1),
        median_font_size_pt=round(_weighted_percentile(font_weights, 0.50), 1),
        contrast_p05_ratio=round(_weighted_percentile(contrast_weights, 0.05), 1),
        contrast_ok=(high_contrast_chars / total_chars) >= 0.95,
        sampled_chars=total_chars,
    )


def _pymupdf_page_texts(content: bytes) -> tuple[str, list[str]]:
    import pymupdf

    with pymupdf.open(stream=content, filetype="pdf") as doc:
        return f"pymupdf-{pymupdf.__version__}", [page.get_text("text") or "" for page in doc]


class PdfTextReader:
    """DocumentReader cho PDF có text layer. Sửa trang lỗi font chọn lọc qua PyMuPDF."""

    def __init__(self) -> None:
        self.parser_version: str | None = None

    def extract(self, content: bytes, mime_type: str) -> DocumentText:
        if mime_type.partition(";")[0].strip().lower() != "application/pdf":
            raise UnsupportedDocumentError(f"No reader for MIME type {mime_type!r}")
        self.parser_version, raw_pages = _raw_pdf_pages(content)
        normalized_pages = [
            (_normalize(raw), _corruption_score(raw, _normalize(raw))) for raw in raw_pages
        ]
        needs_repair = [
            idx
            for idx, (text, score) in enumerate(normalized_pages)
            if not _is_readable(text) or score >= 1
        ]
        repaired_texts: list[str] | None = None
        if needs_repair:
            mu_ver, mu_pages = _pymupdf_page_texts(content)
            if len(mu_pages) == len(raw_pages):
                repaired_texts = mu_pages
                self.parser_version = f"{self.parser_version}+{mu_ver}"
        pages = []
        for idx, (text, score) in enumerate(normalized_pages):
            if repaired_texts is not None and idx in needs_repair:
                cand = _normalize(repaired_texts[idx])
                cand_score = _corruption_score(repaired_texts[idx], cand)
                if _is_readable(cand) and (not _is_readable(text) or cand_score < score):
                    text = cand
            pages.append(DocumentPage(idx + 1, text, "TEXT", _is_readable(text)))
        typography = _extract_pdf_typography(content)
        return DocumentText(
            hashlib.sha256(content).hexdigest(), tuple(pages), typography=typography
        )
