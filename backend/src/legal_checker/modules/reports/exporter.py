"""Export one exact C13 version to DOCX, PDF or JSON.

All formats render only the stored report: no statuses are recomputed. Unpublished reports
carry a visible DRAFT/REVIEW marking on every export, and every export carries a verification
stamp tying the file to the stored version (report SHA-256, run, review revision, pins).
"""

import io
import json
import os
import re
from collections import Counter
from pathlib import Path
from typing import Any, Protocol

from legal_checker.modules.reports.assessment_status import (
    criterion_display_status,
    requirement_display_status,
)
from legal_checker.modules.reports.document import (
    STAMP_ROWS,
    Document,
    add_banners,
    quotes,
    snapshot_text,
    stamp_value,
)
from legal_checker.modules.reports.legal_basis import ReportNames
from legal_checker.modules.reports.presentation import build_presentation
from legal_checker.modules.reports.summary import Cover, summary_document
from legal_checker.modules.reports.wording import (
    NO_DATA,
    REVIEW_TARGETS,
    criterion_reason,
    criterion_status,
    label,
    profile_rows,
    recommendation_text,
    requirement_reason,
    requirement_status,
    review_value,
    vi_date,
)
from legal_checker.shared.contracts.report import FinalReport

# Raised when the wording or layout of the files changes, so a file rendered before is not
# served again for the same report.
LAYOUT = "4"

MEDIA_TYPES = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "json": "application/json",
}
STAMP_VERSION = "lc-export-stamp/1"


class ReportExporter(Protocol):
    def export(self, report: FinalReport, format: str) -> bytes: ...


class ExportUnavailable(RuntimeError):
    """The renderer for this format is not installed/configured on this server."""


def verification_stamp(
    report: FinalReport,
    *,
    run_id: str,
    review_revision: str,
    report_sha256: str,
    exported_at: str,
    exported_by: str,
) -> dict[str, Any]:
    """What a reader needs to check a file against the stored version.

    `report_sha256` is the SHA-256 of the report JSON (keys sorted, UTF-8, ensure_ascii off),
    the same digest stored with the version; the JSON export embeds that exact object.
    """
    case = report.report_json.case
    context = report.report_json.audit.get("context", {})
    publication = report.report_json.audit.get("publication") or {}
    return {
        "stamp_version": STAMP_VERSION,
        "bao_cao_id": report.bao_cao_id,
        "phien_ban_bao_cao": report.phien_ban_bao_cao,
        "report_status": report.report_status,
        "review_status": report.review_status,
        "ca_id": report.ca_id,
        "run_id": run_id,
        "review_revision": review_revision,
        "report_sha256": report_sha256,
        "source_sha256": case.source.sha256,
        "knowledge_snapshot_sha256": context.get("knowledge_snapshot_sha256"),
        "phien_ban_id": case.deployment.phien_ban_id,
        "rule_version": case.deployment.rule_version,
        "legal_knowledge_version": case.deployment.legal_knowledge_version,
        "module_source": report.report_json.audit.get("module_source"),
        "evidence_mode": report.report_json.audit.get("evidence_mode", "SOURCE_ONLY"),
        "published_by": publication.get("published_by"),
        "published_at": publication.get("published_at"),
        "exported_by": exported_by,
        "exported_at": exported_at,
        "verify": f"GET /api/v1/reports/{report.bao_cao_id} → SHA-256 of report == report_sha256",
    }


# Requirements to act on come first: unmet ones, then any with a failed check.
_RESULT_ORDER = ("NON_COMPLIANT", "PARTIAL", "INSUFFICIENT", "COMPLIANT")
_NOT_ASSESSED = ("OUTSIDE_REVIEW_SCOPE", "NOT_TRIGGERED")


def _counts(kind: str, codes) -> str:
    counted = Counter(codes)
    return ", ".join(f"{label(kind, code)}: {n}" for code, n in counted.items()) or "0"


def report_document(
    report: FinalReport,
    stamp: dict[str, Any] | None = None,
    names: ReportNames | None = None,
) -> Document:
    """The report as a reader's document. Codes are worded (wording.py), never recomputed.

    `names` gives the requirement and law names of the pinned knowledge snapshot. Without it
    the text stored with each result is used, and the code where none was stored.
    """
    names = names or ReportNames()
    content = report.report_json
    presentation = build_presentation(content)
    case = content.case
    compliance = content.compliance
    doc = Document()
    doc.heading("Báo cáo rà soát hợp đồng")
    add_banners(doc, report)
    timing = case.assessment_context
    info = [
        ["Mã hợp đồng", case.hop_dong_id],
        ["Mã báo cáo", report.bao_cao_id],
        ["Ngày đánh giá", vi_date(timing.ngay_danh_gia)],
    ]
    if timing.moc_ap_dung:
        info.append(["Ngày làm mốc áp dụng", vi_date(timing.moc_ap_dung)])
    doc.table(["Mục", "Giá trị"], info)

    doc.heading("Tổng quan", 2)
    risks = content.risks
    doc.table(
        ["Nhóm", "Số lượng theo trạng thái"],
        [
            [
                "Quy định",
                _counts(
                    "requirement",
                    (requirement_display_status(r) for r in compliance.requirement_results),
                ),
            ],
            [
                "Điểm kiểm tra",
                _counts(
                    "criterion",
                    (criterion_display_status(c) for c in compliance.criterion_results),
                ),
            ],
            [
                "Viện dẫn",
                _counts("citation", (f.status for f in content.citation_validation.findings)),
            ],
            [
                "Rủi ro",
                f"Tuân thủ: {len(risks.compliance)}, Viện dẫn: {len(risks.citation)}, "
                f"Cần xác minh: {len(risks.verification)}",
            ],
            ["Khuyến nghị", str(len(content.recommendations))],
        ],
    )
    doc.paragraph("Báo cáo không chấm điểm tổng, chỉ đếm theo từng trạng thái.")

    doc.heading("Thông tin hợp đồng", 2)
    doc.table(
        ["Thông tin", "Nội dung"],
        profile_rows(content.contract_profile.profile.model_dump(mode="json")),
    )

    applicable = {r.yeu_cau_ca_id: r for r in content.applicable_legal_scope}

    def requirement_title(requirement) -> str:
        row = applicable.get(requirement.yeu_cau_ca_id)
        return (
            (names.requirements.get(row.requirement_id) if row else None)
            or snapshot_text(
                requirement.requirement_snapshot_json, "version", "requirement_version"
            )
            or requirement.yeu_cau_ca_id
        )

    doc.heading("Kết quả tuân thủ", 2)
    criteria_by_requirement: dict[str, list] = {}
    for criterion in compliance.criterion_results:
        criteria_by_requirement.setdefault(criterion.yeu_cau_ca_id, []).append(criterion)

    def rank(requirement) -> tuple[bool, int]:
        shown = requirement_display_status(requirement)
        failed = shown in ("NON_COMPLIANT", "PARTIAL") or any(
            criterion_display_status(c) in ("VIOLATED", "MISSING")
            for c in criteria_by_requirement.get(requirement.yeu_cau_ca_id, [])
        )
        order = _RESULT_ORDER.index(shown) if shown in _RESULT_ORDER else len(_RESULT_ORDER)
        return (not failed, order)

    skipped = [
        r for r in compliance.requirement_results if requirement_display_status(r) in _NOT_ASSESSED
    ]
    assessed = [
        r
        for r in compliance.requirement_results
        if requirement_display_status(r) not in _NOT_ASSESSED
    ]
    for requirement in sorted(assessed, key=rank):
        title = requirement_title(requirement)
        doc.heading(f"[{requirement_status(requirement)}] {title}", 3)
        doc.paragraph(
            requirement_reason(requirement, applicable.get(requirement.yeu_cau_ca_id))
            + _coverage_note(presentation.requirements[requirement.tuan_thu_id])
        )
        for criterion in criteria_by_requirement.get(requirement.yeu_cau_ca_id, []):
            view = presentation.criteria.get(criterion.ket_qua_id)
            reason = criterion_reason(
                criterion, (view.explanation if view else None) or criterion.giai_thich
            )
            text = (
                snapshot_text(criterion.tieu_chi_snapshot_json, "criterion")
                or criterion.tieu_chi_id
            )
            doc.paragraph(f"• {text}\n{criterion_status(criterion)}: {reason}")
            for quote, caption in quotes(criterion.evidence):
                doc.quote(quote, caption)
            if criterion.legal_basis_ids:
                doc.paragraph("Căn cứ: " + "; ".join(names.laws(criterion.legal_basis_ids)))
    if skipped:
        doc.heading(f"Quy định không đánh giá ({len(skipped)})", 3)
        doc.paragraph(
            "Các quy định này cần giấy tờ về việc thực hiện hợp đồng (đã ký, thu tiền, bàn "
            "giao…) hoặc không phát sinh điều kiện. Không được coi là đã đáp ứng."
        )
        doc.table(
            ["Quy định", "Lý do"],
            [[requirement_title(r), requirement_status(r)] for r in skipped],
        )

    doc.heading("Viện dẫn trong hợp đồng", 2)
    findings: dict[str, list] = {}
    for finding in content.citation_validation.findings:
        findings.setdefault(finding.vien_dan_id, []).append(finding)
    citations = {c.vien_dan_id: c for c in content.citation_validation.citations}
    doc.table(
        ["Viện dẫn", "Tại ngày liên quan", "Hiện tại (tham khảo)", "Lý do"],
        [
            [
                citation.raw_text,
                "; ".join(
                    label("citation", f.status)
                    + (f" ({vi_date(f.relevant_date)})" if f.relevant_date else "")
                    for f in findings.get(citation.vien_dan_id, [])
                )
                or "Chưa xác minh",
                "; ".join(
                    label("docStatus", f.current_status)
                    for f in findings.get(citation.vien_dan_id, [])
                ),
                "; ".join(
                    label("reasonCode", f.reason_code)
                    for f in findings.get(citation.vien_dan_id, [])
                ),
            ]
            for citation in content.citation_validation.citations
        ],
    )

    doc.heading("Rủi ro", 2)
    titles = {r.yeu_cau_ca_id: requirement_title(r) for r in compliance.requirement_results}
    by_criterion = {c.ket_qua_id: titles.get(c.yeu_cau_ca_id) for c in compliance.criterion_results}
    by_finding = {
        f.finding_id: citations[f.vien_dan_id].raw_text
        for f in content.citation_validation.findings
        if f.vien_dan_id in citations
    }
    for title, rows in (
        ("Tuân thủ", risks.compliance),
        ("Viện dẫn", risks.citation),
        ("Cần xác minh", risks.verification),
    ):
        doc.heading(f"{title} ({len(rows)})", 3)
        if rows:
            doc.table(
                ["Mức độ", "Rủi ro", "Liên quan đến"],
                [
                    [
                        label("severity", r.severity),
                        str(r.risk_snapshot.get("ten_rui_ro") or r.rui_ro_id),
                        by_criterion.get(r.source.ket_qua_tieu_chi_id)
                        or by_finding.get(r.source.citation_finding_id)
                        or r.source.ket_qua_tieu_chi_id
                        or r.source.citation_finding_id
                        or "",
                    ]
                    for r in rows
                ],
            )

    doc.heading("Khuyến nghị", 2)
    reviews = {r.review_status for r in content.recommendations}
    if len(reviews) == 1:  # said once instead of after every line
        doc.paragraph(f"Tình trạng rà soát: {label('review', *reviews).lower()}.")
    # What needs a change to the contract first; requests for a check after it.
    for recommendation in sorted(
        content.recommendations, key=lambda r: r.uu_tien == "REVIEW_REQUIRED"
    ):
        text = presentation.recommendations[recommendation.khuyen_nghi_ca_id].text
        suffix = (
            f" ({label('review', recommendation.review_status).lower()})"
            if len(reviews) > 1
            else ""
        )
        doc.paragraph(
            f"• [{label('severity', recommendation.uu_tien)}] "
            f"{label('actionType', recommendation.loai_hanh_dong)}: "
            f"{recommendation_text(text)}{suffix}"
        )

    review = content.audit.get("review")
    if review:
        doc.heading("Rà soát của luật sư", 2)
        rows = [
            [
                REVIEW_TARGETS.get(kind, (kind, {}))[0],
                target_id,
                "; ".join(review_value(kind, k, v) for k, v in values.items()),
            ]
            for kind, targets in review.get("effective", {}).items()
            for target_id, values in targets.items()
        ]
        if rows:
            doc.paragraph(
                "Nội dung luật sư đã chỉnh sửa, có giá trị thay cho kết quả máy ở trên (kết quả "
                "máy được giữ nguyên):"
            )
            doc.table(["Đối tượng", "Mã", "Giá trị sau chỉnh sửa"], rows)
        else:
            doc.paragraph("Không có chỉnh sửa; chỉ có xác nhận hoặc ghi chú.")

    doc.heading("Phụ lục: quy định đã xét phạm vi áp dụng", 2)
    doc.table(
        ["Quy định", "Phạm vi", "Điều luật", "Áp dụng", "Mốc thời gian"],
        [
            [
                names.requirements.get(r.requirement_id) or r.requirement_id,
                label("scope", r.scope_status),
                "Không cần chọn"
                if r.applicability_status == "NOT_APPLICABLE" and not r.requirement_version_id
                else label("version", r.version_status),
                label("applicability", r.applicability_status),
                f"{label('markerType', r.loai_moc)}: {vi_date(r.moc_ap_dung)}"
                if r.loai_moc
                else NO_DATA,
            ]
            for r in content.applicable_legal_scope
        ],
    )

    if stamp:
        doc.heading("Dấu xác thực", 2)
        doc.paragraph(
            "Đối chiếu tệp này với phiên bản đã lưu: tải báo cáo theo mã, tính SHA-256 của JSON "
            "báo cáo (khóa sắp xếp, UTF-8) và so với SHA-256 bên dưới. Tệp xuất JSON chứa đúng "
            "đối tượng đó."
        )
        doc.table(
            ["Mục", "Giá trị"], [[title, stamp_value(stamp, key)] for title, key in STAMP_ROWS]
        )
    return doc


def _coverage_note(view) -> str:
    """For a requirement with a result: whether the whole contract was checked, if recorded."""
    complete = view.coverage.full_text_complete
    if complete is None or view.display_status == "INSUFFICIENT":
        return ""
    return f" {'Đã' if complete else 'Chưa'} đối chiếu toàn văn hợp đồng."


def _docx(document: Document) -> bytes:
    try:
        from docx import Document as Docx
        from docx.shared import Pt, RGBColor
    except ImportError as error:  # pragma: no cover - depends on installed extras
        raise ExportUnavailable("Install the backend 'export' extra for DOCX") from error
    out = Docx()
    out.styles["Normal"].font.size = Pt(10)
    for block in document.blocks:
        kind = block[0]
        if kind == "heading":
            out.add_heading(block[2], level=block[1])
        elif kind == "paragraph":
            run = out.add_paragraph().add_run(block[1])
            if block[2]:
                run.bold = True
                run.font.color.rgb = RGBColor(0x8A, 0x53, 0x00)
        elif kind == "fact":
            paragraph = out.add_paragraph()
            paragraph.add_run(f"{block[1]}: ").bold = True
            paragraph.add_run(block[2])
        elif kind == "quote":
            paragraph = out.add_paragraph(style="Intense Quote")
            paragraph.add_run(block[1])
            out.add_paragraph(block[2]).runs[0].font.size = Pt(8)
        elif kind == "table":
            headers, rows = block[1], block[2]
            table = out.add_table(rows=1, cols=len(headers))
            table.style = "Light Grid Accent 1"
            for cell, text in zip(table.rows[0].cells, headers, strict=True):
                cell.text = text
            for row in rows:
                for cell, text in zip(table.add_row().cells, row, strict=True):
                    cell.text = text
    buffer = io.BytesIO()
    out.save(buffer)
    return buffer.getvalue()


FONT_CANDIDATES = (
    (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ),
    ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf"),
    (
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    ),
)


def _font() -> tuple[str, str]:
    configured = os.getenv("REPORT_PDF_FONT")
    if configured:
        return configured, os.getenv("REPORT_PDF_FONT_BOLD", configured)
    for regular, bold in FONT_CANDIDATES:
        if Path(regular).is_file():
            return regular, bold if Path(bold).is_file() else regular
    raise ExportUnavailable(
        "No Unicode TTF font for Vietnamese PDF; set REPORT_PDF_FONT to a .ttf file"
    )


# Word keeps Symbol/Wingdings glyphs as private-use code points (U+F0xx) that report fonts
# cannot draw; map the known ones to Unicode look-alikes, matching frontend/src/shared/text.ts.
_SYMBOL_FONT = {
    "\uf0b7": "\u2022",  # Symbol bullet
    "\uf0a7": "\u25aa",  # Wingdings small square
    "\uf06c": "\u25cf",  # Wingdings filled circle
    "\uf06e": "\u25a0",  # Wingdings filled square
    "\uf076": "\u2756",  # Wingdings diamond
    "\uf0d8": "\u27a2",  # Wingdings arrowhead
    "\uf0fc": "\u2713",  # Wingdings check mark
    "\uf0fe": "\u2611",  # Wingdings checked box
    "\uf02d": "-",  # Symbol minus
    "\uf02b": "+",  # Symbol plus
    "\u2028": "\n",  # line separator
    "\u2029": "\n",  # paragraph separator
}
_UNDRAWABLE = re.compile("[\ue000-\uf8ff\u2028\u2029]")


def _clean(value):
    if isinstance(value, str):
        # Unknown private-use glyphs become "?" rather than a missing-glyph box.
        return _UNDRAWABLE.sub(lambda m: _SYMBOL_FONT.get(m.group(), "?"), value)
    if isinstance(value, list):
        return [_clean(item) for item in value]
    return value


def _pdf(document: Document) -> bytes:
    try:
        from fpdf import FPDF
        from fpdf.fonts import FontFace
    except ImportError as error:  # pragma: no cover - depends on installed extras
        raise ExportUnavailable("Install the backend 'export' extra for PDF") from error
    regular, bold = _font()
    pdf = FPDF()
    pdf.add_font("Body", "", regular)
    pdf.add_font("Body", "B", bold)
    pdf.set_auto_page_break(True, margin=15)
    pdf.add_page()
    width = pdf.epw
    sizes = {1: 16, 2: 13, 3: 11}
    for block in document.blocks:
        kind = block[0]
        if kind == "heading":
            pdf.set_font("Body", "B", sizes.get(block[1], 11))
            pdf.ln(2)
            pdf.multi_cell(width, 7, block[2], new_x="LMARGIN", new_y="NEXT")
        elif kind == "paragraph":
            pdf.set_font("Body", "B" if block[2] else "", 9)
            if block[2]:
                pdf.set_text_color(138, 83, 0)
            pdf.multi_cell(width, 5, block[1], new_x="LMARGIN", new_y="NEXT")
            pdf.set_text_color(0, 0, 0)
        elif kind == "fact":
            pdf.set_font("Body", "B", 9)
            pdf.write(5, f"{block[1]}: ")
            pdf.set_font("Body", "", 9)
            pdf.write(5, block[2])
            pdf.ln(6)
        elif kind == "quote":
            pdf.set_font("Body", "", 9)
            pdf.set_x(pdf.l_margin + 6)
            pdf.multi_cell(width - 6, 5, f"“{block[1]}”", new_x="LMARGIN", new_y="NEXT")
            pdf.set_font("Body", "", 7)
            pdf.set_x(pdf.l_margin + 6)
            pdf.multi_cell(width - 6, 4, block[2], new_x="LMARGIN", new_y="NEXT")
        elif kind == "table":
            pdf.set_font("Body", "", 8)
            with pdf.table(
                headings_style=FontFace(emphasis="BOLD"), line_height=4.5, padding=1
            ) as table:
                table.row(block[1])
                for row in block[2]:
                    table.row(row)
            pdf.ln(2)
    return bytes(pdf.output())


def export_report(
    report: FinalReport,
    fmt: str,
    stamp: dict[str, Any] | None = None,
    names: ReportNames | None = None,
    *,
    summary: Cover | None = None,
) -> bytes:
    """`summary` asks for the client's short file; JSON is always the exact stored report."""
    if fmt not in MEDIA_TYPES:
        raise ValueError(f"Unsupported export format {fmt}")
    if fmt == "json":
        body = {"verification": stamp, "report": report.model_dump(mode="json")}
        return json.dumps(body, ensure_ascii=False, indent=2).encode()
    document = (
        summary_document(report, stamp, names, summary)
        if summary
        else report_document(report, stamp, names)
    )
    document.blocks = [tuple(_clean(part) for part in block) for block in document.blocks]
    return _docx(document) if fmt == "docx" else _pdf(document)
