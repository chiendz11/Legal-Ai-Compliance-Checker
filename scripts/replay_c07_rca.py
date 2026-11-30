"""Run controlled C07 counterfactuals on the pinned DEV pilot, with normal validators."""

import argparse
from collections import defaultdict
from pathlib import Path

from legal_checker.modules.compliance.llm_observations import (
    LLMObservationProvider,
    _package,
)
from legal_checker.modules.compliance.run_c07 import JsonlAuditSink, run_assessment
from legal_checker.modules.retrieval.coverage import add_review_candidates
from legal_checker.shared.llm import orchestration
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
from scripts.diagnose_c07_rc08_and_ab import restore_scores_order
from scripts.llm_profile_trace import Trace
from scripts.run_benchmark import read_json, write_json

CASE = "CA360_156"
SUBSET = {
    "TC_PV_DS418_01": "missed retrieved source witness and validator rejection",
    "TC_PV_DS441_01": "missed retrieved source witness and validator rejection",
    "TC_PV_DS442_01": "missed retrieved source witness and validator rejection",
    "TC_PV_HYC038_01": "A/B disagreement with missed source witness",
    "TC_MODEL01_2022_05": "incorrect UNKNOWN for an adverse Gold label",
    "TC_MODEL01_2022_11": "incorrect UNKNOWN for MISSING with a source witness",
    "TC_PV_HYC001_01": "false SATISFIED, Gold UNKNOWN",
    "TC_PV_HYC044_02": "validator rejection; all exact witnesses already selected",
    "TC_PV_HYC040_01": "correct control; all exact witnesses already selected",
    "TC_PV_HYC006_01": "VIOLATED with partial witness selection (1/2) and incomplete FDR",
    "TC_PV_HYC037_02": "VIOLATED with partial witness selection (1/3) and FOREIGN_QUOTE_ID",
    "TC_MODEL01_2022_12": "VIOLATED with partial witness selection (1/3) and UNREGISTERED_EXTERNAL_ID",
}


def select_evidence(request, context, owner, row, catalog):
    new_ids = list(
        dict.fromkeys(
            cid
            for witness in row["c06"]["witnesses"]
            for cid in witness["source_chunks"]
            if cid not in row["c06"]["final_ids"]
        )
    )
    if not new_ids:
        return request, new_ids
    updated = request.model_copy(deep=True)
    updated.payload.retrieval = add_review_candidates(
        context,
        updated.payload.requirements,
        updated.payload.chunks,
        updated.payload.retrieval,
        {(owner.yeu_cau_ca_id, row["criterion_id"]): new_ids},
        catalog,
        review_sha256=row["source_sha256"],
        retrieval_version="RCA_DEV_EXACT_WITNESS_V1",
        score_key="rca_dev_exact_witness",
    )
    return updated, new_ids


def observe(
    context, profile, request, catalog, verifications, client, criterion, policy
):
    provider = LLMObservationProvider(
        client,
        automatic_draft_review=True,
        verify_adverse_evidence=True,
        verifications=verifications,
        max_calls=1,
        criterion_ids=[criterion],
        batch_size=1,
        max_context_chars=55000,
    )
    with orchestration.run_scope(
        policy, context, request.payload.hop_dong_id
    ) as budget:
        result = run_assessment(request, catalog, provider=provider, profile=profile)
    a = next(row for row in result.batch.analyses if row.tieu_chi_id == criterion)
    r = next(row for row in result.results if row.tieu_chi_id == criterion)
    return {
        "prediction": r.finding if not r.excluded else "NO_PREDICTION",
        "parsed_proposal": a.proposal.proposed_finding if a.proposal else None,
        "proposal_sha256": payload_sha256(a.proposal) if a.proposal else None,
        "candidate_verified": a.observation_proposal is not None
        and a.error_code is None,
        "verified_observation": a.observation.proposed_finding,
        "error": a.error_code,
        "reason": r.uncertainty_reason,
        "gates": r.gates.model_dump(),
        "final_evidence_chunks": [e.doan_id for e in r.evidence],
        "budget": budget.summary() if budget else None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pilot", type=Path, required=True)
    parser.add_argument("--selection", type=Path, required=True)
    parser.add_argument("--diagnostics", type=Path, required=True)
    parser.add_argument("--policy", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    selection = next(
        row for row in read_json(args.selection)["selected"] if row["case_id"] == CASE
    )
    prediction = read_json(
        case_path(args.pilot, "B-workload", CASE) / "prediction.json"
    )
    if any(prediction["case"][k] != v for k, v in selection["gold_intake"].items()):
        raise ValueError("Counterfactual does not match the Gold C01")
    cat = knowledge()
    context, profile, request, _, verifications = reconstruct(
        prediction, cat, selection["pages"]
    )
    request = restore_scores_order(request)
    if request.payload.external_evidence_registry or any(
        d["code"] == "FULL_DOCUMENT_REVIEW_COMPLETED"
        for d in prediction["evaluation"]["payload"]["diagnostics"]
    ):
        raise ValueError(
            "E1 requires a checkpoint without a finalized full-review registry"
        )
    verification = {row.tieu_chi_id: row for row in verifications}
    owner = {row.requirement_id: row for row in request.payload.requirements}
    selected = {
        row["criterion_id"]: row
        for row in records(args.diagnostics)
        if row["arm"] == "B-workload"
        and row["case_id"] == CASE
        and row["criterion_id"] in SUBSET
    }
    if selected.keys() != SUBSET.keys():
        raise ValueError("E1 selection differs from planned subset")
    policy = orchestration.Policy.load(args.policy)
    trace = Trace(
        args.output / "requests.jsonl", max_per_kind=30, token_cap=400000, deadline=600
    )
    trace.install()
    client = OllamaComplianceClient(
        OllamaComplianceSettings(
            model=MODEL,
            context_tokens=32768,
            max_output_tokens=4096,
            timeout_seconds=150,
        ),
        JsonlAuditSink(args.output / "x02.jsonl"),
    )
    trace.begin(CASE, Path(selection["pdf"]).name, "pin", {})
    if client.digest() != MODEL_DIGEST:
        raise ValueError("Counterfactual requires the original Ollama digest")
    results = []
    for index, (cid, reason) in enumerate(SUBSET.items()):
        row = selected[cid]
        r = owner[row["requirement_id"]]
        first = next(
            c for c in row["c07"]["calls"] if c["prompt_version"] == "C07_SEMANTIC_V16"
        )
        payload, _ = _package(
            request,
            cat,
            r,
            cat.criteria[cid],
            profile,
            verification[cid],
            max_context_chars=55000,
        )
        if payload_sha256(call_body(payload, first)) != first["input_sha256"]:
            raise ValueError(f"Counterfactual baseline body differs from X02: {cid}")
        modified, added = select_evidence(request, context, r, row, cat)
        arms = {"E0-replay": request, "E1-oracle-evidence": modified}
        order = list(arms) if index % 2 == 0 else list(reversed(arms))
        result = {
            "criterion_id": cid,
            "requirement_version_id": row["requirement_version_id"],
            "purpose": reason,
            "gold": row["gold"],
            "E0-frozen": row["prediction"],
            "frozen_input_sha256": first["input_sha256"],
            "added_chunks": added,
            "gold_witness_source_matches": row["c06"]["source_matched_gold_witnesses"],
            "gold_witness_total": len(row["c06"]["witnesses"]),
            "execution_order": order,
        }
        for arm in order:
            trace.begin(CASE, Path(selection["pdf"]).name, arm, {"criterion": cid})
            result[arm] = observe(
                context, profile, arms[arm], cat, verifications, client, cid, policy
            )
        results.append(result)
        write_json(args.output / "oracle_evidence_results.json", results)
        print(
            cid,
            result["E0-frozen"],
            *(result[arm]["prediction"] for arm in arms),
            flush=True,
        )
    trace_by_cell = defaultdict(list)
    for row in records(args.output / "requests.jsonl"):
        if row["event"] == "llm_request":
            trace_by_cell[row["criterion"], row["variant"]].append(row)
    for result in results:
        cid = result["criterion_id"]
        for arm in ("E0-replay", "E1-oracle-evidence"):
            traced = trace_by_cell[cid, arm]
            if arm == "E0-replay" and (
                len(traced) == 0
                or traced[0]["input_sha256"] != result["frozen_input_sha256"]
            ):
                raise ValueError(
                    "Executed E0 primary does not match its frozen X02 payload"
                )
            result[arm]["native_trace"] = traced
    write_json(args.output / "oracle_evidence_results.json", results)
    cohorts = {
        "all": results,
        "intervention": [r for r in results if r["added_chunks"]],
        "identical-input controls": [r for r in results if not r["added_chunks"]],
    }
    report = {}
    for group, rows in cohorts.items():
        report[group] = {}
        for arm in ("E0-frozen", "E0-replay", "E1-oracle-evidence"):
            scores = [
                {
                    "gold": r["gold"],
                    "prediction": r[arm]
                    if arm == "E0-frozen"
                    else r[arm]["prediction"],
                }
                for r in rows
            ]
            report[group][arm] = metric(
                [{**r, "match": r["gold"] == r["prediction"]} for r in scores]
            )
    write_json(args.output / "oracle_evidence_summary.json", report)


if __name__ == "__main__":
    main()
