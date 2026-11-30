"""Aggregate profiler JSONL while keeping censored output out of complete statistics."""

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import correlation, mean

from scripts.run_benchmark import read_json, write_json


def quantile(values, q):
    position = (len(values) - 1) * q
    low = int(position)
    fraction = position - low
    return round(values[low] * (1 - fraction) + values[min(low + 1, len(values) - 1)] * fraction, 2)


def distribution(values):
    data = sorted(x for x in values if isinstance(x, (float, int)) and not isinstance(x, bool))
    if not data:
        return {"n": 0}
    return {
        "n": len(data),
        "min": data[0],
        "mean": round(mean(data), 2),
        "p50": quantile(data, 0.5),
        "p90": quantile(data, 0.9),
        "p95": quantile(data, 0.95),
        "max": data[-1],
    }


def pearson(rows, left, right):
    points = [
        (item[left], item[right])
        for item in rows
        if item.get(left) is not None and item.get(right) is not None
    ]
    if len(points) < 3:
        return {"n": len(points), "r": None}
    a, b = zip(*points, strict=True)
    r = round(correlation(a, b), 3) if len(set(a)) > 1 and len(set(b)) > 1 else None
    return {"n": len(points), "r": r}


def chat_summary(all_rows):
    live = [row for row in all_rows if row["transport_attempt"]]
    complete = [row for row in live if row.get("done") is True and row.get("done_reason") == "stop"]
    return {
        "logical_calls_seen": len(all_rows),
        "physical_chat_attempts": len(live),
        "planned_primary_batches_seen": sum(row["attempt_type"] == "primary" for row in all_rows),
        "executed_primary_chat": sum(row["attempt_type"] == "primary" for row in live),
        "retry_chat": sum(row["attempt_type"] == "repair" for row in live),
        "attempt_kinds": Counter(row["attempt_type"] for row in live),
        "guarded_before_http": sum(not row["transport_attempt"] for row in all_rows),
        "failures": Counter(row["failure_class"] for row in live if row.get("failure_class")),
        "output_censored": sum(row.get("done_reason") == "length" for row in live),
        "complete_json_valid": sum(row.get("json_valid") is True for row in complete),
        "complete_schema_valid": sum(row.get("schema_valid") is True for row in complete),
        "input_tokens": distribution(row.get("prompt_eval_count") for row in live),
        "complete_output_tokens": distribution(row.get("eval_count") for row in complete),
        "system_chars": distribution(row.get("system_chars") for row in live),
        "workload_chars": distribution(row.get("workload_chars") for row in live),
        "latency_seconds": distribution(row.get("latency_s") for row in live),
        "contract_evidence_input_correlation": pearson(
            live, "contract_evidence_chars", "prompt_eval_count"
        ),
        "legal_evidence_input_correlation": pearson(
            live, "legal_evidence_chars", "prompt_eval_count"
        ),
        "batch_input_correlation": pearson(live, "batch_size", "prompt_eval_count"),
        "batch_complete_output_correlation": pearson(complete, "batch_size", "eval_count"),
    }


def summarize(folder):
    records = [
        json.loads(line)
        for line in (folder / "requests.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    stages, groups, unit_reasons, metadata_counts = (
        defaultdict(list),
        defaultdict(list),
        defaultdict(Counter),
        Counter(),
    )
    case_rows = defaultdict(list)
    for row in records:
        case = (row["case_id"], row["variant"])
        if row["event"] == "llm_request":
            stages[row["stage"]].append(row)
            groups[row["stage"], row["attempt_type"], row["variant"], row["batch_size"]].append(row)
            case_rows[case].append(row)
        elif row["event"] == "provider_metadata":
            metadata_counts[case] += 1
        elif row.get("reason"):
            unit_reasons[case][f"{row['stage']}/{row['reason']}"] += 1
    source = folder / "workload-summary.json"
    receipts = (
        {(row["receipt"]["case_id"], row["variant"]): row for row in read_json(source)}
        if source.exists()
        else {}
    )
    cases = []
    for case in sorted(set(case_rows) | set(receipts)):
        profile = chat_summary(case_rows[case])
        lookup = metadata_counts[case]
        cases.append(
            {
                "case_id": case[0],
                "variant": case[1],
                "stage_profiles": {
                    stage: chat_summary([row for row in case_rows[case] if row["stage"] == stage])
                    for stage in ("C02", "C07", "C11")
                },
                "profile": profile,
                "provider_metadata_http_responses": lookup,
                "observed_total_http_attempts": lookup + profile["physical_chat_attempts"],
                "backend_work_unit_reasons": unit_reasons[case],
                **receipts.get(case, {}),
            }
        )
    return {
        "stages": {stage: chat_summary(rows) for stage, rows in stages.items()},
        "groups": {"/".join(map(str, group)): chat_summary(rows) for group, rows in groups.items()},
        "cases": cases,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=Path, nargs="+", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = {path.name: summarize(path) for path in args.runs}
    write_json(args.output, result)


if __name__ == "__main__":
    main()
