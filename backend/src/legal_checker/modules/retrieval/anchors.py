"""Explicit legal-document topic cues, never a conclusion or an absence proof."""

import re

from legal_checker.modules.retrieval.fact_evidence import fold

_TOC_LEADER = re.compile(r"(?:\.{4,}|\u2026{2,})[ \t]*\d{1,4}[ \t]*$", re.M)
_QUERY_ARTICLE_TOPIC_RE = re.compile(
    r"\bdieu\s+\d+[.:]\s*([a-z0-9\s/,-]{4,60}?)(?:\s+(?:cua|tai|theo|trong)\b|[;.(]|$)"
)


def _is_toc(raw: str) -> bool:
    return fold(raw[:40]).startswith("muc luc") or len(_TOC_LEADER.findall(raw)) >= 2


def _article_topic_heading_pattern(query_folded: str) -> str | None:
    """Match contract article headings when a query names 'Điều N. <Topic>'."""
    match = _QUERY_ARTICLE_TOPIC_RE.search(query_folded)
    if not match:
        return None
    topic = re.sub(r"\s+", " ", match.group(1)).strip(" ,.-")
    words = [w for w in topic.split() if len(w) >= 2]
    if len(words) < 2:
        return None
    escaped = r"\s+".join(re.escape(w) for w in words[:6])
    return rf"^dieu\s*\d+[.:]?\s*{escaped}"


def anchored_chunks(query, chunks, limit=3):
    query = fold(query)
    rules = []
    if topic_pat := _article_topic_heading_pattern(query):
        rules.append(topic_pat)
    if re.search(r"dia diem giao|phuong thuc giao|giao tai san", query):
        rules.append(r"^dieu\s*\d+[.:]?\s*(?:giao nhan|ban giao).*can ho")
    if "dieu kien giao dich chung" in query:
        rules.extend(
            (
                r"thoi diem ap dung dieu kien giao dich chung|phien ban dieu kien giao dich chung",
                r"ban noi quy nay co hieu luc|ban noi quy.*mot phan khong the tach roi",
                r"^dieu\s*\d+[.:]?\s*ngay hieu luc|cac phu luc.*hieu luc thi hanh",
            )
        )
    if re.search(r"(?:thoi gian|thoi han|tien do).*thanh toan", query):
        rules.append(r"thoi han (?:phai )?thanh toan|tien do thanh toan|lich bieu thanh toan")
    if re.search(r"tra cham|tra dan|lap thanh van ban", query):
        rules.extend(
            (r"hop dong mua ban can ho", r"thanh toan (?:lam )?nhieu dot|lich bieu thanh toan")
        )
    if re.search(r"bao luu.*so huu|phan bo rui ro", query):
        rules.append(r"quyen so huu.{0,220}(?:thanh toan|tra du|tra het)")
        rules.append(
            r"(?:ke tu|trong thoi gian).{0,180}(?:su dung|ban giao).{0,180}(?:trach nhiem|rui ro)"
        )
    if re.search(r"ho so.*(?:giao|nhan)|(?:giao|nhan).*ho so", query):
        rules.append(r"ho so can ho|kem theo hop dong nay.*ban ve|giay to.*ban giao")
    if re.search(r"sua chua mien phi|giam gia.*doi|doi vat|hoan tien", query):
        rules.append(r"\bdieu\s*\d+[.:]?\s*bao hanh|ben mua co quyen yeu cau.*sua chua")
    if re.search(r"quyen va nghia vu cua ben mua", query):
        rules.append(
            r"^dieu\s*\d+[.:]?\s*quyen(?: va)? nghia vu(?: cua)? ben mua|"
            r"^\d+\.\s*nghia vu cua ben mua"
        )
    if re.search(r"mau hop dong|hop dong theo mau|dang ky.*mau|so tay cu dan|noi quy", query):
        rules.append(r"hop dong theo mau|dieu kien giao dich chung|so tay cu dan|noi quy quan ly")
    if re.search(r"so huu chung|so huu rieng|ban ve|mat bang", query):
        rules.append(
            r"phan dien tich.*so huu chung|phan so huu rieng|ban ve mat bang|phu luc.*ban ve"
        )
    if re.search(r"cham ban giao|phat vi pham|lai cham|cham dut hop dong", query):
        rules.append(r"cham ban giao|phat vi pham|lai suat cham|don phuong cham dut")
    if re.search(r"tranh chap|toa an|trong tai|an phi", query):
        rules.append(r"giai quyet tranh chap|toa an|trong tai|chi phi.*tranh chap|an phi")
    if re.search(r"ro rang|de hieu|mau thuan|uu tien ap dung", query):
        rules.append(r"uu tien ap dung|truong hop co su khac biet|phu luc.*khong the tach roi")
    if re.search(r"loai tru trach nhiem|han che trach nhiem|mien trach nhiem|thiet hai", query):
        rules.append(
            r"mien.*trach nhiem|khong chiu trach nhiem|khong boi thuong|"
            r"coi nhu da nhan|gui xe.*mat mat|tang ham de xe"
        )
    if re.search(
        r"tuan thu nghia vu ngay ca khi|thuc hien trach nhiem khi.*chua hoan thanh|"
        r"phi quan ly|giay chung nhan",
        query,
    ):
        rules.append(r"phi quan ly|kinh phi quan ly|thanh toan 100%|ngay ban giao|tam ngung")
    if re.search(r"che tai bat loi|thien chi|mat can bang|quy dinh ban hang", query):
        rules.append(
            r"^dieu\s*\d+[.:]?\s*trach nhiem.*vi pham|don phuong cham dut|"
            r"phat vi pham|lai cham|noi quy|quy dinh ban hang"
        )
    if re.search(r"dang ky quyen so huu|thoi diem chiu rui ro|hoan thanh.*dang ky", query):
        rules.extend(
            (
                r"giay chung nhan quyen su dung dat",
                r"ke tu (?:ngay|thoi diem).*ban giao.*(?:trach nhiem|rui ro)",
            )
        )
    if re.search(r"chi phi van chuyen|chi phi.*chuyen quyen|chuyen quyen so huu", query):
        rules.append(r"le phi truoc ba|thue,\s*phi,\s*le phi.*giay chung nhan|tien su dung dat")
    if re.search(
        r"chat luong tai san|giao khong dung so luong|giao thieu|giao thua|"
        r"khong dong bo|khong dung chung loai",
        query,
    ):
        rules.extend(
            (
                r"chat luong cong trinh|vat lieu.*hoan thien|trang thiet bi.*can ho",
                r"dien tich.*tam tinh|chenh lech.*dien tich|tu choi nhan ban giao",
            )
        )
    if re.search(r"bao dam quyen so huu|trach nhiem bao ve ben mua", query):
        rules.append(r"khong thuoc dien da ban|khong bi the chap|cam ket cua (?:cac ben|ben ban)")
    if re.search(
        r"ngon ngu.*tieng viet|hinh thuc hop dong|mau chu.*mau nen|bo cuc va thiet ke",
        query,
    ):
        rules.append(r"hop dong mua ban (?:can ho|nha o)|muc luc")
    if re.search(r"khieu nai|khoi kien|nhieu cach hieu|cach hieu khac nhau", query):
        rules.append(r"giai quyet tranh chap|phat sinh.*tranh chap|mot hoac nhieu dieu,\s*khoan")
    if re.search(r"thay doi gia|dieu chinh gia|don phuong thay doi", query):
        rules.append(
            r"thay doi noi dung.*hop dong|som hon hoac muon hon|"
            r"thay doi trang thiet bi,\s*vat lieu"
        )
    if re.search(r"bao ve thong tin|thu thap thong tin|du lieu/thong tin", query):
        rules.append(r"an toan,\s*an ninh thong tin|bao mat thong tin|thong tin cua ben mua")
    if re.search(
        r"chuyen giao (?:quyen,\s*nghia vu|trach nhiem) cho ben thu ba",
        query,
    ):
        rules.append(r"chuyen giao.*cho ben thu ba|chuyen nhuong hop dong|chua nhan ban giao")
    skip_toc = "bo cuc va thiet ke" not in query
    non_toc = [c for c in chunks if not (skip_toc and _is_toc(c.noi_dung))]
    found = []
    for pattern in rules:
        matches = [c for c in non_toc if re.search(pattern, fold(c.noi_dung))]
        if not matches and skip_toc:
            matches = [c for c in chunks if re.search(pattern, fold(c.noi_dung))]
        heading_hits = [
            c.doan_id
            for c in matches
            if re.match(r"(?:dieu|phu luc|chuong|phan)\b", fold(c.noi_dung))
            and re.search(pattern, fold(c.noi_dung[:180]))
        ]
        head_set = set(heading_hits)
        ordered = heading_hits + [c.doan_id for c in matches if c.doan_id not in head_set]
        for key in ordered[:2]:
            if key not in found:
                found.append(key)
    return found[:limit]
