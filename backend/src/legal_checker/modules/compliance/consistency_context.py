"""General cross-clause consistency, fact-sheet, and referenced-schedule checks.

Operates strictly on contract structure, extracted C02 facts, and cross-references,
without criterion-ID hardcoding or dataset-specific literal rules.
"""

from __future__ import annotations

import re
from collections import OrderedDict
from decimal import Decimal, InvalidOperation
from typing import Any

from legal_checker.modules.retrieval.fact_evidence import fold

_PROVINCE_NAMES: tuple[str, ...] = (
    "ha noi",
    "ho chi minh",
    "hai phong",
    "da nang",
    "can tho",
    "khanh hoa",
    "nha trang",
    "vung tau",
    "ba ria",
    "binh duong",
    "dong nai",
    "quang ninh",
    "thua thien hue",
    "binh thuan",
    "lam dong",
    "da lat",
    "phu quoc",
    "kien giang",
    "long an",
    "tay ninh",
    "bac ninh",
    "hung yen",
    "hai duong",
    "thanh hoa",
    "nghe an",
    "ha tinh",
    "quang nam",
    "quang ngai",
    "binh dinh",
    "phu yen",
)
_PROVINCE_RE = re.compile(
    r"\b(" + "|".join(re.escape(p) for p in _PROVINCE_NAMES) + r")\b"
)
_LOCATION_CLAUSE_RE = re.compile(
    r"\b(?:du an|thua dat|vi tri|khu dat|mo ban|so xay dung|ban giao can ho|"
    r"tai san ban giao|co quan.*nha o|dia diem ban giao)\b"
)
_PARTY_RESIDENCE_ONLY_RE = re.compile(
    r"\b(?:tru so|thuong tru|dia chi lien he|toa an|trong tai|nhan vat gia lap)\b"
)
_COMPLETION_YEAR_RE = re.compile(
    r"(?:hoan thanh|du kien hoan thanh)\s+xay dung[^.\n]{0,45}?\b(?:nam\s+)?(20\d{2})\b"
)
_HANDOVER_DATE_YEAR_RE = re.compile(
    r"(?:ngay\s+ban\s+giao\s+(?:du\s+kien|can\s+ho)|ban\s+giao\s+du\s+kien)"
    r"[^.\n]{0,30}?(?:\d{1,2}[/.-]\d{1,2}[/.-](20\d{2})|(20\d{2})-\d{2}-\d{2})"
)
_GCN_INSTALLMENT_RE = re.compile(
    r"(?:\b5\s*%|\bdot\s+cuoi\b|khi\s+(?:duoc\s+)?cap\s+giay\s+chung\s+nhan)"
    r"[^.\n]{0,120}?(?:giay\s+chung\s+nhan|\bgcn\b)"
)
_FULL_PAY_BEFORE_GCN_RE = re.compile(
    r"(?:(?:100\s*%|toan\s+bo\s+gia\s+(?:ban|tri)|5\s*%\s*(?:con\s+lai|cuoi\s+cung))"
    r"[\s\S]{0,280}?(?:giay\s+chung\s+nhan|\bgcn\b)|"
    r"(?:giay\s+chung\s+nhan|\bgcn\b)[\s\S]{0,280}?"
    r"(?:100\s*%|toan\s+bo\s+gia\s+(?:ban|tri)|5\s*%\s*(?:con\s+lai|cuoi\s+cung)))"
)
_DOSSIER_RELEASE_RE = re.compile(
    r"(?:giao\s+ho\s+so|cung\s+cap\s+(?:ho\s+so|giay\s+to)|"
    r"tu\s+(?:nguyen\s+)?(?:di\s+lam|thuc\s+hien\s+thu\s+tuc|lam\s+thu\s+tuc)|"
    r"ho\s+so\s+de\s+nghi\s+cap|thu\s+tuc\s+de\s+nghi\s+cap|thu\s+tuc\s+cap)"
)
_ANNEX_REF_RE = re.compile(
    r"\b(ph[uụ]\s+l[uụ]c(?:\s+s[oố])?\s+(?:\d+|[ivxlc]+))"
    r"(?!\s+(?:c[uủ]a\s+|k[eè]m\s+theo\s+|ban\s+h[aà]nh\s+k[eè]m\s+theo\s+)?"
    r"(?:lu[aậ]t|b[oộ]\s+lu[aậ]t|ngh[iị]\s+[dđ][iị]nh|th[oô]ng\s+t[uư]|quy[eế]t\s+[dđ][iị]nh))",
    re.I,
)
_NAMED_SCHEDULE_RE = re.compile(
    r"\b(b[aả]n\s+m[oô]\s+t[aả]\s+v[aậ]t\s+li[eệ]u(?:\s+v[aà]\s+thi[eế]t\s+b[iị])?|"
    r"danh\s+m[uụ]c\s+v[aậ]t\s+li[eệ]u(?:\s+v[aà]\s+thi[eế]t\s+b[iị])?|"
    r"b[aả]n\s+v[eẽ]\s+m[aặ]t\s+b[aằ]ng|"
    r"s[oổ]\s+tay\s+c[uư]\s+d[aâ]n|"
    r"n[oộ]i\s+quy\s+qu[aả]n\s+l[yý]\s+s[uử]\s+d[uụ]ng)\b",
    re.I,
)
_PASSING_REF_PREFIX_RE = re.compile(
    r"(?:theo|t[aạ]i|quy\s+[dđ][iị]nh\s+(?:t[aạ]i|trong)|tu[aâ]n\s+th[uủ]|c[aă]n\s+c[uứ]|"
    r"[dđ][ií]nh\s+k[eè]m|k[eè]m\s+theo|thu[oộ]c)\s*$"
)
_ROMAN = {
    "i": 1,
    "ii": 2,
    "iii": 3,
    "iv": 4,
    "v": 5,
    "vi": 6,
    "vii": 7,
    "viii": 8,
    "ix": 9,
    "x": 10,
}
_BLANK_LINE_RE = re.compile(
    r"^\s*(?:[-•*+]\s*|\d+[.)]\s*)?[^:\n]{0,60}:\s*(?:[.…_\s-]{3,}|\[[^\]]*\])\s*$"
)
_PLACEHOLDER_TOKEN_RE = re.compile(r"\.{3,}|…+|\[[\s._•●-]*\]|\[chưa[^\]]*\]", re.I)
_TOC_DOT_LEADER_RE = re.compile(r"(?:\.{4,}|…{2,})\s*\d+\s*$")
_DRAFT_BOILERPLATE_BLANK_RE = re.compile(
    r"^\s*(?:[-•*+]\s*|\d+[.)]\s*)?"
    r"(?:đại\s+diện(?:\s+bên\s+(?:bán|mua|cho\s+thuê|thuê))?|"
    r"ký(?:,\s*|\s+và\s+)?ghi\s+rõ\s+họ(?:\s+và)?\s+tên|"
    r"họ\s+(?:và\s+)?tên|chức\s+vụ|số\s+(?:cmnd|cccd|hộ\s+chiếu|điện\s+thoại|tài\s+khoản)|"
    r"điện\s+thoại|fax|email|địa\s+chỉ(?:\s+liên\s+hệ|\s+thường\s+trú)?|"
    r"tài\s+khoản(?:\s+số)?|mở\s+tại\s+ngân\s+hàng|mã\s+số\s+thuế|"
    r"người\s+lập|xác\s+nhận(?:\s+của)?|ngày\s*[.…_\s]+\s*tháng\s*[.…_\s]+\s*năm)\b",
    re.I,
)
_PENALTY_CLAUSE_RE = re.compile(
    r"\b(?:phat\s+vi\s+pham|muc\s+phat|chiu\s+phat|phat\s+hop\s+dong|"
    r"don\s+phuong\s+cham\s+dut|phat\s+cham\s+dut)\b"
)
_PENALTY_EXCLUDE_RE = re.compile(
    r"\b(?:chenh\s+lech\s+dien\s+tich|kinh\s+phi\s+bao\s+tri)\b"
)
_PENALTY_PCT_RE = re.compile(
    r"(\d+(?:[.,]\d+)?)\s*%(?!\s*/\s*(?:ngay|thang|nam)\b)"
)
_MAP_SHEET_ID_RE = re.compile(
    r"\bto\s+ban\s+do(?:\s+so)?\s*[:\s]\s*([a-z0-9][a-z0-9./-]{0,24})\b"
)
_PARCEL_ID_RE = re.compile(
    r"\b(?:so\s+)?thua\s+dat(?:\s+so)?\s*[:\s]\s*([a-z0-9][a-z0-9./-]{0,24})\b"
)
_LOT_ID_RE = re.compile(
    r"\b(?:lo\s+dat|o\s+dat|lo)(?:\s+so)?\s*[:\s]\s*([a-z0-9][a-z0-9./-]{0,24})\b"
)
_LAND_ROLE_PREFIX_RE = re.compile(r"(?:dien\s+tich|vi\s+tri)\s*$")
_LAND_PARCEL_AREA_LINE_RE = re.compile(
    r"\b(?:dien\s+tich\s+(?:thua\s+dat|lo\s+dat|o\s+dat|khu\s+dat)|"
    r"(?:thua\s+dat|lo\s+dat|khu\s+dat)[^.\n]{0,40}?\bdien\s+tich)\b"
)
_LAND_AREA_EXCLUDE_RE = re.compile(
    r"\b(?:can\s+ho|thong\s+thuy|tim\s+tuong|san\s+xay\s+dung|dat\s+xay\s+dung|"
    r"su\s+dung\s+chung|trong\s+tong\s+so|thu\s+hoi)\b"
)
_AREA_M2_RE = re.compile(r"(\d{1,3}(?:\.\d{3})+|\d+(?:[.,]\d+)?)\s*(?:m2|m²|met\s+vuong)\b")
_DEEMED_HANDOVER_RE = re.compile(
    r"(?:mac\s+nhien|duoc\s+coi\s+la|xem\s+nhu|coi\s+nhu)[^.\n]{0,90}?"
    r"(?:da\s+nhan\s+ban\s+giao|dong\s+y\s+nhan\s+ban\s+giao)"
)
_INSTALLMENT_LINE_RE = re.compile(
    r"(?:^|\b)(?:dot|lan(?:\s+thanh\s+toan)?)\s*(?:thu\s*)?(\d{1,2})\b"
    r"[^%\n]{0,140}?(\d+(?:[.,]\d+)?)\s*%"
    r"(?!\s*/\s*(?:ngay|thang|nam)\b)"
)
_INSTALLMENT_EXCLUDE_RE = re.compile(
    r"\b(?:lai\s+suat|phat\s+vi\s+pham|chenh\s+lech\s+dien\s+tich|"
    r"kinh\s+phi\s+bao\s+tri|vat|thue\s+gtgt)\b"
)
_INSTALLMENT_HANDOVER_RE = re.compile(
    r"\b(?:nhan\s+ban\s+giao|thong\s+bao\s+ban\s+giao|khi\s+ban\s+giao|ngay\s+ban\s+giao)\b"
)
_INSTALLMENT_PRE_HANDOVER_RE = re.compile(r"\btruoc\s+(?:khi\s+)?(?:nhan\s+)?ban\s+giao\b")
_INSTALLMENT_GCN_RE = re.compile(
    r"\b(?:giay\s+chung\s+nhan|gcn|so\s+hong|cap\s+giay\s+chung\s+nhan)\b"
)
_ANNEX_PREVAILS_RE = re.compile(
    r"(?:mau\s+thuan|khac\s+biet|khong\s+thong\s+nhat|khac\s+nhau)[^.\n]{0,110}?"
    r"(?:phu\s+luc|dieu\s+kien\s+rieng|dieu\s+khoan\s+rieng)[^.\n]{0,65}?"
    r"(?:uu\s+tien|gia\s+tri\s+cao\s+hon|duoc\s+ap\s+dung)"
    r"|(?:phu\s+luc|dieu\s+kien\s+rieng|dieu\s+khoan\s+rieng)[^.\n]{0,75}?"
    r"(?:uu\s+tien\s+ap\s+dung|co\s+gia\s+tri\s+uu\s+tien|co\s+gia\s+tri\s+cao\s+hon)"
    r"[^.\n]{0,75}?(?:hop\s+dong|dieu\s+kien\s+chung|than\s+hop\s+dong)"
)
_MAIN_CONTRACT_PREVAILS_RE = re.compile(
    r"(?:mau\s+thuan|khac\s+biet|khong\s+thong\s+nhat|khac\s+nhau)[^.\n]{0,110}?"
    r"(?:hop\s+dong\s+nay|than\s+hop\s+dong|noi\s+dung\s+hop\s+dong)[^.\n]{0,65}?"
    r"(?:uu\s+tien|gia\s+tri\s+cao\s+hon|duoc\s+ap\s+dung)"
    r"|(?:hop\s+dong\s+nay|than\s+hop\s+dong|noi\s+dung\s+hop\s+dong)[^.\n]{0,75}?"
    r"(?:uu\s+tien\s+ap\s+dung|co\s+gia\s+tri\s+uu\s+tien|co\s+gia\s+tri\s+cao\s+hon)"
    r"[^.\n]{0,75}?(?:phu\s+luc|tai\s+lieu\s+dinh\s+kem)"
)


def _norm_annex(label: str) -> str:
    folded = fold(label)
    m = re.match(r"phu luc(?:\s+so)?\s+(\d+|[ivxlc]+)$", folded)
    if not m:
        return folded
    token = m.group(1)
    if token.isdigit():
        return f"phu luc {int(token)}"
    if token in _ROMAN:
        return f"phu luc {_ROMAN[token]}"
    return folded


def _excerpt(chunk, quote: str | None = None) -> dict[str, Any]:
    text = (quote or chunk.noi_dung).strip()
    if len(text) > 220:
        text = text[:217] + "..."
    return {"doan_id": chunk.doan_id, "page_start": chunk.page_start, "quote": text}


def _strip_placeholders(text: str) -> str:
    cleaned = _PLACEHOLDER_TOKEN_RE.sub(" ", text)
    return re.sub(r"\W+", " ", cleaned).strip()


_DOC_INDEX_CACHE: OrderedDict[tuple[Any, ...], dict[str, Any]] = OrderedDict()
_DOC_INDEX_CACHE_MAX = 8


def _build_doc_index(chunks: list[Any], fact_sheet: dict[str, Any]) -> dict[str, Any]:
    """Compute document-wide consistency artifacts once per contract instead of per criterion."""
    handover_hint = str(fact_sheet.get("ngay_ban_giao_du_kien") or "")
    key = (
        tuple((c.doan_id, hash(c.noi_dung), getattr(c, "section_path", None)) for c in chunks),
        handover_hint,
    )
    cached = _DOC_INDEX_CACHE.get(key)
    if cached is not None:
        _DOC_INDEX_CACHE.move_to_end(key)
        return cached

    annex_chunks: dict[str, list[Any]] = {}
    folded_chunks: list[tuple[Any, str, str, list[str], list[str]]] = []
    for ch in chunks:
        sec_raw = getattr(ch, "section_path", None) or ""
        sec_folded = fold(sec_raw)
        for m in re.finditer(r"\bphu luc(?:\s+so)?\s+(\d+|[ivxlc]+)\b", sec_folded):
            annex_chunks.setdefault(_norm_annex(m.group(0)), []).append(ch)
        raw_lines = ch.noi_dung.splitlines() if ch.noi_dung else []
        first_line = fold(raw_lines[0]) if raw_lines else ""
        if m := re.match(r"^(phu luc(?:\s+so)?\s+(?:\d+|[ivxlc]+))\b", first_line):
            annex_chunks.setdefault(_norm_annex(m.group(1)), []).append(ch)
        non_empty = [ln for ln in raw_lines if ln.strip()]
        folded_chunks.append(
            (ch, fold(ch.noi_dung), sec_folded, non_empty, [fold(ln) for ln in raw_lines[:3]])
        )
    for a_key, rows in annex_chunks.items():
        seen: set[str] = set()
        annex_chunks[a_key] = [r for r in rows if not (r.doan_id in seen or seen.add(r.doan_id))]

    top_sections = list(
        dict.fromkeys(
            part
            for ch in chunks
            for sp in [getattr(ch, "section_path", None) or ""]
            if sp
            for part in [re.split(r"\s*(?:>|/)\s*", sp)[0].strip()]
            if part and part.casefold() != "hợp đồng"
        )
    )[:25]

    signals, _ = _cross_clause_signals(chunks, fact_sheet)
    precedence_signal = _extract_precedence_signal(chunks)

    doc_idx = {
        "annex_chunks": annex_chunks,
        "folded_chunks": folded_chunks,
        "annex_status": {},
        "schedule_status": {},
        "top_sections": top_sections,
        "signals": signals,
        "precedence_signal": precedence_signal,
    }
    _DOC_INDEX_CACHE[key] = doc_idx
    while len(_DOC_INDEX_CACHE) > _DOC_INDEX_CACHE_MAX:
        _DOC_INDEX_CACHE.popitem(last=False)
    return doc_idx


def _detect_unattached_references(
    selected: dict[str, Any],
    all_chunks: list[Any],
    *,
    doc_index: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    if doc_index is None:
        doc_index = _build_doc_index(all_chunks, {})
    annex_chunks = doc_index["annex_chunks"]
    folded_chunks = doc_index["folded_chunks"]
    annex_status: dict[str, str | None] = doc_index["annex_status"]
    schedule_status: dict[str, str | None] = doc_index["schedule_status"]

    issues: list[dict[str, Any]] = []
    seen_targets: set[str] = set()
    for chunk in selected.values():
        text = chunk.noi_dung
        for match in _ANNEX_REF_RE.finditer(text):
            key = _norm_annex(match.group(1))
            if key in seen_targets:
                continue
            seen_targets.add(key)
            if key not in annex_status:
                matched = annex_chunks.get(key, [])
                if not matched:
                    annex_status[key] = "MISSING_IN_DOCUMENT"
                else:
                    lines = [ln for c in matched for ln in c.noi_dung.splitlines() if ln.strip()]
                    body_lines = [ln for ln in lines if not _norm_annex(ln).startswith(key)]
                    substantive = _strip_placeholders(" ".join(body_lines))
                    blank_lines = sum(1 for ln in body_lines if _BLANK_LINE_RE.match(ln))
                    if len(substantive) < 25 or (
                        blank_lines >= 2 and blank_lines >= len(body_lines) / 2
                    ):
                        annex_status[key] = "BLANK_OR_UNFILLED"
                    else:
                        annex_status[key] = None
            if annex_status[key] is not None:
                issues.append({"reference": match.group(1), "status": annex_status[key]})
        for match in _NAMED_SCHEDULE_RE.finditer(text):
            key = fold(match.group(1))
            if key in seen_targets:
                continue
            seen_targets.add(key)
            if key not in schedule_status:
                has_heading = any(
                    key in sec_folded
                    or any(
                        fln.startswith(key) and len(_strip_placeholders(raw_ln)) > len(key)
                        for fln, raw_ln in zip(
                            top3_folded, c.noi_dung.splitlines()[:3], strict=False
                        )
                    )
                    for c, _, sec_folded, _, top3_folded in folded_chunks
                )
                substantive_defs = 0
                blank_defs = 0
                for c, folded_c, _, lines, _ in folded_chunks:
                    pos = folded_c.find(key)
                    if pos < 0:
                        continue
                    prefix = folded_c[max(0, pos - 35) : pos]
                    if not _PASSING_REF_PREFIX_RE.search(prefix):
                        if len(_strip_placeholders(c.noi_dung)) >= len(key) + 45:
                            substantive_defs += 1
                        if sum(1 for ln in lines if _BLANK_LINE_RE.match(ln)) >= 2:
                            blank_defs += 1
                if not has_heading and substantive_defs == 0:
                    schedule_status[key] = "UNATTACHED_IN_DOCUMENT"
                elif blank_defs > 0 and substantive_defs == 0:
                    schedule_status[key] = "BLANK_OR_UNFILLED"
                else:
                    schedule_status[key] = None
            if schedule_status[key] is not None:
                issues.append({"reference": match.group(1), "status": schedule_status[key]})
    return issues


def _cross_clause_signals(
    all_chunks: list[Any], fact_sheet: dict[str, Any]
) -> tuple[list[dict[str, Any]], list[str]]:
    signals: list[dict[str, Any]] = []
    extra_ids: list[str] = []

    # 1. Timeline consistency: construction completion year vs expected handover year.
    completion_hits: list[tuple[int, Any, str]] = []
    handover_hits: list[tuple[int, Any, str]] = []
    for ch in all_chunks:
        for line in ch.noi_dung.splitlines():
            folded = fold(line)
            if m := _COMPLETION_YEAR_RE.search(folded):
                completion_hits.append((int(m.group(1)), ch, line))
            if m := _HANDOVER_DATE_YEAR_RE.search(folded):
                yr = int(m.group(1) or m.group(2))
                handover_hits.append((yr, ch, line))
    if not handover_hits and isinstance(fact_sheet.get("ngay_ban_giao_du_kien"), str):
        if m := re.match(r"(20\d{2})-", fact_sheet["ngay_ban_giao_du_kien"]):
            handover_hits.append((int(m.group(1)), None, fact_sheet["ngay_ban_giao_du_kien"]))
    if completion_hits and handover_hits:
        max_comp = max(completion_hits, key=lambda x: x[0])
        min_hand = min(handover_hits, key=lambda x: x[0])
        if max_comp[0] > min_hand[0]:
            excerpts = [_excerpt(max_comp[1], max_comp[2])]
            extra_ids.append(max_comp[1].doan_id)
            if min_hand[1] is not None:
                excerpts.append(_excerpt(min_hand[1], min_hand[2]))
                extra_ids.append(min_hand[1].doan_id)
            signals.append(
                {
                    "type": "TIMELINE_CONFLICT",
                    "detail": (
                        f"Năm hoàn thành xây dựng ({max_comp[0]}) muộn hơn "
                        f"năm bàn giao dự kiến ({min_hand[0]})."
                    ),
                    "excerpts": excerpts,
                }
            )

    # 2. Jurisdiction / project-location consistency across clauses.
    by_province: dict[str, tuple[Any, str]] = {}
    for ch in all_chunks:
        for line in ch.noi_dung.splitlines():
            folded = fold(line)
            if not _LOCATION_CLAUSE_RE.search(folded):
                continue
            if (
                _PARTY_RESIDENCE_ONLY_RE.search(folded)
                and "thua dat" not in folded
                and "du an" not in folded
            ):
                continue
            for m in _PROVINCE_RE.finditer(folded):
                prov = "khanh hoa" if m.group(1) == "nha trang" else m.group(1)
                by_province.setdefault(prov, (ch, line))
    if len(by_province) >= 2:
        chosen = list(by_province.items())[:3]
        signals.append(
            {
                "type": "LOCATION_OR_JURISDICTION_CONFLICT",
                "detail": (
                    "Nhiều địa bàn/tỉnh thành khác nhau được nêu cho dự án/thửa đất/"
                    f"bàn giao hoặc mở bán: {', '.join(p for p, _ in chosen)}."
                ),
                "excerpts": [_excerpt(ch, ln) for _, (ch, ln) in chosen],
            }
        )
        extra_ids.extend(ch.doan_id for _, (ch, _) in chosen)

    # 3. Final 5% GCN installment vs 100% payment before releasing GCN dossier.
    installment_hit = None
    prepay_gcn_hit = None
    for ch in all_chunks:
        folded = fold(ch.noi_dung)
        if installment_hit is None and _GCN_INSTALLMENT_RE.search(folded):
            installment_hit = ch
        if (
            prepay_gcn_hit is None
            and _FULL_PAY_BEFORE_GCN_RE.search(folded)
            and _DOSSIER_RELEASE_RE.search(folded)
        ):
            prepay_gcn_hit = ch
    if installment_hit is not None and prepay_gcn_hit is not None:
        signals.append(
            {
                "type": "PAYMENT_GCN_CONFLICT",
                "detail": (
                    "Lịch thanh toán giữ lại đợt cuối (5%) tới khi cấp GCN mâu thuẫn với "
                    "điều khoản yêu cầu thanh toán đủ 100% / 5% cuối trước khi cấp GCN "
                    "(khi giao hồ sơ hoặc khi Bên Mua tự làm / bị coi là tự nguyện làm GCN)."
                ),
                "excerpts": [_excerpt(installment_hit), _excerpt(prepay_gcn_hit)],
            }
        )
        extra_ids.extend([installment_hit.doan_id, prepay_gcn_hit.doan_id])
    elif prepay_gcn_hit is not None:
        signals.append(
            {
                "type": "PRE_GCN_FULL_PAYMENT_CONDITION",
                "detail": (
                    "Hợp đồng có điều khoản yêu cầu thanh toán đủ 100% / 5% cuối ngay khi "
                    "giao hồ sơ làm GCN hoặc khi Bên Mua tự làm (hay bị coi là tự nguyện "
                    "làm) GCN — tức buộc trả vượt 95% trước khi được cấp GCN."
                ),
                "excerpts": [_excerpt(prepay_gcn_hit)],
            }
        )
        extra_ids.append(prepay_gcn_hit.doan_id)

    # 4. Conflicting breach/termination penalty percentage rates across distinct clauses.
    penalty_rates: dict[Decimal, tuple[Any, str]] = {}
    for ch in all_chunks:
        for line in ch.noi_dung.splitlines():
            folded = fold(line)
            if not _PENALTY_CLAUSE_RE.search(folded) or _PENALTY_EXCLUDE_RE.search(folded):
                continue
            for m in _PENALTY_PCT_RE.finditer(folded):
                try:
                    rate = Decimal(m.group(1).replace(",", "."))
                except InvalidOperation:
                    continue
                if Decimal("0") < rate <= Decimal("100"):
                    penalty_rates.setdefault(rate, (ch, line))
    if (
        len(penalty_rates) >= 2
        and len({ch.doan_id for ch, _ in penalty_rates.values()}) >= 2
    ):
        chosen_penalties = sorted(penalty_rates.items(), key=lambda x: x[0])[:3]
        signals.append(
            {
                "type": "PENALTY_RATE_CONFLICT",
                "detail": (
                    "Các điều khoản khác nhau trong hợp đồng nêu nhiều mức phạt vi phạm / "
                    f"chấm dứt khác nhau: {', '.join(f'{r}%' for r, _ in chosen_penalties)}."
                ),
                "excerpts": [_excerpt(ch, ln) for _, (ch, ln) in chosen_penalties],
            }
        )
        extra_ids.extend(ch.doan_id for _, (ch, _) in chosen_penalties)

    # 5. Conflicting land parcel identifiers, map sheets, or parcel land areas across clauses.
    map_sheets: dict[str, tuple[Any, str]] = {}
    parcels: dict[str, tuple[Any, str]] = {}
    lots: dict[str, tuple[Any, str]] = {}
    land_areas: list[tuple[Decimal, Any, str]] = []
    for ch in all_chunks:
        for line in ch.noi_dung.splitlines():
            folded = fold(line)
            for bucket, pattern, require_alpha in (
                (map_sheets, _MAP_SHEET_ID_RE, False),
                (parcels, _PARCEL_ID_RE, False),
                (lots, _LOT_ID_RE, True),
            ):
                for m in pattern.finditer(folded):
                    prefix = folded[max(0, m.start() - 18) : m.start()]
                    if _LAND_ROLE_PREFIX_RE.search(prefix):
                        continue
                    tok = m.group(1).strip(".;,:")
                    if any(c.isdigit() for c in tok) and (
                        not require_alpha or any(c.isalpha() for c in tok)
                    ):
                        bucket.setdefault(tok, (ch, line))
            if _LAND_PARCEL_AREA_LINE_RE.search(folded) and not _LAND_AREA_EXCLUDE_RE.search(
                folded
            ):
                for m in _AREA_M2_RE.finditer(folded):
                    raw_num = m.group(1)
                    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", raw_num):
                        norm_num = raw_num.replace(".", "")
                    else:
                        norm_num = raw_num.replace(",", ".")
                    try:
                        area = Decimal(norm_num)
                    except InvalidOperation:
                        continue
                    if area >= Decimal("200"):
                        land_areas.append((area, ch, line))

    land_conflict_items: list[tuple[Any, str]] = []
    for bucket in (map_sheets, parcels, lots):
        if len(bucket) >= 2 and len({ch.doan_id for ch, _ in bucket.values()}) >= 2:
            land_conflict_items.extend(list(bucket.values())[:2])
    if land_areas:
        min_area = min(land_areas, key=lambda x: x[0])
        max_area = max(land_areas, key=lambda x: x[0])
        if (
            min_area[1].doan_id != max_area[1].doan_id
            and max_area[0] > min_area[0] * Decimal("1.2")
        ):
            land_conflict_items.extend([(min_area[1], min_area[2]), (max_area[1], max_area[2])])
    if land_conflict_items:
        seen_land: set[str] = set()
        unique_land = []
        for ch, ln in land_conflict_items:
            if ch.doan_id not in seen_land:
                seen_land.add(ch.doan_id)
                unique_land.append((ch, ln))
            if len(unique_land) >= 3:
                break
        signals.append(
            {
                "type": "LAND_OR_AREA_CONFLICT",
                "detail": (
                    "Thông tin thửa đất/lô đất, tờ bản đồ hoặc diện tích khu đất "
                    "không nhất quán giữa các phần trong hợp đồng."
                ),
                "excerpts": [_excerpt(ch, ln) for ch, ln in unique_land],
            }
        )
        extra_ids.extend(ch.doan_id for ch, _ in unique_land)

    # 6. Deemed-handover clauses that may conflict with buyer handover-refusal criteria.
    deemed_hits: list[tuple[Any, str]] = []
    seen_deemed: set[str] = set()
    for ch in all_chunks:
        for line in ch.noi_dung.splitlines():
            if _DEEMED_HANDOVER_RE.search(fold(line)) and ch.doan_id not in seen_deemed:
                seen_deemed.add(ch.doan_id)
                deemed_hits.append((ch, line))
                break
        if len(deemed_hits) >= 2:
            break
    if deemed_hits:
        signals.append(
            {
                "type": "HANDOVER_DEEMED_ACCEPTANCE_SIGNAL",
                "detail": (
                    "Hợp đồng có điều khoản mặc nhiên coi bên mua đã nhận bàn giao "
                    "sau một số ngày nhất định cần đối chiếu cùng điều kiện từ chối nhận."
                ),
                "excerpts": [_excerpt(ch, ln) for ch, ln in deemed_hits],
            }
        )
        extra_ids.extend(ch.doan_id for ch, _ in deemed_hits)

    # 7. Pure-Decimal deterministic payment-schedule cap arithmetic (30% / 70% / 95%).
    pay_sig = _extract_payment_schedule_signal(all_chunks)
    if pay_sig is not None:
        signals.append(pay_sig)
        extra_ids.extend(ex["doan_id"] for ex in pay_sig["excerpts"])

    return signals, list(dict.fromkeys(extra_ids))


def _extract_payment_schedule_signal(all_chunks: list[Any]) -> dict[str, Any] | None:
    """Compute exact Decimal installment sums and flag statutory cap breaches (30%/70%/95%)."""
    installments: dict[int, tuple[Decimal, str, Any, str]] = {}
    for ch in all_chunks:
        for line in ch.noi_dung.splitlines():
            folded = fold(line)
            if _INSTALLMENT_EXCLUDE_RE.search(folded):
                continue
            m = _INSTALLMENT_LINE_RE.search(folded)
            if not m:
                continue
            idx = int(m.group(1))
            if not 1 <= idx <= 20:
                continue
            try:
                pct = Decimal(m.group(2).replace(",", "."))
            except InvalidOperation:
                continue
            if pct <= 0 or pct > Decimal("100"):
                continue
            if _INSTALLMENT_GCN_RE.search(folded):
                stage = "GCN"
            elif _INSTALLMENT_HANDOVER_RE.search(
                folded
            ) and not _INSTALLMENT_PRE_HANDOVER_RE.search(folded):
                stage = "HANDOVER"
            else:
                stage = "PROGRESS"
            if idx not in installments:
                installments[idx] = (pct, stage, ch, line)
    if len(installments) < 2:
        return None
    ordered = sorted(installments.items())
    total_pct = sum((item[0] for _, item in ordered), Decimal("0"))
    # Require a coherent full schedule (~95%-105% total) so stray snippets never misfire.
    if total_pct < Decimal("95") or total_pct > Decimal("105"):
        return None
    breaches: list[str] = []
    excerpts: list[dict[str, Any]] = []
    seen_ex: set[tuple[str, str]] = set()

    def _add_ex(ch_obj: Any, ln_str: str) -> None:
        key = (ch_obj.doan_id, ln_str[:80])
        if key not in seen_ex and len(excerpts) < 4:
            seen_ex.add(key)
            excerpts.append(_excerpt(ch_obj, ln_str))

    if 1 in installments and installments[1][0] > Decimal("30"):
        pct1, _, ch1, ln1 = installments[1]
        breaches.append(f"Đợt 1 thu {pct1}% (> 30% trần luật định)")
        _add_ex(ch1, ln1)

    handover_idx = next((i for i, (_, st, _, _) in ordered if st == "HANDOVER"), None)
    if handover_idx is not None:
        pre_h = sum(
            (pct for i, (pct, _, _, _) in ordered if i < handover_idx),
            Decimal("0"),
        )
        if pre_h > Decimal("70"):
            breaches.append(f"Lũy kế trước bàn giao = {pre_h}% (> 70% trần luật định)")
            for i, (_, _, ch_i, ln_i) in ordered:
                if i <= handover_idx:
                    _add_ex(ch_i, ln_i)

    gcn_idx = next((i for i, (_, st, _, _) in ordered if st == "GCN"), None)
    if gcn_idx is not None:
        pre_gcn = sum(
            (pct for i, (pct, _, _, _) in ordered if i < gcn_idx),
            Decimal("0"),
        )
        if pre_gcn > Decimal("95"):
            breaches.append(f"Lũy kế trước khi cấp GCN = {pre_gcn}% (> 95% trần luật định)")
            for i, (_, _, ch_i, ln_i) in ordered:
                if i == gcn_idx or i == gcn_idx - 1:
                    _add_ex(ch_i, ln_i)
    elif total_pct == Decimal("100") and handover_idx is not None:
        breaches.append(
            "Lịch thanh toán thu đủ 100% tại/trước bàn giao, không giữ lại phần chờ cấp GCN (> 95%)"
        )
        _add_ex(installments[handover_idx][2], installments[handover_idx][3])

    if not breaches:
        return None
    return {
        "type": "PAYMENT_SCHEDULE_CAP_EXCEEDED",
        "detail": (
            "Tính toán số học xác định (Decimal) từ lịch thanh toán cho thấy vượt ngưỡng luật: "
            + "; ".join(breaches)
            + f" (tổng các đợt = {total_pct}%)."
        ),
        "excerpts": excerpts,
    }


def _criterion_matches_signal(signal_type: str, criterion_text: str) -> bool:
    folded = fold(criterion_text)
    if signal_type == "TIMELINE_CONFLICT":
        return any(
            k in folded
            for k in (
                "ban giao",
                "tien do xay dung",
                "hoan thanh xay dung",
                "thoi han giao",
                "cham ban giao",
                "thoi diem giao",
            )
        )
    if signal_type == "LOCATION_OR_JURISDICTION_CONFLICT":
        return any(
            k in folded
            for k in ("dia diem", "vi tri", "thua dat", "du an", "khu dat", "dia chi")
        )
    if signal_type in {
        "PAYMENT_GCN_CONFLICT",
        "PAYMENT_SCHEDULE_CAP_EXCEEDED",
        "PRE_GCN_FULL_PAYMENT_CONDITION",
    }:
        if any(
            ex in folded
            for ex in ("sai lech dien tich", "chi phi van chuyen", "tu choi nhan", "bao hanh")
        ):
            return False
        return any(
            k in folded
            for k in (
                "thanh toan",
                "giay chung nhan",
                "gcn",
                "thu tien",
                "tra tien",
                "dot cuoi",
                "tien do",
                "95%",
                "tuan thu nghia vu",
                "khong hoan thanh nghia vu",
            )
        )
    if signal_type == "PENALTY_RATE_CONFLICT":
        return any(
            k in folded
            for k in ("phat", "vi pham", "che tai", "cham dut", "boi thuong", "lai cham")
        )
    if signal_type == "LAND_OR_AREA_CONFLICT":
        return any(
            k in folded
            for k in (
                "thua dat",
                "to ban do",
                "vi tri",
                "dia diem",
                "dac diem",
                "khu dat",
                "lo dat",
                "o dat",
                "du an",
            )
        )
    if signal_type == "HANDOVER_DEEMED_ACCEPTANCE_SIGNAL":
        return any(
            k in folded
            for k in (
                "ban giao",
                "tu choi nhan",
                "nhan tai san",
                "nhan can ho",
                "don phuong xac dinh",
                "don phuong thay doi",
                "mat can bang",
            )
        )
    if signal_type == "DOCUMENT_PRECEDENCE_RULE":
        return any(
            k in folded
            for k in (
                "uu tien ap dung",
                "mau thuan giua",
                "thu tu uu tien",
                "dieu kien giao dich chung",
                "giai thich hop dong",
            )
        )
    return False


def _extract_precedence_signal(all_chunks: list[Any]) -> dict[str, Any] | None:
    """Detect contract order-of-precedence clauses (Main Contract vs Annex/Specific terms)."""
    for ch in all_chunks:
        for line in ch.noi_dung.splitlines():
            folded = fold(line)
            if _ANNEX_PREVAILS_RE.search(folded):
                return {
                    "type": "DOCUMENT_PRECEDENCE_RULE",
                    "precedence_winner": "ANNEX_OR_SPECIFIC",
                    "detail": (
                        "Hợp đồng quy định khi có mâu thuẫn/khác biệt thì Phụ lục hoặc "
                        "Điều khoản riêng được ưu tiên áp dụng hơn Thân hợp đồng / "
                        "Điều khoản chung."
                    ),
                    "excerpts": [_excerpt(ch, line)],
                }
            if _MAIN_CONTRACT_PREVAILS_RE.search(folded):
                return {
                    "type": "DOCUMENT_PRECEDENCE_RULE",
                    "precedence_winner": "MAIN_CONTRACT",
                    "detail": (
                        "Hợp đồng quy định khi có mâu thuẫn/khác biệt thì Thân hợp đồng "
                        "được ưu tiên áp dụng hơn Phụ lục / tài liệu đính kèm."
                    ),
                    "excerpts": [_excerpt(ch, line)],
                }
    return None


def _fact_conflict_matches_criterion(field_name: str, criterion_text: str) -> bool:
    """Scope conflicting C02 fields to criteria whose legal topic depends on that field."""
    name = fold(field_name.removeprefix("profile.")).strip()
    folded = fold(criterion_text)
    if not name or not folded:
        return False
    if name in {
        "gia_ban",
        "don_gia",
        "tong_gia",
        "gia_tri_hop_dong",
        "phuong_thuc_thanh_toan",
    } or name.startswith("maintenance_"):
        return any(
            k in folded
            for k in (
                "gia ban",
                "gia hop dong",
                "gia tri hop dong",
                "don gia",
                "thanh toan",
                "tien",
                "chi phi",
                "bao tri",
                "kinh phi",
            )
        )
    if name in {
        "dien_tich",
        "dien_tich_thong_thuy",
        "gross_area_m2",
        "land_area_m2",
        "ma_can_ho",
        "land_parcel_no",
        "land_map_sheet",
    }:
        return any(
            k in folded
            for k in (
                "dien tich",
                "thong thuy",
                "ma can",
                "can ho",
                "thua dat",
                "to ban do",
                "dac diem",
            )
        )
    if name.startswith(("ngay_ban_giao", "warranty_")) or name == "acceptance_date":
        return any(
            k in folded
            for k in ("ban giao", "tien do", "thoi han", "bao hanh", "nghiem thu", "moc")
        )
    if (
        name.startswith(("dia_chi", "ten_ben_"))
        or name in {"project_name", "land_address"}
    ):
        return any(
            k in folded
            for k in (
                "dia chi",
                "ben ban",
                "ben mua",
                "cac ben",
                "chu the",
                "ten",
                "du an",
                "dia diem",
                "vi tri",
                "thua dat",
            )
        )
    tokens = [tok for tok in name.split("_") if len(tok) >= 2]
    return bool(tokens) and all(tok in folded for tok in tokens)


def _detect_selected_placeholders(selected: dict[str, Any]) -> list[dict[str, Any]]:
    """Surface substantive unfilled placeholders in retrieved chunks (skip TOC/signature)."""
    hits: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for ch in selected.values():
        for raw_line in (ch.noi_dung or "").splitlines():
            line = raw_line.strip()
            if (
                not line
                or _TOC_DOT_LEADER_RE.search(line)
                or _DRAFT_BOILERPLATE_BLANK_RE.match(line)
            ):
                continue
            if _BLANK_LINE_RE.match(raw_line) or _PLACEHOLDER_TOKEN_RE.search(line):
                key = (ch.doan_id, line[:80])
                if key in seen:
                    continue
                seen.add(key)
                hits.append(_excerpt(ch, line))
                if len(hits) >= 6:
                    return hits
    return hits


def build_consistency_context(
    request,
    profile,
    selected: dict[str, Any],
    criterion: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any], list[dict[str, Any]], list[str]]:
    """Build fact sheet, scoped C02 conflicts, structure summary, and cross-clause signals."""
    chunks = request.payload.chunks
    chunk_by_id = {c.doan_id: c for c in chunks}
    ev_by_id = {e.bang_chung_id: e for e in (profile.evidence if profile else [])}

    fact_sheet: dict[str, Any] = {}
    enriched_conflicts: list[dict[str, Any]] = []

    for row in (profile.facts if profile else []):
        if row.trang_thai == "EXTRACTED" and row.gia_tri_chuan_json is not None:
            if not row.ten_truong.startswith("profile."):
                fact_sheet[row.ten_truong] = row.gia_tri_chuan_json
        elif row.trang_thai == "CONFLICT":
            excerpts = []
            for eid in row.evidence_ids:
                ev = ev_by_id.get(eid)
                if ev and ev.doan_id in chunk_by_id:
                    excerpts.append(
                        {
                            "doan_id": ev.doan_id,
                            "page_start": chunk_by_id[ev.doan_id].page_start,
                            "quote": ev.trich_dan,
                        }
                    )
            enriched_conflicts.append(
                {
                    "ten_truong": row.ten_truong,
                    "values": row.gia_tri_chuan_json,
                    "evidence_ids": row.evidence_ids,
                    "excerpts": excerpts,
                }
            )

    doc_index = _build_doc_index(chunks, fact_sheet)
    unattached = _detect_unattached_references(selected, chunks, doc_index=doc_index)
    selected_placeholders = _detect_selected_placeholders(selected)
    structure_summary = {
        "top_sections": list(doc_index["top_sections"]),
        "unattached_referenced_documents": unattached,
        "unfilled_placeholders_in_selected_chunks": selected_placeholders,
    }
    signals = doc_index["signals"]
    crit_text = criterion.get("noi_dung", "") or ""
    matched_signals = [s for s in signals if _criterion_matches_signal(s["type"], crit_text)]
    scoped_conflicts = [
        conflict
        for conflict in enriched_conflicts
        if _fact_conflict_matches_criterion(conflict["ten_truong"], crit_text)
    ]
    if matched_signals or scoped_conflicts or _criterion_matches_signal(
        "DOCUMENT_PRECEDENCE_RULE", crit_text
    ):
        if prec_sig := doc_index["precedence_signal"]:
            matched_signals.append(prec_sig)
    scoped_extra: list[str] = []
    for sig in matched_signals:
        for ex in sig["excerpts"]:
            if ex["doan_id"] in chunk_by_id and ex["doan_id"] not in selected:
                scoped_extra.append(ex["doan_id"])
    for conflict in scoped_conflicts:
        for ex in conflict["excerpts"]:
            if ex["doan_id"] in chunk_by_id and ex["doan_id"] not in selected:
                scoped_extra.append(ex["doan_id"])
    return (
        fact_sheet,
        scoped_conflicts,
        structure_summary,
        matched_signals,
        list(dict.fromkeys(scoped_extra)),
    )
