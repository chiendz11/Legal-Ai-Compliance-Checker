"""Sweep C07 batch sizes and output limits from a pinned live DEV checkpoint."""

import argparse
from hashlib import file_digest
from pathlib import Path

from legal_checker.core.config import Settings
from legal_checker.modules.compliance.batching import (
    pack_batches,
    shared_source_payload,
)
from legal_checker.modules.compliance.input_repository import (
    fork_reference_request,
    readonly_database,
)
from legal_checker.modules.compliance.llm_observations import (
    LLMObservationProvider,
    _numeric_proposal,
    _package,
)
from legal_checker.modules.compliance.review_scope import (
    apply_review_scope,
    scope_receipt,
)
from legal_checker.modules.compliance.run_c07 import JsonlAuditSink, run_assessment
from legal_checker.modules.compliance.source_verifier import SourceFactVerifier
from legal_checker.modules.legal_knowledge.repository import Knowledge
from legal_checker.shared.contracts.assessment import AssessmentCase
from legal_checker.shared.contracts.common import Context
from legal_checker.shared.contracts.document_intelligence import (
    ContractProfile,
    DocumentReadCoverage,
)
from legal_checker.shared.contracts.reasoning import ReasoningRequest
from legal_checker.shared.llm.ollama_client import (
    OllamaComplianceClient,
    OllamaComplianceSettings,
)
from legal_checker.shared.llm.orchestration import DEPLOYMENTS

from scripts.llm_profile_trace import Trace, json_chars
from scripts.profile_llm_workload import MODEL, SNAPSHOT
from scripts.run_benchmark import read_json, write_json


def load_checkpoint(folder, row):
    source = read_json(folder / "prediction.json")
    receipt = read_json(folder / "receipt.json")
    ctx = Context.model_validate(source["context"])
    case = AssessmentCase.model_validate(source["case"])
    if any(
        (
            receipt["split"] != "DEV",
            receipt["case_id"] != row["case_id"],
            receipt["status"] != "COMPLETED",
            receipt["module_source"] != "MODULES",
            ctx.run_id != receipt["run_id"],
            ctx.knowledge_snapshot_sha256 != SNAPSHOT,
            source["case"]["source"]["sha256"] != row["source_sha256"],
            any(
                source["case"].get(name) != value
                for name, value in row.get("gold_intake", {}).items()
            ),
        )
    ):
        raise ValueError("Checkpoint fails DEV pin verification")
    with Path(row["pdf"]).open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != row["source_sha256"]:
            raise ValueError("DEV PDF changed")
    diagnostics = source["evaluation"]["payload"]["diagnostics"]
    if any(
        item.get("code") == "FULL_DOCUMENT_REVIEW_COMPLETED" for item in diagnostics
    ):
        raise ValueError(
            "Replay requires the original run-bound document-review registrations"
        )
    extraction = next(
        item
        for item in diagnostics
        if item.get("code") == "DOCUMENT_EXTRACTION_PERSISTED"
    )
    profile = ContractProfile.model_validate(source["contract_profile"])
    coverage = DocumentReadCoverage(
        hop_dong_id=profile.hop_dong_id,
        source_sha256=row["source_sha256"],
        extraction_version=extraction["extraction_version"],
        page_count=row["pages"],
        unreadable_pages=extraction["unreadable_pages"],
    )
    reference = ReasoningRequest(
        **ctx.model_dump(),
        payload={
            "hop_dong_id": profile.hop_dong_id,
            "requirements": source["requirements"],
            "chunks": source["chunks"],
            "retrieval": [
                item
                for item in source["retrieval"]
                if item["duoc_chon"] and item["giai_doan"] == "FINAL"
            ],
        },
    )
    request, lineage = fork_reference_request(reference)
    return request, lineage, profile, coverage, case, ctx


def pick(request, context, profile, knowledge, verifications, max_chars):
    records = {record.tieu_chi_id: record for record in verifications}
    entries = []
    for owner in request.payload.requirements:
        if owner.version_status != "RESOLVED":
            continue
        scope = scope_receipt(
            owner, context, knowledge, contract_id=profile.hop_dong_id
        )
        for criterion in knowledge.criteria_for(owner.requirement_version_id):
            cid = criterion["tieu_chi_id"]
            if scope and (
                not owner.confirmed
                or scope["criterion_targets"].get(cid) != "CONTRACT_CONTENT"
            ):
                continue
            record = records.get(cid)
            payload, selected = _package(
                request,
                knowledge,
                owner,
                criterion,
                profile,
                record,
                max_context_chars=max_chars,
            )
            if selected and not _numeric_proposal(payload, selected, record):
                entries.append((cid, payload))
    ranked = sorted(entries, key=lambda item: (json_chars(item[1]), item[0]))
    picked = {item[0] for item in ranked[:8]}
    ordered = [item for item in entries if item[0] in picked]
    if len(ordered) != 8:
        raise ValueError(
            "The checkpoint has fewer than eight eligible non-numeric work units"
        )
    groups = list(pack_batches(ordered, max_items=8, max_chars=max_chars))
    return [item[0] for item in ordered], {
        "combined_payload_chars": json_chars(
            shared_source_payload([item[1] for item in ordered])
        ),
        "batch_sizes_at_character_ceiling": [len(group) for group in groups],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--selection", type=Path, required=True)
    parser.add_argument("--checkpoint", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--plan-only", action="store_true")
    parser.add_argument("--max-context-chars", type=int, default=59000)
    parser.add_argument("--matched-units", type=int, choices=(2, 4, 8))
    parser.add_argument("--compare-cardinality", action="store_true")
    parser.add_argument(
        "--variant",
        nargs="+",
        default=["1:2048", "2:2048", "2:4096", "2:8192", "4:8192", "8:8192"],
    )
    args = parser.parse_args()
    variants = [(name, *(int(v) for v in name.split(":"))) for name in args.variant]
    if (
        not variants
        or len(set(args.variant)) != len(args.variant)
        or any(
            b not in (1, 2, 4, 8) or o not in (2048, 4096, 8192) for _, b, o in variants
        )
    ):
        parser.error("Supply unique supported C07 batch:output pairs")
    if args.matched_units and any(
        args.matched_units % batch for _, batch, _ in variants
    ):
        parser.error("Each replay batch must divide the number of matched work units")
    runs = [
        (name + suffix, batch, cap, exact)
        for name, batch, cap in variants
        for suffix, exact in (
            (("", False), (":exact", True))
            if args.compare_cardinality and batch > 1
            else (("", False),)
        )
    ]
    row = next(
        row
        for row in read_json(args.selection)["selected"]
        if row["case_id"] == args.checkpoint.name
    )
    request, lineage, profile, coverage, case, original_context = load_checkpoint(
        args.checkpoint, row
    )
    with readonly_database():
        knowledge = Knowledge(
            Settings.from_env().database_url, snapshot_sha256=SNAPSHOT
        )
    payload = request.payload
    context = Context.model_validate(
        request.model_dump(include=set(Context.model_fields))
    )
    if case.assessment_context.review_mode == "DRAFT_REVIEW":
        originals = payload.requirements
        verified = apply_review_scope(case, original_context, originals, knowledge)
        if any(
            a.assessment_review != b.assessment_review
            for a, b in zip(originals, verified, strict=True)
        ):
            raise ValueError(
                "Original DEV draft review scope does not match its C01 policy"
            )
        payload.requirements = apply_review_scope(case, context, originals, knowledge)
    verifications = SourceFactVerifier().verify(
        context,
        profile,
        payload.requirements,
        payload.chunks,
        knowledge,
        coverage=coverage,
    )
    selected, packing = pick(
        request, context, profile, knowledge, verifications, args.max_context_chars
    )
    print("Chosen C07 work units", selected, packing, flush=True)
    if args.plan_only:
        return
    args.output.mkdir(parents=True, exist_ok=False)
    write_json(
        args.output / "replay-plan.json",
        {
            "case_id": row["case_id"],
            "source_sha256": row["source_sha256"],
            "gold_c01_verified": bool(row.get("gold_intake")),
            "lineage": lineage,
            "work_units": selected[: args.matched_units],
            "variants": [name for name, _, _, _ in runs],
            "matched_units": args.matched_units,
            "eight_unit_packing": packing,
        },
    )
    trace = Trace(
        args.output / "requests.jsonl",
        max_per_kind=args.matched_units or 1,
        token_cap=max(125000, (args.matched_units or 1) * 2 * (32768 + 8192)),
        deadline=max(480, (args.matched_units or 1) * 2 * 150),
    )
    trace.install()
    sink = JsonlAuditSink(args.output / "x02.jsonl")
    summary = []
    owners = {row.yeu_cau_ca_id: row for row in request.payload.requirements}
    for name, batch, cap, exact in runs:
        work_units = selected[: args.matched_units or batch]
        trace.begin(
            row["case_id"],
            Path(row["pdf"]).name,
            name,
            {
                "configured_c07_batch_size": batch,
                "configured_c07_criterion_cap": len(work_units),
                "configured_c07_context_chars": args.max_context_chars,
                "exact_cardinality": exact,
                "band": row["band"],
            },
        )
        client = OllamaComplianceClient(
            OllamaComplianceSettings(
                model=MODEL,
                context_tokens=32768,
                max_output_tokens=cap,
                timeout_seconds=145,
            ),
            sink,
        )
        if client.digest() != DEPLOYMENTS["qwen35_4b_f16"].digest:
            raise ValueError("Replay requires the profiled model digest")
        provider = LLMObservationProvider(
            client,
            verifications=verifications,
            automatic_draft_review=True,
            max_calls=len(work_units),
            criterion_ids=work_units,
            batch_size=batch,
            max_context_chars=args.max_context_chars,
            repair_invalid_batches=False,
            verify_adverse_evidence=True,
            exact_batch_cardinality=exact,
        )
        result = run_assessment(request, knowledge, provider=provider, profile=profile)
        hits = {item.tieu_chi_id: item for item in result.results}
        summary.append(
            {
                "variant": name,
                "criteria": [
                    {
                        "criterion_id": item.tieu_chi_id,
                        "requirement_id": owners[
                            hits[item.tieu_chi_id].yeu_cau_ca_id
                        ].requirement_id,
                        "requirement_version_id": owners[
                            hits[item.tieu_chi_id].yeu_cau_ca_id
                        ].requirement_version_id,
                        "error": item.error_code,
                        "proposal_parsed": item.proposal is not None,
                        "evidence_checked": item.observation_proposal is not None,
                        "accepted": item.observation_proposal is not None
                        and item.error_code is None,
                        "finding": hits[item.tieu_chi_id].finding,
                        "excluded": hits[item.tieu_chi_id].excluded,
                    }
                    for item in result.batch.analyses
                    if item.tieu_chi_id in work_units
                ],
            }
        )
        write_json(args.output / "replay-summary.json", summary)
        print(name, "complete", flush=True)


if __name__ == "__main__":
    main()
