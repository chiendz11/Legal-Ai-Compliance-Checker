"""Lawyer triage context: Article 83(5) verification, contract-evidence precedence & intake."""

import json
from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest
from legal_checker.api.v1.review_requests import ReviewRequestCreate
from legal_checker.api.v1.schemas import CaseTriageRequest, TransitionDecisionInput
from legal_checker.modules.applicable_law.catalog_policy import (
    CUTOFF,
    ELIGIBILITY_FACT,
    selection_date,
)
from legal_checker.modules.applicable_law.temporal_resolver import CatalogTemporalResolver
from legal_checker.shared.contracts.assessment import (
    AssessmentCase,
    AssessmentTiming,
    ClientIntake,
    VerifiedTransitionFact,
)
from legal_checker.shared.contracts.common import Context, DeploymentPin
from legal_checker.shared.contracts.document_intelligence import (
    SALE_NOTICE_DATE,
    ContractProfile,
    ExtractedFact,
    ProfileEvidence,
    ProfileTimeMarker,
)
from legal_checker.shared.contracts.scope import ScopeResolution
from pydantic import ValidationError


def _policy_json(grandfathering: str = "NONE") -> str:
    return json.dumps(
        {
            "policy_id": "LEGAL_VERSION_POLICY_V1",
            "review_scope": "CONTRACT_AT_CONCLUSION",
            "selection_marker": "SIGNING",
            "performance_events": [],
            "transition": "KDBDS_83",
            "grandfathering": grandfathering,
            "source_article_ids": ["ART_VBPL005_83"],
            "source_urls": ["https://example.invalid/law"],
            "criteria_ready": True,
            "notes": "Test KDBDS 83 policy.",
        }
    )


def _kdbds_snapshot():
    return SimpleNamespace(
        sha256="a" * 64,
        articles={},
        versions={
            "VER_2023": {
                "requirement_version_id": "VER_2023",
                "requirement_id": "REQ_TEST",
                "nhom_phien_ban": "KDBDS",
                "loai_moc_ap_dung": "SIGNING",
                "hieu_luc_tu": date(2024, 8, 1),
                "hieu_luc_den": None,
                "quy_tac_chuyen_tiep": _policy_json("NONE"),
            },
            "VER_2014": {
                "requirement_version_id": "VER_2014",
                "requirement_id": "REQ_TEST",
                "nhom_phien_ban": "KDBDS",
                "loai_moc_ap_dung": "SIGNING",
                "hieu_luc_tu": date(2015, 7, 1),
                "hieu_luc_den": date(2024, 8, 1),
                "quy_tac_chuyen_tiep": _policy_json("SALE_PROCEDURE_ONLY"),
            },
        },
    )


def _future_profile(facts=(), evidence=()) -> ContractProfile:
    return ContractProfile(
        hop_dong_id="HD_T1",
        profile={
            "tinh_trang_tai_san": "HINH_THANH_TRONG_TUONG_LAI",
            "ngay_giao_ket": date(2024, 9, 1),
        },
        time_markers=[
            ProfileTimeMarker(
                moc_id="M1",
                loai_moc="SIGNING",
                ngay=date(2024, 9, 1),
                trang_thai="EXTRACTED",
            )
        ],
        facts=list(facts),
        evidence=list(evidence),
    )


def _scope_row() -> ScopeResolution:
    return ScopeResolution(
        yeu_cau_ca_id="YCC_1",
        ca_id="CA_T1",
        requirement_id="REQ_TEST",
        nhom_phien_ban="KDBDS",
        scope_status="MATCH",
        scope_reason="matched",
        dieu_kien_snapshot_json={"group_status": {"KDBDS": "MATCH"}},
    )


def _case_with(verified_transitions: dict[str, VerifiedTransitionFact]) -> AssessmentCase:
    return AssessmentCase(
        ca_id="CA_T1",
        hop_dong_id="HD_T1",
        source={
            "tep_id": "T1",
            "object_uri": "upload://a.pdf",
            "mime_type": "application/pdf",
            "sha256": "b" * 64,
        },
        assessment_context=AssessmentTiming(
            ngay_danh_gia=date(2024, 9, 1),
            review_mode="DRAFT_REVIEW",
            verified_transitions=verified_transitions,
        ),
        deployment=DeploymentPin(
            phien_ban_id="V1", rule_version="R1", legal_knowledge_version="K1"
        ),
        tenant_id="TENANT",
        created_by="luatsu.demo",
    )


def test_lawyer_verified_transition_resolves_kdbds_83_and_records_provenance():
    knowledge = _kdbds_snapshot()
    profile = _future_profile()
    ctx = Context(
        ca_id="CA_T1",
        phien_ban_id="V1",
        rule_version="R1",
        legal_knowledge_version="K1",
        knowledge_snapshot_sha256="a" * 64,
        run_id="RUN_1",
        trace_id="TRACE_1",
    )

    # Without lawyer verification: stays UNKNOWN waiting for Article 83(5).
    unresolved = CatalogTemporalResolver(case=_case_with({})).resolve(
        ctx, profile, [_scope_row()], knowledge
    )[0]
    assert unresolved.applicability_status == "UNKNOWN"
    assert "transition fact required" in unresolved.reason["version"]

    # With lawyer verification = False (not eligible before 01/08/2024 -> Law 2023 applies).
    verified = VerifiedTransitionFact(
        value=False,
        basis_note="Đã đối chiếu Công văn 123/SXD cấp ngày 10/08/2024.",
        verified_by="luatsu.demo",
        verified_at=datetime(2026, 12, 15, 8, 0, tzinfo=timezone.utc),
    )
    resolved = CatalogTemporalResolver(case=_case_with({ELIGIBILITY_FACT: verified})).resolve(
        ctx, profile, [_scope_row()], knowledge
    )[0]
    assert resolved.applicability_status == "CONFIRMED"
    assert resolved.requirement_version_id == "VER_2023"
    assert "Công văn 123/SXD" in resolved.reason["lawyer_verified_transition"]
    assert (
        resolved.nguon_snapshot_json["lawyer_verified_transition"]["verified_by"] == "luatsu.demo"
    )


def test_contract_sale_notice_takes_precedence_over_lawyer_transition():
    ev = ProfileEvidence(
        bang_chung_id="E1",
        doan_id="D1",
        ky_tu_bat_dau=0,
        ky_tu_ket_thuc=20,
        trich_dan="Công văn ngày 15/06/2024",
    )
    fact = ExtractedFact(
        trich_xuat_id="F1",
        ten_truong=ELIGIBILITY_FACT,
        gia_tri_raw="15/06/2024",
        gia_tri_chuan_json=True,
        trang_thai="DERIVED_REVIEW_PENDING",
        phuong_phap=SALE_NOTICE_DATE,
        evidence_ids=["E1"],
    )
    profile = _future_profile(facts=[fact], evidence=[ev])
    lawyer_false = {
        ELIGIBILITY_FACT: VerifiedTransitionFact(
            value=False,
            basis_note="Lawyer note overridden by contract.",
            verified_by="luatsu.demo",
            verified_at=datetime(2026, 12, 15, 8, 0, tzinfo=timezone.utc),
        )
    }
    # Policy with SALE_PROCEDURE_ONLY should still take contract's True -> CUTOFF - 1 day!
    from legal_checker.modules.applicable_law.catalog_policy import read_policy

    p2014 = read_policy(_kdbds_snapshot().versions["VER_2014"])
    day, issue = selection_date(
        profile, date(2024, 9, 1), [p2014], verified_transitions=lawyer_false
    )
    assert issue is None
    assert day < CUTOFF


def test_client_intake_and_triage_validation():
    # Backward compatibility: ReviewRequestCreate without client_intake works.
    req = ReviewRequestCreate(consent_shared=True, client_note="Check")
    assert req.client_intake == ClientIntake()

    # ClientIntake stores dynamic facts & document list cleanly.
    rich = ReviewRequestCreate(
        consent_shared=True,
        client_intake=ClientIntake(
            muc_dich_giao_dich="TIEU_DUNG_KHONG_THUONG_MAI",
            da_ky_hop_dong=False,
            da_dat_coc_hoac_dong_tien=True,
            giay_to_kem_theo=["THONG_BAO_DU_DIEU_KIEN_BAN", "PHIEU_DAT_COC_BIEN_NHAN"],
        ),
    )
    assert rich.client_intake.da_dat_coc_hoac_dong_tien is True

    # Invalid strict bool is rejected in TransitionDecisionInput / CaseTriageRequest.
    with pytest.raises(ValidationError):
        CaseTriageRequest(
            future_sale_eligible_before_20240801=TransitionDecisionInput(
                value="CO", basis_note="ok"
            )
        )
