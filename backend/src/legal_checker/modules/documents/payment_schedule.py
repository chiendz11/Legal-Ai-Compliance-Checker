"""The payment schedule as the contract states it: instalments, shares and events.

Only a complete numbered schedule is read (Đợt 1..n, each with its own share, adding up to
about the whole price). Blank templates, statutory caps quoted in a note and single
references to an instalment give nothing. Whether a share is lawful is not decided here.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from legal_checker.modules.retrieval.fact_evidence import fold

PROGRESS, HANDOVER, CERTIFICATE = "PROGRESS", "HANDOVER", "CERTIFICATE"

_MARKER = re.compile(
    r"^[ \t]*(?:[-•+*][ \t]*)?(?:Đợt|Lần(?:[ \t]+thanh[ \t]+toán)?)[ \t]+(?:thứ[ \t]+)?"
    r"(?P<index>\d{1,2})(?!\d|[ \t]*[/,])",
    re.I | re.M,
)
_PERCENT = re.compile(
    r"(?<![\d.,])(?P<value>\d{1,3}(?:[.,]\d{1,3})?)[ \t]*%(?![ \t]*/[ \t]*(?:ngày|tháng|năm))"
)
# "không quá 30%" quotes a cap, it does not agree an instalment.
_CAP = re.compile(r"\b(?:khong|chua)\s+(?:duoc\s+)?(?:vuot\s+)?qua\b|\btoi\s+da\b|\bkhong\s+vuot\b")
_PARAGRAPH = re.compile(r"\n[ \t\r\f]*\n")
# A new clause or a page footer closes the last row.
_NEXT_CLAUSE = re.compile(
    r"^[ \t]*(?:[a-zđ]\)|\d{1,2}\.[ \t]|Điều[ \t]+\d|Tổng\b|Trường hợp\b|Ghi chú\b|_{5,})", re.M
)
_MAX_ROW = 600
_MAX_LEAD = 200

_HANDOVER_WORDS = re.compile(
    r"\bban\s+giao\b(?!\s+(?:ban\s+chinh\s+)?(?:giay\s+chung\s+nhan|gcn|so\s+(?:hong|do)|ho\s+so"
    r"|mat\s+bang|mong|tho\b|giay\s+to))"
)
_BEFORE_HANDOVER = re.compile(
    r"\btruoc\s+(?:(?:khi|ngay|thoi\s+diem|luc)\s+)?(?:(?:ben\s+(?:ban|mua)|nhan|ky|bien\s+ban"
    r"|du\s+kien|thong\s+bao)\s+){0,4}ban\s+giao\b"
)
_CERTIFICATE_WORDS = re.compile(
    r"\bgiay\s+chung\s+nhan\b|\bgcn\b|\bso\s+hong\b|\b(?:nhan|cap|giao)\s+so\s+do\b"
)
_NOT_YET_CERTIFICATE = re.compile(
    r"\b(?:truoc|chua|khong\s+phu\s+thuoc|khong\s+can)\b[^.;]{0,60}"
    r"(?:giay\s+chung\s+nhan|\bgcn\b|so\s+hong|so\s+do)"
)
_STATED_TOTAL = re.compile(
    r"Tổng\s+(?:số|cộng|các)[^.%\n]{0,80}?(?P<event>(?:khi\s+)?(?:trước|chưa)[^.%]{0,80}?)"
    r"(?:là|:|bằng)\s*(?P<value>\d{1,3}(?:[.,]\d{1,3})?)\s*%",
    re.I,
)


@dataclass(frozen=True)
class Instalment:
    index: int
    percent: Decimal
    stage: str | None
    chunk: object
    start: int
    end: int

    @property
    def quote(self) -> str:
        return self.chunk.noi_dung[self.start : self.end]


@dataclass(frozen=True)
class Cumulative:
    """What has fallen due by an event, with the rows that were added up."""

    percent: Decimal
    rows: tuple[Instalment, ...]
    stated: tuple[Decimal, object, int, int] | None = None

    @property
    def conflicts(self) -> bool:
        return self.stated is not None and self.stated[0] != self.percent


@dataclass(frozen=True)
class PaymentSchedule:
    instalments: tuple[Instalment, ...]
    before_handover: Cumulative | None
    before_certificate: Cumulative | None

    @property
    def total(self) -> Decimal:
        return sum((row.percent for row in self.instalments), Decimal(0))


def _percent(raw: str) -> Decimal | None:
    try:
        value = Decimal(raw.replace(",", "."))
    except InvalidOperation:
        return None
    return value if 0 < value <= 100 else None


def _stage(text: str) -> str | None:
    """The event an instalment waits for; None when the row names no event at all."""
    folded = fold(text)
    if _CERTIFICATE_WORDS.search(folded):
        return None if _NOT_YET_CERTIFICATE.search(folded) else CERTIFICATE
    if _HANDOVER_WORDS.search(folded):
        return PROGRESS if _BEFORE_HANDOVER.search(folded) else HANDOVER
    words = re.sub(
        r"\b(?:dot|lan|thu|thanh toan|tuong ung|dong|vnd|gia (?:tri )?(?:ban|hop dong)|can ho)\b"
        r"|[\d%.,:;()+-]",
        " ",
        folded,
    )
    return PROGRESS if len(words.split()) >= 2 else None


def _row_span(text: str, markers: list[re.Match], position: int) -> tuple[int, int]:
    """From the marker to the next row. In a table drawn with blank lines between rows the
    event of a row can start above its marker; that paragraph then belongs to this row."""
    marker = markers[position]
    start = marker.start() + len(marker.group()) - len(marker.group().lstrip())
    limit = markers[position + 1].start() if position + 1 < len(markers) else len(text)
    limit = min(limit, start + _MAX_ROW)
    previous = [m.end() for m in _PARAGRAPH.finditer(text, 0, marker.start())]
    following = _PARAGRAPH.search(text, marker.end())
    paragraph_end = following.start() if following else len(text)
    if previous and start - previous[-1] <= _MAX_LEAD and paragraph_end - start <= _MAX_ROW:
        lead = text[previous[-1] : start]
        alone = not any(
            previous[-1] <= m.start() < paragraph_end for m in markers if m is not marker
        )
        if alone and lead.strip() and _PERCENT.search(text, marker.end(), paragraph_end):
            return start - len(lead.lstrip()), paragraph_end
    if clause := _NEXT_CLAUSE.search(text, marker.end(), limit):
        limit = clause.start()
    return start, limit


def _rows(chunks: Sequence[object]) -> list[Instalment | None]:
    """Every numbered row in reading order; None marks a row whose share could not be read."""
    rows: list[Instalment | None] = []
    for chunk in chunks:
        text = chunk.noi_dung
        markers = list(_MARKER.finditer(text))
        for position, marker in enumerate(markers):
            start, end = _row_span(text, markers, position)
            match = _PERCENT.search(text, marker.end(), end)
            percent = _percent(match["value"]) if match else None
            if percent is None or _CAP.search(fold(text[start : match.start()])[-40:]):
                rows.append(None)
                continue
            end -= len(text[start:end]) - len(text[start:end].rstrip())
            rows.append(
                Instalment(
                    int(marker["index"]), percent, _stage(text[start:end]), chunk, start, end
                )
            )
    return rows


def _complete_runs(rows: list[Instalment | None]) -> list[tuple[Instalment, ...]]:
    runs, current = [], []
    for row in [*rows, None]:
        if row is not None and current and row.index == current[-1].index + 1:
            current.append(row)
            continue
        if len(current) >= 2:
            runs.append(tuple(current))
        current = [row] if row is not None and row.index == 1 else []
    return [r for r in runs if 95 <= sum((i.percent for i in r), Decimal(0)) <= 105]


def _stated_total(chunks: Sequence[object], certificate: bool):
    for chunk in chunks:
        for match in _STATED_TOTAL.finditer(chunk.noi_dung):
            event = fold(match["event"])
            named = _CERTIFICATE_WORDS if certificate else _HANDOVER_WORDS
            value = _percent(match["value"])
            if value is not None and named.search(event) and not _CAP.search(event):
                return value, chunk, match.start(), match.end()
    return None


def read_payment_schedule(chunks: Sequence[object]) -> PaymentSchedule | None:
    """The one schedule of the contract, or None when there is none or two that differ."""
    runs = _complete_runs(_rows(chunks))
    if not runs or len({tuple(i.percent for i in run) for run in runs}) != 1:
        return None
    rows = runs[0]
    handover = next((i for i, row in enumerate(rows) if row.stage == HANDOVER), None)
    certificate = next((i for i, row in enumerate(rows) if row.stage == CERTIFICATE), None)

    def until(stop: int, certificate_total: bool) -> Cumulative | None:
        # A row without a readable event could fall on either side of the line.
        if any(row.stage is None for row in rows[:stop]):
            return None
        return Cumulative(
            sum((row.percent for row in rows[:stop]), Decimal(0)),
            rows[:stop],
            _stated_total(chunks, certificate_total),
        )

    before_handover = until(handover, False) if handover else None
    if certificate:
        before_certificate = until(certificate, True)
    elif handover is not None and handover == len(rows) - 1:
        # Nothing is kept back: the last instalment falls due at handover.
        before_certificate = until(len(rows), True)
    else:
        before_certificate = None
    return PaymentSchedule(rows, before_handover, before_certificate)


def lawful_certificate_spans(chunks: Sequence[object]) -> tuple[tuple[str, int, int], ...]:
    """Where the contract keeps back 5% or more until the certificate, as ``(doan_id, from, to)``.

    Those rows agree with the 95% limit, so a quote of them never shows a breach by itself.
    """
    schedule = read_payment_schedule(chunks)
    before = schedule.before_certificate if schedule else None
    if before is None or before.conflicts or before.percent > 95:
        return ()
    spans = [(r.chunk.doan_id, r.start, r.end) for r in schedule.instalments[len(before.rows) :]]
    if before.stated:
        _, chunk, start, end = before.stated
        spans.append((chunk.doan_id, start, end))
    return tuple(spans)
