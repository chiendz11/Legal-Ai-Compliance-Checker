"""The contract's own payment schedule, read as shares of one price, and the legal limits."""

from types import SimpleNamespace

import pytest
from legal_checker.modules.compliance import source_bindings
from legal_checker.modules.compliance.micro_nlg import numeric_explanation
from legal_checker.modules.compliance.numeric_rules import (
    PERCENT_OF_PRICE,
    NumericInputError,
    evaluate_numeric,
)
from legal_checker.modules.compliance.review_scope import (
    AGREED_BREACH,
    OUTSIDE,
    PERFORMANCE_WORDING,
    outside_reason,
)
from legal_checker.modules.documents.payment_schedule import (
    lawful_certificate_spans,
    read_payment_schedule,
)
from test_document_profile import _facts, _profile

SCHEDULE = """HỢP ĐỒNG MUA BÁN CĂN HỘ CHUNG CƯ
Căn hộ là nhà ở hình thành trong tương lai.
3. Thời hạn thanh toán: Bên mua thanh toán theo các đợt sau:
- Đợt 1: {first}%, trong thời hạn 07 ngày kể từ ngày Bên mua nhận được thư bảo lãnh.
- Đợt 2: {second}%, khi cất nóc nhà chung cư.
- Đợt 3: {third}%, khi Bên bán bàn giao căn hộ cho Bên mua.
- Đợt 4: {last}%, khi Bên mua được cơ quan nhà nước cấp Giấy chứng nhận.
"""


def _schedule(first, second, third, last):
    chunks, profile = _profile(SCHEDULE.format(first=first, second=second, third=third, last=last))
    return read_payment_schedule(chunks), _facts(profile)


def test_shares_before_handover_and_before_the_certificate_are_added_up():
    schedule, facts = _schedule(30, 40, 25, 5)
    assert [i.percent for i in schedule.instalments] == [30, 40, 25, 5]
    assert facts["payment_first_percent"].gia_tri_chuan_json == "30"
    assert facts["payment_before_handover_percent"].gia_tri_chuan_json == "70"
    assert facts["payment_before_certificate_percent"].gia_tri_chuan_json == "95"


@pytest.mark.parametrize(("third", "last", "rows"), [(25, 5, 1), (27, 3, 0)])
def test_only_a_schedule_within_95_percent_gives_lawful_certificate_rows(third, last, rows):
    chunks, _ = _profile(SCHEDULE.format(first=30, second=40, third=third, last=last))
    spans = lawful_certificate_spans(chunks)
    assert len(spans) == rows
    assert all("Đợt 4" in chunks[0].noi_dung[a:b] for _, a, b in spans)


def test_an_incomplete_schedule_is_not_read():
    assert _schedule(30, 20, 10, 5)[0] is None
    chunks, _ = _profile("Lần đầu không quá 30% giá trị hợp đồng, tổng số không quá 70%.")
    assert read_payment_schedule(chunks) is None


@pytest.mark.parametrize(
    ("clause", "social"),
    [
        ("Bên mua lựa chọn có bảo lãnh cho nghĩa vụ tài chính của Bên bán.", False),
        ("Bên mua lựa chọn không có bảo lãnh cho nghĩa vụ tài chính của Bên bán.", False),
        ("Bên mua lựa chọn có bảo lãnh. Dự án có một phần nhà ở xã hội.", None),
        ("Bên bán bảo đảm chất lượng căn hộ.", None),
    ],
)
def test_the_buyers_guarantee_choice_tells_the_home_is_not_social_housing(clause, social):
    _, profile = _profile(
        "HỢP ĐỒNG MUA BÁN CĂN HỘ CHUNG CƯ\nNgày giao kết: 2026-11-20\n"
        f"Căn hộ là nhà ở hình thành trong tương lai.\n{clause}\n"
    )
    assert profile.profile.la_nha_o_xa_hoi is social


RULES = {
    "TC_PV_GYC062_01": {"first_payment_including_deposit_lte_ratio": 0.3},
    "TC_PV_GYC064_01": {
        "prehandover_cumulative_lte_ratio": 0.7,
        "foreign_seller_art10_4_lte_ratio": 0.5,
    },
    "TC_PV_GYC065_01": {"before_certificate_cumulative_lte_ratio": 0.95},
}


def _bind(monkeypatch, criterion, value, *, deposit="0", foreign=None, social=False):
    rule = {"denominator": "contract_price", "scope": "FUTURE_COMMERCIAL", **RULES[criterion]}
    monkeypatch.setattr(
        source_bindings, "load_decision_rule", lambda *_: (None, {"numeric_rule": rule}, [])
    )
    record = SimpleNamespace(facts={"performance_wording_reviewed": True})
    sources = {PERFORMANCE_WORDING[criterion][0]: (value, ())}
    if deposit is not None:
        sources["payment_deposit_extra_percent"] = (deposit, ())
    profile = SimpleNamespace(
        profile=SimpleNamespace(
            ben_ban_co_von_nuoc_ngoai=foreign,
            tinh_trang_tai_san="HINH_THANH_TRONG_TUONG_LAI",
            la_nha_o_xa_hoi=social,
        )
    )
    source_bindings.bind_payment_limits(record, {"tieu_chi_id": criterion}, sources, profile, None)
    return record.facts, rule


@pytest.mark.parametrize(
    ("criterion", "value", "extra", "shown"),
    [
        ("TC_PV_GYC062_01", "35", {}, "thu 35% giá bán, vượt mức tối đa 30%"),
        ("TC_PV_GYC062_01", "35", {"deposit": None}, "thu 35% giá bán, vượt mức tối đa 30%"),
        ("TC_PV_GYC062_01", "25", {"deposit": "10"}, "cộng tiền đặt cọc 10%, vượt"),
        ("TC_PV_GYC064_01", "80", {}, "là 80% giá bán, vượt mức tối đa 70%"),
        ("TC_PV_GYC064_01", "60", {"foreign": True}, "vượt mức tối đa 50%"),
        ("TC_PV_GYC065_01", "100", {}, "vượt mức tối đa 95%"),
    ],
)
def test_a_schedule_over_the_limit_is_a_breach_in_plain_words(
    monkeypatch, criterion, value, extra, shown
):
    facts, rule = _bind(monkeypatch, criterion, value, **extra)
    assert facts["performance_wording_reviewed"] is True
    assert evaluate_numeric(rule, facts, facts_verified=True) is False
    text = numeric_explanation(rule, facts, "VIOLATED")
    assert shown in text and "Gợi ý sửa: " in text


@pytest.mark.parametrize(
    ("criterion", "value", "extra"),
    [
        ("TC_PV_GYC062_01", "30", {}),
        ("TC_PV_GYC064_01", "70", {}),
        ("TC_PV_GYC064_01", "60", {}),  # the seller's foreign capital is unknown
        ("TC_PV_GYC065_01", "95", {}),
        ("TC_PV_GYC062_01", "35", {"social": True}),
    ],
)
def test_a_schedule_within_the_limit_concludes_nothing(monkeypatch, criterion, value, extra):
    facts, _ = _bind(monkeypatch, criterion, value, **extra)
    assert facts == {}


def test_a_share_within_the_upkeep_margin_stays_open(monkeypatch):
    facts, rule = _bind(monkeypatch, "TC_PV_GYC064_01", "71")
    assert "numeric_binding_issue" in facts
    with pytest.raises(NumericInputError):
        evaluate_numeric(rule, facts, facts_verified=True)


def test_only_a_breach_brings_a_payment_rule_into_a_draft_review():
    receipt = {"criterion_targets": {"A": AGREED_BREACH, "B": OUTSIDE, "C": "CONTRACT_CONTENT"}}
    assert outside_reason(receipt, "A", "VIOLATED") is None
    assert outside_reason(receipt, "A", "SATISFIED") and outside_reason(receipt, "A")
    assert outside_reason(receipt, "B", "VIOLATED")
    assert outside_reason(receipt, "C", "SATISFIED") is None


def test_an_unknown_deposit_or_owner_matters_only_near_the_limit():
    rule = {
        "denominator": "contract_price",
        "scope": "FUTURE_COMMERCIAL",
        **RULES["TC_PV_GYC062_01"],
    }
    facts = {
        "numeric_scope": "FUTURE_COMMERCIAL",
        "contract_price": "100",
        "contract_price_unit": PERCENT_OF_PRICE,
        "first_payment_excluding_deposit": "25",
        "first_payment_excluding_deposit_unit": PERCENT_OF_PRICE,
    }
    with pytest.raises(NumericInputError):
        evaluate_numeric(rule, facts, facts_verified=True)
    facts["first_payment_excluding_deposit"] = "31"
    assert evaluate_numeric(rule, facts, facts_verified=True) is False
