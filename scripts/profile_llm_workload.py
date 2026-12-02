"""Run bounded DEV workload experiments through the stock assessment routes."""

import argparse
import json
from collections import Counter
from dataclasses import replace
from datetime import datetime
from hashlib import file_digest
from math import ceil
from pathlib import Path
from time import sleep
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
from httpx import HTTPError
from legal_checker.core.config import Settings
from legal_checker.core.postgres import connect_postgres
from legal_checker.main import create_app
from legal_checker.shared.llm.orchestration import DEPLOYMENTS, Policy

from scripts.llm_profile_trace import Trace
from scripts.run_benchmark import read_json, request, run_case, write_json

SNAPSHOT = "4ab2d7ea296ea908e25c09fcb6d5f073f1ebe1917678b36390f803b1c725804a"
MODEL = "qwen3.5:4b-q4_K_M"


def recover_run(client, row, folder, trace):
    """Recover a persisted run after an interrupted report read, preserving inference."""
    ctx = read_json(folder / "accepted.json")["context"]
    base = f"/api/v1/cases/{ctx['ca_id']}/runs/{ctx['run_id']}"
    for attempt in range(3):
        try:
            status = request(client, "GET", base + "/status", check_module=True)
            result = request(client, "GET", base + "/results", check_module=True)
            reports = request(client, "GET", base + "/reports")["items"]
        except HTTPError:
            if attempt == 2:
                raise
            sleep(3)
            continue
        break
    if (
        status["status"] != "COMPLETED"
        or result["context"] != ctx
        or result["case"]["source"]["sha256"] != row["source_sha256"]
        or not reports
        or any(report["run_id"] != ctx["run_id"] for report in reports)
    ):
        raise ValueError("Recovered artifacts failed run binding")
    write_json(folder / "status.json", status)
    write_json(folder / "prediction.json", result)
    write_json(folder / "reports.json", reports)
    for line in trace.output.read_text(encoding="utf-8").splitlines():
        event = json.loads(line)
        if event.get("run_id") == ctx["run_id"]:
            if event["event"] == "llm_request" and event["transport_attempt"]:
                trace.calls[event["stage"], event["attempt_type"]] += 1
            if event["event"] == "c07_work_unit":
                trace.inventory[event["work_unit_id"]] = {}
    started = min(
        datetime.fromisoformat(s["started_at"])
        for s in status["stages"]
        if s["started_at"]
    )
    elapsed = datetime.fromisoformat(status["updated_at"]) - started
    return {
        "case_id": row["case_id"],
        "runtime_case_id": ctx["ca_id"],
        "run_id": ctx["run_id"],
        "group_id": row["group_id"],
        "split": "DEV",
        "source_sha256": row["source_sha256"],
        "knowledge_snapshot_sha256": ctx["knowledge_snapshot_sha256"],
        "module_source": "MODULES",
        "status": "COMPLETED",
        "elapsed_seconds": round(elapsed.total_seconds(), 3),
        "elapsed_source": "BACKEND_STAGE_CLOCK",
        "recovered_without_inference": True,
    }


def intake(db, case, review_mode, snapshot_sha256=SNAPSHOT):
    row = db.execute(
        "SELECT d.ngay_danh_gia::date, d.moc_ap_dung, d.loai_moc_ap_dung, d.phien_ban_id, "
        "d.rule_version, d.legal_knowledge_version, q.knowledge_snapshot_sha256 "
        "FROM runtime.ca_danh_gia d JOIN qa.case_manifest q ON q.case_id=d.ca_id "
        "WHERE d.ca_id=%s AND q.split IN ('DEV', 'VALIDATION') AND q.case_kind='CORPUS'",
        (case["case_id"],),
    ).fetchone()
    if not row or row["knowledge_snapshot_sha256"] != SNAPSHOT:
        raise ValueError(f"DEV case and snapshot not verified: {case['case_id']}")
    source = case.get("gold_intake") or {
        "assessment_context": {
            "ngay_danh_gia": row["ngay_danh_gia"].isoformat(),
            "moc_ap_dung": row["moc_ap_dung"].isoformat()
            if row["moc_ap_dung"]
            else None,
            "loai_moc_ap_dung": row["loai_moc_ap_dung"],
            "review_mode": review_mode,
            "document_set_complete": True,
        },
        "deployment": {
            key: row[key]
            for key in ("phien_ban_id", "rule_version", "legal_knowledge_version")
        },
    }
    return {"case": source, "context": {"knowledge_snapshot_sha256": snapshot_sha256}}


def summarize(folder, receipt, trace):
    prediction = folder / "prediction.json"
    if not prediction.is_file():
        return {"receipt": receipt}
    saved = read_json(prediction)
    evaluation = saved["evaluation"]["payload"]
    diagnostics = {
        stage: Counter(
            e["code"]
            for e in evaluation["diagnostics"]
            if (
                e.get("module") == stage
                or stage == "C11"
                and e.get("code", "").startswith("C11_")
            )
        )
        for stage in ("C02", "C07", "C11")
    }
    c11 = Counter(
        row["template_snapshot_json"].get("personalization", {}).get("status", "NONE")
        for row in evaluation["recommendations"]
    )
    for recommendation in evaluation["recommendations"]:
        outcome = recommendation["template_snapshot_json"].get("personalization", {})
        trace.write(
            "c11_work_unit",
            stage="C11",
            run_id=receipt["run_id"],
            work_unit_id=recommendation["khuyen_nghi_ca_id"],
            status=outcome.get("status"),
            reason=outcome.get("error_code"),
        )
    return {
        "receipt": receipt,
        "profile_windows_built": len(trace.inventory),
        "diagnostics": diagnostics,
        "physical_chat_attempts_by_kind": {
            "/".join(key): value for key, value in trace.calls.items()
        },
        "c07_findings": Counter(
            row["finding"] for row in evaluation["criterion_results"]
        ),
        "c11_outcomes": c11,
        "c02_retained_qwen_fields": sum(
            fact["phuong_phap"].startswith("LOCAL_LLM_EXACT_QUOTE_V1@")
            for fact in saved["contract_profile"]["facts"]
        ),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--selection", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--orchestration-config",
        type=Path,
        help="Use application budgets and collect metadata without the sampling guard",
    )
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--case", nargs="+")
    parser.add_argument(
        "--variant", nargs="+", default=["2:4096"], help="C07 batch:output pairs"
    )
    parser.add_argument("--context", type=int, choices=[16384, 32768], default=32768)
    parser.add_argument("--max-context-chars", type=int, default=55000)
    parser.add_argument("--c07-criterion-cap", type=int, default=160)
    parser.add_argument("--c11-output", type=int, default=1024)
    parser.add_argument(
        "--review-mode",
        choices=["FULL_ASSESSMENT", "DRAFT_REVIEW"],
        default="FULL_ASSESSMENT",
    )
    parser.add_argument("--max-http-per-stage-kind", type=int, default=1)
    parser.add_argument("--token-cap", type=int, default=210000)
    parser.add_argument("--deadline", type=float, default=420)
    parser.add_argument(
        "--ollama",
        choices=["http://127.0.0.1:11434", "http://127.0.0.1:11435"],
        default="http://127.0.0.1:11434",
    )
    args = parser.parse_args()
    policy = (
        Policy.load(args.orchestration_config) if args.orchestration_config else None
    )
    if (
        not 1 <= args.max_http_per_stage_kind <= 4
        or not 1 <= args.token_cap <= 800000
        or not 1 <= args.deadline <= 1200
    ):
        parser.error("Invalid measurement guard limits")
    variants = [
        (name, *(int(value) for value in name.split(":"))) for name in args.variant
    ]
    if len(set(args.variant)) != len(args.variant) or any(
        batch not in (1, 2, 3, 4, 8) or cap not in (2048, 4096, 8192)
        for _, batch, cap in variants
    ):
        parser.error("Invalid or repeated batch:output pair")
    selection_payload = read_json(args.selection)
    rows = selection_payload["selected"]
    selected = [row for row in rows if args.case is None or row["case_id"] in args.case]
    if not selected or args.case is not None and len(selected) != len(set(args.case)):
        parser.error("Select cases from the verified DEV workload plan")
    active_snapshot = (
        selection_payload.get("knowledge_snapshot_sha256")
        or selected[0].get("knowledge_snapshot_sha256")
        or SNAPSHOT
    )
    current = Settings.from_env()
    db_url = urlsplit(current.database_url)
    if db_url.hostname != "127.0.0.1" or db_url.path != "/legal_checker_benchmark_r14":
        parser.error("Use the dedicated local benchmark database")
    with connect_postgres(current.database_url) as db:
        db.execute("SET TRANSACTION READ ONLY")
        sources = {
            case["case_id"]: intake(db, case, args.review_mode, active_snapshot)
            for case in selected
        }

    args.output.mkdir(parents=True, exist_ok=args.resume)
    trace = Trace(
        args.output / "requests.jsonl",
        max_per_kind=None if policy else args.max_http_per_stage_kind,
        token_cap=args.token_cap,
        deadline=args.deadline,
    )
    trace.install()
    if policy:
        manifest = args.output / "orchestration-config.json"
        configured = read_json(args.orchestration_config)
        if args.resume and manifest.is_file() and read_json(manifest) != configured:
            parser.error("Orchestration config changed since the first run")
        write_json(manifest, configured)
    summary_path = args.output / "workload-summary.json"
    results = read_json(summary_path) if args.resume and summary_path.exists() else []
    active_model = DEPLOYMENTS[policy.deployment].model if policy else MODEL
    escalation_model = (
        DEPLOYMENTS[policy.deployment].escalation_model if policy else None
    )
    for variant, batch, cap in variants:
        settings = replace(
            current,
            llm_orchestration=policy,
            assessment_modules="modules",
            assessment_queue="inline",
            auth_mode="off",
            knowledge_snapshot_sha256=active_snapshot,
            synthetic_scenario_path=None,
            documents_extractor="hybrid",
            documents_llm_provider="ollama",
            documents_ollama_model=active_model,
            documents_llm_max_calls=(
                policy.limits["c02"].calls if policy and "c02" in policy.limits else 6
            ),
            assessment_llm="ollama",
            c07_ollama_model=active_model,
            c07_escalation_ollama_model=escalation_model,
            c07_escalation_context_tokens=(
                DEPLOYMENTS[policy.deployment].escalation_context if policy else 14336
            ),
            c07_escalation_output_tokens=(
                DEPLOYMENTS[policy.deployment].escalation_output if policy else 2048
            ),
            c11_personalization="ollama",
            c11_ollama_model=active_model,
            documents_ollama_url=args.ollama,
            c07_ollama_url=args.ollama,
            c11_ollama_url=args.ollama,
            c07_ollama_context_tokens=args.context,
            c07_llm_max_output_tokens=cap,
            c07_llm_timeout_seconds=150,
            assessment_llm_batch_size=batch,
            assessment_llm_max_calls=args.c07_criterion_cap,
            assessment_llm_max_context_chars=args.max_context_chars,
            assessment_full_document_review=True,
            c11_llm_output_tokens=args.c11_output,
            c11_llm_max_calls=16,
            run_lease_seconds=max(
                current.run_lease_seconds, ceil(policy.run.seconds + 900)
            )
            if policy
            else current.run_lease_seconds,
            source_cache_dir=args.output.resolve()
            / variant.replace(":", "-")
            / "cache",
            upload_dir=args.output.resolve() / "uploads",
        )
        with TestClient(
            create_app(settings=settings), raise_server_exceptions=False
        ) as client:
            knowledge = client.get("/api/v1/knowledge").raise_for_status().json()
            if knowledge["knowledge_snapshot_sha256"] != active_snapshot:
                raise ValueError("Unexpected live API snapshot")
            for case in selected:
                cid, pdf = case["case_id"], Path(case["pdf"])
                if any(
                    item["variant"] == variant and item["receipt"]["case_id"] == cid
                    for item in results
                ):
                    continue
                with pdf.open("rb") as stream:
                    if (
                        file_digest(stream, "sha256").hexdigest()
                        != case["source_sha256"]
                    ):
                        raise ValueError(f"Changed DEV PDF: {cid}")
                folder = args.output / variant.replace(":", "-") / cid
                folder.mkdir(parents=True, exist_ok=args.resume)
                trace.begin(
                    cid,
                    pdf.name,
                    variant,
                    {
                        "configured_c07_batch_size": batch,
                        "configured_c07_criterion_cap": args.c07_criterion_cap,
                        "configured_c07_context_chars": args.max_context_chars,
                        "band": case.get("band", "medium"),
                    },
                )
                row = {**case, "split": "DEV"}
                try:
                    if args.resume and (folder / "accepted.json").is_file():
                        receipt = recover_run(client, row, folder, trace)
                    else:
                        receipt = run_case(
                            client,
                            row,
                            pdf,
                            sources[cid],
                            folder,
                            policy.run.seconds + 300 if policy else args.deadline + 280,
                        )
                except (HTTPError, KeyError, ValueError) as error:
                    receipt = {
                        "case_id": cid,
                        "status": "ERROR",
                        "error_type": type(error).__name__,
                    }
                    if (folder / "accepted.json").is_file():
                        receipt = recover_run(client, row, folder, trace)
                write_json(folder / "receipt.json", receipt)
                results.append(
                    {"variant": variant, **summarize(folder, receipt, trace)}
                )
                write_json(summary_path, results)
                print(
                    cid,
                    variant,
                    receipt["status"],
                    receipt.get("elapsed_seconds"),
                    flush=True,
                )


if __name__ == "__main__":
    main()
