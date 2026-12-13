"""Run DEV C07->C08 Cloud Gemini/OpenAI benchmark using cached upstream retrieval."""

import argparse
import os
from collections import Counter
from dataclasses import replace
from hashlib import file_digest
from pathlib import Path
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
from legal_checker.core.config import Settings
from legal_checker.core.postgres import connect_postgres
from legal_checker.main import create_app

from scripts.profile_llm_workload import SNAPSHOT, intake
from scripts.run_benchmark import read_json, run_case, write_json


def _load_api_key(path: Path) -> str:
    try:
        key = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ValueError(f"Could not read API key file: {path}") from exc
    if not key:
        raise ValueError(f"API key file is empty: {path}")
    return key


def _audit_summary(database_url: str, runtime_case_id: str | None) -> dict:
    if not runtime_case_id:
        return {
            "rows": [],
            "total_calls": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "latency_ms": 0,
        }
    with connect_postgres(database_url) as db:
        rows = db.execute(
            "SELECT module, provider, model_version, prompt_version, trang_thai, ma_loi, "
            "COUNT(*)::int AS calls, "
            "COALESCE(SUM(input_tokens), 0)::bigint AS input_tokens, "
            "COALESCE(SUM(output_tokens), 0)::bigint AS output_tokens, "
            "COALESCE(SUM(latency_ms), 0)::bigint AS latency_ms "
            "FROM runtime.nhat_ky_goi_llm WHERE ca_id = %s "
            "GROUP BY 1, 2, 3, 4, 5, 6 ORDER BY 1, 3, 4, 5",
            (runtime_case_id,),
        ).fetchall()
    return {
        "rows": rows,
        "total_calls": sum(r["calls"] for r in rows),
        "input_tokens": sum(r["input_tokens"] for r in rows),
        "output_tokens": sum(r["output_tokens"] for r in rows),
        "latency_ms": sum(r["latency_ms"] for r in rows),
    }


def _summarize_case(folder: Path, receipt: dict, database_url: str) -> dict:
    prediction = folder / "prediction.json"
    if not prediction.is_file():
        audit = _audit_summary(database_url, None)
        return {"receipt": receipt, "llm_audit": audit, "openai_audit": audit}
    saved = read_json(prediction)
    evaluation = saved["evaluation"]["payload"]
    diagnostics = {
        stage: dict(
            Counter(
                e["code"]
                for e in evaluation["diagnostics"]
                if e.get("module") == stage
                or (stage == "C11" and e.get("code", "").startswith("C11_"))
            )
        )
        for stage in ("C02", "C07", "C11")
    }
    audit = _audit_summary(database_url, receipt.get("runtime_case_id"))
    return {
        "receipt": receipt,
        "diagnostics": diagnostics,
        "c07_findings": dict(Counter(row["finding"] for row in evaluation["criterion_results"])),
        "llm_audit": audit,
        "openai_audit": audit,
    }


def _should_skip(results: list[dict], variant: str, cid: str) -> bool:
    for item in results:
        if item.get("variant") != variant or item.get("receipt", {}).get("case_id") != cid:
            continue
        if item.get("receipt", {}).get("status") != "COMPLETED":
            continue
        c07_diag = item.get("diagnostics", {}).get("C07", {})
        if any(k in c07_diag for k in ("AUTHENTICATION", "PERMISSION_DENIED")):
            continue
        if c07_diag.get("QUOTA_EXHAUSTED", 0) + c07_diag.get("RATE_LIMIT", 0) > 0:
            continue
        return True
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=["gemini", "openai", "hybrid"], default="gemini")
    parser.add_argument("--selection", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--api-key-file", type=Path, default=None)
    parser.add_argument("--api-key-files", type=Path, nargs="+", default=None)
    parser.add_argument("--gemini-models", default=None)
    parser.add_argument("--gemini-escalation-models", default=None)
    parser.add_argument("--api-key", default=None)
    parser.add_argument("--base-url", default=None)
    parser.add_argument("--groq-api-key-file", type=Path, default=None)
    parser.add_argument("--model", default="gpt-5.4")
    parser.add_argument("--max-output-tokens", type=int, default=16384)
    parser.add_argument("--max-context-chars", type=int, default=55000)
    parser.add_argument(
        "--retrieval-cache-dir",
        type=Path,
        default=Path("data/private/llm_orchestration/p7-local-opt-4pdf-dev/retrieval-cache"),
    )
    parser.add_argument(
        "--review-mode",
        choices=["FULL_ASSESSMENT", "DRAFT_REVIEW"],
        default="DRAFT_REVIEW",
    )
    parser.add_argument("--case", nargs="+")
    parser.add_argument("--case-timeout", type=int, default=3600)
    parser.add_argument("--llm-timeout", type=float, default=None)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    if args.llm_timeout is not None and not 0.1 <= args.llm_timeout <= 300.0:
        parser.error("--llm-timeout must be between 0.1 and 300.0")
    llm_timeout = (
        args.llm_timeout
        if args.llm_timeout is not None
        else (35.0 if args.provider == "hybrid" else (90.0 if args.provider == "gemini" else 240.0))
    )

    api_key_file = args.api_key_file
    if args.provider == "openai":
        api_key = (
            args.api_key
            or os.environ.get("OPENAI_API_KEY")
            or (_load_api_key(api_key_file) if api_key_file else None)
        )
        if not api_key:
            parser.error("Provide --api-key, --api-key-file, or OPENAI_API_KEY")
    elif args.api_key_files:
        for p in args.api_key_files:
            _load_api_key(p)
        api_key = _load_api_key(args.api_key_files[0])
    elif api_key_file is not None:
        api_key = _load_api_key(api_key_file)
    elif (
        os.environ.get("GEMINI_API_KEY")
        or os.environ.get("GEMINI_API_KEY_FILE")
        or os.environ.get("GEMINI_API_KEY_FILES")
    ):
        api_key = os.environ.get("GEMINI_API_KEY", "")
    else:
        parser.error("Provide --api-key-file(s) or GEMINI_API_KEY(_FILE/_FILES)")
    os.environ.setdefault("LEGAL_CHECKER_ML_DEVICE", "cpu")
    os.environ["C07_LLM_MAX_OUTPUT_TOKENS"] = str(args.max_output_tokens)
    if args.provider == "hybrid":
        if args.groq_api_key_file is not None:
            _load_api_key(args.groq_api_key_file)
            os.environ.pop("GROQ_API_KEY", None)
            os.environ["GROQ_API_KEY_FILE"] = str(args.groq_api_key_file.resolve())
        elif not (os.environ.get("GROQ_API_KEY") or os.environ.get("GROQ_API_KEY_FILE")):
            parser.error("Provide --groq-api-key-file or GROQ_API_KEY(_FILE) for hybrid mode")
        if args.gemini_models:
            os.environ["GEMINI_MODELS"] = args.gemini_models
        else:
            os.environ.pop("GEMINI_MODELS", None)
        if args.gemini_escalation_models:
            os.environ["GEMINI_ESCALATION_MODELS"] = args.gemini_escalation_models
        else:
            os.environ.pop("GEMINI_ESCALATION_MODELS", None)
        if args.api_key_files:
            os.environ.pop("GEMINI_API_KEY", None)
            os.environ.pop("GEMINI_API_KEY_FILE", None)
            os.environ["GEMINI_API_KEY_FILES"] = ",".join(
                str(p.resolve()) for p in args.api_key_files
            )
        elif api_key_file is not None:
            os.environ.pop("GEMINI_API_KEY", None)
            os.environ.pop("GEMINI_API_KEY_FILES", None)
            os.environ["GEMINI_API_KEY_FILE"] = str(api_key_file.resolve())
        os.environ["GEMINI_REASONING_EFFORT"] = "low"
        os.environ.setdefault("HYBRID_ROTATE_PROVIDERS", "1")
        os.environ.setdefault("GROQ_MAX_REQUEST_CHARS", "22000")
        os.environ.setdefault("GROQ_MAX_OUTPUT_TOKENS", "1536")
        os.environ.setdefault("GROQ_MIN_REQUEST_INTERVAL_SECONDS", "2.1")
        os.environ["C07_LLM_TIMEOUT_SECONDS"] = str(llm_timeout)
        os.environ["C07_LLM_TOTAL_TIMEOUT_SECONDS"] = str(min(600.0, max(240.0, llm_timeout * 3.0)))
        os.environ["C07_LLM_MIN_REQUEST_INTERVAL_SECONDS"] = "1.0"
        os.environ["GEMINI_RATE_LIMIT_COOLDOWN_SECONDS"] = "65"
        os.environ["GEMINI_TRANSIENT_COOLDOWN_SECONDS"] = "30"
        os.environ["GEMINI_MAX_COOLDOWN_WAIT_SECONDS"] = "300"
    elif args.provider == "gemini":
        if args.api_key_files:
            os.environ.pop("GEMINI_API_KEY", None)
            os.environ.pop("GEMINI_API_KEY_FILE", None)
            os.environ["GEMINI_API_KEY_FILES"] = ",".join(
                str(p.resolve()) for p in args.api_key_files
            )
        elif api_key_file is not None:
            os.environ.pop("GEMINI_API_KEY", None)
            os.environ.pop("GEMINI_API_KEY_FILES", None)
            os.environ["GEMINI_API_KEY_FILE"] = str(api_key_file.resolve())
        os.environ["GEMINI_REASONING_EFFORT"] = "low"
        os.environ["GEMINI_MODELS"] = (
            "gemini-3.5-flash-lite,gemini-3.1-flash-lite,"
            "gemini-3.1-flash-lite-preview,gemini-flash-lite-latest,gemini-3-flash-preview"
        )
        os.environ["GEMINI_ESCALATION_MODELS"] = (
            "gemini-3.8-flash,gemini-3.7-flash,gemini-3.6-flash,"
            "gemini-3.5-flash,gemini-3-flash-preview,gemini-flash-latest,gemini-3.5-flash-lite"
        )
        os.environ["GEMINI_ESCALATION_REASONING_EFFORT"] = "low"
        os.environ["C07_LLM_TIMEOUT_SECONDS"] = str(llm_timeout)
        os.environ["C07_LLM_TOTAL_TIMEOUT_SECONDS"] = str(min(600.0, max(180.0, llm_timeout * 2.0)))
        os.environ["C07_LLM_MIN_REQUEST_INTERVAL_SECONDS"] = "1.0"
        os.environ["GEMINI_RATE_LIMIT_COOLDOWN_SECONDS"] = "65"
        os.environ["GEMINI_TRANSIENT_COOLDOWN_SECONDS"] = "30"
        os.environ["GEMINI_MAX_COOLDOWN_WAIT_SECONDS"] = "300"
    else:
        os.environ["OPENAI_API_KEY"] = api_key
        os.environ["OPENAI_MODEL"] = args.model
        os.environ["OPENAI_BASE_URL"] = (args.base_url or "https://api.openai.com/v1").rstrip("/")
        os.environ["C07_LLM_TIMEOUT_SECONDS"] = str(llm_timeout)
        os.environ["C07_LLM_TOTAL_TIMEOUT_SECONDS"] = str(min(600.0, max(360.0, llm_timeout * 3.0)))
        # Respect operator overrides; gateway Retry-After values are often 15-45s.
        os.environ.setdefault("C07_LLM_MAX_ATTEMPTS", "5")
        os.environ.setdefault("C07_LLM_MAX_RETRY_DELAY_SECONDS", "45" if args.base_url else "60")

    selection_payload = read_json(args.selection)
    rows = selection_payload["selected"]
    selected = [row for row in rows if args.case is None or row["case_id"] in args.case]
    if not selected or (args.case is not None and len(selected) != len(set(args.case))):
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

    variant = f"1:{args.max_output_tokens}"
    variant_dir = variant.replace(":", "-")
    args.output.mkdir(parents=True, exist_ok=args.resume)
    summary_path = args.output / "workload-summary.json"
    results = read_json(summary_path) if args.resume and summary_path.exists() else []
    settings = replace(
        current,
        llm_orchestration=None,
        assessment_modules="modules",
        assessment_queue="inline",
        auth_mode="off",
        knowledge_snapshot_sha256=active_snapshot,
        synthetic_scenario_path=None,
        documents_extractor="rules",
        retrieval_mode="rerank",
        retrieval_min_rerank_score=0.05,
        retrieval_cache_dir=args.retrieval_cache_dir.resolve(),
        assessment_llm="hybrid_cloud" if args.provider == "hybrid" else args.provider,
        assessment_full_document_review=True,
        assessment_llm_batch_size=1,
        assessment_llm_max_calls=5000,
        assessment_llm_max_context_chars=args.max_context_chars,
        c07_llm_max_output_tokens=args.max_output_tokens,
        c07_llm_timeout_seconds=llm_timeout,
        c11_personalization="off",
        run_lease_seconds=max(3600, args.case_timeout),
        source_cache_dir=args.output.resolve() / variant_dir / "cache",
        upload_dir=args.output.resolve() / "uploads",
    )
    with TestClient(create_app(settings=settings), raise_server_exceptions=False) as client:
        knowledge = client.get("/api/v1/knowledge").raise_for_status().json()
        if knowledge["knowledge_snapshot_sha256"] != active_snapshot:
            raise ValueError("Unexpected live API snapshot")
        for case in selected:
            cid, pdf = case["case_id"], Path(case["pdf"])
            if _should_skip(results, variant, cid):
                continue
            with pdf.open("rb") as stream:
                if file_digest(stream, "sha256").hexdigest() != case["source_sha256"]:
                    raise ValueError(f"Changed DEV PDF: {cid}")
            folder = args.output / variant_dir / cid
            folder.mkdir(parents=True, exist_ok=True)
            row = {**case, "split": case.get("split", "DEV")}
            receipt = run_case(client, row, pdf, sources[cid], folder, timeout=args.case_timeout)
            write_json(folder / "receipt.json", receipt)
            summary = {"variant": variant, **_summarize_case(folder, receipt, current.database_url)}
            results = [
                item
                for item in results
                if not (
                    item.get("variant") == variant and item.get("receipt", {}).get("case_id") == cid
                )
            ]
            results.append(summary)
            write_json(summary_path, results)
            audit = summary["llm_audit"]
            print(
                cid,
                args.provider,
                variant,
                receipt["status"],
                receipt.get("elapsed_seconds"),
                f"calls={audit['total_calls']}",
                f"in={audit['input_tokens']}",
                f"out={audit['output_tokens']}",
                flush=True,
            )
            c07_diag = summary.get("diagnostics", {}).get("C07", {})
            for fatal in ("AUTHENTICATION", "PERMISSION_DENIED"):
                if c07_diag.get(fatal):
                    raise SystemExit(f"Aborted on {cid}: {args.provider} returned {fatal}")
            quota_exhausted = c07_diag.get("QUOTA_EXHAUSTED", 0)
            rate_limits = c07_diag.get("RATE_LIMIT", 0)
            if quota_exhausted or rate_limits >= 10:
                raise SystemExit(
                    f"Aborted on {cid}: {args.provider} quota/rate exhaustion "
                    f"(quota={quota_exhausted}, rate_limit={rate_limits})"
                )


if __name__ == "__main__":
    main()
