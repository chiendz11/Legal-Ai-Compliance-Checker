"""Measure local GPU fit, then compare the original and larger model on matched DEV evidence."""

import argparse
from datetime import UTC, datetime
from pathlib import Path
from threading import Event, Thread
from time import perf_counter

import httpx
from legal_checker.modules.compliance.llm_observations import _package
from legal_checker.modules.compliance.run_c07 import JsonlAuditSink
from legal_checker.shared.llm.audit import payload_sha256
from legal_checker.shared.llm.ollama_client import (
    OllamaComplianceClient,
    OllamaComplianceSettings,
)

from scripts.audit_c07_rca import call_body, metric
from scripts.c07_rca_inputs import (
    MODEL,
    MODEL_DIGEST,
    case_path,
    knowledge,
    reconstruct,
    records,
)
from scripts.llm_profile_trace import Trace
from scripts.replay_c07_rca import CASE, observe, select_evidence
from scripts.run_benchmark import read_json, write_json
from scripts.run_orchestration_pilot import gpu_monitor

STRONGER = "qwen3.5:9b-q4_K_M"
SUBSET = (
    "TC_PV_DS442_01",
    "TC_ACCOUNT_2021_01",
    "TC_PV_HYC038_01",
    "TC_PV_DS441_01",
    "TC_PV_DS418_01",
    "TC_PV_HYC044_02",
    "TC_PV_HYC037_02",
    "TC_MODEL01_2022_12",
    "TC_PV_HYC001_01",
    "TC_PV_HYC040_01",
)


def utc_now():
    return datetime.now(UTC).isoformat()


def resident(api, model):
    return next(
        (
            item
            for item in api.get("/api/ps").raise_for_status().json()["models"]
            if item["name"] == model
        ),
        {},
    )


def hardware_probe(api, model):
    started = perf_counter()
    utc = utc_now()
    body = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": "Return JSON with one short sentence about this synthetic text.",
            },
            {
                "role": "user",
                "content": "Dữ liệu thử nghiệm để đo bộ nhớ và độ trễ. " * 875,
            },
        ],
        "format": {
            "type": "object",
            "properties": {"response": {"type": "string"}},
            "required": ["response"],
            "additionalProperties": False,
        },
        "think": False,
        "stream": False,
        "keep_alive": "5m",
        "options": {
            "num_ctx": 32768,
            "num_predict": 128,
            "temperature": 0,
            "seed": 42,
            "num_thread": 4,
        },
    }
    try:
        resp = api.post("/api/chat", json=body)
    except httpx.TimeoutException:
        return {
            "model": model,
            "status": "TIMEOUT",
            "seconds": perf_counter() - started,
        }
    result = resp.json() if not resp.is_error else {}
    info = resident(api, model)
    return {
        "model": model,
        "status": resp.status_code,
        "started_at": utc,
        "ended_at": utc_now(),
        "seconds": perf_counter() - started,
        "metrics": {
            k: result.get(k)
            for k in (
                "done_reason",
                "prompt_eval_count",
                "eval_count",
                "eval_duration",
                "prompt_eval_duration",
                "load_duration",
            )
        },
        "resident": info,
        "cpu_resident_estimate_bytes": (info.get("size", 0) - info.get("size_vram", 0))
        if info
        else None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pilot", type=Path, required=True)
    parser.add_argument("--selection", type=Path, required=True)
    parser.add_argument("--diagnostics", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    with httpx.Client(
        base_url="http://127.0.0.1:11434", timeout=150, trust_env=False
    ) as api:
        models = {
            m["name"]: m["digest"]
            for m in api.get("/api/tags").raise_for_status().json()["models"]
        }
        if models.get(MODEL) != MODEL_DIGEST or STRONGER not in models:
            raise ValueError("Both local model manifests are required")
        cat = knowledge()
        selection = next(
            r for r in read_json(args.selection)["selected"] if r["case_id"] == CASE
        )
        baseline = read_json(
            case_path(args.pilot, "B-workload", CASE) / "prediction.json"
        )
        ctx, profile, request, _, verified = reconstruct(
            baseline, cat, selection["pages"]
        )
        diagnostics = {
            r["criterion_id"]: r
            for r in records(args.diagnostics)
            if r["arm"] == "B-workload" and r["case_id"] == CASE
        }
        owners = {r.requirement_id: r for r in request.payload.requirements}
        trace = Trace(
            args.output / "requests.jsonl",
            max_per_kind=30,
            token_cap=400000,
            deadline=900,
        )
        trace.install()
        sink = JsonlAuditSink(args.output / "x02.jsonl")
        verifications = {v.tieu_chi_id: v for v in verified}
        stop = Event()
        sampler = Thread(
            target=gpu_monitor, args=(args.output / "gpu.jsonl", stop), daemon=True
        )
        sampler.start()
        arms = {}
        try:
            for model in (MODEL, STRONGER):
                probe = hardware_probe(api, model)
                runs = []
                arms[model] = {"digest": models[model], "probe": probe, "results": runs}
                write_json(args.output / "model_comparison_results.json", arms)
                if (
                    probe["status"] != 200
                    or probe["metrics"]["done_reason"] != "stop"
                    or probe["resident"].get("context_length", 0) < 32768
                ):
                    print(model, "capacity gate failed", flush=True)
                    continue
                client = OllamaComplianceClient(
                    OllamaComplianceSettings(
                        model=model,
                        context_tokens=32768,
                        max_output_tokens=4096,
                        timeout_seconds=150,
                    ),
                    sink,
                )
                for cid in SUBSET:
                    row = diagnostics[cid]
                    candidate, added = select_evidence(
                        request, ctx, owners[row["requirement_id"]], row, cat
                    )
                    payload, _ = _package(
                        candidate,
                        cat,
                        owners[row["requirement_id"]],
                        cat.criteria[cid],
                        profile,
                        verifications[cid],
                        max_context_chars=55000,
                    )
                    body = call_body(payload, {"num_ctx": 32768, "num_predict": 4096})
                    body.pop("truncate")
                    body.pop("shift")
                    del body["model"]
                    neutral_hash = payload_sha256(body)
                    body["model"] = model
                    trace.begin(
                        CASE, Path(selection["pdf"]).name, model, {"criterion": cid}
                    )
                    result = observe(
                        ctx, profile, candidate, cat, verified, client, cid, None
                    )
                    runs.append(
                        {
                            "criterion_id": cid,
                            "gold": row["gold"],
                            "match": row["gold"] == result["prediction"],
                            "added_chunks": added,
                            "model_neutral_request_sha256": neutral_hash,
                            "expected_native_input_sha256": payload_sha256(body),
                            **result,
                        }
                    )
                    write_json(args.output / "model_comparison_results.json", arms)
                    print(model, cid, result["prediction"], result["error"], flush=True)
        finally:
            stop.set()
            sampler.join(timeout=6)
    samples = records(args.output / "gpu.jsonl")
    traces = (
        records(args.output / "requests.jsonl")
        if (args.output / "requests.jsonl").is_file()
        else []
    )
    for model, row in arms.items():
        calls = [
            r for r in traces if r["event"] == "llm_request" and r["variant"] == model
        ]
        row["calls"] = calls
        if row["results"]:
            for result in row["results"]:
                (primary,) = [
                    c
                    for c in calls
                    if c["criterion"] == result["criterion_id"]
                    and c["attempt_type"] == "primary"
                ]
                if primary["input_sha256"] != result["expected_native_input_sha256"]:
                    raise ValueError(
                        "Live model comparison did not preserve the matched payload"
                    )
            row["metrics"] = metric(row["results"])
        start = row["probe"].get("started_at")
        end = calls[-1]["time_utc"] if calls else row["probe"].get("ended_at")
        row["peak_vram_mib"] = max(
            (
                r["used_mib"]
                for r in samples
                if start and end and start <= r["utc"] <= end
            ),
            default=None,
        )
    write_json(args.output / "model_comparison_results.json", arms)


if __name__ == "__main__":
    main()
