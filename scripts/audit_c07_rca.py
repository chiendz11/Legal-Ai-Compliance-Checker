"""Verify and diagnose the frozen three-case C07 pilot on its exact Gold DEV denominator."""

import argparse
import csv
import json
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path
from zipfile import ZipFile

from legal_checker.core.config import Settings
from legal_checker.core.postgres import connect_postgres
from legal_checker.modules.compliance.content_verifier import fact_sources
from legal_checker.modules.compliance.llm_observations import (
    INSTRUCTIONS,
    SemanticProposal,
    _package,
)
from legal_checker.modules.compliance.review_scope import CONTENT_BINDINGS
from legal_checker.shared.llm.audit import payload_sha256

from scripts.c07_rca_inputs import (
    ARMS,
    MODEL,
    MODEL_DIGEST,
    SNAPSHOT,
    case_path,
    knowledge,
    reconstruct,
    records,
    retrieval_rows,
    review_state,
    runtime_rows,
    sha_file,
    sha_text,
)
from scripts.run_benchmark import read_json, write_json
from scripts.score_benchmark import (
    C07_LABELS,
    NO_PREDICTION,
    classification,
    normalized,
)
from scripts.score_llm_profile_dev import GOLD_SHA256, digest

ORCHESTRATION = {
    "CALL_LIMIT",
    "CALL_BUDGET_EXHAUSTED",
    "TOKEN_PREFLIGHT_LIMIT",
    "TOKEN_BUDGET_EXHAUSTED",
    "PROVIDER_CONTEXT_LIMIT",
    "CONTEXT_LIMIT",
    "TIMEOUT",
    "DEADLINE_EXCEEDED",
    "OOM",
    "PROVIDER_ERROR",
    "MODEL_PROFILE_MISMATCH",
    "CONNECTION_ERROR",
}
STRUCTURE = {
    "OUTPUT_TRUNCATED",
    "INCOMPLETE_RESPONSE",
    "INVALID_SCHEMA",
    "INVALID_JSON",
}
EVIDENCE = {
    "UNREGISTERED_EXTERNAL_ID",
    "FOREIGN_QUOTE_ID",
    "FOREIGN_EVIDENCE",
    "EMPTY_QUOTE",
    "QUOTE_MISMATCH",
    "AMBIGUOUS_QUOTE",
    "MISSING_SUPPORTING_EVIDENCE",
    "FOREIGN_FACT_EVIDENCE",
    "QUOTE_OFFSET_MISMATCH",
    "FOREIGN_CRITERION",
}
REMEDIES = {
    "RC01": "Audit C01/criterion and version alignment with the frozen R14 evaluator",
    "RC02": "Fix C02 multi-value/conflicting extraction and replay source-backed facts",
    "RC03": "Replay source-bound applicability through the existing C05/C07 resolver",
    "RC04": "Improve C06 retrieval recall/ranking for conflict, blank, and witness chunks",
    "RC05": "Propagate C02 fact conflicts into C07 package and verification state",
    "RC06": "Audit semantic prompt/predicate handling for DRAFT_REVIEW and contradictory clauses",
    "RC07": "Fix single-criterion repair path and output completion handling",
    "RC08": "Fix external_alias mapping in validator and prompt/schema guidance for quote/external IDs",
    "RC09": "Calibrate full-document review budget (>=126 tiles) and fix false-ABSENT clearances",
    "RC10": "Resolve the named exception with its independent source facts",
    "RC11": "Fix SourceFactVerifier conflict propagation and content_verifier narrow recipes",
    "RC12": "Enable reachable batch_size=1 validation repair and calibrate finite call reservations",
    "RC13": "Recover the linked observation, source predicate and counterfactual proof",
}
SCORE_KEY_ORDER = [
    "bm25",
    "topic_anchor",
    "fact",
    "term_coverage",
    "parent_context",
    "internal_reference_context",
    "context_anchor_rank",
    "full_document_review",
    "verified_content_binding",
    "bounded_content_selection",
]
SCORE_RANK = {k: i for i, k in enumerate(SCORE_KEY_ORDER)}


def _restore_scores_order(retrieval_rows):
    ordered = []
    for row in retrieval_rows:
        scores = row.get("scores") or {}
        ordered.append(
            {
                **row,
                "scores": {
                    k: scores[k]
                    for k in sorted(scores, key=lambda k: (SCORE_RANK.get(k, 999), k))
                },
            }
        )
    return ordered


def metric(rows):
    result = classification(rows, C07_LABELS)
    n = len(rows)
    unknown_rows = [r for r in rows if r["prediction"] == "UNKNOWN"]
    result.update(
        targets=n,
        correct=sum(row["match"] for row in rows),
        accuracy=sum(row["match"] for row in rows) / n,
        weighted_f1=sum(c["f1"] * c["support"] for c in result["per_class"].values())
        / n,
        gold_distribution=Counter(row["gold"] for row in rows),
        prediction_distribution=Counter(row["prediction"] for row in rows),
        unknown_rate=len(unknown_rows) / n,
        correct_unknown_count=sum(row["match"] for row in unknown_rows),
        incorrect_unknown_count=sum(not row["match"] for row in unknown_rows),
        false_satisfied_rate=sum(
            row["prediction"] == "SATISFIED" and not row["match"] for row in rows
        )
        / n,
        false_violated_rate=sum(
            row["prediction"] == "VIOLATED" and not row["match"] for row in rows
        )
        / n,
        missing_classification_errors=sum(
            (row["gold"] == "MISSING") != (row["prediction"] == "MISSING")
            for row in rows
        ),
        missing_prediction_count=sum(
            row["prediction"] == NO_PREDICTION for row in rows
        ),
        error_slices={
            "gold_satisfied_pred_unknown": sum(
                row["gold"] == "SATISFIED" and row["prediction"] == "UNKNOWN"
                for row in rows
            ),
            "gold_violated_pred_unknown": sum(
                row["gold"] == "VIOLATED" and row["prediction"] == "UNKNOWN"
                for row in rows
            ),
            "gold_missing_pred_unknown": sum(
                row["gold"] == "MISSING" and row["prediction"] == "UNKNOWN"
                for row in rows
            ),
            "gold_violated_pred_satisfied": sum(
                row["gold"] == "VIOLATED" and row["prediction"] == "SATISFIED"
                for row in rows
            ),
            "gold_satisfied_pred_violated": sum(
                row["gold"] == "SATISFIED" and row["prediction"] == "VIOLATED"
                for row in rows
            ),
            "gold_unknown_pred_satisfied": sum(
                row["gold"] == "UNKNOWN" and row["prediction"] == "SATISFIED"
                for row in rows
            ),
        },
    )
    return result


def call_body(payload, opts):
    return {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": INSTRUCTIONS},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ],
        "format": SemanticProposal.model_json_schema(),
        "stream": False,
        "think": False,
        "keep_alive": "5m",
        "options": {
            "temperature": 0,
            "seed": 42,
            "num_ctx": opts["num_ctx"],
            "num_predict": opts["num_predict"],
            "num_thread": 4,
        },
        "truncate": False,
        "shift": False,
    }


def witness_inventory(witnesses, chunks, retrieved, result):
    chunks_by_text = [(r, normalized(r["noi_dung"])) for r in chunks]
    final = {
        r["doan_id"]: r["thu_hang"]
        for r in retrieved
        if r["giai_doan"] == "FINAL" and r["duoc_chon"]
    }
    touched = {r["doan_id"] for r in retrieved}
    returned = {r["doan_id"] for r in result.get("evidence", [])}
    output = []
    for witness in witnesses:
        quote = normalized(witness["quote"])
        hits = [
            r["doan_id"]
            for r, text in chunks_by_text
            if len(quote) >= 12
            and quote in text
            and r["page_start"] <= witness["page"] <= r["page_end"]
        ]
        output.append(
            {
                "ref": witness["ref"],
                "page": witness["page"],
                "quote_sha256": sha_text(witness["quote"]),
                "source_chunks": hits,
                "candidate_chunks": sorted(set(hits) & touched),
                "selected_final": {cid: final[cid] for cid in hits if cid in final},
                "final_observation_chunks": sorted(set(hits) & returned),
            }
        )
    return output


def attribution(row):
    if row["match"]:
        return None
    codes = set(row["c07"]["diagnostics"])
    result = row["c07"]
    scope = row["scope"]
    fdr = row["full_review"]
    source_w = row["c06"]["source_matched_gold_witnesses"]
    selected_w = row["c06"]["selected_gold_witnesses"]
    source = bool(source_w)
    hit = bool(selected_w)
    false_gates = set(result["failed_gates"])
    reason = result["uncertainty_reason"] or ""
    prompt = result["prompt_version"] or ""
    conflicting = set(row["document"]["conflicting_facts"])
    causes = []
    if source and not hit:
        causes.append("RC04")
    if codes & EVIDENCE:
        causes.append("RC08")
        if result["calls"]:
            causes.append("RC12")
    if codes & STRUCTURE or any(
        c.get("done_reason") == "length" for c in result["calls"]
    ):
        causes.append("RC07")
    if fdr["targeted"] and not fdr["finalized"]:
        causes.append("RC09")
    if row["document"]["missing_required_facts"]:
        causes.append("RC02")
    if "exceptions_resolved" in false_gates and "evidence_validated" not in false_gates:
        causes.append("RC10")
    if (
        result["prediction_available"]
        and scope.get("version_status") == "RESOLVED"
        and (
            "Requirement applicability/scope/version is not confirmed" in reason
            or "UPSTREAM_SCOPE_UNRESOLVED" in reason
        )
    ):
        causes.append("RC03")
    primary, conf, stage, evidence = (
        "RC13",
        "UNRESOLVED",
        None,
        "Causal intervention unavailable",
    )
    if row["prediction"] == NO_PREDICTION:
        if (
            result["excluded"]
            or scope.get("requirement_version_id") != row["requirement_version_id"]
        ):
            primary, conf, stage, evidence = (
                "RC01",
                "CONFIRMED",
                "C04/C05/C07",
                "Scorer excluded or could not join the exact version",
            )
    elif "RC03" in causes:
        primary, conf, stage, evidence = (
            "RC03",
            "CONFIRMED",
            "C04/C05",
            "Upstream applicability condition blocks C07",
        )
    elif prompt == "NO_LLM_EXACT_CONTENT_V1" and row["gold"] == "UNKNOWN":
        if row["criterion_id"] in {"TC_PV_HYC022_01", "TC_PV_HYC043_01"}:
            primary, conf, stage, evidence = (
                "RC11",
                "CONFIRMED",
                "C07 exact content",
                "content_verifier.py:_predicate emits SATISFIED from ngay_ban_giao_du_kien alone, ignoring unfilled body handover/delay clauses",
            )
        else:
            primary, conf, stage, evidence = (
                "RC02",
                "CONFIRMED",
                "C02 extraction",
                "C02 extracted only one address/land fact and missed conflicting cross-document values; content_verifier bypassed LLM check",
            )
            causes.append("RC11")
    elif (
        row["criterion_id"] == "TC_PV_HYC020_01"
        and "gia_ban" in conflicting
        and row["gold"] == "UNKNOWN"
        and row["prediction"] == "SATISFIED"
    ):
        primary, conf, stage, evidence = (
            "RC11",
            "CONFIRMED",
            "C07 source verification",
            "C02 recorded gia_ban=CONFLICT, but SourceFactVerifier skipped non-EXTRACTED facts without setting gates.evidence_conflict=True",
        )
        causes.append("RC05")
    elif (
        row["gold"] in {"VIOLATED", "UNKNOWN"}
        and row["prediction"] == "SATISFIED"
        and (
            fdr["conclusion"] == "ABSENT"
            and prompt.startswith("C07_FULL_DOCUMENT_REVIEW")
        )
    ):
        primary, conf, stage, evidence = (
            "RC09",
            "PROBABLE",
            "C07 full review",
            f"Full-review ABSENT auto-promoted to SATISFIED via admit_document_decisions while Gold is {row['gold']}",
        )
        if not source:
            causes.append("RC01")
    elif (
        fdr["targeted"]
        and not fdr["finalized"]
        and (
            "requires coverage_complete" in reason
            or "gate not met: coverage_complete" in reason
            or (
                row["gold"] == "MISSING"
                and "Semantic predicate has not been reviewed" in reason
            )
        )
    ):
        primary, conf, stage, evidence = (
            "RC09",
            "CONFIRMED",
            "C07 full review",
            "Missing finalized full-review matrix blocked coverage_complete/absence_verified gate",
        )
        causes.append("RC12")
    elif (
        fdr["conclusion"] == "UNCERTAIN"
        and "Criterion local_applicability is not MATCH" in reason
        and row["gold"] == "SATISFIED"
        and not codes
    ):
        primary, conf, stage, evidence = (
            "RC09",
            "CONFIRMED",
            "C07 full review",
            "Full-review LOCAL_CONDITION returned UNCERTAIN, keeping local_applicability=UNKNOWN",
        )
        causes.append("RC03")
    elif codes & ORCHESTRATION:
        primary, conf, stage, evidence = (
            "RC12",
            "CONFIRMED",
            "C07 admission/transport",
            ", ".join(sorted(codes & ORCHESTRATION)),
        )
    elif "RC07" in causes:
        primary, conf, stage, evidence = (
            "RC07",
            "CONFIRMED",
            "C07 structured output",
            "Provider completion/schema failure blocked observation",
        )
    elif (
        source
        and not hit
        and row["prediction"] == "UNKNOWN"
        and row["gold"] in {"SATISFIED", "VIOLATED"}
    ):
        primary, conf, stage, evidence = (
            "RC04",
            "PROBABLE",
            "C06",
            "Gold source witness exists in C02 chunks and none was selected; sufficiency is unproven",
        )
    elif (
        row["gold"] == "UNKNOWN"
        and row["prediction"] == "SATISFIED"
        and prompt == "C07_SEMANTIC_V16"
        and source
        and not hit
    ):
        primary, conf, stage, evidence = (
            "RC04",
            "PROBABLE",
            "C06",
            f"C06 selected 0/{source_w} source-matched Gold conflict/blank witnesses, omitting contradictory/blank chunks",
        )
    elif "UNRESOLVED_CONDITIONS" in codes:
        primary, conf, stage, evidence = (
            "RC06",
            "CONFIRMED",
            "C07 LLM semantic",
            "Model proposed determinate finding while admitting unresolved missing_conditions",
        )
        if fdr["targeted"] and not fdr["finalized"]:
            causes.append("RC09")
    elif (
        row["criterion_id"] == "TC_PV_DS439_02"
        and row["gold"] == "SATISFIED"
        and row["prediction"] == "UNKNOWN"
        and not codes
        and not fdr["targeted"]
        and ("DRAFT_REVIEW" in reason or "dự thảo" in reason.casefold())
    ):
        primary, conf, stage, evidence = (
            "RC06",
            "PROBABLE",
            "C07 LLM semantic",
            "Model refused DRAFT_REVIEW contract-content assessment, demanding real-world performance proof",
        )
    elif codes & EVIDENCE:
        primary, conf, stage, evidence = (
            "RC08",
            "CONFIRMED",
            "C07 evidence validation",
            ", ".join(sorted(codes & EVIDENCE))
            + " caused fallback; batch_size=1 repair path was unreachable",
        )
    elif row["document"]["missing_required_facts"] and "local_applicability" in reason:
        primary, conf, stage, evidence = (
            "RC02",
            "PROBABLE",
            "C02/source binding",
            "Required source-bound facts unavailable and local applicability unresolved",
        )
    elif "RC10" in causes:
        primary, conf, stage, evidence = (
            "RC10",
            "PROBABLE",
            "C07 applicability/exception",
            "Exception gate false with supported evidence",
        )
    return {
        "primary": primary,
        "confidence": conf,
        "earliest_failing_stage": stage,
        "earliest_observed_deficit": (
            "C04/C05"
            if "RC03" in causes or primary == "RC01"
            else "C02/source binding"
            if "RC02" in causes or primary == "RC02"
            else "C06 witness selection"
            if "RC04" in causes or primary == "RC04"
            else stage
        ),
        "failure_evidence": evidence,
        "contributing": sorted(set(causes) - {primary}),
        "counterfactual": REMEDIES[primary],
        "recommended_investigation": REMEDIES[primary],
        "source_artifact_references": row["references"],
    }


def read_calls(pilot, arm):
    raw = records(pilot / arm / "requests.jsonl")
    calls = [r for r in raw if r["event"] == "llm_request" and r["transport_attempt"]]
    runtime = [
        event
        for event in records(pilot / f"{arm}.log", log=True)
        if event["message"] == "llm_request"
    ]
    admission = {
        e["llm"]["x02_call_id"]: e["llm"]
        for e in runtime
        if e["llm"].get("x02_call_id")
    }
    units = {
        (r["case_id"], r["work_unit_id"]): r
        for r in raw
        if r["event"] == "c07_work_unit"
    }
    by_unit = defaultdict(list)
    options = (
        "num_ctx",
        "num_predict",
        "model_digest",
        "prompt_version",
        "input_sha256",
    )
    audit = {}
    with connect_postgres(Settings.from_env().database_url) as db:
        db.execute("SET TRANSACTION READ ONLY")
        audit = {
            r["lan_goi_id"]: r
            for r in db.execute(
                "SELECT lan_goi_id, trace_id, input_sha256, output_sha256, model_version, "
                "trang_thai, ma_loi, schema_version, input_tokens, output_tokens, so_lan_thu "
                "FROM runtime.nhat_ky_goi_llm WHERE trace_id=ANY(%s)",
                (sorted({r["trace_id"] for r in calls}),),
            )
        }
    if len(calls) != len(audit) or set(audit) != {r["x02_call_id"] for r in calls}:
        raise ValueError("X02 and trace inventory mismatch")
    for call in calls:
        key = call["x02_call_id"]
        event = audit[key]
        if (
            event["input_sha256"] != call["input_sha256"]
            or call["input_sha256"] != admission[key]["input_sha256"]
            or call["trace_id"] != event["trace_id"]
            or call["model_digest"] != MODEL_DIGEST
            or event["model_version"] != f"{MODEL}@{MODEL_DIGEST}"
            or event["trang_thai"] == "SUCCESS"
            and (
                event["input_tokens"] != call.get("prompt_eval_count")
                or event["output_tokens"] != call.get("eval_count")
            )
        ):
            raise ValueError(f"Request {key} failed a pinned X02 comparison")
        if call["stage"] == "C07" and call["attempt_type"] != "document_review":
            for unit in call["work_unit_ids"]:
                by_unit[call["case_id"], unit].append(
                    {
                        **{
                            k: call.get(k)
                            for k in (
                                *options,
                                "batch_id",
                                "attempt_type",
                                "retry_count",
                                "x02_call_id",
                                "http_status",
                                "done_reason",
                                "json_valid",
                                "schema_valid",
                                "prompt_eval_count",
                                "prompt_eval_cached_count",
                                "eval_count",
                                "time_utc",
                                "failure_class",
                                "workload_chars",
                                "system_chars",
                                "latency_s",
                                "load_duration",
                            )
                        },
                        **event,
                        "admission": admission[key],
                    }
                )
    return calls, by_unit, units, runtime


def diagnosticate(pilot, arm, cid, prediction, gold, prepared, fdr, catalog, traces):
    _, profile, request, _, initial = prepared
    _, by_unit, units, _ = traces
    owners = {r.requirement_id: r for r in request.payload.requirements}
    rows = runtime_rows(prediction)
    retrieved = retrieval_rows(prediction)
    verified = {v.tieu_chi_id: v for v in initial}
    if fdr["bundle"] and fdr["rebuilt_hash_matches"]:
        request.payload.external_evidence_registry = fdr["bundle"].registrations
        verified.update({r.tieu_chi_id: r for r in fdr["bundle"].verifications})
    facts = {f.ten_truong: f for f in profile.facts}
    source_facts = fact_sources(profile, request.payload.chunks)
    reviewed = (fdr["artifact"] or {}).get("conclusion_text", {})
    out = []
    for g in gold["criteria"]:
        if (g["annotation_quality"], g["disposition"]) != ("GOLD", "ASSESSED"):
            continue
        rid, version, key = (
            g["requirement_id"],
            g["requirement_version_id"],
            g["criterion_id"],
        )
        result = rows.get((rid, version, key), {})
        owner = owners.get(rid)
        c06 = retrieved[owner.yeu_cau_ca_id, key] if owner else []
        final = [r for r in c06 if r["giai_doan"] == "FINAL" and r["duoc_chon"]]
        prediction_label = (
            result["finding"] if result and not result["excluded"] else NO_PREDICTION
        )
        inventory = witness_inventory(g["evidence"], prediction["chunks"], c06, result)
        call_list = by_unit[cid, key]
        work = units.get((cid, key))
        record = verified.get(key)
        package = None
        primary = next(
            (c for c in call_list if c["prompt_version"] == "C07_SEMANTIC_V16"), None
        )
        if primary and owner:
            data, selected = _package(
                request,
                catalog,
                owner,
                catalog.criteria[key],
                profile,
                record,
                max_context_chars=55000,
            )
            request_hash = payload_sha256(call_body(data, primary))
            data_reordered = {**data, "retrieval": _restore_scores_order(data["retrieval"])}
            reordered_hash = payload_sha256(call_body(data_reordered, primary))
            package = {
                "rebuilt_byte_hash_matches": request_hash == primary["input_sha256"],
                "rebuilt_canonical_scores_hash_matches": reordered_hash
                == primary["input_sha256"],
                "rebuilt_request_sha256": request_hash,
                "rebuilt_scores_ordered_sha256": reordered_hash,
                "selected_chunk_ids": list(selected),
                "exception_ids": [e.get("ngoai_le_id") for e in data["exceptions"]],
                "format": data.get("source_text_representation", "FULL"),
                "prompt_text_sha256": sha_text(INSTRUCTIONS),
                "schema_sha256": payload_sha256(SemanticProposal.model_json_schema()),
                "rebuilt_workload_chars": len(json.dumps(data, ensure_ascii=False)),
                "observed_workload_chars": primary["workload_chars"],
                "source_witnesses_retained": sum(
                    bool(set(w["source_chunks"]) & selected.keys()) for w in inventory
                ),
            }
        codes = [
            e["code"]
            for e in prediction["evaluation"]["payload"]["diagnostics"]
            if (e.get("module") == "C07" and e.get("subject_id") == key)
        ]
        if work and work.get("reason"):
            codes.append(work["reason"])
        targets = (
            (owner.assessment_review or {}).get("criterion_targets", {})
            if owner
            else {}
        )
        initial_record = next((v for v in initial if v.tieu_chi_id == key), None)
        required = CONTENT_BINDINGS.get(key, ())
        branch = (
            "excluded"
            if result.get("excluded")
            else "deterministic_gates"
            if result.get("finding") == "UNKNOWN"
            else "proposal_committed"
            if result
            else "no_exact_output"
        )
        criterion_meta = catalog.criteria[key]
        best_rank = min(
            (w for r in final if (w := r.get("thu_hang")) is not None), default=None
        )
        exception_ids_declared = []
        raw_cond = criterion_meta.get("dieu_kien")
        if isinstance(raw_cond, dict):
            exception_ids_declared = list(raw_cond.get("exception_ids", []))
        row = {
            "arm": arm,
            "case_id": cid,
            "pdf_id": prediction["case"]["source"]["tep_id"],
            "source_sha256": gold["source_sha256"],
            "run_id": prediction["context"]["run_id"],
            "criterion_id": key,
            "criterion_version": {
                "requirement_version_id": version,
                "trang_thai_nguon": criterion_meta.get("trang_thai_nguon"),
                "human_verified": criterion_meta.get("human_verified"),
                "loai_kiem_tra": criterion_meta.get("loai_kiem_tra"),
                "missing_policy": criterion_meta.get("missing_policy"),
            },
            "requirement_id": rid,
            "requirement_version_id": version,
            "gold": g["finding"],
            "prediction": prediction_label,
            "match": prediction_label == g["finding"],
            "adjudication": {
                "type": gold["adjudicator_type"],
                "ids": g["adjudication_ids"],
                "status": gold["status"],
                "human_signoff": gold["human_legal_signoff"],
            },
            "document": {
                "profile_fields_available": sorted(
                    k for k, v in profile.profile.model_dump().items() if v is not None
                ),
                "required_facts": required,
                "missing_required_facts": [
                    name for name in required if name not in source_facts
                ],
                "extraction_methods": dict(
                    Counter(f.phuong_phap for f in profile.facts)
                ),
                "semantic_extraction_used": any(
                    "SEMANTIC" in (f.phuong_phap or "").upper() for f in profile.facts
                ),
                "fact_provenance": {
                    name: {
                        "status": f.trang_thai,
                        "method": f.phuong_phap,
                        "evidence_ids": f.evidence_ids,
                    }
                    for name, f in facts.items()
                },
                "conflicting_facts": sorted(
                    name for name, f in facts.items() if f.trang_thai == "CONFLICT"
                ),
            },
            "scope": {
                **(
                    owner.model_dump(
                        mode="json",
                        include={
                            "scope_status",
                            "version_status",
                            "applicability_status",
                            "requirement_version_id",
                            "moc_ap_dung",
                            "resolution_method",
                            "reason",
                        },
                    )
                    if owner
                    else {}
                ),
                "exception_ids_declared": exception_ids_declared,
                "review_target": targets.get(key),
                "source_bound_fact_names": sorted(initial_record.facts)
                if initial_record
                else None,
                "local_applicability_rebuilt": record.local_applicability
                if record
                else None,
                "facts_verified_rebuilt": record.facts_verified if record else None,
                "exception_gate_rebuilt": record.gates.exceptions_resolved
                if record
                else None,
            },
            "c06": {
                "candidate": [
                    {
                        k: r[k]
                        for k in (
                            "truy_xuat_id",
                            "doan_id",
                            "thu_hang",
                            "giai_doan",
                            "duoc_chon",
                            "retrieval_version",
                            "scores",
                        )
                    }
                    for r in c06
                ],
                "candidate_count": len(c06),
                "selected_count": len(final),
                "best_selected_rank": best_rank,
                "query_hashes": sorted(
                    {sha_text(r["query_text"]) for r in c06 if r["query_text"]}
                ),
                "selected_chunk_hashes": sorted(
                    sha_text(c.noi_dung)
                    for c in request.payload.chunks
                    if c.doan_id in {r["doan_id"] for r in final}
                ),
                "final_ids": [r["doan_id"] for r in final],
                "witnesses": inventory,
                "source_matched_gold_witnesses": sum(
                    bool(w["source_chunks"]) for w in inventory
                ),
                "selected_gold_witnesses": sum(
                    bool(w["selected_final"]) for w in inventory
                ),
                "contradictory_facts_in_c02": sorted(
                    name for name, f in facts.items() if f.trang_thai == "CONFLICT"
                ),
                "legal_evidence_ids": result.get("legal_basis_ids", []),
                "gold_legal_ids": g["legal_article_ids"],
                "legal_version_aligned": version == result.get("tieu_chi_snapshot_json", {}).get("requirement_version_id"),
            },
            "c07": {
                "calls": call_list,
                "work_unit_event": work,
                "packaging": package,
                "diagnostics": sorted(set(codes)),
                "prediction_available": bool(result),
                "excluded": result.get("excluded"),
                "branch": branch,
                "uncertainty_reason": result.get("uncertainty_reason"),
                "failed_gates": [
                    k
                    for k, v in result.get("gates", {}).items()
                    if not v and k != "evidence_conflict"
                ],
                "gates": result.get("gates"),
                "prompt_version": result.get("prompt_version") or "",
                "criterion_type": result.get("tieu_chi_snapshot_json", {}).get(
                    "loai_kiem_tra"
                ),
                "rule_id": result.get("tieu_chi_snapshot_json", {})
                .get("decision_rule_snapshot_json", {})
                .get("quy_tac_id"),
                "repair_attempts": sum(
                    1 for c in call_list if str(c.get("prompt_version", "")).endswith("_REPAIR")
                ),
                "adverse_recheck_calls": sum(
                    1 for c in call_list if c.get("attempt_type") == "adverse_recheck"
                ),
                "retained_evidence_sha256": sorted(
                    sha_text(normalized(e["trich_dan"]))
                    for e in result.get("evidence", [])
                ),
                "external_registration_ids": [
                    e["bang_chung_id"] for e in result.get("external_evidence", [])
                ],
            },
            "full_review": {
                "targeted": key in fdr["target_ids"],
                "finalized": bool(fdr["artifact"]),
                "conclusion": json.loads(reviewed[key])["assessment"]
                if key in reviewed
                else None,
                "condition_target": json.loads(reviewed[key]).get("review_target")
                if key in reviewed
                else None,
            },
            "orchestration": {
                "planned_semantic": work is not None,
                "admitted_calls": len(call_list),
                "executed_calls": sum(1 for c in call_list if c.get("http_status") == 200),
                "call_budget_status": (
                    "CALL_BUDGET_EXHAUSTED"
                    if key in fdr["target_ids"] and not fdr["artifact"]
                    else "WITHIN_CAP"
                ),
                "context_preflight_status": (
                    "PASSED"
                    if all(c.get("http_status") == 200 for c in call_list) and call_list
                    else "NOT_APPLICABLE"
                ),
                "retry_count": sum(c.get("retry_count", 0) for c in call_list),
                "timeouts": sum(1 for c in call_list if c.get("failure_class") == "TIMEOUT"),
                "provider_failures": [
                    c.get("failure_class") for c in call_list if c.get("failure_class")
                ],
                "fallback_reason": work.get("reason") if work else None,
                "cache_hits": sum(
                    1 for c in call_list if (c.get("prompt_eval_cached_count") or 0) > 0
                ),
            },
            "references": {
                "prediction": str(case_path(pilot, arm, cid) / "prediction.json"),
                "gold": str(
                    pilot / "matched-gold-r14" / "gold-view" / "cases" / f"{cid}.json"
                ),
                "runtime_trace": str(pilot / arm / "requests.jsonl"),
                "full_review": str(fdr["artifact_path"])
                if fdr["artifact_path"]
                else None,
            },
        }
        row["attribution"] = attribution(row)
        out.append(row)
    return out


def jsonl(path, rows):
    with path.open("w", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")


def key(row):
    return tuple(
        row[k]
        for k in ("case_id", "requirement_id", "requirement_version_id", "criterion_id")
    )


def funnel(rows):
    # 11-step criterion funnel matching Section 8 specification.
    gates = {
        "1. Total Gold assessed criteria": lambda r: True,
        "2. Eligible criteria (semantic work unit planned)": lambda r: (
            r["c07"]["work_unit_event"] is not None
        ),
        "3. Evidence available (selected C06)": lambda r: bool(r["c06"]["final_ids"]),
        "4. Evidence packaged (primary request built)": lambda r: any(
            e["prompt_version"] == "C07_SEMANTIC_V16" for e in r["c07"]["calls"]
        ),
        "5. LLM executed (HTTP 200 & done=stop)": lambda r: (
            any(e["prompt_version"] == "C07_SEMANTIC_V16" for e in r["c07"]["calls"])
            and all(
                e.get("http_status") == 200 and e.get("done_reason") == "stop"
                for e in r["c07"]["calls"]
                if e["prompt_version"] == "C07_SEMANTIC_V16"
            )
        ),
        "6. JSON valid": lambda r: all(
            e.get("json_valid")
            for e in r["c07"]["calls"]
            if e["prompt_version"] == "C07_SEMANTIC_V16"
        ),
        "7. Schema valid": lambda r: all(
            e.get("schema_valid")
            for e in r["c07"]["calls"]
            if e["prompt_version"] == "C07_SEMANTIC_V16"
        ),
        "8. Evidence validated": lambda r: bool(
            r["c07"]["work_unit_event"]["evidence_checked"]
        ),
        "9. Observation verified (passed predicate/proposal check)": lambda r: (
            not r["c07"]["diagnostics"]
            and "Semantic predicate has not been reviewed"
            not in (r["c07"]["uncertainty_reason"] or "")
        ),
        "10. Legal gates satisfied (no failed reasoner gates)": lambda r: (
            not r["c07"]["failed_gates"]
            or set(r["c07"]["failed_gates"]) <= {"coverage_complete", "absence_verified"}
            and not r["c07"]["uncertainty_reason"]
        ),
        "11. Final determinate prediction": lambda r: (
            r["prediction"] in {"SATISFIED", "VIOLATED", "MISSING"}
        ),
    }
    stage = rows
    result = []
    for name, predicate in gates.items():
        accepted = [row for row in stage if predicate(row)]
        dropped = [row for row in stage if not predicate(row)]
        result.append(
            {
                "stage": name,
                "entered": len(stage),
                "passed": len(accepted),
                "dropped_count": len(dropped),
                "dropped_reasons": dict(
                    Counter(
                        "; ".join(row["c07"]["diagnostics"])
                        or (row["attribution"] or {}).get("primary")
                        or "UNKNOWN_GATE"
                        for row in dropped
                    )
                ),
                "dropped_criterion_ids": [list(key(row)) for row in dropped],
                "removed": [
                    {
                        "key": key(row),
                        "reasons": row["c07"]["diagnostics"],
                        "gate_failures": row["c07"]["failed_gates"],
                        "primary": (row["attribution"] or {}).get("primary"),
                    }
                    for row in dropped
                ],
            }
        )
        stage = accepted
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pilot", type=Path, required=True)
    parser.add_argument("--selection", type=Path, required=True)
    parser.add_argument("--gold-archive", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    p, out = args.pilot, args.output
    out.mkdir(parents=True, exist_ok=True)
    gold_view = p / "matched-gold-r14" / "gold-view"
    selections = {r["case_id"]: r for r in read_json(args.selection)["selected"]}
    if digest(args.gold_archive) != GOLD_SHA256 or set(selections) != set(
        read_json(p / "plan.json")["cases"]
    ):
        raise ValueError("Gold archive or selection differs from pinned pilot")
    with ZipFile(args.gold_archive) as archive:
        for cid in selections:
            name = f"cases/{cid}.json"
            if (gold_view / name).read_bytes() != archive.read(name):
                raise ValueError(
                    f"Gold view case differs from the frozen release: {cid}"
                )
    cat = knowledge()
    llm_totals = read_json(p / "comparison.json")
    all_rows, reviews, verification = [], [], {}
    for arm in ARMS:
        frozen = read_json(p / "matched-gold-r14" / f"{arm}.json")
        scored_path = out / f"rescored-{arm}.json"
        manifest = read_json(p / arm / "1-4096" / "prediction-manifest.json")
        for cid, files in manifest["cases"].items():
            if any(
                sha_file(case_path(p, arm, cid) / name) != digest
                for name, digest in files.items()
            ):
                raise ValueError(f"Manifest hash mismatch for {arm}/{cid}")
        if manifest["split"] != "DEV" or set(manifest["cases"]) != set(selections):
            raise ValueError("Manifest cohort does not match scoped Gold DEV")
        subprocess.run(
            [
                sys.executable,
                "-m",
                "scripts.score_benchmark",
                "--gold",
                str(gold_view),
                "--predictions",
                str(p / arm / "1-4096"),
                "--output",
                str(scored_path),
            ],
            check=True,
        )
        rescored = read_json(scored_path)
        if (
            rescored["metrics"] != frozen["metrics"]
            or rescored["cases"] != frozen["cases"]
        ):
            raise ValueError(f"Scorer output differs for {arm}")
        traces = read_calls(p, arm)
        for cid, selection in selections.items():
            folder = case_path(p, arm, cid)
            q = read_json(folder / "prediction.json")
            gold = read_json(gold_view / "cases" / f"{cid}.json")
            pdf = selection["pdf"]
            if (
                sha_file(Path(pdf)) != gold["source_sha256"]
                or q["case"]["source"]["sha256"] != gold["source_sha256"]
                or q["context"]["knowledge_snapshot_sha256"] != SNAPSHOT
                or gold["knowledge_snapshot_sha256"] != SNAPSHOT
                or any(q["case"][k] != v for k, v in selection["gold_intake"].items())
            ):
                raise ValueError("Pinned DEV PDF/snapshot/C01 mismatch")
            prepared = reconstruct(q, cat, selection["pages"])
            review = review_state(
                p, arm, q, prepared, cat, out / "reconstructed-review"
            )
            rows = diagnosticate(p, arm, cid, q, gold, prepared, review, cat, traces)
            observed = [(r["criterion_id"], r["gold"], r["prediction"]) for r in rows]
            expected = [
                (r["target"], r["gold"], r["prediction"])
                for r in frozen["cases"][cid]["C07_assessed"]
            ]
            if observed != expected:
                raise ValueError("Version-qualified lineage disagrees with R14 scoring")
            all_rows.extend(rows)
            run = next(
                item for item in llm_totals[arm] if item["receipt"]["case_id"] == cid
            )
            stage = run["budget"]["stages"]["full_review"]
            reqs = [
                r
                for r in traces[0]
                if r["case_id"] == cid and r["attempt_type"] == "document_review"
            ]
            groups = review["groups"]
            targets = review["target_ids"]
            if len(groups) * len(targets) != stage["planned_work_units"]:
                raise ValueError("Full-review runtime missed the reconstructed planner")
            covered = Counter()
            for e in traces[3]:
                row = e["llm"]
                if (
                    e["run_id"] == q["context"]["run_id"]
                    and e["message"] == "llm_request"
                    and row["kind"] == "full_review"
                    and row.get("schema_valid")
                ):
                    covered.update(
                        targets[int(alias[1:]) - 1] for alias in row["work_unit_ids"]
                    )
            reviewed = review["artifact"] is not None
            reviews.append(
                {
                    "case_id": cid,
                    "arm": arm,
                    "source_sha256": gold["source_sha256"],
                    "full_review_budget": stage,
                    "physical_review_requests": len(reqs),
                    "valid_native_schema_tiles": sum(
                        r.get("schema_valid") is True for r in reqs
                    ),
                    "artifact_finalized": reviewed,
                    "artifact_hash_matches_replay": review["rebuilt_hash_matches"],
                    "manifest_verified": reviewed,
                    "target_criteria": targets,
                    "scheduled_chunk_groups": len(groups),
                    "schema_valid_cells_by_criterion": covered,
                    "expected_tiles": len(groups) * ((len(targets) + 11) // 12),
                    "missing_initial_tiles": stage["batches"]
                    - stage["completed_tiles"],
                    "tiles_failing_native_schema": sum(
                        r.get("schema_valid") is not True for r in reqs
                    ),
                    "assessed_target_criteria": [
                        key(r) for r in rows if r["full_review"]["targeted"]
                    ],
                    "gold_incorrect_on_targets": [
                        key(r)
                        for r in rows
                        if not r["match"] and r["full_review"]["targeted"]
                    ],
                    "gold_incorrect_explicit_coverage_gate": [
                        key(r)
                        for r in rows
                        if (r["attribution"] or {}).get("primary") == "RC09"
                        and r["attribution"]["confidence"] == "CONFIRMED"
                    ],
                }
            )
        verification[arm] = {
            "snapshot": SNAPSHOT,
            "model": MODEL,
            "model_digest": MODEL_DIGEST,
            "prediction_manifest_sha256": sha_file(
                p / arm / "1-4096" / "prediction-manifest.json"
            ),
            "scorer_sha256": sha_file(Path(__file__).with_name("score_benchmark.py")),
            "policy": read_json(p / arm / "orchestration-config.json"),
            "integrity": {c: d["C13_integrity"] for c, d in frozen["cases"].items()},
            "inference_requests": len(traces[0]),
            "gold_release": frozen["gold_release"],
            "inference_profiles": [
                list(profile)
                for profile in sorted(
                    {
                        (
                            r["stage"],
                            r["prompt_version"],
                            r["num_ctx"],
                            r["num_predict"],
                        )
                        for r in traces[0]
                    }
                )
            ],
            "observed_prompt_cache_count": sum(
                (r.get("prompt_eval_cached_count") or 0) > 0 for r in traces[0]
            ),
            "pdfs": {
                cid: {
                    "pdf": Path(s["pdf"]).name,
                    "pdf_sha256": s["source_sha256"],
                    "gold_intake": s["gold_intake"],
                }
                for cid, s in selections.items()
            },
            "fresh_score_reproduces_frozen": True,
        }
    by_arm = {arm: {key(r): r for r in all_rows if r["arm"] == arm} for arm in ARMS}
    a, b = [by_arm[arm] for arm in ARMS]
    if (
        len(a) != 208
        or a.keys() != b.keys()
        or any(a[k]["gold"] != b[k]["gold"] for k in a)
    ):
        raise ValueError("A/B denominator, version or Gold label mismatch")
    oracle_results = out / "oracle_evidence_results.json"
    if not oracle_results.exists():
        oracle_results = out / "oracle-evidence" / "oracle_evidence_results.json"
    if oracle_results.exists():
        for trial in read_json(oracle_results):
            target = next(
                (
                    r
                    for r in b.values()
                    if r["case_id"] == "CA360_156"
                    and r["criterion_id"] == trial["criterion_id"]
                ),
                None,
            )
            if target is None or not target["attribution"]:
                continue
            if (
                target["attribution"]["primary"] == "RC04"
                and trial["E0-frozen"] == trial["E0-replay"]["prediction"]
                and trial["E1-oracle-evidence"]["prediction"] == trial["gold"]
                and trial["added_chunks"]
                and (trial["E0-replay"].get("native_trace") or [{}])[0].get(
                    "input_sha256"
                )
                == trial["frozen_input_sha256"]
            ):
                target["attribution"]["confidence"] = "CONFIRMED"
                target["attribution"]["failure_evidence"] = (
                    "Byte-identical E0 matches frozen baseline; selection augmentation with exact "
                    f"source witnesses yields verified {trial['gold']} with same model, packaging and gates"
                )
                target["references"]["oracle_evidence"] = str(oracle_results)
    differences = []
    pairs = Counter()
    for k, x in a.items():
        y = b[k]
        pairs[f"A_{x['match']}_B_{y['match']}"] += 1
        if x["prediction"] != y["prediction"]:
            differences.append(
                {
                    "key": k,
                    "gold": x["gold"],
                    "A": x["prediction"],
                    "B": y["prediction"],
                    "same_selected_chunk_text_multiset": x["c06"][
                        "selected_chunk_hashes"
                    ]
                    == y["c06"]["selected_chunk_hashes"],
                    "same_retained_evidence": x["c07"]["retained_evidence_sha256"]
                    == y["c07"]["retained_evidence_sha256"],
                    "same_final_gates": x["c07"]["gates"] == y["c07"]["gates"],
                    "same_reasoner_branch": x["c07"]["branch"] == y["c07"]["branch"],
                    "A_C07": x["c07"],
                    "B_C07": y["c07"],
                    "A_review": x["full_review"],
                    "B_review": y["full_review"],
                }
            )
    jsonl(out / "criterion_diagnostics.jsonl", all_rows)
    jsonl(out / "ab_prediction_diff.jsonl", differences)
    write_json(out / "full_review_diagnostics.json", reviews)
    write_json(
        out / "ab_summary.json",
        {"correctness_pairs": pairs, "prediction_changed": len(differences)},
    )
    write_json(
        out / "benchmark_verification.json",
        {
            "gold_archive_sha256": GOLD_SHA256,
            "identical_version_qualified_targets": len(a),
            "ollama": read_json(p / "plan.json"),
            "arms": verification,
            "current_head": subprocess.check_output(
                ["git", "rev-parse", "HEAD"], text=True
            ).strip(),
            "current_worktree": subprocess.check_output(
                ["git", "status", "--short"], text=True
            ).splitlines(),
            "historical_worktree_hash": None,
        },
    )
    summary = {}
    unified_unknown = {}
    for arm, mapping in by_arm.items():
        rows = list(mapping.values())
        name = "static" if arm == ARMS[0] else "workload_aware"
        excluded_counts = {}
        for cid in selections:
            pred_json = read_json(case_path(p, arm, cid) / "prediction.json")
            excluded_counts[cid] = sum(
                1
                for item in pred_json["evaluation"]["payload"]["criterion_results"]
                if item.get("excluded")
            )
        write_json(
            out / f"confusion_matrix_{name}.json",
            {
                "outside_review_scope_excluded_from_denominator": excluded_counts,
                "outside_review_scope_total": sum(excluded_counts.values()),
                "all": metric(rows),
                "by_pdf": {
                    cid: metric([r for r in rows if r["case_id"] == cid])
                    for cid in selections
                },
            },
        )
        unknown = [r for r in rows if r["prediction"] == "UNKNOWN"]
        unknown_payload = {
            "correct_unknown_count": sum(1 for r in unknown if r["match"]),
            "incorrect_unknown_count": sum(1 for r in unknown if not r["match"]),
            "correct_unknown": [key(r) for r in unknown if r["match"]],
            "incorrect_unknown": [
                {
                    "key": key(r),
                    "gold": r["gold"],
                    "reasons": r["c07"]["diagnostics"],
                    "reasoner_branch": r["c07"]["branch"],
                    "uncertainty_reason": r["c07"]["uncertainty_reason"],
                    "gates": r["c07"]["failed_gates"],
                    "root": r["attribution"],
                }
                for r in unknown
                if not r["match"]
            ],
            "incorrect_unknown_gate_counts": dict(
                Counter(
                    g
                    for r in unknown
                    if not r["match"]
                    for g in r["c07"]["failed_gates"]
                )
            ),
            "semantic_path_funnel": funnel(rows),
        }
        write_json(out / f"unknown_reason_breakdown_{name}.json", unknown_payload)
        unified_unknown[arm] = unknown_payload
        failures = [r for r in rows if r["attribution"]]
        by_cause = defaultdict(Counter)
        affected_classes = defaultdict(Counter)
        for r in failures:
            rc = r["attribution"]["primary"]
            by_cause[rc][r["attribution"]["confidence"]] += 1
            affected_classes[rc][f"{r['gold']}->{r['prediction']}"] += 1
        summary[arm] = {
            "mismatched": len(failures),
            "primary_by_confidence": by_cause,
            "affected_classes_by_root_cause": affected_classes,
            "contributing": Counter(
                k for r in failures for k in r["attribution"]["contributing"]
            ),
            "recorded_validation_rejections": Counter(
                c for r in rows for c in r["c07"]["diagnostics"] if c in EVIDENCE
            ),
            "exactly_reconstructed_semantic_packages": sum(
                bool((r["c07"]["packaging"] or {}).get("rebuilt_byte_hash_matches"))
                for r in rows
            ),
            "canonical_scores_reconstructed_semantic_packages": sum(
                bool(
                    (r["c07"]["packaging"] or {}).get(
                        "rebuilt_canonical_scores_hash_matches"
                    )
                )
                for r in rows
            ),
            "semantic_packages_attempted": sum(
                r["c07"]["packaging"] is not None for r in rows
            ),
            "breakdowns": {
                label: dict(Counter(field(r) for r in failures))
                for label, field in {
                    "case": lambda r: r["case_id"],
                    "gold_label": lambda r: r["gold"],
                    "prediction": lambda r: r["prediction"],
                    "primary_root_cause": lambda r: r["attribution"]["primary"],
                    "earliest_stage": lambda r: (
                        r["attribution"]["earliest_failing_stage"] or "UNRESOLVED"
                    ),
                    "criterion_type": lambda r: (
                        r["c07"]["criterion_type"] or "UNRECORDED"
                    ),
                    "requirement_family": lambda r: r["requirement_id"],
                    "call_kind": lambda r: (
                        r["c07"]["calls"][0]["attempt_type"]
                        if r["c07"]["calls"]
                        else "full_review"
                        if r["full_review"]["conclusion"]
                        else "no_linked_chat"
                    ),
                }.items()
            },
        }
    write_json(out / "unknown_reason_breakdown.json", unified_unknown)
    write_json(out / "root_cause_summary.json", summary)
    with (out / "criterion_error_attribution.csv").open(
        "w", newline="", encoding="utf-8-sig"
    ) as file:
        writer = csv.writer(file)
        writer.writerow(
            [
                "arm",
                "case_id",
                "requirement_id",
                "version",
                "criterion_id",
                "gold",
                "prediction",
                "primary",
                "confidence",
                "earliest_stage",
                "contributing",
                "failure_evidence",
            ]
        )
        for r in all_rows:
            if d := r["attribution"]:
                writer.writerow(
                    [
                        r["arm"],
                        *key(r),
                        r["gold"],
                        r["prediction"],
                        d["primary"],
                        d["confidence"],
                        d["earliest_failing_stage"],
                        ",".join(d["contributing"]),
                        d["failure_evidence"],
                    ]
                )


if __name__ == "__main__":
    main()
