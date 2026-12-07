"""Run source-grounded C05 and C07 counterfactuals entirely offline."""

import argparse
from pathlib import Path

from legal_checker.modules.applicable_law.scope_resolver import (
    DEFAULT_PARTY_CAPACITY_CHECKS,
    CatalogScopeResolver,
)
from legal_checker.modules.applicable_law.temporal_resolver import (
    CatalogTemporalResolver,
)
from legal_checker.modules.compliance.automatic_review import automatic_review
from legal_checker.modules.compliance.content_verifier import (
    content_candidates,
)
from legal_checker.modules.compliance.criterion_reasoner import reason
from legal_checker.modules.compliance.llm_observations import (
    ProposalValidationError,
    SemanticProposal,
    _package,
    _proposal_observation,
    _quote_catalog,
    _whitespace_quote,
)
from legal_checker.modules.compliance.review_admission import admit_document_decisions
from legal_checker.modules.compliance.review_scope import apply_review_scope
from legal_checker.modules.compliance.reviewed_observations import (
    build_verified_observation,
)
from legal_checker.modules.compliance.source_verifier import SourceFactVerifier
from legal_checker.shared.contracts.assessment import AssessmentCase
from legal_checker.shared.contracts.reasoning import ExternalEvidenceRegistration

from scripts.audit_c07_rca import witness_inventory
from scripts.c07_rca_inputs import (
    case_path,
    knowledge,
    reconstruct,
    records,
    review_state,
    sha_text,
)
from scripts.replay_c07_rca import select_evidence
from scripts.run_benchmark import read_json, write_json

CASE = "CA360_156"
FAMILY = "FAM_MAINTENANCE_ACCOUNT"

# The proposed findings follow explicit source statements, independently of scoring.
OBSERVATIONS = {
    "TC_PV_HYC038_01": (
        ("P004B002",),
        "Điều khoản định nghĩa hợp đồng và phạm vi sửa đổi bằng văn bản xác nhận hình thức văn bản.",
    ),
    "TC_PV_DS441_01": (
        ("P005B008", "P012B010"),
        (
            "Định nghĩa giấy chứng nhận và thủ tục cấp giấy chứng nhận tách nhà ở phải đăng ký "
            "khỏi tài sản thông thường. Chỉ đánh giá nội dung hợp đồng."
        ),
    ),
    "TC_PV_DS442_01": (
        ("P015B004", "P015B006"),
        (
            "Các điều khoản phân bổ lệ phí trước bạ và nghĩa vụ tài chính cho từng bên. "
            "Nghĩa vụ của bên bán vẫn được quy định riêng."
        ),
    ),
}


def result_for(request, catalog, criterion, observation=None):
    clone = request.model_copy(deep=True)
    clone.payload.observations = [observation] if observation else []
    return next(row for row in reason(clone, catalog) if row.tieu_chi_id == criterion)


def e2(prediction, gold, prepared, catalog, baseline):
    context, profile, request, coverage, _ = prepared
    owner = next(r for r in request.payload.requirements if r.requirement_id == FAMILY)
    checks = []
    for field in ("ben_ban_la_chu_dau_tu", "ben_mua_la_ca_nhan"):
        fact = next(f for f in gold["facts"] if f["field"] == field and f["status"] == "KNOWN")
        runtime_facts = [f for f in profile.facts if f.ten_truong == f"profile.{field}"]
        evidence_ids = {i for f in runtime_facts for i in f.evidence_ids}
        profile_sources = [e for e in profile.evidence if e.bang_chung_id in evidence_ids]
        chunks = {c.doan_id: c.noi_dung for c in request.payload.chunks}
        exact = [
            e
            for e in profile_sources
            if chunks[e.doan_id][e.ky_tu_bat_dau : e.ky_tu_ket_thuc] == e.trich_dan
        ]
        gold_evidence = witness_inventory(fact["evidence"], prediction["chunks"], [], {})
        if (
            not exact
            or fact["value"] is not True
            or getattr(profile.profile, field) is not True
            or not any(w["source_chunks"] for w in gold_evidence)
        ):
            raise ValueError("Party-capacity counterfactual lacks independent PDF support")
        checks.append({"field": field, "op": "EQ", "value": "CO"})
    case = AssessmentCase.model_validate(prediction["case"])
    candidates = {}
    for arm, policy in (
        ("E0-rebuilt", DEFAULT_PARTY_CAPACITY_CHECKS),
        (
            "E2b-oracle-party-capacity",
            {**DEFAULT_PARTY_CAPACITY_CHECKS, FAMILY: tuple(checks)},
        ),
    ):
        # Run the full catalog resolution so historical family interactions are preserved.
        scope = CatalogScopeResolver(party_capacity_checks=policy).resolve(
            context, profile, catalog
        )
        requirements = CatalogTemporalResolver(case=case).resolve(context, profile, scope, catalog)
        requirements = apply_review_scope(case, context, requirements, catalog)
        variant = next(r for r in requirements if r.requirement_id == FAMILY)
        if variant.requirement_version_id != owner.requirement_version_id:
            raise ValueError("E2 scope experiment unexpectedly changed version")
        clone = request.model_copy(deep=True)
        clone.payload.requirements = [
            variant if r.requirement_id == FAMILY else r for r in request.payload.requirements
        ]
        candidates[arm] = {
            "scope": variant.scope_status,
            "version": variant.requirement_version_id,
            "version_status": variant.version_status,
            "applicability": variant.applicability_status,
            "reason": variant.reason,
            "criteria": {},
        }
        verified = {
            v.tieu_chi_id: v
            for v in SourceFactVerifier().verify(
                context,
                profile,
                clone.payload.requirements,
                clone.payload.chunks,
                catalog,
                coverage=coverage,
            )
        }
        for r in baseline:
            if r["requirement_id"] != FAMILY:
                continue
            cid = r["criterion_id"]
            selected = next((v for v in verified.values() if v.tieu_chi_id == cid), None)
            result = result_for(clone, catalog, cid)
            candidates[arm]["criteria"][cid] = {
                "gold": r["gold"],
                "frozen_baseline": r["prediction"],
                "fixed_observation_input": "NONE",
                "prediction": result.finding,
                "local_applicability": selected.local_applicability if selected else None,
                "fdr_required_by_verification": bool(
                    selected and selected.facts.get("full_document_review_required")
                ),
                "uncertainty_reason": result.uncertainty_reason,
            }
    return {"case": CASE, "family": FAMILY, "checks": checks, "variants": candidates}


def exact_proposal(
    cid,
    spans,
    explanation,
    request,
    selected,
    *,
    proposed_finding="SATISFIED",
    missing_conditions=(),
):
    evidence = []
    for span in spans:
        for chunk in selected.values():
            if not chunk.page_start <= span["page"] <= chunk.page_end:
                continue
            pos = _whitespace_quote(chunk.noi_dung, span["quote"].strip())
            if pos is not None:
                start, end = pos
                evidence.append(
                    {
                        "doan_id": chunk.doan_id,
                        "trich_dan": chunk.noi_dung[start:end],
                        "ky_tu_bat_dau": start,
                    }
                )
                break
        else:
            raise ValueError(f"Source review span {span['ref']} has no exact selected binding")
    return SemanticProposal(
        tieu_chi_id=cid,
        proposed_finding=proposed_finding,
        giai_thich=explanation,
        checked_conditions=[] if proposed_finding == "UNKNOWN" else ["Source span verified"],
        missing_conditions=list(missing_conditions),
        verification_requirements=[],
        evidence=evidence,
        external_evidence_ids=[],
        candidate_facts=[],
    )


def _find_span_chunks(request, span):
    hits = []
    for chunk in request.payload.chunks:
        if (
            chunk.page_start <= span["page"] <= chunk.page_end
            and _whitespace_quote(chunk.noi_dung, span["quote"].strip()) is not None
        ):
            hits.append(chunk.doan_id)
    return hits


def e2a_conflict_propagation(pilot, selection, catalog):
    results = []
    for cid in ("CA360_156", "CA360_212"):
        pred = read_json(case_path(pilot, "B-workload", cid) / "prediction.json")
        gold = read_json(pilot / "matched-gold-r14" / "gold-view" / "cases" / f"{cid}.json")
        _ctx, profile, req, _, verified = reconstruct(pred, catalog, selection[cid]["pages"])
        verifications = {v.tieu_chi_id: v for v in verified}
        owner = next(r for r in req.payload.requirements if r.requirement_id == "FAM_PRICE__KDBDS")
        key = "TC_PV_HYC020_01"
        c02_conflict_facts = [f.ten_truong for f in profile.facts if f.trang_thai == "CONFLICT"]
        _, selected = _package(
            req, catalog, owner, catalog.criteria[key], profile, verifications[key]
        )
        annotation = next(g for g in gold["criteria"] if g["criterion_id"] == key)
        span = next(
            s
            for s in annotation["evidence"]
            if any(
                c.page_start <= s["page"] <= c.page_end
                and _whitespace_quote(c.noi_dung, s["quote"].strip()) is not None
                for c in selected.values()
            )
        )
        proposal = exact_proposal(
            key,
            [span],
            "Hợp đồng ghi giá bán trong phụ lục.",
            req,
            selected,
            proposed_finding="SATISFIED",
        )
        obs = _proposal_observation(proposal, selected, req, "RCA_E2A_BASELINE")
        # Baseline: evidence_conflict=False (frozen behavior)
        ver_base = verifications[key].model_copy(deep=True)
        rev_base = automatic_review(obs, req, catalog, verification=ver_base)
        chk_base = build_verified_observation(obs, rev_base, req, catalog)
        res_base = result_for(req, catalog, key, chk_base)
        # Counterfactual E2a: propagate C02 gia_ban=CONFLICT to gates.evidence_conflict=True
        ver_e2a = verifications[key].model_copy(deep=True)
        ver_e2a.gates.evidence_conflict = True
        rev_e2a = automatic_review(obs, req, catalog, verification=ver_e2a)
        chk_e2a = build_verified_observation(obs, rev_e2a, req, catalog)
        res_e2a = result_for(req, catalog, key, chk_e2a)
        results.append(
            {
                "case_id": cid,
                "criterion_id": key,
                "gold": annotation["finding"],
                "c02_conflict_facts": c02_conflict_facts,
                "E0_rebuilt_prediction": res_base.finding,
                "E0_evidence_conflict_gate": res_base.gates.evidence_conflict,
                "E2a_conflict_propagated_prediction": res_e2a.finding,
                "E2a_evidence_conflict_gate": res_e2a.gates.evidence_conflict,
                "E2a_uncertainty_reason": res_e2a.uncertainty_reason,
            }
        )
    # Also test content_verifier.py when a second conflicting dia_chi_ben_ban fact is present on CA360_156
    pred156 = read_json(case_path(pilot, "B-workload", "CA360_156") / "prediction.json")
    _ctx156, prof156, req156, _, _ver156 = reconstruct(
        pred156, catalog, selection["CA360_156"]["pages"]
    )
    base_candidates = content_candidates(
        prof156, req156.payload.requirements, req156.payload.chunks, catalog
    )
    clone_prof = prof156.model_copy(deep=True)
    orig_addr = next(f for f in clone_prof.facts if f.ten_truong == "dia_chi_ben_ban")
    clone_prof.facts.append(
        orig_addr.model_copy(
            update={
                "gia_tri_chuan_json": "68 Nguyen Co Thach (conflicting annex address)",
            }
        )
    )
    e2a_candidates = content_candidates(
        clone_prof, req156.payload.requirements, req156.payload.chunks, catalog
    )
    hyc039_admitted_base = any(k == "TC_PV_HYC039_02" for _, k in base_candidates)
    hyc039_admitted_e2a = any(k == "TC_PV_HYC039_02" for _, k in e2a_candidates)
    return {
        "gia_ban_conflict_propagation": results,
        "content_verifier_multi_address_conflict": {
            "case_id": "CA360_156",
            "criterion_id": "TC_PV_HYC039_02",
            "gold": "UNKNOWN",
            "E0_content_verifier_admitted": hyc039_admitted_base,
            "E2a_with_conflicting_fact_admitted": hyc039_admitted_e2a,
        },
    }


def e2c_local_applicability(pilot, selection, catalog, scratch):
    cid = "CA360_212"
    key = "TC_PV_DS442_02"
    pred = read_json(case_path(pilot, "B-workload", cid) / "prediction.json")
    gold = read_json(pilot / "matched-gold-r14" / "gold-view" / "cases" / f"{cid}.json")
    prep = reconstruct(pred, catalog, selection[cid]["pages"])
    _ctx, profile, req, _, initial = prep
    rev = review_state(pilot, "B-workload", pred, prep, catalog, scratch)
    verifications = {v.tieu_chi_id: v for v in initial}
    if rev["bundle"]:
        req.payload.external_evidence_registry = rev["bundle"].registrations
        verifications.update({r.tieu_chi_id: r for r in rev["bundle"].verifications})
    owner = next(r for r in req.payload.requirements if r.requirement_id == "FAM_DS442")
    _, selected = _package(req, catalog, owner, catalog.criteria[key], profile, verifications[key])
    annotation = next(g for g in gold["criteria"] if g["criterion_id"] == key)
    # Use a real selected chunk quote to isolate local_applicability from quote binding
    first_chunk = next(iter(selected.values()))
    first_line = next(line for line in first_chunk.noi_dung.splitlines() if len(line.strip()) >= 12)
    start = first_chunk.noi_dung.find(first_line)
    proposal = SemanticProposal(
        tieu_chi_id=key,
        proposed_finding="SATISFIED",
        giai_thich="Hợp đồng có điều khoản phân bổ lệ phí và nghĩa vụ tài chính các bên.",
        checked_conditions=["Source span verified"],
        missing_conditions=[],
        verification_requirements=[],
        evidence=[
            {
                "doan_id": first_chunk.doan_id,
                "trich_dan": first_line,
                "ky_tu_bat_dau": start,
            }
        ],
        external_evidence_ids=[],
        candidate_facts=[],
    )
    obs = _proposal_observation(proposal, selected, req, "RCA_E2C_PROBE")
    ver_base = verifications[key].model_copy(deep=True)
    res_base = result_for(
        req,
        catalog,
        key,
        build_verified_observation(
            obs, automatic_review(obs, req, catalog, verification=ver_base), req, catalog
        ),
    )
    ver_e2c = verifications[key].model_copy(deep=True)
    ver_e2c.local_applicability = "MATCH"
    ver_e2c.facts["condition_triggered"] = True
    res_e2c = result_for(
        req,
        catalog,
        key,
        build_verified_observation(
            obs, automatic_review(obs, req, catalog, verification=ver_e2c), req, catalog
        ),
    )
    return {
        "case_id": cid,
        "criterion_id": key,
        "gold": annotation["finding"],
        "E0_local_applicability": ver_base.local_applicability,
        "E0_prediction": res_base.finding,
        "E2c_local_applicability": ver_e2c.local_applicability,
        "E2c_prediction": res_e2c.finding,
        "E2c_uncertainty_reason": res_e2c.uncertainty_reason,
    }


def e3(pilot, selection, gold, prepared, catalog, baseline):
    ctx, profile, req, _, verified = prepared
    verifications = {r.tieu_chi_id: r for r in verified}
    by_key = {r["criterion_id"]: r for r in baseline}
    rows = []
    for cid, (refs, explanation) in OBSERVATIONS.items():
        row = by_key[cid]
        owner = next(
            r for r in req.payload.requirements if r.requirement_id == row["requirement_id"]
        )
        oracle, added = select_evidence(req, ctx, owner, row, catalog)
        _, selected = _package(
            oracle, catalog, owner, catalog.criteria[cid], profile, verifications[cid]
        )
        annotation = next(g for g in gold["criteria"] if g["criterion_id"] == cid)
        spans = [s for s in annotation["evidence"] if s["ref"] in refs]
        if len(spans) != len(refs):
            raise ValueError("Source-reviewed spans must remain present")
        proposal = exact_proposal(cid, spans, explanation, oracle, selected)
        observation = _proposal_observation(proposal, selected, oracle, "RCA_DEV_SOURCE_REVIEW")
        review = automatic_review(observation, oracle, catalog, verification=verifications[cid])
        checked = build_verified_observation(observation, review, oracle, catalog)
        result = result_for(oracle, catalog, cid, checked)
        rows.append(
            {
                "criterion_id": cid,
                "gold": row["gold"],
                "E0-frozen": row["prediction"],
                "scope": owner.applicability_status,
                "source_refs": refs,
                "added_retrieval_chunks": added,
                "proposal": proposal.proposed_finding,
                "source_basis": explanation,
                "evidence_sha256": [sha_text(e.trich_dan) for e in observation.evidence],
                "predicate_verified": review.predicate_verified,
                "verified_observation": checked.proposed_finding,
                "final": result.finding,
                "gates": result.gates.model_dump(),
                "uncertainty_reason": result.uncertainty_reason,
            }
        )
    # Extended E3: test VIOLATED, MISSING, and UNKNOWN classes through real validators and reason()
    violated_specs = [
        (
            "CA360_056",
            "TC_PV_HYC004_01",
            ("P026B016",),
            "Điều 5.2h kết hợp Điều 17.1 mặc nhiên coi bên mua tự làm GCN sau 30 ngày và buộc trả nốt 5% trước khi được cấp GCN.",
        ),
        (
            "CA360_056",
            "TC_PV_HYC006_02",
            ("P045B003",),
            "Nội quy Điều 16.4 ràng buộc tuân thủ Sổ Tay Cư Dân do Chủ Đầu Tư tự ban hành và điều chỉnh.",
        ),
        (
            "CA360_056",
            "TC_PV_HYC011_01",
            ("P016B007",),
            "Điều 8.1a buộc bên mua đóng trước 03 tháng phí quản lý vận hành mới được bàn giao căn hộ.",
        ),
        (
            "CA360_156",
            "TC_PV_HYC037_02",
            ("P012B011",),
            "Điều 5 buộc bên mua thanh toán 100% trước khi cấp GCN.",
        ),
        (
            "CA360_156",
            "TC_MODEL01_2022_12",
            ("P021B007",),
            "Điều khoản áp đặt hạn chế bất lợi cho bên mua trái mẫu quy định.",
        ),
    ]
    violated_rows = []
    missing_rows = []
    unknown_rows = []
    # Cache reconstructed cases
    case_cache = {}
    for cid_case in ("CA360_056", "CA360_156"):
        pred_c = read_json(case_path(pilot, "B-workload", cid_case) / "prediction.json")
        gold_c = read_json(pilot / "matched-gold-r14" / "gold-view" / "cases" / f"{cid_case}.json")
        prep_c = reconstruct(pred_c, catalog, selection[cid_case]["pages"])
        case_cache[cid_case] = (pred_c, gold_c, prep_c)

    for cid_case, key, refs, explanation in violated_specs:
        pred_c, gold_c, prep_c = case_cache[cid_case]
        ctx_c, prof_c, req_c, _, ver_c = prep_c
        ver_map = {r.tieu_chi_id: r for r in ver_c}
        owner = next(
            r
            for r in req_c.payload.requirements
            if r.version_status == "RESOLVED"
            and any(c["tieu_chi_id"] == key for c in catalog.criteria_for(r.requirement_version_id))
        )
        ann = next(g for g in gold_c["criteria"] if g["criterion_id"] == key)
        spans = [s for s in ann["evidence"] if s["ref"] in refs]
        chunk_hits = list(dict.fromkeys(d for s in spans for d in _find_span_chunks(req_c, s)))
        oracle_req, _ = select_evidence(
            req_c,
            ctx_c,
            owner,
            {
                "criterion_id": key,
                "source_sha256": gold_c["source_sha256"],
                "c06": {"witnesses": [{"source_chunks": chunk_hits}], "final_ids": []},
            },
            catalog,
        )
        _, selected = _package(
            oracle_req, catalog, owner, catalog.criteria[key], prof_c, ver_map[key]
        )
        proposal = exact_proposal(
            key, spans, explanation, oracle_req, selected, proposed_finding="VIOLATED"
        )
        obs = _proposal_observation(proposal, selected, oracle_req, "RCA_E3_VIOLATED")
        rev = automatic_review(obs, oracle_req, catalog, verification=ver_map[key])
        chk = build_verified_observation(obs, rev, oracle_req, catalog)
        res = result_for(oracle_req, catalog, key, chk)
        violated_rows.append(
            {
                "case_id": cid_case,
                "criterion_id": key,
                "gold": ann["finding"],
                "proposal": "VIOLATED",
                "predicate_verified": rev.predicate_verified,
                "verified_observation": chk.proposed_finding,
                "final": res.finding,
                "uncertainty_reason": res.uncertainty_reason,
            }
        )

    missing_specs = [
        (
            "CA360_156",
            "TC_MODEL01_2022_11",
            ("P019B011",),
            "Ô ngày/nội dung bàn giao chậm để trống chưa điền.",
        ),
        (
            "CA360_156",
            "TC_PV_HYC029_01",
            ("P025B013",),
            "Điều 19.1 để trống ngày hiệu lực hợp đồng.",
        ),
    ]
    for cid_case, key, refs, explanation in missing_specs:
        pred_c, gold_c, prep_c = case_cache[cid_case]
        ctx_c, prof_c, req_c, _, ver_c = prep_c
        ver_map = {r.tieu_chi_id: r for r in ver_c}
        owner = next(
            r
            for r in req_c.payload.requirements
            if r.version_status == "RESOLVED"
            and any(c["tieu_chi_id"] == key for c in catalog.criteria_for(r.requirement_version_id))
        )
        ann = next(g for g in gold_c["criteria"] if g["criterion_id"] == key)
        spans = [s for s in ann["evidence"] if s["ref"] in refs]
        chunk_hits = list(dict.fromkeys(d for s in spans for d in _find_span_chunks(req_c, s)))
        oracle_req, _ = select_evidence(
            req_c,
            ctx_c,
            owner,
            {
                "criterion_id": key,
                "source_sha256": gold_c["source_sha256"],
                "c06": {"witnesses": [{"source_chunks": chunk_hits}], "final_ids": []},
            },
            catalog,
        )
        _, selected = _package(
            oracle_req, catalog, owner, catalog.criteria[key], prof_c, ver_map[key]
        )
        proposal = exact_proposal(
            key, spans, explanation, oracle_req, selected, proposed_finding="MISSING"
        )
        obs = _proposal_observation(proposal, selected, oracle_req, "RCA_E3_MISSING")
        # 1) Frozen verification (coverage_complete=False, absence_verified=False)
        rev_frozen = automatic_review(obs, oracle_req, catalog, verification=ver_map[key])
        res_frozen = result_for(
            oracle_req,
            catalog,
            key,
            build_verified_observation(obs, rev_frozen, oracle_req, catalog),
        )
        # 2) Complete absence verification (simulating finalized FDR)
        ver_abs = ver_map[key].model_copy(deep=True)
        ver_abs.gates.coverage_complete = True
        ver_abs.gates.absence_verified = True
        rev_abs = automatic_review(obs, oracle_req, catalog, verification=ver_abs)
        chk_abs = build_verified_observation(obs, rev_abs, oracle_req, catalog)
        res_abs = result_for(oracle_req, catalog, key, chk_abs)
        missing_rows.append(
            {
                "case_id": cid_case,
                "criterion_id": key,
                "gold": ann["finding"],
                "proposal": "MISSING",
                "without_fdr_gates_final": res_frozen.finding,
                "without_fdr_gates_reason": res_frozen.uncertainty_reason,
                "with_complete_absence_predicate_verified": rev_abs.predicate_verified,
                "with_complete_absence_final": res_abs.finding,
                "with_complete_absence_reason": res_abs.uncertainty_reason,
            }
        )

    # UNKNOWN class check + external_alias E1 bug verification
    _, _gold156, prep156 = case_cache["CA360_156"]
    ctx156, prof156, req156, _, ver156 = prep156
    ver_map156 = {r.tieu_chi_id: r for r in ver156}
    key_u = "TC_PV_HYC001_01"
    owner_u = next(
        r for r in req156.payload.requirements if r.requirement_id == "FAM_CONTRACT_CLARITY"
    )
    _, sel_u = _package(
        req156, catalog, owner_u, catalog.criteria[key_u], prof156, ver_map156[key_u]
    )
    first_u = next(iter(sel_u.values()))
    line_u = next(line for line in first_u.noi_dung.splitlines() if len(line.strip()) >= 12)
    prop_u = SemanticProposal(
        tieu_chi_id=key_u,
        proposed_finding="UNKNOWN",
        giai_thich="Địa chỉ và phạm vi giá còn mâu thuẫn chưa đủ căn cứ khẳng định rõ nghĩa.",
        checked_conditions=[],
        missing_conditions=["Chưa thống nhất địa chỉ bên bán giữa thân hợp đồng và phụ lục"],
        verification_requirements=[],
        evidence=[
            {
                "doan_id": first_u.doan_id,
                "trich_dan": line_u,
                "ky_tu_bat_dau": first_u.noi_dung.find(line_u),
            }
        ],
        external_evidence_ids=[],
        candidate_facts=[],
    )
    obs_u = _proposal_observation(prop_u, sel_u, req156, "RCA_E3_UNKNOWN")
    rev_u = automatic_review(
        obs_u, req156, catalog, verification=ver_map156[key_u], unresolved_provider_conditions=True
    )
    res_u = result_for(
        req156, catalog, key_u, build_verified_observation(obs_u, rev_u, req156, catalog)
    )
    unknown_rows.append(
        {
            "case_id": "CA360_156",
            "criterion_id": key_u,
            "gold": "UNKNOWN",
            "proposal": "UNKNOWN",
            "final": res_u.finding,
        }
    )

    # Verify external_alias E1 mismatch in _package vs _proposal_observation
    clone_req_e1 = req156.model_copy(deep=True)
    reg_item = ExternalEvidenceRegistration(
        **ctx156.model_dump(),
        hop_dong_id=prof156.hop_dong_id,
        yeu_cau_ca_id=owner_u.yeu_cau_ca_id,
        tieu_chi_id=key_u,
        bang_chung_id="EXT_TEST_01",
        object_uri="memory://ext_test_01",
        sha256="a" * 64,
        verified=True,
        verification_reference="RCA_TEST",
    )
    clone_req_e1.payload.external_evidence_registry = [reg_item]
    pkg_e1, sel_e1 = _package(
        clone_req_e1, catalog, owner_u, catalog.criteria[key_u], prof156, ver_map156[key_u]
    )
    emitted_alias = pkg_e1["external_registry_metadata_only"][0]["external_alias"]
    prop_e1 = SemanticProposal(
        tieu_chi_id=key_u,
        proposed_finding="SATISFIED",
        giai_thich="Test alias E1",
        checked_conditions=[],
        missing_conditions=[],
        verification_requirements=[],
        evidence=[],
        external_evidence_ids=[emitted_alias],
        candidate_facts=[],
    )
    alias_error = None
    try:
        _proposal_observation(prop_e1, sel_e1, clone_req_e1, "RCA_E1_BUG_PROBE")
    except ProposalValidationError as exc:
        alias_error = exc.code

    return {
        "satisfied_oracle_observations": rows,
        "violated_oracle_observations": violated_rows,
        "missing_oracle_observations": missing_rows,
        "unknown_oracle_observations": unknown_rows,
        "external_alias_bug_probe": {
            "emitted_external_alias": emitted_alias,
            "registered_bang_chung_id": reg_item.bang_chung_id,
            "validator_error_on_alias": alias_error,
        },
    }


def echo_check(prepared, catalog, baseline):
    _, profile, request, _, verified = prepared
    owners = {r.requirement_id: r for r in request.payload.requirements}
    verifications = {r.tieu_chi_id: r for r in verified}
    tested, failures = 0, []
    for row in baseline:
        package = row["c07"]["packaging"]
        if not package or not package["rebuilt_byte_hash_matches"]:
            continue
        cid = row["criterion_id"]
        data, selected = _package(
            request,
            catalog,
            owners[row["requirement_id"]],
            catalog.criteria[cid],
            profile,
            verifications[cid],
            max_context_chars=55000,
        )
        expected = _quote_catalog(selected)
        compact = data.get("source_text_representation") == "ORDERED_QUOTE_LINES_V1"
        for group in data["quote_catalog"]:
            for entry in group["quotes"]:
                alias = entry[0] if compact else entry["quote_id"]
                if alias is None:
                    continue
                tested += 1
                proposal = SemanticProposal(
                    tieu_chi_id=cid,
                    proposed_finding="UNKNOWN",
                    giai_thich="Verify alias transport",
                    checked_conditions=[],
                    missing_conditions=[],
                    verification_requirements=[],
                    evidence=[
                        {
                            "doan_id": group["doan_id"],
                            "trich_dan": "",
                            "ky_tu_bat_dau": None,
                            "quote_id": alias,
                        }
                    ],
                    external_evidence_ids=[],
                    candidate_facts=[],
                )
                try:
                    obs = _proposal_observation(proposal, selected, request, "RCA_ALIAS_ECHO")
                    quote = expected[alias]
                    end = quote["ky_tu_bat_dau"] + len(quote["trich_dan"])
                    if obs.evidence[0].model_dump() != {**quote, "ky_tu_ket_thuc": end}:
                        raise ValueError("Alias span differs from backend catalog")
                except (ProposalValidationError, ValueError, KeyError) as err:
                    failures.append({"criterion_id": cid, "alias": alias, "error": str(err)})
    return {"aliases_tested": tested, "failures": failures}


def replay_document_findings(pilot, selections, catalog, rows, scratch):
    result = []
    for case in ("CA360_056", "CA360_212"):
        q = read_json(case_path(pilot, "B-workload", case) / "prediction.json")
        prepared = reconstruct(q, catalog, selections[case]["pages"])
        review = review_state(pilot, "B-workload", q, prepared, catalog, scratch)
        if not review["rebuilt_hash_matches"]:
            raise ValueError("Frozen full-review artifact could not be exactly rebuilt")
        bundle = review["bundle"]
        _, _, req, _, verifications = prepared
        req.payload.external_evidence_registry = bundle.registrations
        updates = {v.tieu_chi_id: v for v in bundle.verifications}
        verified = [updates.get(v.tieu_chi_id, v) for v in verifications]
        observations = admit_document_decisions(
            req,
            catalog,
            bundle.decisions,
            verified,
            model_version="+".join(bundle.artifact.model_versions),
            prompt_version=bundle.artifact.prompt_version,
        )
        by_id = {o.tieu_chi_id: o for o in observations}
        for row in rows:
            cid = row["criterion_id"]
            if row["case_id"] == case and row["gold"] == "VIOLATED" and cid in by_id:
                obs = by_id[cid]
                checked = result_for(req, catalog, cid, obs)
                result.append(
                    {
                        "case_id": case,
                        "criterion_id": cid,
                        "gold": row["gold"],
                        "artifact_assessment": bundle.decisions[cid]["assessment"],
                        "verified_observation": obs.proposed_finding,
                        "reasoner": checked.finding,
                        "frozen": row["prediction"],
                        "artifact_sha256": bundle.diagnostic["artifact_sha256"],
                    }
                )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pilot", type=Path, required=True)
    parser.add_argument("--selection", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    selection = {r["case_id"]: r for r in read_json(args.selection)["selected"]}
    all_rows = [
        r for r in records(args.output / "criterion_diagnostics.jsonl") if r["arm"] == "B-workload"
    ]
    baseline = [r for r in all_rows if r["case_id"] == CASE]
    prediction = read_json(case_path(args.pilot, "B-workload", CASE) / "prediction.json")
    gold = read_json(args.pilot / "matched-gold-r14" / "gold-view" / "cases" / f"{CASE}.json")
    catalog = knowledge()
    prepared = reconstruct(prediction, catalog, selection[CASE]["pages"])
    e2_payload = {
        "E2a_conflict_propagation": e2a_conflict_propagation(args.pilot, selection, catalog),
        "E2b_party_capacity": e2(prediction, gold, prepared, catalog, baseline),
        "E2c_local_applicability": e2c_local_applicability(
            args.pilot,
            selection,
            catalog,
            args.output / "reconstructed-review",
        ),
    }
    write_json(args.output / "oracle_facts_results.json", e2_payload)
    e3_payload = e3(args.pilot, selection, gold, prepared, catalog, baseline)
    write_json(
        args.output / "oracle_observation_results.json",
        {
            "source_reviewed_observations": e3_payload["satisfied_oracle_observations"],
            "violated_oracle_observations": e3_payload["violated_oracle_observations"],
            "missing_oracle_observations": e3_payload["missing_oracle_observations"],
            "unknown_oracle_observations": e3_payload["unknown_oracle_observations"],
            "external_alias_bug_probe": e3_payload["external_alias_bug_probe"],
            "frozen_document_review_replay": replay_document_findings(
                args.pilot,
                selection,
                catalog,
                all_rows,
                args.output / "reconstructed-review",
            ),
            "valid_catalog_alias_echo": echo_check(prepared, catalog, baseline),
        },
    )


if __name__ == "__main__":
    main()
