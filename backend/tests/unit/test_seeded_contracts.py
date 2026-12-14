"""The planted-fault contracts stay well formed, and the scorer tells a miss from a false alarm."""

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import seeded_contracts as seeded  # noqa: E402

KEY, BASE = seeded.load_key(), seeded.base_text()
PRICE = 3_909_600_000  # tax included, maintenance fund excluded: the base of every percentage


def row(rule, finding="VIOLATED", quote="", **extra):
    return {
        "tieu_chi_id": f"TC_{rule}",
        "finding": finding,
        "evidence": [{"trich_dan": quote}] if quote else [],
        **extra,
    }


def report(*rows, diagnostics=()):
    return {
        "compliance": {"criterion_results": list(rows)},
        "audit": {"diagnostics": list(diagnostics)},
    }


@pytest.mark.parametrize("contract_id", KEY["contracts"])
def test_every_planted_passage_is_in_its_contract_and_not_in_the_clean_one(contract_id):
    text = seeded.contract_text(KEY, BASE, contract_id)
    for name, entry in seeded.planted(KEY, contract_id):
        assert seeded.marks(entry), name
        for mark in seeded.marks(entry):
            assert mark in text, name
            assert mark not in BASE, name


def test_each_fault_is_used_once_and_names_its_law_and_rules():
    used = [i for c in KEY["contracts"].values() for i in c["faults"]]
    assert sorted(used) == sorted(KEY["faults"])
    for name, entry in KEY["faults"].items():
        assert entry["rules"] and entry["law"]["cite"] and entry["law"]["quote"], name


@pytest.mark.parametrize("contract_id", KEY["contracts"])
def test_payment_amounts_match_their_percentages(contract_id):
    text = seeded.contract_text(KEY, BASE, contract_id)
    rows = re.findall(r"- Đợt \d: (\d+)%, tương ứng ([\d.]+) đồng", text)
    assert all(PRICE * int(p) // 100 == int(v.replace(".", "")) for p, v in rows)
    # The sum is wrong only where that is the planted fault.
    expected = 95 if "tong-khong-du-100" in KEY["contracts"][contract_id]["faults"] else 100
    assert sum(int(p) for p, _ in rows) == expected


def test_an_edit_that_no_longer_matches_is_refused():
    with pytest.raises(ValueError, match="found 0"):
        seeded.apply_edits("abc", [{"old": "xyz", "new": ""}])


def test_score_separates_found_refiled_unchecked_and_missed():
    marks = {i: seeded.marks(KEY["faults"][i])[0] for i in KEY["contracts"]["loi-1"]["faults"]}
    result = seeded.score(
        KEY,
        "loi-1",
        report(
            row("PV_GYC154_01"),
            row("PV_GYC031_01", quote=marks["chuyen-giao"]),
            row("PV_GYC062_01", "UNKNOWN", exclusion_reason="REVIEW_SCOPE_EXCLUDED: x"),
            row("PV_GYC018_01", "SATISFIED"),
            row("PV_GYC027_01", "UNKNOWN"),
            row("PV_GYC004_01", "UNKNOWN"),
            row("PV_GYC150_01", quote="một câu không liên quan"),
            row("PV_GYC232_01"),
        ),
    )
    assert result.faults["bao-hanh-24"] == seeded.FOUND
    assert result.faults["chuyen-giao"] == seeded.OTHER_RULE
    assert result.faults["dot-1-35"] == seeded.NOT_CHECKED
    assert result.faults["cam-khoi-kien"] == seeded.MISSED
    assert result.faults["ban-tieng-anh"] == seeded.UNRESOLVED
    assert (result.concluded, result.total) == (5, 8)
    assert result.false_alarms == [("PV_GYC150_01", "")]
    assert result.disputed == ["PV_GYC232_01"]


def test_a_catch_all_finding_does_not_count_as_finding_each_clause_it_quotes():
    quoted = [seeded.marks(KEY["faults"][i])[0] for i in ("chuyen-giao", "kho-khan-tai-chinh")]
    catch_all = row("PV_GYC031_01")
    catch_all["evidence"] = [{"trich_dan": q} for q in quoted]
    result = seeded.score(KEY, "loi-1", report(catch_all, row("PV_GYC027_01")))
    assert result.faults["chuyen-giao"] == seeded.FOUND  # by its own rule
    assert "kho-khan-tai-chinh" not in result.found
    assert result.false_alarms == []


def test_a_finding_on_a_trap_is_a_false_alarm_that_names_the_trap():
    quote = seeded.marks(KEY["traps"]["bao-hanh-thiet-bi"])[0]
    result = seeded.score(KEY, "bay", report(row("PV_GYC154_01", quote=quote)))
    assert result.false_alarms == [("PV_GYC154_01", "bao-hanh-thiet-bi")]


def test_summary_counts_stability_across_repeated_runs():
    first = seeded.score(KEY, "loi-1", report(row("PV_GYC154_01"), row("PV_GYC018_01")))
    second = seeded.score(
        KEY,
        "loi-1",
        report(row("PV_GYC154_01"), diagnostics=[{"step": "FULL_DOCUMENT_REVIEW"}]),
    )
    text = seeded.summary(KEY, [first, second])
    assert "Tìm được 3/12 lỗi" in text
    assert "Ổn định: 1/2 lỗi" in text
    assert text.count("đọc chưa hết hợp đồng") == 1


def test_build_writes_readable_contracts_and_a_key(tmp_path):
    docx = pytest.importorskip("docx")
    seeded.build(tmp_path)
    assert {p.stem for p in tmp_path.glob("*.docx")} == set(KEY["contracts"])
    body = "\n".join(p.text for p in docx.Document(tmp_path / "loi-1.docx").paragraphs)
    assert "24 (hai mươi bốn) tháng" in body and "# Điều" not in body
    assert "24 (hai mươi bốn) tháng" in (tmp_path / "DAP-AN.md").read_text(encoding="utf-8")
