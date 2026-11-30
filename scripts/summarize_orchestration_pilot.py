"""Summarize completed pilot receipts and reconcile native, raw HTTP and X02 records."""

import argparse
import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

from legal_checker.core.config import Settings
from legal_checker.core.postgres import connect_postgres

from scripts.run_benchmark import read_json, write_json
from scripts.summarize_llm_workloads import chat_summary, distribution


def records(path, *, mixed=False):
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            if mixed and not line.startswith("{"):
                continue
            yield json.loads(line)


def reconcile(db, trace_id, raw_calls, admitted):
    persisted = {
        row["lan_goi_id"]: row
        for row in db.execute(
            "SELECT lan_goi_id,ca_id,model_version,prompt_version,input_sha256,input_tokens,"
            "output_tokens,trang_thai,so_lan_thu FROM runtime.nhat_ky_goi_llm WHERE trace_id=%s",
            (trace_id,),
        )
    }
    raw = {row["x02_call_id"]: row for row in raw_calls}
    local = {row["x02_call_id"]: row for row in admitted if "x02_call_id" in row}
    fields = ("model_version", "prompt_version", "input_sha256")
    return {
        "admitted": len(admitted),
        "physical_chat_attempts": len(raw_calls),
        "x02_rows": len(persisted),
        "missing_local_ids": len(admitted) - len(local),
        "missing_from_x02": len(raw.keys() - persisted.keys()),
        "missing_from_raw": len(local.keys() - raw.keys()),
        "missing_from_admitted": len(raw.keys() - local.keys()),
        "extra_x02": len(persisted.keys() - raw.keys()),
        "identity_mismatches": sum(
            any(local[key][field] != persisted[key][field] for field in fields)
            or raw[key]["input_sha256"] != persisted[key]["input_sha256"]
            or raw[key]["runtime_case_id"] != persisted[key]["ca_id"]
            or (2 if local[key]["attempt_type"] == "transport_retry" else 1)
            != persisted[key]["so_lan_thu"]
            for key in raw.keys() & local.keys() & persisted.keys()
        ),
        "successful_usage_mismatches": sum(
            raw[key].get("prompt_eval_count") != persisted[key]["input_tokens"]
            or raw[key].get("eval_count") != persisted[key]["output_tokens"]
            for key in raw.keys() & persisted.keys()
            if persisted[key]["trang_thai"] == "SUCCESS"
        ),
    }


def rate(rows, count_key, duration_key):
    total_count = sum(row.get(count_key) or 0 for row in rows if row.get(duration_key))
    total_ns = sum(row.get(duration_key) or 0 for row in rows)
    return round(total_count * 1e9 / total_ns, 2) if total_ns else None


def c13_integrity(folder, receipt):
    if receipt["status"] != "COMPLETED":
        return {"verified": False}
    status = read_json(folder / "status.json")
    reports = read_json(folder / "reports.json")
    initial = [
        row
        for row in reports
        if row["review_revision"] == "none"
        and row["report"]["phien_ban_bao_cao"] == "draft-v1"
    ]
    if len(initial) != 1:
        return {"verified": False, "initial_reports": len(initial)}
    row = initial[0]
    report = row["report"]
    payload = report["report_json"]
    return {
        "verified": (
            status["status"] == "COMPLETED"
            and all(stage["status"] == "COMPLETED" for stage in status["stages"])
            and row["run_id"] == receipt["run_id"]
            and report["ca_id"] == receipt["runtime_case_id"]
            and payload["audit"]["context"] == status["context"]
            and payload["audit"]["module_source"] == receipt["module_source"]
            and payload["case"]["source"]["sha256"] == receipt["source_sha256"]
        ),
        "report_status": report["report_status"],
        "review_status": report["review_status"],
        "review_required": payload["overall_summary"]["review_required"],
    }


def summarize(db, root, arm, gpu):
    folder = root / arm
    summary = folder / "workload-summary.json"
    if not summary.exists():
        return []
    raw, requests, runs = defaultdict(list), defaultdict(list), {}
    for row in records(folder / "requests.jsonl"):
        raw[row["case_id"]].append(row)
    for event in records(root / f"{arm}.log", mixed=True):
        if event.get("message") == "llm_request":
            requests[event["run_id"]].append(event["llm"])
        if event.get("message") == "llm_run_budget":
            runs[event["run_id"]] = event
    result = []
    for item in read_json(summary):
        cid = item["receipt"]["case_id"]
        event = runs.get(item["receipt"].get("run_id"))
        if event is None:
            result.append(item)
            continue
        budget = event["llm"]
        calls = requests[event["run_id"]]
        admitted = [row for row in calls if row["admitted"]]
        live = [
            row
            for row in raw[cid]
            if row["event"] == "llm_request" and row["transport_attempt"]
        ]
        end = datetime.fromisoformat(event["timestamp"])
        start = end - timedelta(seconds=budget["elapsed_seconds"])
        gpu_used = [r["used_mib"] for r in gpu if start <= r["utc"] <= end]
        stages = defaultdict(list)
        for row in calls:
            stages[row["work_kind"]].append(row)
        minutes = item["receipt"].get("elapsed_seconds", 0) / 60
        sem = budget["stages"]["semantic"]
        result.append(
            {
                **item,
                "c13_integrity": c13_integrity(
                    folder / item["variant"].replace(":", "-") / cid, item["receipt"]
                ),
                "budget": budget,
                "x02_reconciliation": reconcile(db, event["trace_id"], live, admitted),
                "provider_metadata_http_responses": sum(
                    row["event"] == "provider_metadata" for row in raw[cid]
                ),
                "raw_chat": chat_summary(live),
                "input_tokens": sum(row.get("prompt_eval_count") or 0 for row in live),
                "output_tokens": sum(row.get("eval_count") or 0 for row in live),
                "prompt_tokens_per_second": rate(
                    live, "prompt_eval_count", "prompt_eval_duration"
                ),
                "output_tokens_per_second": rate(live, "eval_count", "eval_duration"),
                "peak_gpu_used_mib": max(gpu_used, default=None),
                "gpu_sample_count": len(gpu_used),
                "completed_semantic_per_minute": round(
                    sem.get("completed_work_units", 0) / minutes, 3
                )
                if minutes
                else None,
                "accepted_semantic_per_minute": round(
                    sem.get("accepted_observations", 0) / minutes, 3
                )
                if minutes
                else None,
                "request_outcomes_by_kind": {
                    kind: {
                        "failures": Counter(
                            row["failure"] for row in subset if row.get("failure")
                        ),
                        "input_residual": distribution(
                            row.get("input_residual_tokens") for row in subset
                        ),
                        "request_latency_seconds": distribution(
                            row.get("latency_s") for row in subset
                        ),
                        "json_valid": sum(
                            row.get("json_valid") is True for row in subset
                        ),
                        "schema_valid": sum(
                            row.get("schema_valid") is True for row in subset
                        ),
                    }
                    for kind, subset in stages.items()
                },
                "work_unit_reasons": Counter(
                    f"{row['stage']}/{row['reason']}"
                    for row in raw[cid]
                    if row.get("reason")
                ),
            }
        )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pilot", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    gpu = list(records(args.pilot / "gpu.jsonl"))
    for row in gpu:
        row["utc"] = datetime.fromisoformat(row["utc"])
    with connect_postgres(Settings.from_env().database_url) as db:
        db.execute("SET TRANSACTION READ ONLY")
        result = {
            arm: summarize(db, args.pilot, arm, gpu)
            for arm in ("A-static", "B-workload")
        }
    write_json(args.output, result)


if __name__ == "__main__":
    main()
