"""Two duties a draft can already break in writing: the filing deadline and the transfer fee."""

from types import SimpleNamespace

import pytest
from legal_checker.modules.compliance import source_bindings
from legal_checker.modules.compliance.micro_nlg import numeric_explanation
from legal_checker.modules.compliance.numeric_rules import evaluate_numeric
from test_document_profile import _facts, _profile

TITLE = "HỢP ĐỒNG MUA BÁN CĂN HỘ CHUNG CƯ\n"
RULE = {
    "application_submission_max_days": 50,
    "start": "HANDOVER",
    "exception": "BUYER_VOLUNTARILY_SELF_FILES",
    "not_certificate_issuance_deadline": True,
}


def _read(sentence, name):
    _, profile = _profile(TITLE + sentence)
    fact = _facts(profile).get(name)
    return None if fact is None else fact.gia_tri_chuan_json


@pytest.mark.parametrize(
    ("sentence", "days"),
    [
        (
            "h) Trong thời hạn 180 ngày kể từ ngày bàn giao căn hộ, Bên bán nộp hồ sơ đề nghị cấp "
            "Giấy chứng nhận cho Bên mua.",
            180,
        ),
        (
            "i) Trong thời hạn 50 (năm mươi)24 ngày, kể từ ngày bàn giao Căn Hộ, thực hiện thủ tục "
            "đề nghị cơ quan nhà nước có thẩm quyền cấp Giấy Chứng Nhận cho Bên Mua, trừ trường "
            "hợp Bên Mua tự nguyện làm thủ tục đề nghị cấp Giấy Chứng Nhận.",
            50,
        ),
        (
            "Trừ trường hợp Bên Mua tự nguyện làm thủ tục, trong thời hạn 3 tháng kể từ ngày bàn "
            "giao căn hộ, Bên Bán nộp hồ sơ đề nghị cấp Giấy chứng nhận.",
            90,
        ),
        # The buyer files, the authority issues, or the time runs from something else.
        (
            "Trong thời hạn 180 ngày kể từ ngày bàn giao căn hộ, Bên mua tự làm thủ tục đề nghị "
            "cấp Giấy chứng nhận.",
            None,
        ),
        ("Giấy chứng nhận được cấp trong thời hạn 180 ngày kể từ ngày bàn giao căn hộ.", None),
        (
            "Trong thời hạn 90 ngày kể từ ngày nhận được thông báo, Bên bán nộp hồ sơ đề nghị cấp "
            "Giấy chứng nhận.",
            None,
        ),
    ],
)
def test_the_filing_deadline_is_read_only_where_the_seller_files_after_handover(sentence, days):
    value = _read(sentence, "certificate_filing_days")
    assert (None if value is None else int(float(value))) == days


@pytest.mark.parametrize(
    ("sentence", "charged"),
    [
        (
            "Bên mua phải nộp cho Bên bán phí chuyển nhượng hợp đồng bằng 2% giá bán căn hộ thì "
            "Bên bán mới làm thủ tục xác nhận.",
            True,
        ),
        ("Bên bán được thu phí xác nhận chuyển nhượng hợp đồng là 10.000.000 đồng.", True),
        ("Khi chuyển nhượng hợp đồng, Bên mua phải trả cho Bên bán 2% giá bán.", True),
        (
            "Bên bán không được thu thêm bất kỳ một khoản phí chuyển nhượng hợp đồng nào khi làm "
            "thủ tục xác nhận việc chuyển nhượng hợp đồng cho Bên mua.",
            None,
        ),
        ("Bên mua nộp thuế, phí chuyển nhượng hợp đồng cho Nhà nước theo quy định.", None),
        (
            "Trước khi chuyển nhượng hợp đồng, Bên mua thanh toán cho Bên bán phí quản lý vận "
            "hành còn nợ.",
            None,
        ),
        (
            "Bên Mua thanh toán cho Bên Bán 20% Giá Bán Căn hộ ngay sau khi ký Hợp Đồng, kể cả "
            "trường hợp nhận chuyển nhượng.",
            None,
        ),
    ],
)
def test_only_a_fee_the_seller_takes_for_the_transfer_counts(sentence, charged):
    assert _read(sentence, "transfer_fee_charged") is charged


def _bind(monkeypatch, days):
    monkeypatch.setattr(
        source_bindings, "load_decision_rule", lambda *_: (None, {"numeric_rule": RULE}, [])
    )
    record = SimpleNamespace(facts={"performance_wording_reviewed": True})
    source_bindings.bind_filing_deadline(
        record,
        {"tieu_chi_id": "TC_PV_APT_CERTIFICATE_50D_2024_01"},
        {"certificate_filing_days": (days, ())},
        None,
    )
    return record.facts


def test_a_longer_filing_deadline_is_a_breach_in_plain_words(monkeypatch):
    facts = _bind(monkeypatch, "180")
    assert evaluate_numeric(RULE, facts, facts_verified=True) is False
    text = numeric_explanation(RULE, facts, "VIOLATED")
    assert "tới 180 ngày" in text and "tối đa 50 ngày" in text and "Gợi ý sửa" in text


def test_a_lawful_filing_deadline_concludes_nothing(monkeypatch):
    assert _bind(monkeypatch, "50") == {}


def test_a_transfer_fee_is_named_only_when_the_contract_charges_one():
    criterion = {"tieu_chi_id": "TC_PV_GYC156_01"}
    record = SimpleNamespace(facts={"performance_wording_reviewed": True})
    source_bindings.bind_worded_breach(record, criterion, {"transfer_fee_charged": (True, ())})
    assert record.facts["numeric_fact_source"] == "transfer_fee_charged"
    silent = SimpleNamespace(facts={})
    source_bindings.bind_worded_breach(silent, criterion, {})
    assert silent.facts == {}
