from types import SimpleNamespace

import pytest
from legal_checker.modules.assessments.service import AssessmentService, ReviewRequired


def test_a_report_without_any_conclusion_cannot_be_published():
    """The check comes before any review is read: there is nothing a review could approve."""
    empty = SimpleNamespace(
        report=SimpleNamespace(
            report_status="IN_REVIEW",
            report_json=SimpleNamespace(compliance=SimpleNamespace(requirement_results=[])),
        )
    )
    with pytest.raises(ReviewRequired, match="chưa có kết luận"):
        AssessmentService.publish(SimpleNamespace(), empty, SimpleNamespace(actor_id="U"), "r1")
