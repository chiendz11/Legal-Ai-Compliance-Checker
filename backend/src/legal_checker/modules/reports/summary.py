"""The short file for a client: the conclusion, the points to look at and what to do.

It holds what the client's page shows (frontend SimpleReport.tsx, attention.ts) and counts the
same way. Everything is read from the stored report; nothing is scored again. A lawyer's edit is
written next to the machine result it replaces. The full file (exporter.py) keeps every rule.
"""

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from legal_checker.modules.reports import wording
from legal_checker.modules.reports.assessment_status import requirement_display_status
from legal_checker.modules.reports.document import (
    STAMP_ROWS,
    Document,
    add_banners,
    distinct_quotes,
    quotes,
    snapshot_text,
    stamp_value,
)
from legal_checker.modules.reports.legal_basis import ReportNames
from legal_checker.modules.reports.presentation import build_presentation
from legal_checker.modules.reports.reviewed import edits_of, reviewed_content
from legal_checker.modules.reports.wording import label, vi_date
from legal_checker.shared.contracts.document_intelligence import SALE_ELIGIBILITY_FACT
from legal_checker.shared.contracts.report import FinalReport

_UNMET = ("NON_COMPLIANT", "PARTIAL")
_FAILED = ("VIOLATED", "MISSING")
_FACTS = (
    ("ngay_giao_ket", "Ngày ký"),
    ("gia_tri_hop_dong", "Giá trị hợp đồng"),
    ("ngay_ban_giao_du_kien", "Bàn giao dự kiến"),
)
_ROLES = {"BEN_BAN": "Bên bán", "BEN_MUA": "Bên mua"}
_STAMP_KEYS = {
    "bao_cao_id",
    "phien_ban_bao_cao",
    "report_sha256",
    "source_sha256",
    "published_at",
    "exported_at",
}


@dataclass
class Cover:
    """What the reader knows the file by; stored with the case, not in the report."""

    document_name: str | None = None
    lawyer_note: str | None = None  # the lawyer's message to the client for this exact report


@dataclass
class Point:
    """One requirement to look at, with the checks that failed."""

    requirement: Any
    criteria: list[Any] = field(default_factory=list)
    severity: str | None = None  # the highest level among the risks found here


class _Edits:
    """Values a lawyer changed, by target; `take` marks one as written in the file."""

    def __init__(self, edits: dict[str, dict[str, dict[str, Any]]]):
        self.all = {(k, i): v for k, targets in edits.items() for i, v in targets.items()}
        self.rows = dict(self.all)
        self.total = len(self.rows)

    def take(self, kind: str, target_id: str) -> dict[str, Any]:
        return self.rows.pop((kind, target_id), {})


def attention_points(content: Any) -> tuple[list[Point], list[Any]]:
    """Points to look at, and compliance risks without a known check (attention.ts).

    modules/assessments/cases.py counts the same way for the case list; keep the three in step.
    """
    requirements = {r.yeu_cau_ca_id: r for r in content.compliance.requirement_results}
    criteria = {c.ket_qua_id: c for c in content.compliance.criterion_results}
    unmet = sorted(
        (r for r in requirements.values() if r.status in _UNMET),
        key=lambda r: _UNMET.index(r.status),
    )
    points = {r.yeu_cau_ca_id: Point(r) for r in unmet}
    for criterion in criteria.values():
        point = points.get(criterion.yeu_cau_ca_id)
        if point and not criterion.excluded and criterion.finding in _FAILED:
            point.criteria.append(criterion)
    loose = []
    for risk in content.risks.compliance:
        criterion = criteria.get(risk.source.ket_qua_tieu_chi_id or "")
        if criterion is None:
            loose.append(risk)
            continue
        key = criterion.yeu_cau_ca_id
        point = points.setdefault(key, Point(requirements.get(key)))
        if criterion not in point.criteria:
            point.criteria.append(criterion)
        if _rank(risk.severity) < _rank(point.severity):
            point.severity = risk.severity
    # Most serious first; points of one level keep their order (attention.ts sorts the same way).
    return sorted(points.values(), key=lambda p: _rank(p.severity)), loose


_SEVERITIES = ("CRITICAL", "HIGH", "MEDIUM", "LOW")


def _rank(severity: str | None) -> int:
    return _SEVERITIES.index(severity) if severity in _SEVERITIES else len(_SEVERITIES)


def summary_document(
    report: FinalReport,
    stamp: dict[str, Any] | None = None,
    names: ReportNames | None = None,
    cover: Cover | None = None,
) -> Document:
    return _Summary(report, names or ReportNames(), cover or Cover()).build(stamp)


class _Summary:
    def __init__(self, report: FinalReport, names: ReportNames, cover: Cover):
        self.report, self.names, self.cover = report, names, cover
        self.content = content = reviewed_content(report.report_json)
        self.views = build_presentation(content)
        self.edits = _Edits(edits_of(content))
        self.applicable = {r.yeu_cau_ca_id: r for r in content.applicable_legal_scope}
        self.citations = {c.vien_dan_id: c for c in content.citation_validation.citations}
        self.results = content.compliance.requirement_results
        self.points, self.loose = attention_points(content)
        self.total = len(self.points) + len(self.loose) + len(content.risks.citation)
        self.shown = Counter(requirement_display_status(r) for r in self.results)
        self.doc = Document()

    def build(self, stamp: dict[str, Any] | None) -> Document:
        doc = self.doc
        doc.heading("Báo cáo rà soát hợp đồng (bản rút gọn)")
        add_banners(doc, self.report)
        if self.cover.document_name:
            doc.fact("Hợp đồng", self.cover.document_name)
        doc.fact("Ngày đánh giá", vi_date(self.content.case.assessment_context.ngay_danh_gia))
        self._conclusion()
        if self.cover.lawyer_note:
            doc.heading("Ý kiến của luật sư", 2)
            doc.paragraph(self.cover.lawyer_note)
        self._points()
        self._citations()
        if self.shown["INSUFFICIENT"]:
            self._inconclusive()
        if self.edits.rows:
            doc.heading("Nội dung khác luật sư đã chỉnh sửa", 2)
            doc.table(["Nội dung", "Sau chỉnh sửa"], self._other_edits())
        doc.heading("Thông tin đọc được từ hợp đồng", 2)
        doc.table(["Thông tin", "Nội dung"], _facts(self.content))
        self._notes()
        if stamp:
            doc.heading("Dấu xác thực", 2)
            doc.table(
                ["Mục", "Giá trị"],
                [
                    [title, stamp_value(stamp, key)]
                    for title, key in STAMP_ROWS
                    if key in _STAMP_KEYS and stamp.get(key)
                ],
            )
        return doc

    def _conclusion(self) -> None:
        # The same words and numbers as the web (attention.ts): how many rules have an answer is
        # part of the conclusion, because "no problem found" means little when few were answered.
        ok = self.shown["COMPLIANT"]
        pointed = {id(p.requirement) for p in self.points}
        insufficient = sum(
            requirement_display_status(r) == "INSUFFICIENT" and id(r) not in pointed
            for r in self.results
        )
        concluded = ok + len(self.points)
        ratio = f"{concluded} trong {concluded + insufficient} quy định"
        broken = wording.ai_broken(self.content.compliance.criterion_results)
        if not self.results:
            headline, text = (
                "Chưa có kết quả kiểm tra",
                "Lần phân tích này chưa tạo được kết quả.",
            )
        elif self.total:
            headline, text = (
                f"Hợp đồng có {self.total} điểm cần xem lại",
                (
                    "AI bị lỗi trong lần chạy này nên có thể còn điểm khác chưa phát hiện. "
                    if broken
                    else f"Mới kết luận được {ratio}, nên có thể còn điểm khác. "
                    if insufficient
                    else ""
                )
                + "Sửa trong hợp đồng (đã ký thì sửa bằng phụ lục), rồi tải bản mới lên để kiểm "
                "tra lại.",
            )
        elif not ok and wording.ai_unused(self.content.compliance.criterion_results):
            headline, text = (
                "AI chưa đọc điều khoản của hợp đồng này",
                "Lần phân tích này chưa có kết luận nào. Hãy phân tích lại; nếu vẫn vậy, liên hệ "
                "văn phòng.",
            )
        elif broken:
            headline, text = (
                "Phân tích chưa hoàn tất",
                "Không kết nối được dịch vụ AI nên hợp đồng chưa được đọc. Đừng dùng kết quả này; "
                "hãy phân tích lại khi hệ thống hoạt động.",
            )
        elif ok > insufficient > 0:
            headline, text = (
                "Chưa thấy vấn đề trong phần đã kiểm tra",
                f"Đã kết luận được {ratio} và đều đạt. Phần còn lại cần xem thêm.",
            )
        elif insufficient:
            headline, text = (
                "Chưa đủ cơ sở để kết luận",
                f"Mới kết luận được {ratio} và đều đạt. Điều này chưa có nghĩa là hợp đồng an toàn."
                if ok
                else f"Chưa kết luận được quy định nào trong {insufficient} quy định. Điều này "
                "không có nghĩa là hợp đồng an toàn.",
            )
        elif ok:
            headline, text = (
                "Chưa phát hiện vấn đề nào",
                f"Hợp đồng đạt cả {ok} quy định đã kiểm tra.",
            )
        else:
            headline, text = (
                "Không có quy định nào cần kết luận",
                "Các quy định được xét đều không áp dụng cho hợp đồng này trong phạm vi đã chọn.",
            )
        if self.results and not broken and wording.scan_incomplete(self.content):
            text = f"{text} {wording.SCAN_INCOMPLETE}"
        self.doc.heading(headline, 2)
        self.doc.paragraph(text)
        if self.results:
            self.doc.table(
                ["Cần xem lại", "Đạt", "Chưa kết luận được"],
                [[str(self.total), str(ok), str(insufficient)]],
            )
        if self.edits.total:
            self.doc.paragraph(
                f"Luật sư đã chỉnh sửa {self.edits.total} nội dung. Kết quả trong bản này là kết "
                "quả sau chỉnh sửa."
            )

    def _points(self) -> None:
        doc = self.doc
        if self.points or self.loose:
            doc.heading("Nội dung chưa đáp ứng quy định pháp luật", 2)
        risks_of: dict[str, list[Any]] = {}
        for risk in (*self.content.risks.compliance, *self.content.risks.verification):
            risks_of.setdefault(risk.source.ket_qua_tieu_chi_id or "", []).append(risk)
        for number, point in enumerate(self.points, 1):
            title = self._title_of(point)
            # Content the contract leaves out is named as missing, not as a breach.
            bad = any(c.finding == "VIOLATED" for c in point.criteria) or (
                not point.criteria
                and point.requirement
                and point.requirement.status == "NON_COMPLIANT"
            )
            doc.heading(f"{number}. {title}", 3)
            doc.fact("Nhận định", "Có dấu hiệu trái quy định" if bad else "Thiếu nội dung")
            if point.severity:
                doc.fact("Ưu tiên xử lý", wording.label("severity", point.severity))
            if point.requirement:
                self._lawyer_line("ket_qua_tuan_thu", point.requirement.tuan_thu_id)
            if not point.criteria:
                doc.paragraph(
                    "Quy định này chưa được đáp ứng đầy đủ nhưng chưa xác định được đoạn hợp "
                    "đồng cụ thể; cần luật sư xem lại."
                )
            said: set[str] = set()  # checks of one requirement often share a risk and a law
            shown = distinct_quotes(
                [quotes(c.evidence, about=self._note(c), limit=2) for c in point.criteria]
            )
            for criterion, rows in zip(point.criteria, shown, strict=True):
                self._criterion(
                    criterion, title, risks_of.get(criterion.ket_qua_id, []), said, rows
                )
        for number, risk in enumerate(self.loose, len(self.points) + 1):
            doc.heading(f"{number}. {wording.risk_title(risk)}", 3)
            if note := wording.first_note(risk.giai_thich):
                doc.paragraph(note)
            self._lawyer_line("ket_qua_rui_ro", risk.ket_qua_rui_ro_id)
            self._actions([risk])

    def _note(self, criterion: Any) -> str | None:
        """What the contract says on this check, in the reader's words."""
        view = self.views.criteria.get(criterion.ket_qua_id)
        return wording.reader_note((view.explanation if view else None) or criterion.giai_thich)

    def _criterion(
        self,
        criterion: Any,
        title: str,
        risks: list[Any],
        said: set[str],
        shown: list[tuple[str, str]],
    ) -> None:
        doc = self.doc

        def once(name: str, text: str) -> None:
            if text not in said:
                said.add(text)
                doc.fact(name, text)

        asks = _criterion_text(criterion)
        if asks and asks.strip() != title.strip():  # often the requirement has its check's name
            doc.fact("Quy định yêu cầu", wording.reader_words(asks))
        written = self.edits.all.get(("ket_qua_tieu_chi", criterion.ket_qua_id), {})
        missing = "Hợp đồng thiếu nội dung mà quy định yêu cầu."
        status = f"{wording.criterion_status(criterion)}."
        note = self._note(criterion)
        doc.fact(
            "Trong hợp đồng",
            written.get("giai_thich")
            or note
            or (missing if criterion.finding == "MISSING" else status),
        )
        for quote, caption in shown:
            doc.quote(quote, caption)
        # The lawyer's own words replace the AI's, so its proposal goes with them.
        fix = None
        if criterion.finding == "VIOLATED" and not written.get("giai_thich"):
            fix = wording.reader_fix(criterion.giai_thich)
        if fix:
            doc.fact("Gợi ý sửa", fix)
        self._lawyer_line("ket_qua_tieu_chi", criterion.ket_qua_id)
        found = [r for r in risks if r.risk_type != "VERIFICATION"]
        if why := next(filter(None, map(wording.risk_consequence, found)), None):
            once("Rủi ro có thể gặp", why)
        for risk in found:
            self._lawyer_line("ket_qua_rui_ro", risk.ket_qua_rui_ro_id)
        if criterion.legal_basis_ids:
            once("Căn cứ", "; ".join(self.names.laws(criterion.legal_basis_ids)))
        # A fix written for this clause says more than the catalogue's general advice.
        self._actions(found or risks, written_only=bool(fix))

    def _citations(self) -> None:
        """Laws the contract names itself, apart from the applicable law (BRD 8.8, AC-11)."""
        findings = self.content.citation_validation.findings
        if not findings:
            return
        self.doc.heading("Văn bản pháp luật hợp đồng viện dẫn", 2)
        counts = Counter(f.status for f in findings)
        words = {
            "INVALID": "không hợp lệ",
            "STALE": "đã hết hiệu lực hoặc bị thay thế",
            "UNKNOWN": "chưa xác minh được (chưa phải là sai)",
            "VALID": "hợp lệ",
        }
        found = ", ".join(f"{counts[code]} {text}" for code, text in words.items() if counts[code])
        self.doc.paragraph(f"Đã kiểm tra {len(findings)} viện dẫn: {found}.")
        by_finding: dict[str, list[Any]] = {}
        for risk in self.content.risks.citation:
            by_finding.setdefault(risk.source.citation_finding_id or "", []).append(risk)
        rows = []
        for finding in findings:
            risks = by_finding.get(finding.finding_id, [])
            if finding.status not in ("INVALID", "STALE") and not risks:
                continue
            citation = self.citations.get(finding.vien_dan_id)
            parts = [label("citation", finding.status), label("reasonCode", finding.reason_code)]
            if edited := self.edits.take("phat_hien_vien_dan", finding.finding_id):
                parts.append("Luật sư chỉnh sửa: " + _values("phat_hien_vien_dan", edited))
            rows.append(
                [
                    citation.raw_text if citation else "Viện dẫn trong hợp đồng",
                    ". ".join(parts),
                    " ".join(self._actions_for(risks)) or "Đối chiếu với văn bản đang có hiệu lực.",
                ]
            )
        if rows:
            self.doc.table(["Viện dẫn", "Tình trạng", "Nên làm"], rows)

    def _inconclusive(self) -> None:
        """Why the rest has no conclusion, by who can do something about it."""
        doc = self.doc
        by_requirement: dict[str, list[Any]] = {}
        for criterion in self.content.compliance.criterion_results:
            by_requirement.setdefault(criterion.yeu_cau_ca_id, []).append(criterion)
        pointed = {p.requirement.yeu_cau_ca_id for p in self.points if p.requirement}
        who: Counter = Counter()
        missing: Counter = Counter()
        for result in self.results:
            if requirement_display_status(result) != "INSUFFICIENT":
                continue
            key = result.yeu_cau_ca_id
            if key in pointed:
                continue  # already listed as a point to look at
            owner, fields = wording.who_can_settle(
                self.applicable.get(key), by_requirement.get(key, [])
            )
            who[owner] += 1
            missing.update(fields)
        if not who:
            return
        doc.heading(f"{who.total()} quy định chưa kết luận được", 2)
        doc.paragraph("Đây không phải là vi phạm. Hệ thống chỉ kết luận khi có đủ thông tin.")
        if n := who[wording.CONTRACT]:
            lacking = "; ".join(wording.open_question(name) for name, _ in missing.most_common(5))
            why = (
                f"Hợp đồng chưa ghi rõ: {lacking}. Nên làm rõ trong hợp đồng hoặc phụ lục."
                if lacking
                else "Chưa tìm thấy điều khoản hoặc thông tin liên quan trong hợp đồng."
            )
            doc.paragraph(f"• {n} quy định cần thêm thông tin từ hợp đồng. {why}")
        if n := who[wording.REVIEWER]:
            doc.paragraph(f"• {n} quy định cần luật sư xác minh trước khi kết luận.")
        if n := who[wording.SYSTEM]:
            doc.paragraph(
                f"• {n} quy định hệ thống hiện chưa tự đánh giá được. Đây là giới hạn của hệ "
                "thống, không phải do hợp đồng."
            )

    def _notes(self) -> None:
        self.doc.heading("Lưu ý", 2)
        self.doc.paragraph(
            "Hệ thống là công cụ hỗ trợ rà soát, không thay thế ý kiến của luật sư hoặc quyết "
            "định của cơ quan có thẩm quyền."
        )
        if self.shown["OUTSIDE_REVIEW_SCOPE"]:
            self.doc.paragraph(
                "Hệ thống chỉ kiểm tra nội dung các điều khoản, chưa kiểm tra việc thực hiện hợp "
                "đồng (ký kết, thu tiền, bàn giao)."
            )
        self.doc.paragraph("Bản này chỉ nêu phần chính, không liệt kê từng quy định đã kiểm tra.")

    def _title_of(self, point: Point) -> str:
        first = point.criteria[0] if point.criteria else None
        requirement = point.requirement
        row = self.applicable.get((requirement or first).yeu_cau_ca_id)
        return (
            (self.names.requirements.get(row.requirement_id) if row else None)
            or (
                snapshot_text(
                    requirement.requirement_snapshot_json, "version", "requirement_version"
                )
                if requirement
                else None
            )
            or (_criterion_text(first) if first else None)
            or "Quy định chưa có tên"
        )

    def _lawyer_line(self, kind: str, target_id: str) -> None:
        if values := self.edits.take(kind, target_id):
            self.doc.fact("Luật sư chỉnh sửa", _values(kind, values))

    def _actions(self, risks: list[Any], written_only: bool = False) -> None:
        for action in self._actions_for(risks, written_only):
            self.doc.fact("Nên làm", action)

    def _actions_for(self, risks: list[Any], written_only: bool = False) -> list[str]:
        ids = {r.ket_qua_rui_ro_id for r in risks}
        found = []
        for item in self.content.recommendations:
            if item.ket_qua_rui_ro_id not in ids:
                continue
            edited = self.edits.take("khuyen_nghi_danh_gia", item.khuyen_nghi_ca_id)
            if edited.get("noi_dung"):
                found.append(f"{edited['noi_dung']} (luật sư chỉnh sửa)")
                continue
            if written_only:
                continue
            text = self.views.recommendations[item.khuyen_nghi_ca_id].text
            found.append(wording.recommended_action(item.loai_hanh_dong, text))
        return list(dict.fromkeys(found))

    def _other_edits(self) -> list[list[str]]:
        """Edits on results this file does not list, each with the name of what was changed."""
        content = self.content
        risks = {
            r.ket_qua_rui_ro_id: r
            for r in (
                *content.risks.compliance,
                *content.risks.citation,
                *content.risks.verification,
            )
        }
        names: dict[str, Callable[[], str | None]] = {}
        for r in self.results:
            names[r.tuan_thu_id] = lambda r=r: self._title_of(Point(r))
        for c in content.compliance.criterion_results:
            names[c.ket_qua_id] = lambda c=c: _criterion_text(c)
        for f in content.citation_validation.findings:
            citation = self.citations.get(f.vien_dan_id)
            names[f.finding_id] = lambda citation=citation: citation and citation.raw_text
        for risk_id, risk in risks.items():
            names[risk_id] = lambda risk=risk: wording.risk_title(risk)
        for k in content.recommendations:
            risk = risks.get(k.ket_qua_rui_ro_id)
            names[k.khuyen_nghi_ca_id] = lambda risk=risk: risk and wording.risk_title(risk)
        return [
            [
                f"{wording.REVIEW_TARGETS.get(kind, (kind, {}))[0]}: "
                f"{names.get(target_id, lambda: None)() or target_id}",
                _values(kind, values),
            ]
            for (kind, target_id), values in self.edits.rows.items()
        ]


def _criterion_text(criterion: Any) -> str | None:
    return snapshot_text(criterion.tieu_chi_snapshot_json, "criterion")


def _values(kind: str, values: dict[str, Any]) -> str:
    return "; ".join(wording.review_value(kind, k, v) for k, v in values.items())


def sale_notice(profile: Any) -> str | None:
    """Which law applies rests on this date, so the report names the notice (web saleNotice)."""
    fact = next((f for f in profile.facts if f.ten_truong == SALE_ELIGIBILITY_FACT), None)
    if fact is None:
        return None
    if not isinstance(fact.gia_tri_chuan_json, bool):
        return "Chưa rõ, ngày của các văn bản trong hợp đồng không khớp nhau"
    return f"{'Đã' if fact.gia_tri_chuan_json else 'Chưa'}, theo {fact.gia_tri_raw}"


def _facts(content: Any) -> list[list[str]]:
    profile = content.contract_profile.profile.model_dump(mode="json")
    rows = [
        [_ROLES.get(s.vai_tro, s.vai_tro), s.ten_chu_the]
        for s in content.contract_profile.subjects
        if s.ten_chu_the
    ]
    for name, title in _FACTS:
        value = profile.get(name)
        if value is None and name == "ngay_ban_giao_du_kien":
            continue
        # The amount is written with its unit; the unit itself gives no row.
        [[_, text]] = wording.profile_rows({name: value, "don_vi_tien": profile.get("don_vi_tien")})
        rows.append([title, text if text != wording.NO_DATA else "Chưa đọc được"])
    if notice := sale_notice(content.contract_profile):
        rows.append([wording.field_label(SALE_ELIGIBILITY_FACT), notice])
    for name, fact in (content.case.assessment_context.verified_transitions or {}).items():
        if name == SALE_ELIGIBILITY_FACT and notice:
            continue
        verdict = "Đã đủ điều kiện" if fact.value else "Chưa đủ điều kiện"
        rows.append([wording.field_label(name), f"{verdict} (luật sư xác minh: {fact.basis_note})"])
    # What the uploader declared, where the contract itself does not say.
    declared = content.case.assessment_context.declared_facts.model_dump(exclude_none=True)
    for name, value in declared.items():
        if profile.get(name) is None:
            [[title, text]] = wording.profile_rows({name: value})
            rows.append([title, f"{text} (người tải lên khai)"])
    return rows
