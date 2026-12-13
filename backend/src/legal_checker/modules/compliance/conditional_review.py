"""Finite conditions for supplied-draft review; loaded from versioned policy data."""

from legal_checker.modules.legal_knowledge.models import KnowledgeSnapshot
from legal_checker.modules.legal_knowledge.policies import load_conditional_review_policy

_DEFAULT_POLICY = load_conditional_review_policy()
POLICY = _DEFAULT_POLICY.policy_id
CONDITIONS: dict[str, tuple[str, bool]] = {
    cid: (spec.question, spec.applies_when_present)
    for cid, spec in _DEFAULT_POLICY.conditions.items()
}


def condition_spec(criterion_id: str, knowledge: KnowledgeSnapshot | None = None) -> dict | None:
    if knowledge is not None:
        policy = load_conditional_review_policy(knowledge)
        item = policy.conditions.get(criterion_id)
        if item is not None:
            return {
                "policy_id": policy.policy_id,
                "question": item.question,
                "applies_when_present": item.applies_when_present,
            }
    row = CONDITIONS.get(criterion_id)
    if row is None:
        return None
    return {"policy_id": POLICY, "question": row[0], "applies_when_present": row[1]}


def condition_review_notes(
    criterion_id: str, knowledge: KnowledgeSnapshot | None = None
) -> str | None:
    """Criterion-specific LOCAL_CONDITION guidance injected per criterion (not global prompt)."""
    item = load_conditional_review_policy(knowledge).conditions.get(criterion_id)
    return item.review_note if item is not None else None


def condition_result(
    criterion_id: str, assessment: str, knowledge: KnowledgeSnapshot | None = None
):
    spec = condition_spec(criterion_id, knowledge=knowledge)
    if spec is None or assessment not in {"PRESENT", "ABSENT"}:
        return "UNKNOWN", None
    applies = (assessment == "PRESENT") is spec["applies_when_present"]
    reason = (
        f"{spec['policy_id']}: toàn bộ hồ sơ dự thảo cho kết quả {assessment} "
        f"đối với điều kiện: {spec['question']}"
    )
    return ("MATCH", None) if applies else ("NO_MATCH", reason)


def interpretation_notes(
    criterion_id: str, knowledge: KnowledgeSnapshot | None = None
) -> str | None:
    return load_conditional_review_policy(knowledge).interpretation_notes.get(criterion_id)
