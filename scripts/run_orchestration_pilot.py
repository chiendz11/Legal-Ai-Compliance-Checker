"""Run paired full-workload Gold DEV pilots using the existing PDF-to-C13 harness."""

import argparse
import json
import subprocess
import sys
from datetime import UTC, datetime
from hashlib import file_digest
from pathlib import Path
from threading import Event, Thread

import httpx
from legal_checker.shared.llm.orchestration import DEPLOYMENTS, Policy

from scripts.run_benchmark import read_json, write_json


def checksum(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def gpu_monitor(path, stop):
    with path.open("a", encoding="utf-8") as stream:
        while not stop.is_set():
            try:
                line = subprocess.check_output(
                    [
                        "nvidia-smi",
                        "--query-gpu=memory.used,memory.free,utilization.gpu",
                        "--format=csv,noheader,nounits",
                    ],
                    text=True,
                    timeout=5,
                ).splitlines()[0]
                used, free, utilization = map(int, line.split(","))
                event = {
                    "utc": datetime.now(UTC).isoformat(),
                    "used_mib": used,
                    "free_mib": free,
                    "utilization_pct": utilization,
                }
                stream.write(json.dumps(event) + "\n")
                stream.flush()
            except (OSError, ValueError, subprocess.SubprocessError):
                return
            stop.wait(5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--selection", type=Path, required=True)
    parser.add_argument("--static", type=Path, required=True)
    parser.add_argument("--workload", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    static, workload = Policy.load(args.static), Policy.load(args.workload)
    if (static.mode, workload.mode) != ("static", "workload") or any(
        getattr(static, key) != getattr(workload, key)
        for key in ("run", "limits", "margin", "deployment", "optional_c11_borrow")
    ):
        parser.error(
            "Pilot arms must share deployment, output options and finite hard budgets"
        )
    if read_json(args.static).get("tokenizer_sha256") != read_json(args.workload).get(
        "tokenizer_sha256"
    ):
        parser.error("Pilot arms must share the pinned tokenizer")
    selection = read_json(args.selection)
    if selection["provenance"] != "GOLD_R14_DEV_INPUT_BINDING":
        parser.error("Pilot requires C01 bindings from Gold DEV")
    pinned = DEPLOYMENTS[static.deployment]
    with httpx.Client(
        base_url="http://127.0.0.1:11434", trust_env=False, timeout=10
    ) as api:
        version = api.get("/api/version").raise_for_status().json()["version"]
        tags = api.get("/api/tags").raise_for_status().json()["models"]
        if not any(
            m["name"] == pinned.model and m["digest"] == pinned.digest for m in tags
        ):
            parser.error("Ollama model digest does not match the deployment profile")
    args.output.mkdir(parents=True, exist_ok=args.resume)
    path = args.output / "plan.json"
    plan = {
        "ollama_version": version,
        "model_digest": pinned.digest,
        "cases": [c["case_id"] for c in selection["selected"]],
        "selection_sha256": checksum(args.selection),
        "policy_sha256": {
            "A-static": checksum(args.static),
            "B-workload": checksum(args.workload),
        },
    }
    if (
        args.resume
        and path.is_file()
        and any(plan.get(key) != value for key, value in read_json(path).items())
    ):
        parser.error(
            "Pilot selection, policy or runtime pin changed since the original run"
        )
    write_json(path, plan)
    stop = Event()
    sampler = Thread(
        target=gpu_monitor, args=(args.output / "gpu.jsonl", stop), daemon=True
    )
    sampler.start()
    try:
        for case in selection["selected"]:
            for arm, settings in (
                ("A-static", args.static),
                ("B-workload", args.workload),
            ):
                print(case["case_id"], arm, "START", flush=True)
                folder = args.output / arm
                legacy_work_units = (
                    static.limits["full_review"].calls * 12
                    + static.limits["semantic"].calls
                    + static.limits["recovery"].calls * 12
                    + static.limits["micro_nlg"].calls
                )
                with (args.output / (arm + ".log")).open("ab") as log:
                    subprocess.run(
                        [
                            sys.executable,
                            "-m",
                            "scripts.profile_llm_workload",
                            "--selection",
                            str(args.selection),
                            "--output",
                            str(folder),
                            "--case",
                            case["case_id"],
                            "--variant",
                            "1:4096",
                            "--resume",
                            "--c07-criterion-cap",
                            str(legacy_work_units),
                            "--orchestration-config",
                            str(settings),
                        ],
                        stdout=log,
                        stderr=subprocess.STDOUT,
                        check=True,
                    )
                result = next(
                    row["receipt"]
                    for row in read_json(folder / "workload-summary.json")
                    if row["receipt"]["case_id"] == case["case_id"]
                )
                print(
                    case["case_id"],
                    arm,
                    result["status"],
                    result.get("elapsed_seconds"),
                    flush=True,
                )
    finally:
        stop.set()
        sampler.join(timeout=6)


if __name__ == "__main__":
    main()
