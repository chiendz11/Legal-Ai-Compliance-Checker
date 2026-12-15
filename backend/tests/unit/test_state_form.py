"""A sentence kept from the State form is not the seller's breach; a changed one is."""

from types import SimpleNamespace

import pytest
from legal_checker.modules.compliance import state_form
from legal_checker.modules.compliance.llm_observations import LLMObservationProvider
from legal_checker.modules.reports.wording import _ai_suggestion, _unknown_reason
from legal_checker.shared.contracts.reasoning import Observation, ReasoningRequest
from legal_checker.workflows.integrated import keep_form_content_open
from test_criterion_reasoner import reasoning_case as reasoning_case
from test_llm_observations import FakeClient, semantic

FORM = """Điều 8. Giao nhận căn hộ
4. Trường hợp Bên mua không đên nhận bàn giao căn hộ theo thông báo của Bên bán trong
thời hạn ...... ngày kể từ ngày nhận được thông báo thì 12
được xem như Bên mua đã mặc nhiên đồng ý nhận bàn giao căn hộ theo thực tế.
c) Bên bán sẽ không phải chịu trách nhiệm đối với việc tranh chấp khoản tiền mà Bên mua
đã thanh toán cho Bên bán theo hợp đồng này;"""
KNOWLEDGE = SimpleNamespace(
    documents={"VBPL006": {"hieu_luc_tu": "2024-08-01", "hieu_luc_den": None}},
    articles={"A": {"van_ban_id": "VBPL006", "noi_dung_nguon": FORM}},
)
KEPT = (
    "c) Bên bán sẽ không phải chịu trách nhiệm đối với việc tranh chấp khoản tiền mà Bên mua "
    "đã thanh toán cho Bên bán theo hợp đồng này;"
)
FILLED = (
    "Trường hợp Bên mua không đến nhận bàn giao căn hộ theo thông báo của Bên bán trong thời "
    "hạn 30 ngày kể từ ngày nhận được thông báo thì được xem như Bên mua đã mặc nhiên đồng ý "
    "nhận bàn giao căn hộ theo thực tế."
)


def _check(text, quote=None, signed="2026-11-20"):
    quote = quote or text
    start = text.index(quote)
    evidence = SimpleNamespace(doan_id="D", ky_tu_bat_dau=start, ky_tu_ket_thuc=start + len(quote))
    return state_form.form_wording(
        [evidence], {"D": SimpleNamespace(noi_dung=text)}, KNOWLEDGE, signed
    )


def test_a_kept_sentence_matches_and_a_filled_blank_is_named():
    assert _check(KEPT).filled == ()
    assert _check(FILLED).filled == ("30",)  # page number and a misread letter do not matter


@pytest.mark.parametrize(
    "text",
    [
        KEPT.replace("không phải chịu", "phải chịu"),
        KEPT.replace("khoản tiền", "mọi khoản tiền và thiệt hại"),
        KEPT.replace("Bên bán sẽ", "Bên mua sẽ"),
        KEPT.replace("theo hợp đồng này;", "theo hợp đồng này và không được khởi kiện;"),
        KEPT.replace("theo hợp đồng này;", "theo hợp đồng này trong 5 ngày;"),
        "Bên bán được chuyển giao toàn bộ nghĩa vụ theo hợp đồng này cho bên thứ ba.",
    ],
)
def test_a_changed_or_added_wording_is_the_sellers_own(text):
    assert _check(text) is None


def test_a_cut_quote_cannot_hide_the_added_words():
    text = KEPT.replace("theo hợp đồng này;", "theo hợp đồng này và không được khởi kiện;")
    assert _check(text, text[: text.index(" và không")]) is None


def test_the_form_counts_only_while_it_is_in_force():
    assert _check(KEPT, signed="2024-07-31") is None
    assert _check(KEPT, signed=None) is None


def test_the_review_keeps_a_form_sentence_open_without_a_second_question(
    reasoning_case, monkeypatch
):
    knowledge, data = reasoning_case
    monkeypatch.setattr(state_form, "form_wording", lambda *_, **__: state_form.FormMatch(()))
    client = FakeClient([semantic(data, proposed_finding="VIOLATED")])
    batch = LLMObservationProvider(
        client, verify_adverse_evidence=True, repair_invalid_batches=True, max_calls=5
    ).analyze(ReasoningRequest.model_validate(data), knowledge)
    result = batch.analyses[0]
    assert result.error_code == state_form.ERROR
    assert result.observation.proposed_finding == "UNKNOWN"
    assert len(client.calls) == 1


def _second_reader(reasoning_case, monkeypatch, **answer):
    knowledge, data = reasoning_case
    match = state_form.FormMatch(("30", "fax"))
    monkeypatch.setattr(state_form, "form_wording", lambda *_, **__: match)
    request = ReasoningRequest.model_validate(data)
    quote = semantic(data, proposed_finding="VIOLATED")
    reply = {"verdict": "SUPPORTED", "supporting_quote_ids": ["E1"], "explanation": "Đủ."}
    client = FakeClient([quote, {**reply, **answer}])
    batch = LLMObservationProvider(client, verify_adverse_evidence=True).analyze(request, knowledge)
    return batch.analyses[0], client.calls[1][1]["payload"], request.payload.chunks[0].noi_dung


def test_the_second_reader_is_told_which_sentences_are_the_forms(reasoning_case, monkeypatch):
    result, payload, _ = _second_reader(reasoning_case, monkeypatch)
    assert payload["state_form_sentences"][0]["filled_values"] == ["30", "fax"]
    assert result.error_code is None  # no sentence named, nothing to overrule


def test_a_breach_named_in_a_form_sentence_is_kept_open_unless_the_filled_value_is_at_fault(
    reasoning_case, monkeypatch
):
    _, _, text = _second_reader(reasoning_case, monkeypatch)
    named, _, _ = _second_reader(reasoning_case, monkeypatch, decisive_text=text)
    assert named.error_code == state_form.ERROR
    assert named.observation.proposed_finding == "UNKNOWN"
    value, _, _ = _second_reader(
        reasoning_case, monkeypatch, decisive_text=text, faulty_filled_value="fax"
    )
    assert value.error_code is None
    other, _, _ = _second_reader(
        reasoning_case, monkeypatch, decisive_text=text, faulty_filled_value="fa"
    )
    assert other.error_code == state_form.ERROR


def test_the_sellers_own_sentence_beside_a_form_sentence_stays_a_breach():
    own = "Bên mua không được khởi kiện Bên bán trong mọi trường hợp tranh chấp hợp đồng này."
    text = f"{KEPT}\n{own}"
    chunks = {"D": SimpleNamespace(noi_dung=text)}
    evidence = [state_form.Span("D", 0, len(text))]

    def check(spans):
        return state_form.form_wording(spans, chunks, KNOWLEDGE, "2026-11-20")

    assert [s["sentence"] for s in state_form.kept_sentences(evidence, chunks, check)] == [KEPT]
    assert not state_form.rests_on_form(own, None, evidence, chunks, check)
    assert state_form.rests_on_form(KEPT[3:60], None, evidence, chunks, check)
    assert not state_form.rests_on_form(
        "câu không có trong hợp đồng", None, evidence, chunks, check
    )


def test_a_lawful_schedule_row_beside_a_form_sentence_is_not_the_sellers_breach():
    row = "Đợt 6: 5% khi cơ quan nhà nước đã cấp Giấy chứng nhận cho Bên mua."
    text = f"{KEPT}\n{row}"
    chunks = {"D": SimpleNamespace(noi_dung=text)}
    evidence = [state_form.Span("D", 0, len(text))]
    lawful = (("D", text.index(row), len(text)),)
    args = (evidence, chunks, KNOWLEDGE, "2026-11-20")
    assert state_form.form_wording(*args) is None
    assert state_form.form_wording(*args, neutral=lawful).filled == ()
    alone = [state_form.Span("D", text.index(row), len(text))]
    assert state_form.form_wording(alone, *args[1:], neutral=lawful) is None


AREA_FORM = """7. “Diện tích sử dụng căn hộ” là diện tích sàn tính theo kích thước thông thủy của
căn hộ: bao gồm cả phần diện tích tường ngăn các phòng bên trong căn hộ; không tính tường bao
ngôi nhà, tường phân chia các căn hộ và diện tích sàn có cột, hộp kỹ thuật nằm bên trong căn hộ.
2. Giá bán căn hộ sẽ được điều chỉnh lại giá bán/giá cho Bên mua căn hộ theo diện tích thực tế.
"""
AREA_RULE = (
    "Diện tích sử dụng tính theo kích thước thông thủy; loại trừ tường bao, tường phân chia căn "
    "hộ, cột, hộp kỹ thuật và tường bao hộp kỹ thuật."
)
AREA_KNOWLEDGE = SimpleNamespace(
    documents=KNOWLEDGE.documents,
    articles={"A": {"van_ban_id": "VBPL006", "noi_dung_nguon": AREA_FORM}},
    criteria={"TC": {"noi_dung": AREA_RULE}},
)


@pytest.mark.parametrize(
    ("text", "finding"),
    [
        (AREA_FORM, "UNKNOWN"),
        (AREA_FORM.replace("không tính tường bao", "tính cả tường bao"), "MISSING"),
        (AREA_FORM.split("7. ")[1].split(":")[0] + ".", "MISSING"),
    ],
)
def test_a_clause_kept_in_the_forms_words_is_not_missing(text, finding):
    chunks = [SimpleNamespace(doan_id="D", noi_dung=text)]
    missing = Observation(tieu_chi_id="TC", proposed_finding="MISSING", giai_thich="Thiếu.")
    kept, changed = keep_form_content_open([missing], chunks, AREA_KNOWLEDGE, "2026-11-20")
    assert kept[0].proposed_finding == finding
    assert changed == (["TC"] if finding == "UNKNOWN" else [])
    if changed:
        assert _unknown_reason(kept[0].giai_thich).endswith("không kết luận là thiếu điều khoản.")


def test_one_side_of_a_choice_in_the_form_is_the_forms_wording():
    def check(text):
        chunk = SimpleNamespace(noi_dung=text)
        span = [state_form.Span("D", 0, len(text))]
        return state_form.form_wording(span, {"D": chunk}, AREA_KNOWLEDGE, "2026-11-20")

    kept = "Giá bán căn hộ sẽ được điều chỉnh lại giá bán căn hộ theo diện tích thực tế."
    assert check(kept) is not None
    assert check(kept.replace("theo diện tích thực tế", "theo quyết định của Bên bán")) is None


def test_a_number_cannot_go_against_a_rule_that_measures_nothing():
    text = FILLED
    chunks = {"D": SimpleNamespace(noi_dung=text)}
    evidence = [state_form.Span("D", 0, len(text))]

    def check(spans):
        return state_form.form_wording(spans, chunks, KNOWLEDGE, "2026-11-20")

    args = (text, "30", evidence, chunks, check)
    assert state_form.rests_on_form(*args, "Phải xác định hình thức thông báo giữa các bên.")
    assert not state_form.rests_on_form(*args, "Thời hạn nhận bàn giao phải hợp lý.")
    assert not state_form.rests_on_form(*args)


def test_the_report_says_it_in_one_plain_sentence():
    raw = f"Semantic predicate has not been reviewed (AI proposed VIOLATED): {state_form.MESSAGE}"
    assert "hợp đồng mẫu của Nhà nước" in _unknown_reason(raw)
    assert "AI proposed" not in _unknown_reason(raw)
    assert _ai_suggestion(raw) is None
