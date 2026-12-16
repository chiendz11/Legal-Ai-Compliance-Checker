"""What the uploader declares fills gaps in scope resolution only, never the contract's facts."""

from types import SimpleNamespace

import pytest
from legal_checker.modules.applicable_law.declared_facts import DeclaredFactsScopeResolver
from legal_checker.modules.applicable_law.scope_resolver import CatalogScopeResolver
from legal_checker.shared.contracts.assessment import AssessmentTiming, DeclaredFacts
from legal_checker.shared.contracts.document_intelligence import ContractProfile, ExtractedFact
from pydantic import ValidationError

CONSUMER = "TIEU_DUNG_KHONG_THUONG_MAI"


def catalog(**condition):
    check = {"field": "muc_dich_giao_dich", "op": "EQ", "value": CONSUMER}
    return SimpleNamespace(
        tables={
            "loai_hop_dong": [],
            "yeu_cau_phap_ly": [{"requirement_id": "FAM", "che_do_ket_hop": "ALL_MANDATORY"}],
            "pham_vi_ap_dung": [
                {
                    "pham_vi_id": "PV",
                    "requirement_id": "FAM",
                    "nhom_phien_ban": "NTD",
                    "dieu_kien_json": {"all": [check], **condition},
                }
            ],
        }
    )


def resolve(declared, knowledge=None, *, stated=None, facts=()):
    profile = ContractProfile(
        hop_dong_id="HD", profile={"muc_dich_giao_dich": stated}, facts=list(facts)
    )
    before = profile.model_dump()
    resolver = DeclaredFactsScopeResolver(CatalogScopeResolver(), DeclaredFacts(**declared))
    [row] = resolver.resolve(SimpleNamespace(ca_id="CA"), profile, knowledge or catalog())
    assert profile.model_dump() == before
    return row


def test_a_declaration_settles_scope_and_is_recorded_as_declared():
    assert resolve({}).scope_status == "UNKNOWN"
    row = resolve({"muc_dich_giao_dich": CONSUMER})
    assert row.scope_status == "MATCH"
    snapshot = row.profile_snapshot_json
    assert snapshot["profile"]["muc_dich_giao_dich"] is None  # still not a contract fact
    assert snapshot["declared_facts"] == {
        "source": "C01_DECLARED",
        "values": {"muc_dich_giao_dich": CONSUMER},
    }
    assert resolve({"muc_dich_giao_dich": "KINH_DOANH"}).scope_status == "NO_MATCH"


def test_the_contract_is_never_overridden():
    stated = resolve({"muc_dich_giao_dich": "KINH_DOANH"}, stated=CONSUMER)
    assert stated.scope_status == "MATCH" and "declared_facts" not in stated.profile_snapshot_json
    conflict = ExtractedFact(
        trich_xuat_id="X",
        ten_truong="profile.muc_dich_giao_dich",
        trang_thai="CONFLICT",
        phuong_phap="TEST",
    )
    assert resolve({"muc_dich_giao_dich": CONSUMER}, facts=[conflict]).scope_status == "UNKNOWN"


def test_a_rule_that_requires_contract_evidence_does_not_accept_a_declaration():
    strict = catalog(scope_confirmed_requires_validated_facts=True)
    assert resolve({"muc_dich_giao_dich": CONSUMER}, strict) == resolve({}, strict)


def test_cases_without_a_declaration_keep_their_stored_form():
    old = {"ngay_danh_gia": "2026-10-12", "moc_ap_dung": None, "loai_moc_ap_dung": None}
    assert AssessmentTiming.model_validate(old).model_dump(mode="json") == old
    with pytest.raises(ValidationError):
        DeclaredFacts(ben_ban_la_chu_dau_tu="CO")


def test_extended_declared_facts_and_strict_booleans():
    extended = DeclaredFacts(
        muc_dich_giao_dich=CONSUMER,
        ben_ban_la_chu_dau_tu=True,
        la_nha_xay_moi=True,
        tinh_trang_tai_san="HINH_THANH_TRONG_TUONG_LAI",
        la_nha_o_xa_hoi=False,
    )
    assert extended.la_nha_xay_moi is True
    assert extended.tinh_trang_tai_san == "HINH_THANH_TRONG_TUONG_LAI"
    assert extended.la_nha_o_xa_hoi is False
    with pytest.raises(ValidationError):
        DeclaredFacts(la_nha_xay_moi="CO")
    with pytest.raises(ValidationError):
        DeclaredFacts(la_nha_o_xa_hoi=1)
