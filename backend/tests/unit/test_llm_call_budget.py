"""The C07 call budget goes to backend-verified criteria first and may run concurrently."""

import threading
from copy import deepcopy

import pytest
from legal_checker.modules.compliance.llm_observations import LLMObservationProvider
from legal_checker.shared.contracts.reasoning import ReasoningRequest
from test_criterion_reasoner import reasoning_case as reasoning_case
from test_llm_observations import FakeClient, prior_verification, semantic


def two_criteria(knowledge, data):
    """Add CRITERION_2 with its own chunk and C06 selection to the one-criterion fixture."""
    second = deepcopy(knowledge.criteria["CRITERION_1"])
    second.update(tieu_chi_id="CRITERION_2", thu_tu=2)
    knowledge.criteria["CRITERION_2"] = second
    knowledge.tables["tieu_chi_danh_gia"].append(second)
    for finding in ("SATISFIED", "VIOLATED", "MISSING", "UNKNOWN"):
        rule = deepcopy(knowledge.decision("CRITERION_1", finding))
        rule.update(tieu_chi_id="CRITERION_2", quy_tac_id="RULE_2_" + finding)
        knowledge.tables["quy_tac_quyet_dinh"].append(rule)
    chunk = deepcopy(data["payload"]["chunks"][0])
    chunk.update(doan_id="CHUNK_2", noi_dung="Second criterion evidence only.")
    data["payload"]["chunks"].append(chunk)
    retrieval = deepcopy(data["payload"]["retrieval"][0])
    retrieval.update(truy_xuat_id="C06_2", tieu_chi_id="CRITERION_2", doan_id="CHUNK_2")
    data["payload"]["retrieval"].append(retrieval)
    return semantic(
        data,
        tieu_chi_id="CRITERION_2",
        evidence=[{"doan_id": "CHUNK_2", "trich_dan": chunk["noi_dung"], "ky_tu_bat_dau": None}],
    )


class ByCriterionClient(FakeClient):
    """Answers by the criterion in the payload, so call order does not matter."""

    def __init__(self, proposals, barrier=None):
        super().__init__([])
        self.proposals = proposals
        self.barrier = barrier
        self.lock = threading.Lock()

    def complete(self, context, **kwargs):
        if self.barrier is not None:
            self.barrier.wait(timeout=5)  # both calls must be in flight at once
        criterion = kwargs["payload"]["criterion"]["tieu_chi_id"]
        with self.lock:
            self.responses = iter([self.proposals[criterion]])
            return super().complete(context, **kwargs)


def test_verified_criteria_get_the_budget_first(reasoning_case):
    knowledge, data = reasoning_case
    proposal_2 = two_criteria(knowledge, data)
    request = ReasoningRequest.model_validate(data)
    client = FakeClient([proposal_2])
    batch = LLMObservationProvider(
        client,
        max_calls=1,
        verifications=[
            prior_verification(request).model_copy(update={"tieu_chi_id": "CRITERION_2"})
        ],
    ).analyze(request, knowledge)
    assert [kw["payload"]["criterion"]["tieu_chi_id"] for _, kw in client.calls] == ["CRITERION_2"]
    # Records keep checklist order; the unverified criterion is the one left over.
    assert [a.tieu_chi_id for a in batch.analyses] == ["CRITERION_1", "CRITERION_2"]
    assert batch.analyses[0].error_code == "CALL_LIMIT"
    assert batch.analyses[1].origin == "OPENAI"


def test_parallel_calls_give_the_same_records_as_sequential(reasoning_case):
    knowledge, data = reasoning_case
    proposal_2 = two_criteria(knowledge, data)
    request = ReasoningRequest.model_validate(data)
    proposals = {"CRITERION_1": semantic(data), "CRITERION_2": proposal_2}
    sequential = LLMObservationProvider(ByCriterionClient(proposals), max_calls=2).analyze(
        request, knowledge
    )
    parallel_client = ByCriterionClient(proposals, barrier=threading.Barrier(2))
    parallel = LLMObservationProvider(parallel_client, max_calls=2, max_parallel_calls=4).analyze(
        request, knowledge
    )
    assert len(parallel_client.calls) == 2
    assert [a.model_dump() for a in parallel.analyses] == [
        a.model_dump() for a in sequential.analyses
    ]


class FollowUpClient(FakeClient):
    """CRITERION_1 needs a recheck of its adverse answer, CRITERION_2 a repair."""

    def __init__(self, data, proposal_2, together=1):
        super().__init__([])
        self.adverse = semantic(data, proposed_finding="VIOLATED")
        self.fixed = proposal_2
        self.lock = threading.Lock()
        # With together=2 the first recheck and the other repair must be in flight at once.
        self.first_follow_ups = threading.Barrier(together)
        self.followed = set()

    def complete(self, context, **kwargs):
        version = kwargs["prompt_version"]
        if ("ADVERSE" in version or version.endswith("_REPAIR")) and version not in self.followed:
            self.followed.add(version)
            self.first_follow_ups.wait(timeout=5)
        if "ADVERSE" in version:
            answer = {
                "verdict": "UNSUPPORTED",
                "supporting_quote_ids": [],
                "explanation": "The quote does not establish the alleged act.",
            }
        elif kwargs["payload"]["criterion"]["tieu_chi_id"] == "CRITERION_1":
            answer = self.adverse
        else:
            answer = self.fixed if version.endswith("_REPAIR") else "not json"
        with self.lock:
            self.responses = iter([answer])
            return super().complete(context, **kwargs)


@pytest.mark.parametrize(
    ("budget", "together", "second_error"),
    # With 3, the first repair takes the last of the budget, whatever the order of the answers.
    [(4, 2, None), (3, 1, "INVALID_SCHEMA")],
)
def test_repairs_and_adverse_rechecks_also_run_in_parallel(
    reasoning_case, budget, together, second_error
):
    knowledge, data = reasoning_case
    proposal_2 = two_criteria(knowledge, data)
    request = ReasoningRequest.model_validate(data)

    def analyze(client, parallel):
        return LLMObservationProvider(
            client,
            max_calls=budget,
            repair_invalid_batches=True,
            verify_adverse_evidence=True,
            max_parallel_calls=parallel,
        ).analyze(request, knowledge)

    one, many = FollowUpClient(data, proposal_2), FollowUpClient(data, proposal_2, together)
    expected, got = analyze(one, 1), analyze(many, 4)
    errors = [a.error_code for a in expected.analyses]
    assert errors == ["ADVERSE_EVIDENCE_NOT_SUPPORTED", second_error]
    assert [a.model_dump() for a in got.analyses] == [a.model_dump() for a in expected.analyses]
    assert len(many.calls) == len(one.calls)


@pytest.mark.parametrize("value", [0, -1, 1.5])
def test_parallel_setting_must_be_a_positive_integer(value):
    with pytest.raises(ValueError):
        LLMObservationProvider(max_parallel_calls=value)


def _voted(data, knowledge, *answers, max_calls=10):
    client = FakeClient([a if isinstance(a, str) else semantic(data, **a) for a in answers])
    batch = LLMObservationProvider(client, votes=3, max_calls=max_calls).analyze(
        ReasoningRequest.model_validate(data), knowledge
    )
    return len(client.calls), batch.analyses[0]


UNSURE = {"proposed_finding": "UNKNOWN", "evidence": []}


def test_two_equal_answers_need_no_third(reasoning_case):
    knowledge, data = reasoning_case
    assert _voted(data, knowledge, {}, {})[0] == 2
    calls, row = _voted(data, knowledge, UNSURE, UNSURE)
    assert calls == 2 and row.proposal.proposed_finding == "UNKNOWN"


def test_the_finding_most_answers_reach_is_kept(reasoning_case):
    knowledge, data = reasoning_case
    calls, row = _voted(data, knowledge, UNSURE, {}, {})
    assert calls == 3 and row.proposal.proposed_finding == "SATISFIED"
    calls, row = _voted(data, knowledge, {}, "not json", {})
    assert calls == 3 and row.proposal.proposed_finding == "SATISFIED"


def test_three_different_answers_conclude_nothing(reasoning_case):
    knowledge, data = reasoning_case
    violated = {"proposed_finding": "VIOLATED"}
    _, row = _voted(data, knowledge, {}, violated, UNSURE)
    assert row.observation.proposed_finding == "UNKNOWN" and row.error_code is None
    _, row = _voted(data, knowledge, {}, violated, "not json")
    assert row.error_code == "MODEL_DISAGREEMENT"
    assert row.observation.proposed_finding == "UNKNOWN"


def test_votes_stay_within_the_call_budget(reasoning_case):
    knowledge, data = reasoning_case
    assert _voted(data, knowledge, {}, max_calls=2)[0] == 1


@pytest.mark.parametrize("value", [0, 2, -1, 1.5])
def test_votes_must_be_odd_so_that_a_majority_exists(value):
    with pytest.raises(ValueError):
        LLMObservationProvider(votes=value)
