"""Whether a quoted clause is the State's own form wording, kept as issued.

Mẫu Ia (Phụ lục I, Nghị định 96/2024/NĐ-CP) is what a seller must use. A sentence taken over
word for word is not the seller's drafting, so it is not reported as the seller's breach. Any
word added, dropped or changed makes it the seller's wording again. The form text comes from a
scan: a word misread by a letter or two still counts as the same word, a number never does.
"""

import re
from dataclasses import dataclass
from datetime import date
from difflib import SequenceMatcher
from functools import lru_cache

from legal_checker.modules.retrieval.fact_evidence import fold

FORM_DOCUMENTS = ("VBPL006",)
ERROR = "STATE_FORM_WORDING"
MESSAGE = (
    "Câu này giữ nguyên theo hợp đồng mẫu của Nhà nước (Mẫu Ia, Nghị định 96/2024/NĐ-CP) nên "
    "không kết luận là vi phạm của Bên bán."
)
MISSING_MESSAGE = (
    "Câu này giữ nguyên theo hợp đồng mẫu của Nhà nước (Mẫu Ia, Nghị định 96/2024/NĐ-CP) nên "
    "không kết luận là thiếu điều khoản."
)
_BLANK = "<blank>"
_OR = "/"
_BLANKS = re.compile(r"[.…„]{2,}|_{3,}|(?:\.\s){2,}")
# Notes to the parties inside the form: "(các bên thỏa thuận …)", "(ghi rõ …)".
_NOTES = re.compile(
    r"\((?:các\s+bên|có\s+hoặc|g\w*\s+rõ|do\s+(?:các|hai)\s+bên|thông\s+qua|nêu\s+rõ)[^()]{0,300}\)",
    re.I,
)
_TOKEN = re.compile(r"<blank>|%|[a-z0-9]+")
# "giá bán/giá cho Bên mua căn hộ": the form offers a choice, the contract keeps one side.
_FORM_TOKEN = re.compile(r"<blank>|%|/|[a-z0-9]+")
# What a criterion must speak of before a number written into a blank can go against it.
_MEASURED = re.compile(
    r"\d|%|\b(?:thoi (?:han|gian|diem)|tien do|muc|ty le|lai|phat|che tai|boi thuong|gia|so tien"
    r"|mat can bang|bat loi|hop ly)\b"
)
# Words that say what a criterion asks, not what it is about.
_ASKING = frozenset(
    "phai duoc co khong neu va hoac cua cac cho voi theo trong ve la ro ghi xac dinh quy dinh "
    "hop dong ben mua ban tinh loai tru".split()
)
_SAME_SUBJECT = 0.9
_MIN_SUBJECT = 6
_SENTENCE_END = re.compile(
    r"(?<=[.;:!?])\s+|\n[ \t]*\n|\n(?=[ \t]*(?:\d{1,2}[.)]|[a-zđ]\)|[-•+*]|Điều[ \t]+\d))"
)
_NUMBERING = re.compile(r"^\s*(?:\d{1,2}(?:\.\d{1,2})*[.)]|[a-zđ]\)|[-•+*]|[a-zđ]\.)\s*", re.I)
# Dropping or adding one of these turns a clause around, however alike the rest looks.
_TURNS = {"khong", "chua", "tru", "chi", "duoc", "phai", "ban", "mua", "va", "hoac"}
_MIN_WORDS = 8
_SAME_WORD = 0.7


@dataclass(frozen=True)
class Span:
    doan_id: str
    ky_tu_bat_dau: int
    ky_tu_ket_thuc: int


@dataclass(frozen=True)
class FormMatch:
    """The sentence is the form's; ``filled`` lists what the parties wrote into its blanks."""

    filled: tuple[str, ...]


def _tokens(text: str, pattern: re.Pattern = _TOKEN) -> tuple[str, ...]:
    return tuple(pattern.findall(fold(_BLANKS.sub(" <blank> ", text))))


@lru_cache(maxsize=8)
def _form_tokens(texts: tuple[str, ...]) -> tuple[tuple[str, ...], ...]:
    return tuple(_tokens(_NOTES.sub(" <blank> ", text), _FORM_TOKEN) for text in texts)


def _same_words(ours: list[str], form: list[str]) -> bool:
    a, b = "".join(ours), "".join(form)
    if a == b:
        return True
    if any(ch.isdigit() for ch in a) or (set(ours) ^ set(form)) & _TURNS:
        return False
    return SequenceMatcher(None, a, b, autojunk=False).ratio() >= _SAME_WORD


def _match(ours: tuple[str, ...], form: tuple[str, ...]) -> FormMatch | None:
    block = SequenceMatcher(None, ours, form, autojunk=False).find_longest_match()
    if block.size < 4:
        return None
    # Room for page numbers and blanks the scan adds between words.
    start = max(0, block.b - block.a - 12)
    window = form[start : block.b + len(ours) - block.a + 12]
    filled = []
    codes = SequenceMatcher(None, ours, window, autojunk=False).get_opcodes()
    for position, (tag, a1, a2, b1, b2) in enumerate(codes):
        mine, theirs = list(ours[a1:a2]), list(window[b1:b2])
        if tag == "equal":
            continue
        if not mine and position in (0, len(codes) - 1):
            continue  # the form goes on before and after this sentence
        if position in (0, len(codes) - 1) and len(theirs) > len(mine):
            theirs = theirs[-len(mine) :] if position == 0 else theirs[: len(mine)]
        if not mine and _OR in (theirs[0], theirs[-1]) and _BLANK not in theirs:
            continue
        theirs = [t for t in theirs if t != _OR]
        if _BLANK in theirs and mine:
            words = [t for t in theirs if t != _BLANK]
            if words and not _same_words(mine[-len(words) :], words):
                return None
            filled.append(" ".join(mine[: len(mine) - len(words)]))
            continue
        # Blanks left empty, page numbers and stray letters of the scan say nothing.
        if not mine and all(
            t == _BLANK or len(t) == 1 or (t.isdigit() and len(t) <= 3) for t in theirs
        ):
            continue
        if not mine or not theirs or not _same_words(mine, theirs):
            return None
    return FormMatch(tuple(f for f in filled if f))


def _spans(text: str, start: int, end: int) -> list[tuple[int, int]]:
    """Every whole sentence the quote touches, so a cut quote cannot hide an added word."""
    cuts = [0, *(m.end() for m in _SENTENCE_END.finditer(text)), len(text)]
    return [(a, b) for a, b in zip(cuts, cuts[1:], strict=False) if a < end and start < b]


def kept_sentences(evidence, chunks, check) -> list[dict]:
    """The form's own sentences among the quotes, each with what was written into its blanks."""
    found = {}
    for item in evidence:
        chunk = chunks.get(item.doan_id)
        for a, b in (
            _spans(chunk.noi_dung, item.ky_tu_bat_dau, item.ky_tu_ket_thuc) if chunk else ()
        ):
            if (match := check([Span(item.doan_id, a, b)])) is not None:
                found[item.doan_id, a] = {
                    "sentence": chunk.noi_dung[a:b].strip(),
                    "filled_values": list(match.filled),
                }
    return list(found.values())


def kept_content(criterion_text: str, chunks, check) -> bool:
    """Whether the contract covers a criterion's subject in the form's own words.

    The form leaves out a detail the law names now and then. A seller who keeps the form has not
    left the clause out, so "missing" is not the seller's omission.
    """
    subject = set(_tokens(criterion_text)) - _ASKING
    if len(subject) < _MIN_SUBJECT:
        return False
    for doan_id, chunk in chunks.items():
        text = chunk.noi_dung
        if len(subject & set(_tokens(text))) < _SAME_SUBJECT * len(subject):
            continue
        # A definition runs over colons and semicolons: read up to four pieces together.
        spans = _spans(text, 0, len(text))
        for i, (start, _) in enumerate(spans):
            for _, end in spans[i : i + 4]:
                words = set(_tokens(text[start:end]))
                if _BLANK in words:
                    break  # a blank left empty is missing content, whoever wrote the sentence
                if len(subject & words) >= _SAME_SUBJECT * len(subject):
                    if check([Span(doan_id, start, end)]):
                        return True
                    break
    return False


def rests_on_form(
    decisive: str | None,
    filled_value: str | None,
    evidence,
    chunks,
    check,
    criterion_text: str | None = None,
) -> bool:
    """Whether the words named as the breach are the form's, not the seller's.

    A value written into a blank is the seller's, so naming one of them keeps the finding. A
    plain number only counts for a criterion about an amount, a time or the balance of the
    parties: it cannot go against "the form of notice must be stated". Words that cannot be
    found in the cited clauses decide nothing.
    """
    pattern = r"\s+".join(map(re.escape, (decisive or "").split()))
    if not pattern:
        return False
    for item in evidence:
        chunk = chunks.get(item.doan_id)
        place = re.search(pattern, chunk.noi_dung) if chunk else None
        if place is None:
            continue
        match = check([Span(item.doan_id, *place.span())])
        if match is None:
            return False
        named = " ".join(_tokens(filled_value or ""))
        if re.search(r"\d", named) and not _MEASURED.search(fold(criterion_text or "0")):
            return True
        return not (named and any(f" {named} " in f" {value} " for value in match.filled))
    return False


def form_wording(evidence, chunks, knowledge, signing_date, neutral=()) -> FormMatch | None:
    """A match when every quoted sentence is the form's own, else None.

    Only for a contract signed while the form is in force; chunks are keyed by doan_id.
    ``neutral`` lists ``(doan_id, from, to)`` passages known to be lawful: quoted beside a form
    sentence they do not make it the seller's own wording.
    """
    if signing_date is None or not evidence:
        return None
    if isinstance(signing_date, str):
        signing_date = date.fromisoformat(signing_date[:10])
    texts = []
    for document in FORM_DOCUMENTS:
        row = knowledge.documents.get(document) or {}
        begins, ends = row.get("hieu_luc_tu"), row.get("hieu_luc_den")
        if (
            not begins
            or signing_date < date.fromisoformat(str(begins)[:10])
            or (ends and signing_date >= date.fromisoformat(str(ends)[:10]))
        ):
            continue
        texts.extend(
            article.get("noi_dung_nguon") or article.get("noi_dung") or ""
            for article in knowledge.articles.values()
            if article.get("van_ban_id") == document
        )
    if not texts:
        return None
    forms = _form_tokens(tuple(texts))
    filled: list[str] = []
    kept = False
    for item in evidence:
        chunk = chunks.get(item.doan_id)
        if chunk is None:
            return None
        for a, b in _spans(chunk.noi_dung, item.ky_tu_bat_dau, item.ky_tu_ket_thuc):
            sentence = chunk.noi_dung[a:b]
            end = a + len(sentence.rstrip(" \t\n.;"))
            if any(d == item.doan_id and s <= a and end <= e for d, s, e in neutral):
                continue
            words = _tokens(_NUMBERING.sub("", sentence))
            if not words:
                continue
            if len(words) < _MIN_WORDS:
                return None
            match = next((m for form in forms if (m := _match(words, form))), None)
            if match is None:
                return None
            filled.extend(match.filled)
            kept = True
    return FormMatch(tuple(filled)) if kept else None
