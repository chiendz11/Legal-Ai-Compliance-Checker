"""Contracts with faults planted on purpose, and the score of the app's reports against them.

build: write the Word contracts and the answer key. score: compare finished reports with the key.
Neither command calls an AI, and the key is never sent to the application.
"""

import argparse
import json
from collections import defaultdict
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SEEDED = ROOT / "evals" / "seeded"
OUTPUT = ROOT / "data" / "private" / "bo-thu"
PROBLEM = {"VIOLATED", "MISSING"}
# A quote counts as pointing at a planted passage when they share this much running text.
SHARED = 60

FOUND = "TÌM ĐƯỢC"
OTHER_RULE = "TÌM ĐƯỢC (xếp vào luật khác)"
NOT_CHECKED = "BỎ SÓT (ứng dụng không kiểm tra điểm này)"
UNRESOLVED = "BỎ SÓT (ứng dụng ghi chưa kết luận)"
MISSED = "BỎ SÓT (ứng dụng cho là đúng luật)"


def load_key(folder=SEEDED):
    return json.loads((folder / "faults.json").read_text(encoding="utf-8"))


def base_text(folder=SEEDED):
    return (folder / "base_contract.txt").read_text(encoding="utf-8")


def apply_edits(text, edits, name=""):
    for edit in edits:
        if (count := text.count(edit["old"])) != 1:
            raise ValueError(
                f"{name}: expected the passage once, found {count}: {edit['old'][:70]}"
            )
        text = text.replace(edit["old"], edit["new"])
    return text


def planted(key, contract_id):
    """The (id, entry) pairs written into a contract: faults first, then traps."""
    contract = key["contracts"][contract_id]
    return [(i, key["faults"][i]) for i in contract["faults"]] + [
        (i, key["traps"][i]) for i in contract["traps"]
    ]


def contract_text(key, text, contract_id):
    for name, entry in planted(key, contract_id):
        text = apply_edits(text, entry["edits"], name)
    return text


def marks(entry):
    """The exact wording that carries the fault (or looks like one, for a trap)."""
    return [e["new"] if e["mark"] is True else e["mark"] for e in entry["edits"] if e.get("mark")]


def write_docx(text, path):
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt

    document = Document()
    style = document.styles["Normal"]
    style.font.name, style.font.size = "Times New Roman", Pt(13)
    style.element.rPr.rFonts.set(qn("w:eastAsia"), "Times New Roman")
    style.paragraph_format.space_after = Pt(5)
    section = document.sections[0]
    section.page_width, section.page_height = Cm(21), Cm(29.7)
    section.left_margin, section.right_margin = Cm(3), Cm(2)
    section.top_margin = section.bottom_margin = Cm(2)
    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    page = OxmlElement("w:fldSimple")
    page.set(qn("w:instr"), "PAGE")
    footer._p.append(page)
    for line in text.splitlines():
        if not line.strip():
            continue
        marker, body = (line[0], line[2:]) if line[:2] in {"# ", "^ "} else ("", line)
        paragraph = document.add_paragraph()
        paragraph.add_run(body).bold = bool(marker)
        if marker == "^":
            paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
        elif marker == "#":
            paragraph.paragraph_format.keep_with_next = True
            paragraph.paragraph_format.space_before = Pt(8)
        else:
            paragraph.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    document.save(path)


def answer_key(key):
    lines = [
        "# Đáp án bộ hợp đồng thử",
        "",
        "Không đưa tệp này vào ứng dụng. Mọi tên, số tài khoản và giấy tờ đều là giả định.",
    ]
    for contract_id, contract in key["contracts"].items():
        lines += ["", f"## {contract_id}: {contract['title']}", ""]
        rows = planted(key, contract_id)
        if not rows:
            lines.append("Không có lỗi nào. Ứng dụng báo vi phạm ở đây là báo nhầm.")
        if contract["traps"]:
            lines += ["Các điểm dưới đây hợp pháp. Ứng dụng báo vi phạm là báo nhầm.", ""]
        for number, (_, entry) in enumerate(rows, 1):
            lines.append(f"{number}. **{entry['name']}**. Căn cứ: {entry['law']['cite']}.")
            lines += [f"   - “{m.strip()}”" for m in marks(entry)]
    return "\n".join(lines) + "\n"


def build(output=OUTPUT):
    key, text = load_key(), base_text()
    output.mkdir(parents=True, exist_ok=True)
    for contract_id in key["contracts"]:
        write_docx(contract_text(key, text, contract_id), output / f"{contract_id}.docx")
    (output / "DAP-AN.md").write_text(answer_key(key), encoding="utf-8")
    return output


def _plain(value):
    return " ".join((value or "").split()).casefold()


def points_at(quote, passages):
    quote = _plain(quote)
    for passage in map(_plain, passages):
        need = min(SHARED, len(passage))
        match = SequenceMatcher(None, quote, passage, autojunk=False).find_longest_match()
        if match.size >= need:
            return True
    return False


@dataclass
class Score:
    contract_id: str
    faults: dict = field(default_factory=dict)  # fault id -> outcome
    false_alarms: list = field(default_factory=list)  # (rule id, trap id or "")
    disputed: list = field(default_factory=list)
    incomplete: bool = False
    concluded: int = 0
    total: int = 0

    @property
    def found(self):
        return {i for i, outcome in self.faults.items() if outcome in (FOUND, OTHER_RULE)}


def score(key, contract_id, report):
    """Compare one finished report with the faults known to be in that contract."""
    report = report.get("report_json") or report
    results = {
        row["tieu_chi_id"].removeprefix("TC_"): row
        for row in report["compliance"]["criterion_results"]
    }
    problems = {rule: row for rule, row in results.items() if row["finding"] in PROBLEM}

    def at(row, entry):
        return any(points_at(e.get("trich_dan"), marks(entry)) for e in row.get("evidence") or [])

    contract = key["contracts"][contract_id]
    outcome = Score(
        contract_id,
        incomplete=any(
            d.get("step") == "FULL_DOCUMENT_REVIEW"
            for d in (report.get("audit") or {}).get("diagnostics") or []
        ),
        concluded=sum(row["finding"] in {*PROBLEM, "SATISFIED"} for row in results.values()),
        total=len(results),
    )
    entries = {i: key["faults"][i] for i in contract["faults"]}
    by_own_rule = {i: {r for r in e["rules"] if r in problems} for i, e in entries.items()}
    at_place = {i: {r for r, row in problems.items() if at(row, e)} for i, e in entries.items()}
    # A finding that quotes several planted passages, or already answers another fault, names
    # none of the rest: quoting a clause in passing is not finding what is wrong with it.
    explained = set().union(*by_own_rule.values(), *at_place.values())
    for fault_id, entry in entries.items():
        by_rule = by_own_rule[fault_id]
        by_place = {
            rule
            for rule in at_place[fault_id]
            if not any(
                rule in by_own_rule[other] or rule in at_place[other]
                for other in entries
                if other != fault_id
            )
        }
        if by_rule:
            outcome.faults[fault_id] = FOUND
        elif by_place:
            outcome.faults[fault_id] = OTHER_RULE
        else:
            checked = [
                rule
                for rule in entry["rules"]
                if rule in results
                and not any(
                    (results[rule].get(k) or "").startswith("REVIEW_SCOPE_EXCLUDED")
                    for k in ("exclusion_reason", "uncertainty_reason")
                )
            ]
            if not checked:
                outcome.faults[fault_id] = NOT_CHECKED
            elif any(results[rule]["finding"] == "SATISFIED" for rule in checked):
                outcome.faults[fault_id] = MISSED
            else:
                outcome.faults[fault_id] = UNRESOLVED
    for rule, row in sorted(problems.items()):
        if rule in explained:
            continue
        if rule in key["disputed_rules"]["rules"]:
            outcome.disputed.append(rule)
            continue
        trap = next((i for i in contract["traps"] if at(row, key["traps"][i])), "")
        outcome.false_alarms.append((rule, trap))
    return outcome


def summary(key, scores):
    lines = []
    for item in scores:
        lines += ["", f"== {item.contract_id}: {key['contracts'][item.contract_id]['title']}"]
        if item.incomplete:
            lines.append("  ! Lượt này đọc chưa hết hợp đồng, không nên dùng để kết luận.")
        lines.append(f"  Ứng dụng kết luận được {item.concluded}/{item.total} điểm kiểm tra.")
        for fault_id, outcome in item.faults.items():
            lines.append(f"  {outcome:<42} {key['faults'][fault_id]['name']}")
        for rule, trap in item.false_alarms:
            where = f" (bẫy: {key['traps'][trap]['name']})" if trap else ""
            lines.append(f"  BÁO NHẦM{'':<34} {rule}{where}")
        if item.disputed:
            lines.append(f"  Không tính (luật chưa thống nhất): {', '.join(item.disputed)}")
    total = sum(len(s.faults) for s in scores)
    found = sum(len(s.found) for s in scores)
    outcomes = [outcome for s in scores for outcome in s.faults.values()]
    alarms = sum(len(s.false_alarms) for s in scores)
    lines += ["", "== TỔNG"]
    if total:
        lines.append(f"  Tìm được {found}/{total} lỗi ({found / total:.0%}).")
        lines += [
            f"  {kind}: {outcomes.count(kind)}." for kind in (NOT_CHECKED, UNRESOLVED, MISSED)
        ]
    lines.append(f"  Báo nhầm {alarms} điểm trên {len(scores)} báo cáo.")
    runs = defaultdict(list)
    for item in scores:
        if item.faults:
            runs[item.contract_id].append(item.found)
    repeated = [found_sets for found_sets in runs.values() if len(found_sets) > 1]
    if repeated:
        always = sum(len(set.intersection(*sets)) for sets in repeated)
        ever = sum(len(set.union(*sets)) for sets in repeated)
        share = f" ({always / ever:.0%})" if ever else ""
        lines.append(f"  Ổn định: {always}/{ever} lỗi có mặt ở mọi lượt chạy lại{share}.")
    return "\n".join(lines).strip()


def stored_report(run_id):
    import psycopg
    from legal_checker.core.config import Settings

    with psycopg.connect(Settings.from_env().database_url) as connection:
        connection.read_only = True
        row = connection.execute(
            "SELECT report_json FROM runtime.report_versions"
            " WHERE run_id=%s ORDER BY created_at DESC LIMIT 1",
            (run_id,),
        ).fetchone()
    if row is None:
        raise SystemExit(f"Chưa có báo cáo cho lượt chạy {run_id}")
    return row[0]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("build", help="write the contracts and the answer key")
    command.add_argument("--output", type=Path, default=OUTPUT)
    command = commands.add_parser(
        "score", help="score finished reports; repeat a contract to compare"
    )
    command.add_argument(
        "reports", nargs="+", metavar="HỢP_ĐỒNG=RUN_ID|TỆP.json", help="e.g. loi-1=RUN_ab12"
    )
    args = parser.parse_args(argv)
    if args.command == "build":
        print(build(args.output))
        return
    key, scores = load_key(), []
    for value in args.reports:
        contract_id, _, source = value.partition("=")
        if contract_id not in key["contracts"] or not source:
            parser.error(f"Không hiểu '{value}'. Hợp đồng: {', '.join(key['contracts'])}")
        if source.startswith("RUN_"):
            report = stored_report(source)
        else:
            report = json.loads(Path(source).read_text(encoding="utf-8"))
        scores.append(score(key, contract_id, report))
    print(summary(key, scores))


if __name__ == "__main__":
    main()
