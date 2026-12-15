"""Blocks of an exported file, and the parts every file shares (markings, quotes, stamp)."""

import re
from dataclasses import dataclass, field
from typing import Any

from legal_checker.modules.reports.wording import NO_DATA, label, vi_time
from legal_checker.shared.contracts.report import FinalReport


@dataclass
class Document:
    blocks: list[tuple] = field(default_factory=list)

    def heading(self, text: str, level: int = 1):
        self.blocks.append(("heading", level, text))

    def paragraph(self, text: str, *, emphasis: bool = False):
        self.blocks.append(("paragraph", text, emphasis))

    def fact(self, name: str, text: str):
        """One named line of a short list: "Căn cứ: Điều 418…"."""
        self.blocks.append(("fact", name, text))

    def table(self, headers: list[str], rows: list[list[str]]):
        self.blocks.append(("table", headers, rows))

    def quote(self, text: str, caption: str):
        self.blocks.append(("quote", text, caption))


def add_banners(doc: Document, report: FinalReport) -> None:
    """What the reader must know first: not yet official, made-up facts, or sample data."""
    content = report.report_json
    if content.audit.get("evidence_mode") == "SYNTHETIC":
        doc.paragraph(
            "DỮ LIỆU ĐỒ ÁN: có dữ kiện và chứng từ hư cấu; kết quả được tính theo kịch bản "
            "dựng sẵn.",
            emphasis=True,
        )
    if report.report_status != "PUBLISHED":
        doc.paragraph(
            f"{label('reportStatus', report.report_status).upper()} – "
            f"{label('review', report.review_status).lower()}. Kết quả do AI phân tích, chưa "
            "qua luật sư thẩm định, không thay thế ý kiến pháp lý.",
            emphasis=True,
        )
    if content.audit.get("module_source") == "MODULES_DI_REFERENCE":
        doc.paragraph(
            "DỮ LIỆU THAM CHIẾU: thông tin và đoạn văn hợp đồng lấy từ bộ dữ liệu mẫu vì máy chủ "
            "không có tệp PDF gốc; phần đánh giá do hệ thống thực hiện.",
            emphasis=True,
        )
    if content.audit.get("module_source") == "REFERENCE_REPLAY":
        doc.paragraph(
            "DỮ LIỆU THAM CHIẾU: kết quả mẫu được phát lại để kiểm thử, không phải do hệ thống "
            "đánh giá.",
            emphasis=True,
        )


def _words(text: str) -> set[str]:
    return set(re.findall(r"[\w%]{3,}|\d+%?", text.lower()))


def quotes(evidence, about: str | None = None, limit: int | None = None) -> list[tuple[str, str]]:
    """Quoted contract text; lines that follow on in one passage are read as one quote.

    With `limit`, the quotes the explanation `about` talks about come first; a contract read in
    parts often carries quotes of parts that found nothing (plainText.ts readerQuotes).
    """
    merged: list[list] = []
    for item in evidence:
        last = merged[-1] if merged else None
        if last and last[0] == item.doan_id and 0 <= item.ky_tu_bat_dau - last[2] <= 8:
            last[1] += " " + item.trich_dan
            last[2] = item.ky_tu_ket_thuc
        else:
            merged.append([item.doan_id, item.trich_dan, item.ky_tu_ket_thuc])
    if limit is not None:
        said = _words(about or "")
        scores = [len(_words(text) & said) for _, text, _ in merged]
        floor = max(2, max(scores, default=0) / 2)
        order = [i for i, score in enumerate(scores) if score >= floor] or list(range(len(merged)))
        order = sorted(sorted(order, key=lambda i: (-scores[i], i))[:limit])
        merged = [merged[i] for i in order]
    rows = []
    for passage, text, _ in merged:
        number = re.search(r"_0*(\d+)$", passage)
        where = f"đoạn {number.group(1)}" if number else passage
        rows.append((re.sub(r"\s+", " ", text).strip(), f"Trích hợp đồng, {where}"))
    return rows


def distinct_quotes(lists: list[list[tuple[str, str]]]) -> list[list[tuple[str, str]]]:
    """Checks of one point often quote the same clause: it is shown once, in its longest form
    (plainText.ts distinctQuotes)."""
    out: list[list[tuple[str, str]]] = [[] for _ in lists]
    seen: list[tuple[int, int]] = []
    for owner, rows in enumerate(lists):
        for row in rows:
            same = next(
                ((o, i) for o, i in seen if row[0] in out[o][i][0] or out[o][i][0] in row[0]),
                None,
            )
            if same is None:
                out[owner].append(row)
                seen.append((owner, len(out[owner]) - 1))
            elif len(row[0]) > len(out[same[0]][same[1]][0]):
                out[same[0]][same[1]] = row
    return out


def snapshot_text(snapshot: dict[str, Any], *nested: str) -> str | None:
    """Catalogue text pinned with a result; reference runs nest the row, module runs do not."""
    for key in nested:
        row = snapshot.get(key)
        if isinstance(row, dict) and row.get("noi_dung"):
            return str(row["noi_dung"])
    return str(snapshot["noi_dung"]) if snapshot.get("noi_dung") else None


STAMP_ROWS = [
    ("Mã báo cáo", "bao_cao_id"),
    ("Phiên bản", "phien_ban_bao_cao"),
    ("Trạng thái", "report_status"),
    ("Rà soát", "review_status"),
    ("Mã hồ sơ", "ca_id"),
    ("Mã lần phân tích", "run_id"),
    ("Mã bản rà soát", "review_revision"),
    ("SHA-256 báo cáo", "report_sha256"),
    ("SHA-256 hợp đồng gốc", "source_sha256"),
    ("SHA-256 kho tri thức", "knowledge_snapshot_sha256"),
    ("Bộ quy tắc", "rule_version"),
    ("Tri thức pháp lý", "legal_knowledge_version"),
    ("Phát hành bởi", "published_by"),
    ("Phát hành lúc", "published_at"),
    ("Xuất bởi", "exported_by"),
    ("Xuất lúc", "exported_at"),
]
_STAMP_LABELS = {"report_status": "reportStatus", "review_status": "review"}


def _v(value) -> str:
    if value is None:
        return NO_DATA
    if isinstance(value, bool):
        return "Có" if value else "Không"
    return str(value)


def stamp_value(stamp: dict[str, Any], key: str) -> str:
    value = stamp.get(key)
    if key in _STAMP_LABELS:
        return label(_STAMP_LABELS[key], value)
    return vi_time(value) if key in ("published_at", "exported_at") else _v(value)
