"""Tests for data-driven policy packs and KnowledgeSnapshot overrides (C05/C07/C08)."""

from copy import deepcopy
from datetime import date
from types import SimpleNamespace

from legal_checker.modules.applicable_law.scope_resolver import (
    DEFAULT_PARTY_CAPACITY_CHECKS,
    CatalogScopeResolver,
)
from legal_checker.modules.compliance.conditional_review import (
    CONDITIONS,
    condition_result,
    condition_review_notes,
    condition_spec,
    interpretation_notes,
)
from legal_checker.modules.compliance.requirement_aggregator import (
    POLICY_CONDITIONS,
    POLICY_ID,
    POLICY_PRIORITY,
    aggregate,
)
from legal_checker.modules.legal_knowledge.policies import (
    load_aggregation_policy,
    load_conditional_review_policy,
    load_scope_policy,
)
from legal_checker.shared.contracts.common import Context
from legal_checker.shared.contracts.document_intelligence import ContractProfile, ProfileFields
from test_requirement_aggregator import AggregationKnowledge, findings_for


def test_default_policy_packs_load_without_hardcoded_drift():
    scope = load_scope_policy()
    assert scope.policy_id == "SCOPE_POLICY_V1"
    assert scope.law_2024_cutoff == date(2024, 8, 1)
    assert set(scope.party_capacity_checks) == set(DEFAULT_PARTY_CAPACITY_CHECKS)

    local = load_conditional_review_policy()
    assert local.policy_id == "DRAFT_LOCAL_CONDITIONS_V1"
    assert set(local.conditions) == set(CONDITIONS)
    assert "TC_PV_DS453_01" in local.interpretation_notes
    # The R15 catalogue renumbered the consumer rules; their reading notes must follow.
    notes = local.interpretation_notes
    for before, after in (("003", "018"), ("004", "017"), ("011", "026"), ("012", "027")):
        assert notes[f"TC_PV_GYC{after}_01"] == notes[f"TC_PV_HYC{before}_01"]
    # "Deemed received" notices are one issue, judged once: at the notice rule, not at each
    # rule that only asks for the parties' names and addresses.
    for key in (
        "TC_APT_COMMERCIAL_CONTENT_PARTIES",
        "TC_APT_HOUSING_CONTENT_PARTIES",
        "TC_PV_GYC005_02",
        "TC_PV_GYC081_01",
    ):
        assert "TC_PV_GYC186_01" in notes[key]
    # This rule also asks for registration, contact, account and tax code: not just the address.
    assert "mã số thuế" in notes["TC_PV_GYC081_01"]
    # Paying 100% before the certificate is judged at the payment cap, not at the due dates.
    for key in ("TC_APT_COMMERCIAL_CONTENT_TERM", "TC_APT_HOUSING_CONTENT_TERM"):
        assert "TC_PV_GYC100_01" in notes[key]
    assert "VIOLATED khi điều khoản coi một bên đã nhận được thông báo" in notes["TC_PV_GYC186_01"]

    agg = load_aggregation_policy(POLICY_ID)
    assert agg is not None
    assert agg.priority == POLICY_PRIORITY
    assert agg.conditions == POLICY_CONDITIONS
    assert load_aggregation_policy("NON_EXISTENT_POLICY") is None


def test_knowledge_snapshot_tables_override_scope_and_conditional_policies():
    snapshot = SimpleNamespace(
        tables={
            "scope_policies": [
                {
                    "policy_id": "SCOPE_COMMERCIAL_LEASE_V2",
                    "law_2024_cutoff": "2024-08-01",
                    "social_housing_maintenance_exception": "FAM_MAINTENANCE_ACCOUNT",
                    "post_2024_social_housing_excluded_groups": [],
                    "post_2024_social_housing_excluded_families": [],
                    "commercial_only_requirements": ["FAM_LEASE_ONLY"],
                    "party_capacity_checks": {
                        "LEASE_GROUP": [{"field": "ben_ban_la_ca_nhan", "op": "EQ", "value": "CO"}]
                    },
                }
            ],
            "local_condition_policies": [
                {
                    "policy_id": "LEASE_LOCAL_CONDITIONS_V2",
                    "conditions": {
                        "TC_LEASE_01": {
                            "question": "Có thỏa thuận đặt cọc thuê hay không?",
                            "applies_when_present": True,
                            "review_note": "Kiểm tra điều khoản đặt cọc thuê.",
                        }
                    },
                    "interpretation_notes": {
                        "TC_LEASE_01": "Áp dụng quy tắc thuê thương mại theo snapshot."
                    },
                }
            ],
            "loai_hop_dong": [{"loai_hop_dong_id": "THUE_NHA_O", "loai_cha_id": None}],
            "yeu_cau_phap_ly": [
                {
                    "requirement_id": "FAM_LEASE_ONLY",
                    "che_do_ket_hop": "ALL_MANDATORY",
                }
            ],
            "pham_vi_ap_dung": [
                {
                    "pham_vi_id": "PV_LEASE_1",
                    "requirement_id": "FAM_LEASE_ONLY",
                    "nhom_phien_ban": "LEASE_GROUP",
                    "loai_chu_the": "CAN_XAC_MINH_TU_CACH_CAC_BEN",
                    "dieu_kien_json": {
                        "all": [{"field": "loai_hop_dong_id", "op": "EQ", "value": "THUE_NHA_O"}]
                    },
                }
            ],
        },
        sha256="b" * 64,
    )

    spec = condition_spec("TC_LEASE_01", knowledge=snapshot)
    assert spec is not None and spec["policy_id"] == "LEASE_LOCAL_CONDITIONS_V2"
    assert condition_review_notes("TC_LEASE_01", knowledge=snapshot) == (
        "Kiểm tra điều khoản đặt cọc thuê."
    )
    assert condition_result("TC_LEASE_01", "ABSENT", knowledge=snapshot)[0] == "NO_MATCH"
    assert (
        interpretation_notes("TC_LEASE_01", knowledge=snapshot)
        == "Áp dụng quy tắc thuê thương mại theo snapshot."
    )

    ctx = Context(
        ca_id="CA_LEASE",
        phien_ban_id="DEPLOY",
        rule_version="R",
        legal_knowledge_version="L",
        knowledge_snapshot_sha256="b" * 64,
        run_id="RUN_1",
        trace_id="TRACE_1",
    )
    profile = ContractProfile(
        hop_dong_id="HD_LEASE",
        profile=ProfileFields(
            loai_hop_dong_id="THUE_NHA_O",
            ben_ban_la_ca_nhan=True,
            la_nha_o_xa_hoi=False,
        ),
    )
    [res] = CatalogScopeResolver().resolve(ctx, profile, snapshot)
    assert res.scope_status == "MATCH"
    assert "LEASE_GROUP" in res.scope_reason


def test_aggregation_supports_new_snapshot_policy_and_fails_closed_for_unknown():
    knowledge = AggregationKnowledge()
    new_policy_id = "AGG_THUE_V1"
    new_priority = ["PROVEN_VIOLATION=NON_COMPLIANT", "ALL_SATISFIED=COMPLIANT"]
    new_conditions = {"COMPLIANT": "all mandatory SATISFIED", "NON_COMPLIANT": "any VIOLATED"}
    knowledge.versions["VERSION_A"]["quy_tac_tong_hop_id"] = new_policy_id
    knowledge.aggregations[new_policy_id] = {
        "quy_tac_tong_hop_id": new_policy_id,
        "rule_version": "AGG_THUE_1.0",
        "dieu_kien_json": deepcopy(new_conditions),
        "thu_tu_uu_tien_json": deepcopy(new_priority),
        "trang_thai": "ENGINE_POLICY",
    }
    knowledge.tables = {
        "aggregation_policy_specs": [
            {
                "policy_id": new_policy_id,
                "trang_thai": "ENGINE_POLICY",
                "priority": deepcopy(new_priority),
                "conditions": deepcopy(new_conditions),
                "rules": {
                    "on_blocker": "INSUFFICIENT",
                    "on_violated": "NON_COMPLIANT",
                    "on_unknown": "INSUFFICIENT",
                    "on_all_missing": "NON_COMPLIANT",
                    "on_mixed_satisfied_missing": "PARTIAL",
                    "on_all_satisfied": "COMPLIANT",
                },
            }
        ]
    }
    context = Context(
        ca_id="CASE_A",
        phien_ban_id="DEPLOY_A",
        rule_version="DEPLOY_RULES",
        legal_knowledge_version="LEGAL_A",
        knowledge_snapshot_sha256=knowledge.sha256,
        run_id="RUN_A",
        trace_id="TRACE_A",
    )
    from legal_checker.shared.contracts.temporal import ApplicableRequirement

    requirement = ApplicableRequirement(
        yeu_cau_ca_id="CASE_REQUIREMENT_A",
        ca_id=context.ca_id,
        requirement_id="FAMILY_A",
        requirement_version_id="VERSION_A",
        scope_status="MATCH",
        version_status="RESOLVED",
        applicability_status="CONFIRMED",
        moc_ap_dung="2026-01-01",
        phien_ban_id=context.phien_ban_id,
    )
    [compliant] = aggregate(
        context,
        knowledge,
        findings_for((context, knowledge, requirement), ["SATISFIED", "SATISFIED", "SATISFIED"]),
        [requirement],
    )
    assert compliant.status == "COMPLIANT"
    assert compliant.rule_version == "AGG_THUE_1.0"

    # Unregistered policy still fails closed.
    knowledge.versions["VERSION_A"]["quy_tac_tong_hop_id"] = "AGG_UNKNOWN_V99"
    knowledge.aggregations["AGG_UNKNOWN_V99"] = {
        "quy_tac_tong_hop_id": "AGG_UNKNOWN_V99",
        "rule_version": "X",
        "dieu_kien_json": {},
        "thu_tu_uu_tien_json": [],
        "trang_thai": "ENGINE_POLICY",
    }
    [blocked] = aggregate(
        context,
        knowledge,
        findings_for((context, knowledge, requirement), ["SATISFIED", "SATISFIED", "SATISFIED"]),
        [requirement],
    )
    assert blocked.status == "INSUFFICIENT"
    assert "UNSUPPORTED_POLICY: AGG_UNKNOWN_V99" in blocked.requirement_snapshot_json["diagnostics"]
