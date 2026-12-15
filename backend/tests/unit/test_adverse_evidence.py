"""An adverse opinion without supporting quotes must not become a legal risk."""

import pytest
from legal_checker.modules.compliance.llm_observations import LLMObservationProvider
from legal_checker.shared.contracts.reasoning import ReasoningRequest
from test_criterion_reasoner import reasoning_case as reasoning_case
from test_llm_observations import FakeClient, semantic


@pytest.mark.parametrize("verdict", ["UNSUPPORTED", "UNCERTAIN"])
def test_adverse_recheck_rejects_opinion_without_turning_it_positive(reasoning_case, verdict):
    knowledge, data = reasoning_case
    client = FakeClient(
        [
            semantic(data, proposed_finding="VIOLATED"),
            {
                "verdict": verdict,
                "supporting_quote_ids": [],
                "explanation": "The actual quote does not establish the alleged prohibited act.",
            },
        ]
    )
    batch = LLMObservationProvider(client, verify_adverse_evidence=True).analyze(
        ReasoningRequest.model_validate(data), knowledge
    )
    result = batch.analyses[0]
    assert result.error_code == "ADVERSE_EVIDENCE_NOT_SUPPORTED"
    assert result.observation.proposed_finding == "UNKNOWN"
    assert result.proposal.proposed_finding == "VIOLATED"  # Raw opinion retained for review.
    assert result.adverse_evidence_review["verdict"] == verdict
    assert len(client.calls) == 2


@pytest.mark.parametrize("ids", [[], ["FOREIGN"], ["E1", "E1"]])
def test_supported_response_requires_real_unique_quote_ids(reasoning_case, ids):
    knowledge, data = reasoning_case
    client = FakeClient(
        [
            semantic(data, proposed_finding="VIOLATED"),
            {
                "verdict": "SUPPORTED",
                "supporting_quote_ids": ids,
                "explanation": "Claimed support.",
            },
        ]
    )
    batch = LLMObservationProvider(client, verify_adverse_evidence=True).analyze(
        ReasoningRequest.model_validate(data), knowledge
    )
    assert batch.analyses[0].error_code == "INVALID_ADVERSE_EVIDENCE_CHECK"
    assert batch.observations[0].proposed_finding == "UNKNOWN"


def test_support_check_cannot_approve_backend_gates(reasoning_case):
    knowledge, data = reasoning_case
    client = FakeClient(
        [
            semantic(data, proposed_finding="VIOLATED"),
            {
                "verdict": "SUPPORTED",
                "supporting_quote_ids": ["E1"],
                "explanation": "Offline synthetic quote/predicate agreement.",
            },
        ]
    )
    batch = LLMObservationProvider(client, verify_adverse_evidence=True).analyze(
        ReasoningRequest.model_validate(data), knowledge
    )
    result = batch.analyses[0]
    assert result.error_code is None
    assert result.adverse_evidence_review["verdict"] == "SUPPORTED"
    assert result.observation.proposed_finding == "UNKNOWN"  # No trusted backend review.
    assert not result.observation.gates.source_verified
    assert len(result.adverse_evidence_review["input_sha256"]) == 64


def test_adverse_recheck_receives_surrounding_chunk_context_and_repairs_once(reasoning_case):
    knowledge, data = reasoning_case
    client = FakeClient(
        [
            semantic(data, proposed_finding="VIOLATED"),
            {
                "verdict": "UNCERTAIN",
                "supporting_quote_ids": [],
                "explanation": "Cần thêm câu trước để rõ chủ thể.",
            },
            semantic(
                data,
                proposed_finding="VIOLATED",
                giai_thich="Đầy đủ chủ thể Bên Bán và hành vi bị cấm.",
            ),
            {
                "verdict": "SUPPORTED",
                "supporting_quote_ids": ["E1"],
                "explanation": "Đoạn gốc xác nhận đủ chủ thể và hành vi.",
            },
        ]
    )
    batch = LLMObservationProvider(
        client, verify_adverse_evidence=True, repair_invalid_batches=True, max_calls=5
    ).analyze(ReasoningRequest.model_validate(data), knowledge)
    assert batch.analyses[0].error_code is None
    assert len(client.calls) == 4
    recheck_payload = client.calls[1][1]["payload"]
    assert "surrounding_chunk_context" in recheck_payload
    assert "CHUNK_1" in recheck_payload["surrounding_chunk_context"]
    assert "ADVERSE_EVIDENCE_NOT_SUPPORTED" in client.calls[2][1]["instructions"]


def test_recheck_asks_whether_the_criterion_itself_is_breached():
    """Most VIOLATED rules end with a sentence shared by a whole group of criteria; a breach
    named there must still contradict the criterion's own proposition."""
    from legal_checker.modules.compliance.adverse_evidence import INSTRUCTIONS, PROMPT

    assert PROMPT == "C07_ADVERSE_EVIDENCE_V6"
    text = " ".join(INSTRUCTIONS.split())
    assert "quyết định là trái chính mệnh đề đó" in text
    assert "phạm vi của tiêu chí theo đúng ghi chú đó" in text
    assert "vẫn xét SUPPORTED" in text  # General consumer-protection rules keep their reach.


def test_the_second_reader_checks_the_finding_not_the_proposed_fix(reasoning_case):
    knowledge, data = reasoning_case
    client = FakeClient(
        [
            semantic(
                data,
                proposed_finding="VIOLATED",
                giai_thich="Điều 6 buộc trả đủ trước khi cấp giấy. Gợi ý sửa: sửa Điều 6.",
            ),
            {
                "verdict": "SUPPORTED",
                "supporting_quote_ids": ["E1"],
                "explanation": "Đoạn gốc xác nhận.",
            },
        ]
    )
    batch = LLMObservationProvider(client, verify_adverse_evidence=True).analyze(
        ReasoningRequest.model_validate(data), knowledge
    )
    asked = client.calls[1][1]["payload"]["proposed_explanation"]
    assert asked == "Điều 6 buộc trả đủ trước khi cấp giấy."
    assert batch.observations[0].giai_thich.endswith(
        "Gợi ý sửa: sửa Điều 6."
    )  # kept for the report
