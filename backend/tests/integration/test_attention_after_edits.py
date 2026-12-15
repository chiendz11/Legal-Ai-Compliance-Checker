"""The case list counts points after the lawyer's edits, as the report page and short file do."""

import psycopg
import pytest
from legal_checker.modules.assessments.cases import _ATTENTION_QUERY
from psycopg.types.json import Json


def _body(edits):
    return {
        "compliance": {
            "requirement_results": [
                {"tuan_thu_id": "R_A", "yeu_cau_ca_id": "A", "status": "NON_COMPLIANT"},
                {"tuan_thu_id": "R_B", "yeu_cau_ca_id": "B", "status": "INSUFFICIENT"},
                {"tuan_thu_id": "R_C", "yeu_cau_ca_id": "C", "status": "COMPLIANT"},
            ],
            "criterion_results": [
                {"ket_qua_id": "C_A", "yeu_cau_ca_id": "A", "finding": "VIOLATED"},
                {"ket_qua_id": "C_B", "yeu_cau_ca_id": "B", "finding": "MISSING"},
            ],
        },
        "risks": {
            "compliance": [
                {"source": {"ket_qua_tieu_chi_id": "C_A"}},
                {"source": {"ket_qua_tieu_chi_id": "C_B"}},
                {"source": {}},
            ],
            "citation": [{"source": {"citation_finding_id": "F"}}],
        },
        "audit": {"review": {"effective": edits}} if edits else {},
    }


@pytest.mark.parametrize(
    ("edits", "expected"),
    [
        (None, 4),  # A, B (through its risk), one loose risk, one citation
        ({"ket_qua_tuan_thu": {"R_A": {"status": "COMPLIANT"}}}, 3),
        ({"ket_qua_tuan_thu": {"R_A": {"status": "PARTIAL"}}}, 4),
        ({"ket_qua_tuan_thu": {"R_C": {"status": "PARTIAL"}}}, 5),
        ({"ket_qua_tieu_chi": {"C_B": {"finding": "SATISFIED"}}}, 3),
        ({"ket_qua_tieu_chi": {"C_A": {"giai_thich": "Viết lại."}}}, 4),
        ({"phat_hien_vien_dan": {"F": {"status": "VALID"}}}, 3),
    ],
)
def test_points_are_counted_after_the_lawyers_edits(knowledge_database_url, edits, expected):
    with psycopg.connect(knowledge_database_url) as connection:
        connection.execute("CREATE TEMP TABLE report_versions (bao_cao_id text, report_json jsonb)")
        connection.execute(
            "INSERT INTO report_versions VALUES ('R', %s)", (Json({"report_json": _body(edits)}),)
        )
        query = _ATTENTION_QUERY.replace("runtime.report_versions", "pg_temp.report_versions")
        row = connection.execute(query, {"ids": ["R"]}).fetchone()
        assert row == ("R", expected)
        connection.rollback()
