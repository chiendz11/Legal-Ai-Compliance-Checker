"""Diagnose exact structural causes of RC08 rejections and measure matched A/B LLM nondeterminism."""

import argparse
import difflib
import re
from collections import Counter
from pathlib import Path

from legal_checker.modules.compliance.decision_rules import parse_json_object
from legal_checker.modules.compliance.llm_contracts import SemanticProposal
from legal_checker.modules.compliance.llm_observations import (
    INSTRUCTIONS,
    PROMPT_VERSION,
    SCHEMA_VERSION,
    ProposalValidationError,
    _package,
    _proposal_observation,
    _quote_catalog,
)
from legal_checker.modules.compliance.run_c07 import JsonlAuditSink
from legal_checker.shared.llm.audit import payload_sha256
from legal_checker.shared.llm.ollama_client import (
    OllamaComplianceClient,
    OllamaComplianceSettings,
)

from scripts.audit_c07_rca import call_body, read_calls
from scripts.c07_rca_inputs import (
    MODEL,
    MODEL_DIGEST,
    case_path,
    knowledge,
    reconstruct,
    records,
    review_state,
)
from scripts.llm_profile_trace import Trace
from scripts.run_benchmark import read_json, write_json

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


def restore_scores_order(request):
    cloned = request.model_copy(deep=True)
    for row in cloned.payload.retrieval:
        row.scores = {
            k: row.scores[k] for k in sorted(row.scores, key=lambda k: (SCORE_RANK.get(k, 999), k))
        }
    return cloned


def classify_external_id(value: str, package: dict, quote_catalog: dict, selected: dict) -> str:
    aliases = {
        row["external_alias"]: row["bang_chung_id"]
        for row in package.get("external_registry_metadata_only", [])
    }
    if value in aliases:
        return "external_alias_E_pattern_matched_registry"
    if re.fullmatch(r"E\d+", value):
        return "external_alias_E_pattern_empty_or_unmatched"
    if value in quote_catalog or re.fullmatch(r"Q\d+", value):
        return "quote_id_Q_placed_in_external_ids"
    if value in selected or "_DOAN_" in value:
        return "chunk_doan_id_placed_in_external_ids"
    if value.startswith(("ART_", "DKPL", "ANNEX_", "VBPL", "VB_")):
        return "legal_article_id_placed_in_external_ids"
    if value.startswith(("TC_", "PV_", "FAM_")):
        return "criterion_or_version_id_placed_in_external_ids"
    return f"other_unregistered_pattern(len={len(value)})"


def classify_quote_item(item, selected: dict, quote_catalog: dict) -> dict:
    qid = item.quote_id
    did = item.doan_id
    if qid is not None:
        q = quote_catalog.get(qid)
        if q is None:
            return {
                "kind": "out_of_range_quote_id" if re.fullmatch(r"Q\d+", qid) else "non_Q_quote_id",
                "quote_id_shape": "Q#" if re.fullmatch(r"Q\d+", qid) else f"nonQ(len={len(qid)})",
                "doan_id_in_selected": did in selected,
            }
        if q["doan_id"] != did:
            close = difflib.get_close_matches(did, list(selected), n=1, cutoff=0.8)
            return {
                "kind": (
                    "valid_quote_id_other_selected_doan_id"
                    if did in selected
                    else "valid_quote_id_typoed_doan_id"
                    if close
                    else "valid_quote_id_unknown_doan_id"
                ),
                "quote_id": qid,
                "expected_doan_suffix": q["doan_id"][-4:],
                "returned_doan_in_selected": did in selected,
                "returned_doan_suffix": did[-4:] if did else None,
            }
    if did not in selected:
        return {"kind": "foreign_doan_id", "has_quote_id": qid is not None}
    if not item.trich_dan:
        return {"kind": "empty_quote", "has_quote_id": qid is not None}
    return {"kind": "valid_or_offset_issue", "has_quote_id": qid is not None}


def inspect_case_arm(pilot, sel, cat, arm, cid, review_dir, by_unit):
    q = read_json(case_path(pilot, arm, cid) / "prediction.json")
    prep = reconstruct(q, cat, sel[cid]["pages"])
    ctx, profile, req, _, initial = prep
    rev = review_state(pilot, arm, q, prep, cat, review_dir)
    verified = {v.tieu_chi_id: v for v in initial}
    if rev["bundle"]:
        req.payload.external_evidence_registry = rev["bundle"].registrations
        verified.update({r.tieu_chi_id: r for r in rev["bundle"].verifications})
    req_ordered = restore_scores_order(req)
    owners = {}
    for r in req_ordered.payload.requirements:
        if r.version_status == "RESOLVED" and r.requirement_version_id:
            for c in cat.criteria_for(r.requirement_version_id):
                owners[c["tieu_chi_id"]] = r
    return ctx, profile, req_ordered, verified, owners


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pilot", type=Path, required=True)
    parser.add_argument("--selection", type=Path, required=True)
    parser.add_argument("--diagnostics", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    out_dir = args.output / "rc08-anatomy"
    out_dir.mkdir(parents=True, exist_ok=True)
    sel = {r["case_id"]: r for r in read_json(args.selection)["selected"]}
    cat = knowledge()
    diag_rows = [r for r in records(args.diagnostics) if r["arm"] == "B-workload"]
    by_case_crit = {(r["case_id"], r["criterion_id"]): r for r in diag_rows}

    # Select CA360_212 UNREGISTERED_EXTERNAL_ID cases where external_registry is non-empty
    c212_with_reg = [
        (r["case_id"], r["criterion_id"])
        for r in diag_rows
        if r["case_id"] == "CA360_212"
        and "UNREGISTERED_EXTERNAL_ID" in r["c07"]["diagnostics"]
        and r["full_review"]["conclusion"] in ("PRESENT", "UNCERTAIN")
    ][:3]

    rc08_targets = [
        ("CA360_156", "TC_PV_DS442_01"),
        ("CA360_156", "TC_ACCOUNT_2021_01"),
        ("CA360_156", "TC_ACCOUNT_2021_04"),
        ("CA360_156", "TC_PV_HYC029_01"),
        ("CA360_156", "TC_MODEL01_2022_12"),
        ("CA360_156", "TC_PV_HYC038_01"),
        ("CA360_156", "TC_PV_HYC002_01"),
        ("CA360_156", "TC_PV_DS418_01"),
        ("CA360_156", "TC_PV_DS441_01"),
        ("CA360_156", "TC_PV_HYC037_02"),
        ("CA360_156", "TC_MODEL01_2022_11"),
        ("CA360_212", "TC_PV_HYC042_01"),
        *c212_with_reg,
    ]
    nondet_targets = [
        ("CA360_156", "TC_ACCOUNT_2021_01"),
        ("CA360_156", "TC_PV_HYC038_01"),
        ("CA360_212", "TC_PV_HYC002_01"),
    ]

    traces_b = read_calls(args.pilot, "B-workload")
    _, by_unit_b, _, _ = traces_b
    prepared_cache = {}
    for cid in ("CA360_156", "CA360_212"):
        prepared_cache[cid] = inspect_case_arm(
            args.pilot, sel, cat, "B-workload", cid, args.output / "reconstructed-review", by_unit_b
        )

    trace = Trace(out_dir / "requests.jsonl", max_per_kind=60, token_cap=1_500_000, deadline=900)
    trace.install()
    sink = JsonlAuditSink(out_dir / "x02.jsonl")
    client = OllamaComplianceClient(
        OllamaComplianceSettings(
            model=MODEL,
            context_tokens=32768,
            max_output_tokens=4096,
            timeout_seconds=150,
        ),
        sink,
    )
    trace.begin("CA360_156", Path(sel["CA360_156"]["pdf"]).name, "pin", {})
    if client.digest() != MODEL_DIGEST:
        raise ValueError("Model digest mismatch")

    rc08_results = []
    pattern_counts = Counter()
    for cid, key in rc08_targets:
        ctx, profile, req, verified, owners = prepared_cache[cid]
        call = next(c for c in by_unit_b[cid, key] if c["prompt_version"] == PROMPT_VERSION)
        package, selected = _package(
            req,
            cat,
            owners[key],
            cat.criteria[key],
            profile,
            verified.get(key),
            max_context_chars=55000,
        )
        rebuilt_hash = payload_sha256(call_body(package, call))
        quote_catalog = _quote_catalog(selected)
        trace.begin(cid, Path(sel[cid]["pdf"]).name, "rc08-anatomy", {"criterion": key})
        resp = client.complete(
            ctx,
            instructions=INSTRUCTIONS,
            payload=package,
            schema=SemanticProposal.model_json_schema(),
            prompt_version=PROMPT_VERSION,
            schema_version=SCHEMA_VERSION,
        )
        proposal = SemanticProposal.model_validate(parse_json_object(resp.content))
        error_code = None
        try:
            _proposal_observation(proposal, selected, req, resp.model_version)
        except ProposalValidationError as exc:
            error_code = exc.code

        ext_patterns = [
            classify_external_id(eid, package, quote_catalog, selected)
            for eid in proposal.external_evidence_ids
        ]
        quote_patterns = [
            classify_quote_item(item, selected, quote_catalog) for item in proposal.evidence
        ]
        if error_code == "UNREGISTERED_EXTERNAL_ID":
            for p in ext_patterns:
                pattern_counts[f"UNREGISTERED_EXTERNAL_ID:{p}"] += 1
        elif error_code == "FOREIGN_QUOTE_ID":
            for p in quote_patterns:
                if p["kind"] != "valid_or_offset_issue":
                    pattern_counts[f"FOREIGN_QUOTE_ID:{p['kind']}"] += 1
        elif error_code is not None:
            pattern_counts[f"OTHER:{error_code}"] += 1

        row_b = by_case_crit[cid, key]
        rc08_results.append(
            {
                "case_id": cid,
                "criterion_id": key,
                "gold": row_b["gold"],
                "historical_B_prediction": row_b["prediction"],
                "historical_B_diagnostics": row_b["c07"]["diagnostics"],
                "input_sha256_matches_historical_X02": rebuilt_hash == call["input_sha256"],
                "external_registry_count": len(package.get("external_registry_metadata_only", [])),
                "quote_catalog_size": len(quote_catalog),
                "selected_chunks_count": len(selected),
                "replayed_finding": proposal.proposed_finding,
                "replayed_error_code": error_code,
                "proposal_sha256": payload_sha256(proposal),
                "external_evidence_ids_count": len(proposal.external_evidence_ids),
                "external_id_patterns": ext_patterns,
                "quote_items_count": len(proposal.evidence),
                "quote_patterns": quote_patterns,
                "eval_count": resp.output_tokens,
            }
        )
        print(
            f"[RC08] {cid} {key}: hist={row_b['c07']['diagnostics']} -> replay={error_code} "
            f"(hash_match={rebuilt_hash == call['input_sha256']}, ext={ext_patterns}, quote={quote_patterns})",
            flush=True,
        )

    # Part B: Repeated matched nondeterminism probe (3 runs per criterion)
    nondet_results = []
    for cid, key in nondet_targets:
        ctx, profile, req, verified, owners = prepared_cache[cid]
        call = next(c for c in by_unit_b[cid, key] if c["prompt_version"] == PROMPT_VERSION)
        package, selected = _package(
            req,
            cat,
            owners[key],
            cat.criteria[key],
            profile,
            verified.get(key),
            max_context_chars=55000,
        )
        rebuilt_hash = payload_sha256(call_body(package, call))
        trials = []
        for idx in range(3):
            trace.begin(
                cid, Path(sel[cid]["pdf"]).name, f"nondet-rep-{idx + 1}", {"criterion": key}
            )
            resp = client.complete(
                ctx,
                instructions=INSTRUCTIONS,
                payload=package,
                schema=SemanticProposal.model_json_schema(),
                prompt_version=PROMPT_VERSION,
                schema_version=SCHEMA_VERSION,
            )
            proposal = SemanticProposal.model_validate(parse_json_object(resp.content))
            error_code = None
            try:
                _proposal_observation(proposal, selected, req, resp.model_version)
            except ProposalValidationError as exc:
                error_code = exc.code
            trials.append(
                {
                    "repeat": idx + 1,
                    "proposal_sha256": payload_sha256(proposal),
                    "proposed_finding": proposal.proposed_finding,
                    "error_code": error_code,
                    "eval_count": resp.output_tokens,
                }
            )
        nondet_results.append(
            {
                "case_id": cid,
                "criterion_id": key,
                "input_sha256_matches_historical_X02": rebuilt_hash == call["input_sha256"],
                "unique_proposal_hashes": len({t["proposal_sha256"] for t in trials}),
                "unique_outcomes": len({(t["proposed_finding"], t["error_code"]) for t in trials}),
                "trials": trials,
            }
        )
        print(
            f"[NONDET] {cid} {key}: unique_hashes={len({t['proposal_sha256'] for t in trials})}/3, "
            f"trials={[(t['proposed_finding'], t['error_code']) for t in trials]}",
            flush=True,
        )

    summary = {
        "model": MODEL,
        "model_digest": MODEL_DIGEST,
        "rc08_replay_count": len(rc08_results),
        "historical_input_hash_exact_matches": sum(
            r["input_sha256_matches_historical_X02"] for r in rc08_results
        ),
        "replayed_error_counts": dict(
            Counter(r["replayed_error_code"] or "ACCEPTED" for r in rc08_results)
        ),
        "structural_pattern_counts": dict(pattern_counts),
        "rc08_trials": rc08_results,
        "nondeterminism_probe": nondet_results,
    }
    write_json(out_dir / "results.json", summary)
    write_json(args.output / "rc08_rejection_anatomy.json", summary)


if __name__ == "__main__":
    main()
