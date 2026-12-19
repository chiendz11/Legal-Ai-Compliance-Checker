"""Unit tests for C07 OR-fusion FDR deferral and criterion-type prompt routing."""

from __future__ import annotations

import json
import re
from copy import deepcopy
from types import SimpleNamespace

from legal_checker.modules.compliance.llm_observations import (
    INSTRUCTIONS,
    INSTRUCTIONS_CONDITIONAL_DEFAULT,
    INSTRUCTIONS_MANDATORY_CONTENT,
    INSTRUCTIONS_PROHIBITED_CLAUSE,
    PROMPT_VERSION,
    LLMObservationProvider,
    _repair_instructions,
    instructions_for_criterion,
)
from legal_checker.shared.contracts.reasoning import Observation, ReasoningRequest
from legal_checker.shared.llm.types import LlmResponse
from legal_checker.workflows.integrated import (
    resolve_fdr_fallback_observation,
    select_fdr_absent_fallbacks,
)
from test_criterion_reasoner import reasoning_case as reasoning_case


class _CaptureClient:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.calls = []

    def complete(self, context, **kwargs):
        self.calls.append((context.model_dump(), deepcopy(kwargs)))
        value = next(self.responses)
        return LlmResponse(
            content=value if isinstance(value, str) else json.dumps(value, ensure_ascii=False),
            model_version="SYNTHETIC_FAKE_MODEL",
            request_id="memory-request",
        )


def test_select_fdr_absent_fallbacks_defers_on_risk_and_consistency_signals():
    knowledge = SimpleNamespace(
        criteria={
            "TC_PROHIB_RISK": {"loai_kiem_tra": "PROHIBITED_CLAUSE"},
            "TC_PROHIB_CONS": {"loai_kiem_tra": "PROHIBITED_CLAUSE"},
            "TC_MAND_CONS": {"loai_kiem_tra": "NOI_DUNG_BAT_BUOC"},
            "TC_CLEAN": {"loai_kiem_tra": "PROHIBITED_CLAUSE"},
        }
    )
    docs = [
        Observation(
            tieu_chi_id="TC_PROHIB_RISK",
            proposed_finding="SATISFIED",
            giai_thich="FDR absent",
            prompt_version="C07_FULL_DOCUMENT_REVIEW_V10",
        ),
        Observation(
            tieu_chi_id="TC_PROHIB_CONS",
            proposed_finding="SATISFIED",
            giai_thich="FDR absent",
            prompt_version="C07_FULL_DOCUMENT_REVIEW_V10",
        ),
        Observation(
            tieu_chi_id="TC_MAND_CONS",
            proposed_finding="MISSING",
            giai_thich="FDR absent",
            prompt_version="C07_FULL_DOCUMENT_REVIEW_V10",
        ),
        Observation(
            tieu_chi_id="TC_CLEAN",
            proposed_finding="SATISFIED",
            giai_thich="FDR absent",
            prompt_version="C07_FULL_DOCUMENT_REVIEW_V10",
        ),
    ]
    fdr_decisions = {
        cid: {"review_target": "LEGAL_PREDICATE", "assessment": "ABSENT"}
        for cid in knowledge.criteria
    }

    # Baseline without signals or selected C06 witnesses: nothing is deferred.
    prohib_base, mand_base = select_fdr_absent_fallbacks(
        docs, set(), fdr_decisions, knowledge, client_configured=True
    )
    assert prohib_base == {}
    assert mand_base == {}

    # With risk_signal_cids / consistency_signal_cids (OR-fusion), signaled criteria defer.
    prohib, mand = select_fdr_absent_fallbacks(
        docs,
        set(),
        fdr_decisions,
        knowledge,
        client_configured=True,
        risk_signal_cids={"TC_PROHIB_RISK"},
        consistency_signal_cids={"TC_PROHIB_CONS", "TC_MAND_CONS"},
    )
    assert set(prohib) == {"TC_PROHIB_RISK", "TC_PROHIB_CONS"}
    assert set(mand) == {"TC_MAND_CONS"}

    # Even in escalation-only mode (client_configured=False, escalation_configured=True),
    # signaled criteria still defer while C06-only mandatory criteria stay guarded.
    prohib_esc, mand_esc = select_fdr_absent_fallbacks(
        docs,
        {"TC_CLEAN"},
        fdr_decisions,
        knowledge,
        client_configured=False,
        escalation_configured=True,
        risk_signal_cids={"TC_PROHIB_RISK"},
        consistency_signal_cids={"TC_MAND_CONS"},
    )
    assert set(prohib_esc) == {"TC_PROHIB_RISK", "TC_CLEAN"}
    assert set(mand_esc) == {"TC_MAND_CONS"}


def test_resolve_fdr_fallback_keeps_unknown_on_unsupported_prohibited_when_signaled():
    fdr_prohib = Observation(
        tieu_chi_id="TC_P",
        proposed_finding="SATISFIED",
        giai_thich="FDR absent",
        prompt_version="C07_FULL_DOCUMENT_REVIEW_V10",
    )
    sem_open = Observation(
        tieu_chi_id="TC_P",
        proposed_finding="UNKNOWN",
        giai_thich="ADVERSE_EVIDENCE_NOT_SUPPORTED",
    )
    kw = {"prohibited_fallbacks": {"TC_P": fdr_prohib}, "mandatory_fallbacks": {}}

    # Without risk/consistency signals: keeps baseline revert to FDR SATISFIED.
    assert (
        resolve_fdr_fallback_observation(sem_open, row_err="ADVERSE_EVIDENCE_NOT_SUPPORTED", **kw)
        is fdr_prohib
    )
    # With risk_signal_cids: stays UNKNOWN for lawyer review instead of hiding a flagged risk.
    assert (
        resolve_fdr_fallback_observation(
            sem_open,
            row_err="ADVERSE_EVIDENCE_NOT_SUPPORTED",
            risk_signal_cids={"TC_P"},
            **kw,
        )
        is sem_open
    )
    # With consistency_signal_cids: stays UNKNOWN for lawyer review.
    assert (
        resolve_fdr_fallback_observation(
            sem_open,
            row_err="ADVERSE_EVIDENCE_NOT_SUPPORTED",
            consistency_signal_cids={"TC_P"},
            **kw,
        )
        is sem_open
    )
    # State form safeguard STILL resolves cleanly to FDR SATISFIED even with signals.
    assert (
        resolve_fdr_fallback_observation(
            sem_open,
            row_err="STATE_FORM_WORDING",
            risk_signal_cids={"TC_P"},
            **kw,
        )
        is fdr_prohib
    )


def test_instructions_for_criterion_routes_compact_few_shot_prompts():
    assert PROMPT_VERSION == "C07_SEMANTIC_V27"
    assert (
        instructions_for_criterion({"loai_kiem_tra": "PROHIBITED_CLAUSE"})
        is INSTRUCTIONS_PROHIBITED_CLAUSE
    )
    assert (
        instructions_for_criterion({"loai_kiem_tra": "NOI_DUNG_BAT_BUOC"})
        is INSTRUCTIONS_MANDATORY_CONTENT
    )
    assert (
        instructions_for_criterion({"loai_kiem_tra": "CONTRACT_CONTENT"})
        is INSTRUCTIONS_MANDATORY_CONTENT
    )
    assert (
        instructions_for_criterion({"loai_kiem_tra": "DOI_CHIEU_CO_DIEU_KIEN"})
        is INSTRUCTIONS_CONDITIONAL_DEFAULT
    )
    assert instructions_for_criterion(None) is INSTRUCTIONS
    assert instructions_for_criterion({"loai_kiem_tra": "UNKNOWN_TYPE"}) is INSTRUCTIONS

    routed = (
        INSTRUCTIONS_PROHIBITED_CLAUSE,
        INSTRUCTIONS_MANDATORY_CONTENT,
        INSTRUCTIONS_CONDITIONAL_DEFAULT,
    )
    assert len(set(routed)) == 3
    for prompt in routed:
        assert len(prompt) < len(INSTRUCTIONS)
        assert "VÍ DỤ ĐỐI CHIẾU" in prompt
        assert "VIOLATED" in prompt and "SATISFIED" in prompt
        assert not re.search(r"\bTC_PV_", prompt)
        examples = re.findall(r"-> (\{.*?\n.*?\[\]\})", prompt, flags=re.DOTALL)
        assert examples
        from legal_checker.modules.compliance.llm_contracts import SemanticProposal

        for raw_json in examples:
            parsed = SemanticProposal.model_validate_json(raw_json)
            assert parsed.evidence and parsed.evidence[0].doan_id == "D1"


def test_provider_analyze_and_repair_send_routed_instructions(reasoning_case):
    knowledge, data = reasoning_case
    base_data = deepcopy(data)

    for loai, expected_prompt in (
        ("PROHIBITED_CLAUSE", INSTRUCTIONS_PROHIBITED_CLAUSE),
        ("NOI_DUNG_BAT_BUOC", INSTRUCTIONS_MANDATORY_CONTENT),
        ("DOI_CHIEU_CO_DIEU_KIEN", INSTRUCTIONS_CONDITIONAL_DEFAULT),
    ):
        case_data = deepcopy(base_data)
        case_data["payload"]["observations"] = []
        knowledge.criteria["CRITERION_1"]["loai_kiem_tra"] = loai
        chunk_id = case_data["payload"]["chunks"][0]["doan_id"]
        quote = case_data["payload"]["chunks"][0]["noi_dung"]
        proposal = {
            "tieu_chi_id": "CRITERION_1",
            "proposed_finding": "SATISFIED",
            "giai_thich": "Synthetic routed prompt check.",
            "checked_conditions": ["Reviewed clause"],
            "missing_conditions": [],
            "verification_requirements": [],
            "evidence": [{"doan_id": chunk_id, "trich_dan": quote, "ky_tu_bat_dau": None}],
            "external_evidence_ids": [],
            "candidate_facts": [],
        }
        client = _CaptureClient([proposal])
        LLMObservationProvider(client).analyze(
            ReasoningRequest.model_validate(case_data), knowledge
        )
        assert client.calls[0][1]["instructions"] == expected_prompt
        repair = _repair_instructions(
            "QUOTE_MISMATCH",
            {"external_registry_metadata_only": [], "criterion": {"loai_kiem_tra": loai}},
        )
        assert repair.startswith(expected_prompt)
