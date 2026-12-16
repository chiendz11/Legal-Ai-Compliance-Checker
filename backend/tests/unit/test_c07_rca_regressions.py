"""Regression and characterization tests for bugs confirmed in the C07 RCA."""

import json
from pathlib import Path

import pytest
from legal_checker.modules.applicable_law.scope_resolver import (
    DEFAULT_PARTY_CAPACITY_CHECKS,
    evaluate_clause,
)
from legal_checker.modules.compliance.content_verifier import admit_content
from legal_checker.modules.compliance.criterion_reasoner import reason
from legal_checker.modules.compliance.document_review import (
    INSTRUCTIONS as DOC_REVIEW_INSTRUCTIONS,
)
from legal_checker.modules.compliance.document_review import (
    PROMPT as DOC_REVIEW_PROMPT,
)
from legal_checker.modules.compliance.document_review import (
    FullDocumentReviewer,
    _criterion_batches,
)
from legal_checker.modules.compliance.llm_contracts import ProposedQuote, SemanticProposal
from legal_checker.modules.compliance.llm_observations import (
    INSTRUCTIONS,
    PROMPT_VERSION,
    LLMObservationProvider,
    ProposalValidationError,
    _package,
    _proposal_observation,
    _proposal_schema,
)
from legal_checker.modules.compliance.source_verifier import SourceFactVerifier
from legal_checker.modules.documents.chunker import ChunkRecord
from legal_checker.modules.documents.profile_extractor import extract_profile
from legal_checker.modules.retrieval.anchors import anchored_chunks
from legal_checker.modules.retrieval.fact_evidence import FactEvidence, matching_chunks
from legal_checker.shared.contracts.common import Context
from legal_checker.shared.contracts.document_intelligence import (
    ContractProfile,
    DocumentReadCoverage,
    ExtractedFact,
    ProfileFields,
)
from legal_checker.shared.contracts.reasoning import (
    ExternalEvidenceRegistration,
    ReasoningRequest,
)
from test_content_verifier import prepare as prepare_content
from test_criterion_reasoner import reasoning_case as reasoning_case
from test_full_document_review import MatrixClient
from test_full_document_review import prepare as prepare_full_review
from test_llm_observations import FakeClient, semantic


def test_source_fact_verifier_propagates_criterion_scoped_conflict_fact(reasoning_case):
    from copy import deepcopy

    knowledge, data = reasoning_case
    knowledge.criteria["CRITERION_1"]["noi_dung"] = (
        "Hợp đồng phải ghi rõ giá bán căn hộ thống nhất giữa các phần."
    )
    second = deepcopy(knowledge.criteria["CRITERION_1"])
    second["tieu_chi_id"] = "CRITERION_UNRELATED"
    second["noi_dung"] = "Thời hạn bảo hành nhà ở tối thiểu 60 tháng."
    knowledge.criteria["CRITERION_UNRELATED"] = second
    request = ReasoningRequest.model_validate(data)
    context = Context(**{k: getattr(request, k) for k in Context.model_fields})
    profile = ContractProfile(
        hop_dong_id=request.payload.hop_dong_id,
        profile=ProfileFields(),
        facts=[
            ExtractedFact(
                trich_xuat_id="F_CONFLICT_1",
                ten_truong="gia_ban",
                gia_tri_chuan_json=[
                    {"don_vi": "VND", "so_tien": "2533950000"},
                    {"don_vi": "VND", "so_tien": "2914042500"},
                ],
                trang_thai="CONFLICT",
                phuong_phap="LABEL_REGEX",
                evidence_ids=[],
            )
        ],
    )
    coverage = DocumentReadCoverage(
        hop_dong_id=profile.hop_dong_id,
        source_sha256="b" * 64,
        extraction_version="test",
        page_count=1,
    )
    rows = SourceFactVerifier().verify(
        context,
        profile,
        request.payload.requirements,
        request.payload.chunks,
        knowledge,
        coverage=coverage,
    )
    by_id = {row.tieu_chi_id: row for row in rows}
    assert by_id["CRITERION_1"].gates.evidence_conflict is True
    assert by_id["CRITERION_1"].facts["conflicting_c02_fields"] == "gia_ban"
    assert by_id["CRITERION_UNRELATED"].gates.evidence_conflict is False


def test_external_alias_e1_in_package_resolves_to_canonical_id(reasoning_case):
    knowledge, data = reasoning_case
    request = ReasoningRequest.model_validate(data)
    request.payload.external_evidence_registry = [
        ExternalEvidenceRegistration(
            **{k: getattr(request, k) for k in Context.model_fields},
            hop_dong_id=request.payload.hop_dong_id,
            yeu_cau_ca_id=request.payload.requirements[0].yeu_cau_ca_id,
            tieu_chi_id="CRITERION_1",
            bang_chung_id="EXT_REG_001",
            object_uri="memory://ext/001",
            sha256="a" * 64,
            verified=True,
            verification_reference="TEST",
        )
    ]
    profile = ContractProfile(hop_dong_id=request.payload.hop_dong_id, profile=ProfileFields())
    package, selected = _package(
        request,
        knowledge,
        request.payload.requirements[0],
        knowledge.criteria["CRITERION_1"],
        profile,
    )
    emitted_alias = package["external_registry_metadata_only"][0]["external_alias"]
    assert emitted_alias == "E1"
    proposal = SemanticProposal(
        tieu_chi_id="CRITERION_1",
        proposed_finding="SATISFIED",
        giai_thich="External evidence confirms compliance.",
        checked_conditions=["Checked"],
        missing_conditions=[],
        verification_requirements=[],
        evidence=[],
        external_evidence_ids=[emitted_alias],
        candidate_facts=[
            {"name": "ext_ok", "value": "true", "unit": None, "evidence_ids": [emitted_alias]}
        ],
    )
    obs = _proposal_observation(proposal, selected, request, "SYNTHETIC_FAKE_MODEL")
    assert obs.external_evidence[0].bang_chung_id == "EXT_REG_001"
    dup = proposal.model_copy(update={"external_evidence_ids": ["E1", "EXT_REG_001"]})
    with pytest.raises(ProposalValidationError) as exc_dup:
        _proposal_observation(dup, selected, request, "SYNTHETIC_FAKE_MODEL")
    assert exc_dup.value.code == "DUPLICATE_EXTERNAL_ID"


def test_repair_invalid_batches_repairs_once_for_batch_size_1(reasoning_case):
    knowledge, data = reasoning_case
    request = ReasoningRequest.model_validate(data)
    bad = semantic(data, external_evidence_ids=["ART_NONEXISTENT"])
    repaired = semantic(data)
    client = FakeClient([bad, repaired])
    request_no_obs = request.model_copy(deep=True)
    request_no_obs.payload.observations = []
    provider = LLMObservationProvider(
        client,
        automatic_draft_review=True,
        max_calls=2,
        batch_size=1,
        repair_invalid_batches=True,
    )
    batch = provider.analyze(request_no_obs, knowledge)
    assert len(client.calls) == 2
    assert batch.analyses[0].error_code is None
    assert batch.analyses[0].prompt_version.endswith("_REPAIR")
    assert batch.observations[0].proposed_finding == "SATISFIED"

    # Still invalid after 1 bounded retry stays UNKNOWN without infinite loop
    client_fail = FakeClient([bad, bad, repaired])
    batch_fail = LLMObservationProvider(
        client_fail,
        automatic_draft_review=True,
        max_calls=5,
        batch_size=1,
        repair_invalid_batches=True,
    ).analyze(request_no_obs, knowledge)
    assert len(client_fail.calls) == 2
    assert batch_fail.analyses[0].error_code == "UNREGISTERED_EXTERNAL_ID"
    assert batch_fail.observations[0].proposed_finding == "UNKNOWN"


def test_content_verifier_skips_shortcut_when_handover_has_placeholders(reasoning_case):
    k, r, p, v = prepare_content(reasoning_case, "TC_PV_HYC022_01")
    chunk_text = r.payload.chunks[0].noi_dung
    r.payload.chunks[0].noi_dung = (
        chunk_text
        + "\nĐiều 12.2(b): Nếu chậm bàn giao quá [...] ngày thì bên mua có quyền chấm dứt."
    )
    assert admit_content(r, p, k, v) == []
    r.payload.chunks[0].noi_dung = (
        chunk_text + "\nBên bán bàn giao căn hộ vào tháng ….năm….. hoặc chậm quá 30... ngày."
    )
    assert admit_content(r, p, k, v) == []


def test_content_verifier_skips_shortcut_when_land_has_placeholders(reasoning_case):
    k_land, r_land, p_land, v_land = prepare_content(reasoning_case, "TC_PV_HYC040_02")
    r_land.payload.chunks[0].noi_dung += "\n- Thửa đất số: …………..;"
    assert admit_content(r_land, p_land, k_land, v_land) == []


def test_proposal_schema_constrains_external_and_quote_ids(reasoning_case):
    knowledge, data = reasoning_case
    request = ReasoningRequest.model_validate(data)
    profile = ContractProfile(hop_dong_id=request.payload.hop_dong_id, profile=ProfileFields())
    pkg_empty, sel_empty = _package(
        request,
        knowledge,
        request.payload.requirements[0],
        knowledge.criteria["CRITERION_1"],
        profile,
    )
    schema_empty = _proposal_schema(pkg_empty, sel_empty)
    assert schema_empty["properties"]["external_evidence_ids"]["maxItems"] == 0
    assert schema_empty["properties"]["tieu_chi_id"]["enum"] == ["CRITERION_1"]
    assert schema_empty["$defs"]["ProposedQuote"]["properties"]["quote_id"]["anyOf"] == [
        {"type": "string", "enum": ["Q1"]},
        {"type": "null"},
    ]

    request.payload.external_evidence_registry = [
        ExternalEvidenceRegistration(
            **{k: getattr(request, k) for k in Context.model_fields},
            hop_dong_id=request.payload.hop_dong_id,
            yeu_cau_ca_id=request.payload.requirements[0].yeu_cau_ca_id,
            tieu_chi_id="CRITERION_1",
            bang_chung_id="EXT_REG_001",
            object_uri="memory://ext/001",
            sha256="a" * 64,
            verified=True,
            verification_reference="TEST",
        )
    ]
    pkg_ext, sel_ext = _package(
        request,
        knowledge,
        request.payload.requirements[0],
        knowledge.criteria["CRITERION_1"],
        profile,
    )
    schema_ext = _proposal_schema(pkg_ext, sel_ext)
    assert schema_ext["properties"]["external_evidence_ids"]["items"]["enum"] == [
        "E1",
        "EXT_REG_001",
    ]


def _chunk(doan_id: str, thu_tu: int, noi_dung: str) -> ChunkRecord:
    return ChunkRecord(
        doan_id=doan_id,
        hop_dong_id="HD_TEST",
        thu_tu=thu_tu,
        page_start=thu_tu,
        page_end=thu_tu,
        section_path=None,
        noi_dung=noi_dung,
        sha256="a" * 64,
        global_start=0,
        global_end=len(noi_dung),
    )


def test_profile_extractor_detects_seller_party_block_address_conflict():
    chunks = [
        _chunk(
            "C1",
            1,
            (
                "BÊN BÁN: CÔNG TY CỔ PHẦN ABC\n"
                "- Địa chỉ: Tòa nhà MD Complex, 68 Nguyễn Cơ Thạch, Hà Nội\n"
                "BÊN MUA: Ông Nguyễn Văn A\n"
                "- Địa chỉ: 10 Hàng Bài, Hà Nội"
            ),
        ),
        _chunk("C2", 2, "Địa chỉ bên bán: Số 165 Đường Dự Án Mô Phỏng, Hà Nội"),
    ]
    profile = extract_profile(chunks, hop_dong_id="HD_TEST", version="vtest")
    seller_addr = [f for f in profile.facts if f.ten_truong == "dia_chi_ben_ban"]
    assert len(seller_addr) == 1
    assert seller_addr[0].trang_thai == "CONFLICT"

    # Cross-chunk BÊN BÁN section split before `- Địa chỉ:`
    split_chunks = [
        _chunk("S1", 1, "I. BÊN BÁN CĂN HỘ CHUNG CƯ:\n- Công ty ABC"),
        _chunk("S2", 2, "- Địa chỉ: Tòa nhà MD Complex, 68 Nguyễn Cơ Thạch, Hà Nội\nII. BÊN MUA:"),
        _chunk("S3", 3, "Địa chỉ bên bán: Số 165 Đường Dự Án Mô Phỏng, Hà Nội"),
    ]
    split_profile = extract_profile(split_chunks, hop_dong_id="HD_SPLIT", version="vtest")
    split_addr = [f for f in split_profile.facts if f.ten_truong == "dia_chi_ben_ban"]
    assert len(split_addr) == 1
    assert split_addr[0].trang_thai == "CONFLICT"


def test_anchors_and_fact_evidence_surface_high_miss_criteria():
    chunks = [
        _chunk(
            "D_DELAY",
            1,
            "Nếu bên bán chậm bàn giao quá 90 ngày thì phải chịu phạt vi phạm.",
        ),
        _chunk(
            "D_PRIORITY",
            2,
            "Trường hợp có sự khác biệt giữa thân hợp đồng và phụ lục thì ưu tiên áp dụng...",
        ),
    ]
    assert "D_DELAY" in anchored_chunks("Phạt vi phạm do chậm bàn giao căn hộ", chunks)
    assert "D_PRIORITY" in anchored_chunks("Điều khoản phải rõ ràng, không mâu thuẫn", chunks)

    facts = [
        FactEvidence("gia_ban", ("C_PRICE_1", "C_PRICE_2")),
        FactEvidence("dia_chi_ben_ban", ("C_ADDR_1",)),
    ]
    matched = matching_chunks(
        "Các điều khoản phải minh bạch.", facts, criterion_id="TC_PV_HYC001_01", limit=3
    )
    assert [doc_id for doc_id, _ in matched] == ["C_PRICE_1", "C_ADDR_1", "C_PRICE_2"]


def test_scope_resolver_confirms_fam_maintenance_account():
    profile = ContractProfile(
        hop_dong_id="HD_MAINT",
        profile=ProfileFields(
            la_nha_o_xa_hoi=False,
            ben_ban_la_chu_dau_tu=True,
            ben_mua_la_ca_nhan=True,
        ),
    )
    clause = {
        "pham_vi_id": "PV_MAINT_1",
        "requirement_id": "FAM_MAINTENANCE_ACCOUNT",
        "nhom_phien_ban": "V_LUAT_NHA_O_2023",
        "loai_chu_the": "CAN_XAC_MINH_TU_CACH_CAC_BEN",
        "dieu_kien_json": {"all": [{"field": "la_nha_o_xa_hoi", "op": "EQ", "value": "KHONG"}]},
    }
    result = evaluate_clause(clause, profile, {}, DEFAULT_PARTY_CAPACITY_CHECKS)
    assert result.status == "MATCH"


def test_workload_orchestration_example_config_covers_full_review():
    cfg = json.loads(
        Path("configs/llm_orchestration_qwen35_4b_f16.example.json").read_text(encoding="utf-8")
    )
    assert cfg["limits"]["full_review"]["calls"] >= 180
    assert cfg["limits"]["recovery"]["calls"] >= 24
    assert cfg["run"]["calls"] >= sum(v["calls"] for v in cfg["limits"].values())


def test_proposal_observation_quote_id_ownership_and_unregistered_external_id(reasoning_case):
    knowledge, data = reasoning_case
    request = ReasoningRequest.model_validate(data)
    chunk = request.payload.chunks[0]
    selected = {chunk.doan_id: chunk}

    valid = SemanticProposal(
        tieu_chi_id="CRITERION_1",
        proposed_finding="SATISFIED",
        giai_thich="Valid Q1 quote.",
        checked_conditions=["Checked"],
        missing_conditions=[],
        verification_requirements=[],
        evidence=[
            {
                "doan_id": chunk.doan_id,
                "trich_dan": "",
                "ky_tu_bat_dau": None,
                "quote_id": "Q1",
            }
        ],
        external_evidence_ids=[],
        candidate_facts=[],
    )
    obs = _proposal_observation(valid, selected, request, "SYNTHETIC_FAKE_MODEL")
    assert obs.evidence[0].doan_id == chunk.doan_id

    foreign_quote = valid.model_copy(
        update={
            "evidence": [
                ProposedQuote(
                    doan_id=chunk.doan_id,
                    trich_dan="",
                    ky_tu_bat_dau=None,
                    quote_id="Q999",
                )
            ]
        }
    )
    with pytest.raises(ProposalValidationError) as exc_quote:
        _proposal_observation(foreign_quote, selected, request, "SYNTHETIC_FAKE_MODEL")
    assert exc_quote.value.code == "FOREIGN_QUOTE_ID"

    unreg_ext = valid.model_copy(update={"external_evidence_ids": ["ART_1"]})
    with pytest.raises(ProposalValidationError) as exc_ext:
        _proposal_observation(unreg_ext, selected, request, "SYNTHETIC_FAKE_MODEL")
    assert exc_ext.value.code == "UNREGISTERED_EXTERNAL_ID"


def test_tiered_4b_9b_config_and_escalation_vram_handoff(reasoning_case, monkeypatch):
    from types import SimpleNamespace

    import legal_checker.modules.retrieval.embedding as emb_mod
    from legal_checker.modules.compliance.llm_observations import LLMObservationProvider
    from legal_checker.shared.llm.types import LlmResponse

    cfg = json.loads(
        Path("configs/llm_orchestration_qwen35_tiered_4b_9b.json").read_text(encoding="utf-8")
    )
    assert cfg["deployment"] == "qwen35_tiered_4b_9b"
    assert cfg["limits"]["c02"]["calls"] == 6
    assert cfg["run"]["calls"] >= sum(v["calls"] for v in cfg["limits"].values())

    knowledge, data = reasoning_case
    base_criteria = knowledge.criteria.pop("CRITERION_1")
    knowledge.criteria["C_STD"] = {
        **base_criteria,
        "tieu_chi_id": "C_STD",
        "loai_kiem_tra": "CONTENT",
        "thu_tu": 1,
    }
    knowledge.criteria["C_PROHIB"] = {
        **base_criteria,
        "tieu_chi_id": "C_PROHIB",
        "loai_kiem_tra": "PROHIBITED_CLAUSE",
        "thu_tu": 2,
    }
    knowledge.tables["tieu_chi_danh_gia"] = list(knowledge.criteria.values())
    orig_rules = [
        r for r in knowledge.tables["quy_tac_quyet_dinh"] if r["tieu_chi_id"] == "CRITERION_1"
    ]
    knowledge.tables["quy_tac_quyet_dinh"] = [
        {**r, "quy_tac_id": f"RULE_{cid}_{r['finding']}", "tieu_chi_id": cid}
        for cid in ("C_STD", "C_PROHIB")
        for r in orig_rules
    ]
    data["payload"]["retrieval"] = [
        {**data["payload"]["retrieval"][0], "tieu_chi_id": "C_STD"},
        {
            **data["payload"]["retrieval"][0],
            "truy_xuat_id": "RET_2",
            "tieu_chi_id": "C_PROHIB",
        },
    ]
    data["payload"]["observations"] = []
    request = ReasoningRequest.model_validate(data)
    calls, unloaded = [], []
    monkeypatch.setattr(emb_mod, "unload_ollama_models", lambda url, **kw: unloaded.append(url))

    class FakeClient:
        def __init__(self, tag, url):
            self.tag = tag
            self.settings = SimpleNamespace(provider="OLLAMA_LOCAL", base_url=url)

        def complete(self, ctx, *, instructions, payload, schema, prompt_version, schema_version):
            cid = payload["criterion"]["tieu_chi_id"]
            calls.append((self.tag, cid))
            return LlmResponse(
                content=json.dumps(
                    {
                        "tieu_chi_id": cid,
                        "proposed_finding": "UNKNOWN",
                        "giai_thich": "Need more.",
                        "checked_conditions": [],
                        "missing_conditions": ["Missing info"],
                        "verification_requirements": [],
                        "evidence": [],
                        "external_evidence_ids": [],
                        "candidate_facts": [],
                    }
                ),
                model_version=self.tag,
                input_tokens=10,
                output_tokens=10,
            )

    provider = LLMObservationProvider(
        client=FakeClient("4B", "http://127.0.0.1:11434"),
        escalation_client=FakeClient("9B", "http://127.0.0.1:11434"),
        max_calls=10,
        escalation_max_context_chars=26000,
    )
    provider.analyze(request, knowledge)
    assert calls == [("4B", "C_STD"), ("9B", "C_PROHIB")]
    assert len(unloaded) == 2


def test_reasoner_emits_violated_and_gates_missing_on_coverage(reasoning_case):
    knowledge, data = reasoning_case
    # 1. Valid VIOLATED observation passes through reason()
    violated_data = json.loads(json.dumps(data))
    violated_data["payload"]["observations"][0]["proposed_finding"] = "VIOLATED"
    req_v = ReasoningRequest.model_validate(violated_data)
    res_v = reason(req_v, knowledge)[0]
    assert res_v.finding == "VIOLATED"

    # 2. MISSING requires coverage_complete=True and absence_verified=True
    missing_data = json.loads(json.dumps(data))
    obs_m = missing_data["payload"]["observations"][0]
    obs_m["proposed_finding"] = "MISSING"
    obs_m["mandatory_confirmed"] = True
    obs_m["all_pages_readable"] = True
    obs_m["all_related_documents_received"] = True
    obs_m["gates"]["coverage_complete"] = False
    obs_m["gates"]["absence_verified"] = False
    req_m_blocked = ReasoningRequest.model_validate(missing_data)
    res_m_blocked = reason(req_m_blocked, knowledge)[0]
    assert res_m_blocked.finding == "UNKNOWN"
    assert "coverage_complete" in (res_m_blocked.uncertainty_reason or "")

    obs_m["gates"]["coverage_complete"] = True
    obs_m["gates"]["absence_verified"] = True
    req_m_ok = ReasoningRequest.model_validate(missing_data)
    res_m_ok = reason(req_m_ok, knowledge)[0]
    assert res_m_ok.finding == "MISSING"


def test_full_document_review_splits_prohibited_clause_into_smaller_batches(
    tmp_path, reasoning_case
):
    items = [{"criterion_alias": f"P{i}", "meaning": "PROHIBITED_CLAUSE"} for i in range(1, 4)] + [
        {"criterion_alias": f"M{i}", "meaning": "MANDATORY_CONTENT"} for i in range(1, 6)
    ]
    batches = _criterion_batches(items, max_per_call=4, prohibited_max=2)
    assert [[x["criterion_alias"] for x in b] for b in batches] == [
        ["P1", "P2"],
        ["P3"],
        ["M1", "M2", "M3", "M4"],
        ["M5"],
    ]
    unsplit = _criterion_batches(items, max_per_call=4, prohibited_max=None)
    assert [len(b) for b in unsplit] == [4, 4]

    knowledge, data = reasoning_case
    knowledge, request, ctx, profile, coverage, records = prepare_full_review(
        tmp_path, (knowledge, data), kind="PROHIBITED_CLAUSE"
    )
    reviewer = FullDocumentReviewer(
        MatrixClient(),
        tmp_path / "artifacts",
        max_criteria_per_call=12,
        prohibited_max_criteria=5,
    )
    assert reviewer.prohibited_max_criteria == 5
    bundle = reviewer.review(
        ctx,
        profile,
        request.payload.requirements,
        request.payload.chunks,
        knowledge,
        records,
        coverage,
    )
    assert bundle is not None and reviewer.calls == 1

    with pytest.raises(ValueError):
        FullDocumentReviewer(MatrixClient(), tmp_path / "artifacts", prohibited_max_criteria=0)


def test_semantic_instructions_disallow_satisfied_on_unfilled_placeholders():
    from legal_checker.modules.compliance.llm_observations import (
        INSTRUCTIONS_CONDITIONAL_DEFAULT,
        INSTRUCTIONS_MANDATORY_CONTENT,
        INSTRUCTIONS_PROHIBITED_CLAUSE,
        instructions_for_criterion,
    )

    assert PROMPT_VERSION == "C07_SEMANTIC_V27"
    # A problem outside the criterion never changes its answer, in any of the four findings.
    assert "PHẠM VI TIÊU CHÍ" in INSTRUCTIONS
    assert "EVIDENCE-FIRST" in INSTRUCTIONS
    assert "document_risk_signals" in INSTRUCTIONS
    assert "unfilled_placeholders_in_selected_chunks" in INSTRUCTIONS
    assert "DOI_CHIEU_CO_DIEU_KIEN" in INSTRUCTIONS
    assert "mới không đề xuất SATISFIED" in INSTRUCTIONS
    assert "chỉ đánh giá nội dung điều khoản đang xét" in INSTRUCTIONS
    assert "ô trống ở trường điền khác" in INSTRUCTIONS
    assert (
        instructions_for_criterion({"loai_kiem_tra": "PROHIBITED_CLAUSE"})
        is INSTRUCTIONS_PROHIBITED_CLAUSE
    )
    assert (
        instructions_for_criterion({"loai_kiem_tra": "NOI_DUNG_BAT_BUOC"})
        is INSTRUCTIONS_MANDATORY_CONTENT
    )
    assert (
        instructions_for_criterion({"loai_kiem_tra": "DOI_CHIEU_CO_DIEU_KIEN"})
        is INSTRUCTIONS_CONDITIONAL_DEFAULT
    )


@pytest.mark.parametrize(
    "gates,kind,expected",
    [
        ({"coverage_complete": False, "absence_verified": True}, "PROHIBITED_CLAUSE", {}),
        (
            {"coverage_complete": True, "absence_verified": True},
            "PROHIBITED_CLAUSE",
            {"whole_contract_read": True, "prohibited_clause_found": False},
        ),
        # A batch did find something: the model is told the contract was read, nothing more.
        (
            {"coverage_complete": True, "absence_verified": False},
            "PROHIBITED_CLAUSE",
            {"whole_contract_read": True},
        ),
        (
            {"coverage_complete": True, "absence_verified": True},
            "CONTRACT_CONTENT",
            {"whole_contract_read": True},
        ),
    ],
)
def test_the_model_is_told_only_what_the_full_reading_established(gates, kind, expected):
    from legal_checker.modules.compliance.llm_observations import _read_result

    assert _read_result({"gates": gates}, {"loai_kiem_tra": kind}) == expected


def test_missing_and_violated_proposals_with_missing_conditions_are_not_rejected(reasoning_case):
    knowledge, data = reasoning_case
    missing_payload = semantic(
        data,
        proposed_finding="MISSING",
        evidence=[],
        giai_thich="Không có điều khoản và chỗ trống chưa điền.",
        missing_conditions=["Chưa có ngày hiệu lực cụ thể"],
    )
    batch_m = LLMObservationProvider(FakeClient([missing_payload])).analyze(
        ReasoningRequest.model_validate(data), knowledge
    )
    assert batch_m.analyses[0].error_code is None
    assert batch_m.analyses[0].proposal.proposed_finding == "MISSING"
    assert batch_m.analyses[0].observation_proposal.proposed_finding == "MISSING"

    violated_payload = semantic(
        data,
        proposed_finding="VIOLATED",
        giai_thich="Buộc thanh toán 100% trước khi cấp GCN.",
        missing_conditions=["Không tìm thấy điều khoản giữ lại phần chờ GCN."],
    )
    batch_v = LLMObservationProvider(
        FakeClient([violated_payload]), verify_adverse_evidence=False
    ).analyze(ReasoningRequest.model_validate(data), knowledge)
    assert batch_v.analyses[0].error_code is None
    assert batch_v.analyses[0].proposal.proposed_finding == "VIOLATED"
    assert batch_v.analyses[0].observation_proposal.proposed_finding == "VIOLATED"

    satisfied_payload = semantic(
        data,
        proposed_finding="SATISFIED",
        missing_conditions=["Chưa có ngày hiệu lực cụ thể"],
    )
    batch_s = LLMObservationProvider(FakeClient([satisfied_payload])).analyze(
        ReasoningRequest.model_validate(data), knowledge
    )
    assert batch_s.analyses[0].error_code == "UNRESOLVED_CONDITIONS"


def test_full_document_review_marks_unfilled_placeholders_absent():
    assert DOC_REVIEW_PROMPT == "C07_FULL_DOCUMENT_REVIEW_V11"
    assert "đánh ABSENT" in DOC_REVIEW_INSTRUCTIONS


def test_consistency_context_scopes_conflicts_and_signals_by_criterion_topic(reasoning_case):
    from copy import deepcopy

    from legal_checker.modules.compliance.consistency_context import build_consistency_context

    knowledge, data = reasoning_case
    data_copy = deepcopy(data)
    base_chunk = data_copy["payload"]["chunks"][0]
    data_copy["payload"]["chunks"].extend(
        [
            {
                **base_chunk,
                "doan_id": "CHUNK_PRICE_1",
                "page_start": 2,
                "page_end": 2,
                "noi_dung": "Giá bán căn hộ: 2.533.950.000 VND.",
            },
            {
                **base_chunk,
                "doan_id": "CHUNK_PRICE_2",
                "page_start": 10,
                "page_end": 10,
                "noi_dung": "Giá bán căn hộ: 2.914.042.500 VND.",
            },
            {
                **base_chunk,
                "doan_id": "CHUNK_YEAR",
                "page_start": 4,
                "page_end": 4,
                "noi_dung": (
                    "Dự kiến hoàn thành xây dựng năm 2027. Ngày bàn giao dự kiến 30/12/2025."
                ),
            },
        ]
    )
    request = ReasoningRequest.model_validate(data_copy)
    profile = ContractProfile(
        hop_dong_id=request.payload.hop_dong_id,
        profile=ProfileFields(),
        evidence=[
            {
                "bang_chung_id": "EV_P1",
                "doan_id": "CHUNK_PRICE_1",
                "trich_dan": "Giá bán căn hộ: 2.533.950.000 VND.",
                "ky_tu_bat_dau": 0,
                "ky_tu_ket_thuc": 35,
            },
            {
                "bang_chung_id": "EV_P2",
                "doan_id": "CHUNK_PRICE_2",
                "trich_dan": "Giá bán căn hộ: 2.914.042.500 VND.",
                "ky_tu_bat_dau": 0,
                "ky_tu_ket_thuc": 35,
            },
        ],
        facts=[
            ExtractedFact(
                trich_xuat_id="F_GIA_CONF",
                ten_truong="gia_ban",
                gia_tri_chuan_json=[2533950000, 2914042500],
                trang_thai="CONFLICT",
                phuong_phap="LABEL_REGEX",
                evidence_ids=["EV_P1", "EV_P2"],
            )
        ],
    )
    selected = {"CHUNK_1": request.payload.chunks[0]}
    risk_crit = {
        "tieu_chi_id": "CRIT_RISK",
        "noi_dung": "Thời điểm chuyển rủi ro đối với tài sản phải đăng ký quyền sở hữu.",
    }
    _, risk_conflicts, _, risk_signals, risk_extra = build_consistency_context(
        request, profile, selected, risk_crit
    )
    assert risk_conflicts == []
    assert risk_signals == []
    assert risk_extra == []

    price_crit = {
        "tieu_chi_id": "CRIT_PRICE",
        "noi_dung": "Hợp đồng phải ghi rõ giá bán và tiến độ bàn giao căn hộ.",
    }
    _, price_conflicts, _, price_signals, price_extra = build_consistency_context(
        request, profile, selected, price_crit
    )
    assert len(price_conflicts) == 1 and price_conflicts[0]["ten_truong"] == "gia_ban"
    assert [s["type"] for s in price_signals] == ["TIMELINE_CONFLICT"]
    assert set(price_extra) == {"CHUNK_PRICE_1", "CHUNK_PRICE_2", "CHUNK_YEAR"}


def test_consistency_context_candidates_preserve_primary_top5_ranks(reasoning_case):
    from legal_checker.modules.retrieval.coverage import add_review_candidates

    knowledge, data = reasoning_case
    request = ReasoningRequest.model_validate(data)
    base_chunks = request.payload.chunks
    chunk_dicts = [base_chunks[0].model_dump()]
    retrieval_rows = []
    req_id = request.payload.requirements[0].yeu_cau_ca_id
    crit_id = request.payload.retrieval[0].tieu_chi_id
    for idx in range(1, 7):
        did = f"CHUNK_{idx}"
        if idx > 1:
            chunk_dicts.append(
                {
                    **chunk_dicts[0],
                    "doan_id": did,
                    "noi_dung": f"Đoạn nội dung số {idx}.",
                }
            )
        retrieval_rows.append(
            {
                **request.payload.retrieval[0].model_dump(),
                "truy_xuat_id": f"RET_{idx}",
                "doan_id": did,
                "thu_hang": idx,
                "duoc_chon": idx != 3 and idx <= 6,
                "scores": {"rerank": 0.9 - idx * 0.05},
            }
        )
    data_ext = json.loads(json.dumps(data))
    data_ext["payload"]["chunks"] = chunk_dicts
    data_ext["payload"]["retrieval"] = retrieval_rows
    req_ext = ReasoningRequest.model_validate(data_ext)
    ctx = Context(**{k: getattr(req_ext, k) for k in Context.model_fields})

    updated = add_review_candidates(
        ctx,
        req_ext.payload.requirements,
        req_ext.payload.chunks,
        req_ext.payload.retrieval,
        {(req_id, crit_id): ["CHUNK_3"]},
        knowledge,
        retrieval_version="CONSISTENCY_CONTEXT_V1",
        score_key="consistency_context",
    )
    final_rows = sorted(
        [r for r in updated if r.giai_doan == "FINAL" and r.duoc_chon],
        key=lambda r: r.thu_hang,
    )
    assert [r.doan_id for r in final_rows[:5]] == [
        "CHUNK_1",
        "CHUNK_2",
        "CHUNK_4",
        "CHUNK_5",
        "CHUNK_6",
    ]
    assert final_rows[-1].doan_id == "CHUNK_3"
    assert final_rows[-1].thu_hang == 6


def test_deep_compact_source_view_strips_bloat_while_preserving_rules_and_quotes(reasoning_case):
    from legal_checker.modules.compliance.llm_observations import _compact_source_view, _package

    knowledge, data = reasoning_case
    rule = knowledge.decision("CRITERION_1", "SATISFIED")
    raw_conds = rule["dieu_kien_json"]
    conds = json.loads(raw_conds) if isinstance(raw_conds, str) else dict(raw_conds)
    conds["numeric_rule"] = {"kind": "MAX_DEPOSIT_PCT", "limit": "5"}
    rule["dieu_kien_json"] = json.dumps(conds)
    request = ReasoningRequest.model_validate(data)
    profile = ContractProfile(hop_dong_id=request.payload.hop_dong_id, profile=ProfileFields())
    payload, selected = _package(
        request,
        knowledge,
        request.payload.requirements[0],
        knowledge.criteria["CRITERION_1"],
        profile,
    )
    compact = _compact_source_view(payload, selected)
    assert len(json.dumps(compact, ensure_ascii=False)) < len(
        json.dumps(payload, ensure_ascii=False)
    )
    assert "context" not in compact
    assert "unverified_profile_context" not in compact
    assert compact["external_registry_metadata_only"] == []
    assert compact["decision_rules"]["SATISFIED"]["conditions"]["numeric_rule"] == {
        "kind": "MAX_DEPOSIT_PCT",
        "limit": "5",
    }
    assert "rule" not in compact["decision_rules"]["SATISFIED"]
    assert list(compact["retrieval"][0].keys()) <= ["doan_id", "flags"]
    assert set(compact["selected_contract_evidence"][0].keys()) <= {
        "doan_id",
        "page_start",
        "page_end",
        "section_path",
        "source_text_ref",
    }


def test_ds442_02_condition_and_interpretation_notes():
    from legal_checker.modules.compliance.conditional_review import (
        CONDITIONS,
        condition_result,
        interpretation_notes,
    )

    question, applies_when_present = CONDITIONS["TC_PV_DS442_02"]
    assert applies_when_present is False
    assert "CẢ chi phí vận chuyển LẪN toàn bộ" in question
    assert condition_result("TC_PV_DS442_02", "PRESENT")[0] == "NO_MATCH"
    assert condition_result("TC_PV_DS442_02", "ABSENT")[0] == "MATCH"
    assert "khoản 2–4 Điều 442" in (interpretation_notes("TC_PV_DS442_02") or "")


def test_numeric_proposal_works_on_compact_source_view_and_missing_issues(reasoning_case):
    from legal_checker.modules.compliance.llm_observations import (
        _compact_source_view,
        _numeric_proposal,
        _package,
    )
    from legal_checker.modules.compliance.verification import CriterionVerification

    knowledge, data = reasoning_case
    knowledge.decision("CRITERION_1", "SATISFIED")["dieu_kien_json"]["numeric_rule"] = {
        "warranty_min_months": "60",
        "scope": "NEW_PROJECT",
        "start": "COMPLETION_AND_ACCEPTANCE_INTO_USE",
    }
    request = ReasoningRequest.model_validate(data)
    profile = ContractProfile(hop_dong_id=request.payload.hop_dong_id, profile=ProfileFields())
    verification = CriterionVerification(
        **{key: getattr(request, key) for key in Context.model_fields},
        hop_dong_id=request.payload.hop_dong_id,
        yeu_cau_ca_id="CASE_REQUIREMENT_1",
        tieu_chi_id="CRITERION_1",
        verification_reference="backend://compact-numeric-test",
        local_applicability="MATCH",
        facts_verified=True,
        gates={"source_verified": True, "exceptions_resolved": True},
        facts={
            "warranty_months": "60",
            "warranty_unit": "MONTH",
            "numeric_scope": "NEW_PROJECT",
            "warranty_start": "COMPLETION_AND_ACCEPTANCE_INTO_USE",
        },
    )
    payload, selected = _package(
        request,
        knowledge,
        request.payload.requirements[0],
        knowledge.criteria["CRITERION_1"],
        profile,
        verification,
        compact_source_view=True,
    )
    compact = _compact_source_view(payload, selected)
    assert compact["decision_rules"]["SATISFIED"]["issues"] == []
    proposal_compact = _numeric_proposal(compact, selected, verification)
    assert proposal_compact is not None
    assert proposal_compact.proposed_finding == "SATISFIED"

    # Defensive tolerance even if a dict omits "issues"
    compact_no_issues = {
        **compact,
        "decision_rules": {
            **compact["decision_rules"],
            "SATISFIED": {"conditions": compact["decision_rules"]["SATISFIED"]["conditions"]},
        },
    }
    proposal_no_issues = _numeric_proposal(compact_no_issues, selected, verification)
    assert proposal_no_issues is not None
    assert proposal_no_issues.proposed_finding == "SATISFIED"


def test_full_document_reviewer_uses_max_pool_output_tokens_when_groq_is_first(tmp_path):
    from types import SimpleNamespace

    pool_client = SimpleNamespace(
        settings=SimpleNamespace(max_output_tokens=750),
        _model_settings=[
            SimpleNamespace(max_output_tokens=750),
            SimpleNamespace(max_output_tokens=16384),
        ],
    )
    reviewer = FullDocumentReviewer(pool_client, tmp_path)
    assert reviewer.max_criteria_per_call == 24


def test_select_fdr_absent_fallbacks_defers_mandatory_and_contract_content_with_c06_witness():
    from types import SimpleNamespace

    from legal_checker.modules.compliance.verification import (
        CriterionVerification,
        VerifiedExternalExcerpt,
    )
    from legal_checker.shared.contracts.reasoning import Observation
    from legal_checker.workflows.integrated import (
        select_fdr_absent_fallbacks,
        strip_deferred_external_excerpts,
    )

    knowledge = SimpleNamespace(
        criteria={
            "TC_NOI_DUNG": {"loai_kiem_tra": "NOI_DUNG_BAT_BUOC"},
            "TC_CONTRACT": {"loai_kiem_tra": "CONTRACT_CONTENT"},
            "TC_PROHIBITED": {"loai_kiem_tra": "PROHIBITED_CLAUSE"},
            "TC_VISUAL": {"loai_kiem_tra": "NOI_DUNG_BAT_BUOC"},
            "TC_LOCAL": {"loai_kiem_tra": "DOI_CHIEU_CO_DIEU_KIEN"},
            "TC_NO_C06": {"loai_kiem_tra": "NOI_DUNG_BAT_BUOC"},
        }
    )
    docs = [
        Observation(
            tieu_chi_id="TC_NOI_DUNG",
            proposed_finding="MISSING",
            giai_thich="Không phát hiện nội dung.",
            prompt_version="C07_FULL_DOCUMENT_REVIEW_V10",
        ),
        Observation(
            tieu_chi_id="TC_CONTRACT",
            proposed_finding="UNKNOWN",
            giai_thich="Không phát hiện nội dung.",
            prompt_version="C07_FULL_DOCUMENT_REVIEW_V10",
        ),
        Observation(
            tieu_chi_id="TC_PROHIBITED",
            proposed_finding="SATISFIED",
            giai_thich="Không phát hiện vi phạm.",
            prompt_version="C07_FULL_DOCUMENT_REVIEW_V10",
        ),
        Observation(
            tieu_chi_id="TC_VISUAL",
            proposed_finding="MISSING",
            giai_thich="Visual missing.",
            prompt_version="VISUAL_SOURCE_INSPECTION_20261108",
        ),
        Observation(
            tieu_chi_id="TC_LOCAL",
            proposed_finding="UNKNOWN",
            giai_thich="Local NO_MATCH.",
            prompt_version="C07_FULL_DOCUMENT_REVIEW_V10",
        ),
        Observation(
            tieu_chi_id="TC_NO_C06",
            proposed_finding="MISSING",
            giai_thich="Genuine whole-doc missing.",
            prompt_version="C07_FULL_DOCUMENT_REVIEW_V10",
        ),
    ]
    fdr_decisions = {
        "TC_NOI_DUNG": {"review_target": "LEGAL_PREDICATE", "assessment": "ABSENT"},
        "TC_CONTRACT": {"review_target": "LEGAL_PREDICATE", "assessment": "ABSENT"},
        "TC_PROHIBITED": {"review_target": "LEGAL_PREDICATE", "assessment": "ABSENT"},
        "TC_LOCAL": {"review_target": "LOCAL_CONDITION", "assessment": "ABSENT"},
        "TC_NO_C06": {"review_target": "LEGAL_PREDICATE", "assessment": "ABSENT"},
    }
    selected_cids = {"TC_NOI_DUNG", "TC_CONTRACT", "TC_PROHIBITED", "TC_VISUAL", "TC_LOCAL"}
    prohibited, mandatory = select_fdr_absent_fallbacks(
        docs, selected_cids, fdr_decisions, knowledge, client_configured=True
    )
    assert set(prohibited) == {"TC_PROHIBITED"}
    assert set(mandatory) == {"TC_NOI_DUNG", "TC_CONTRACT"}

    deferred = set(prohibited) | set(mandatory)
    rec = CriterionVerification(
        contract_version="1.0",
        ca_id="CA_1",
        phien_ban_id="DEPLOYMENT_1",
        rule_version="R1",
        legal_knowledge_version="V1",
        knowledge_snapshot_sha256="a" * 64,
        run_id="RUN_1",
        trace_id="TRACE_1",
        hop_dong_id="HD_1",
        yeu_cau_ca_id="YC_1",
        tieu_chi_id="TC_CONTRACT",
        verification_reference="REF_1",
        gates={"coverage_complete": True, "absence_verified": True},
        external_excerpts=[
            VerifiedExternalExcerpt(
                bang_chung_id="DOCREVIEW_123_TC_CONTRACT",
                sha256="b" * 64,
                text='{"assessment":"ABSENT"}',
                source_locator="/conclusion_text/TC_CONTRACT",
            )
        ],
    )
    stripped = strip_deferred_external_excerpts([rec], deferred)[0]
    assert stripped.external_excerpts == []
    assert stripped.gates.coverage_complete is True
    assert stripped.gates.absence_verified is True


def test_resolve_fdr_fallback_preserves_grounded_unknown_for_mandatory():
    from legal_checker.shared.contracts.document_intelligence import Evidence
    from legal_checker.shared.contracts.reasoning import Observation
    from legal_checker.workflows.integrated import resolve_fdr_fallback_observation

    fdr_mand = Observation(
        tieu_chi_id="TC_M",
        proposed_finding="MISSING",
        giai_thich="FDR absent",
        prompt_version="C07_FULL_DOCUMENT_REVIEW_V10",
    )
    fdr_prohib = Observation(
        tieu_chi_id="TC_P",
        proposed_finding="SATISFIED",
        giai_thich="FDR absent",
        prompt_version="C07_FULL_DOCUMENT_REVIEW_V10",
    )
    quote = Evidence(
        doan_id="D1",
        trich_dan="Điều 10 quy định diện tích sở hữu riêng để trống.",
        ky_tu_bat_dau=0,
        ky_tu_ket_thuc=51,
    )
    sem_sat = Observation(tieu_chi_id="TC_M", proposed_finding="SATISFIED", giai_thich="ok")
    sem_unk_ev = Observation(
        tieu_chi_id="TC_M", proposed_finding="UNKNOWN", giai_thich="conflict", evidence=[quote]
    )
    sem_unk_no_ev = Observation(
        tieu_chi_id="TC_M", proposed_finding="UNKNOWN", giai_thich="empty", evidence=[]
    )
    sem_mis = Observation(tieu_chi_id="TC_M", proposed_finding="MISSING", giai_thich="absent")

    kw = {
        "prohibited_fallbacks": {"TC_P": fdr_prohib},
        "mandatory_fallbacks": {"TC_M": fdr_mand},
    }
    assert resolve_fdr_fallback_observation(sem_sat, row_err=None, **kw) is sem_sat
    assert resolve_fdr_fallback_observation(sem_unk_ev, row_err=None, **kw) is sem_unk_ev
    assert resolve_fdr_fallback_observation(sem_unk_no_ev, row_err=None, **kw) is fdr_mand
    # Both reads agree: the full reading decides, told in the second read's single explanation.
    agreed = resolve_fdr_fallback_observation(sem_mis, row_err=None, **kw)
    assert agreed == fdr_mand.model_copy(update={"giai_thich": "absent"})
    # No second read, no confirmation: neither "missing" nor "no prohibited clause" is concluded.
    p_open = Observation(tieu_chi_id="TC_P", proposed_finding="UNKNOWN", giai_thich="lỗi API")
    for code in ("QUOTA_EXHAUSTED", "CALL_LIMIT", "TIMEOUT", "QUOTE_MISMATCH"):
        assert resolve_fdr_fallback_observation(sem_unk_no_ev, row_err=code, **kw) is sem_unk_no_ev
        assert resolve_fdr_fallback_observation(p_open, row_err=code, **kw) is p_open
    # A second read that answered, with a breach its quote does not prove, leaves "absent" standing.
    refused = {"row_err": "ADVERSE_EVIDENCE_NOT_SUPPORTED", **kw}
    assert resolve_fdr_fallback_observation(p_open, **refused) is fdr_prohib
    # The second read did quote the clause, so "missing from the whole contract" is not proven.
    for code in ("TEMPLATE_PLACEHOLDER", "ADVERSE_EVIDENCE_NOT_SUPPORTED"):
        assert resolve_fdr_fallback_observation(sem_unk_no_ev, row_err=code, **kw) is sem_unk_no_ev

    p_vio = Observation(tieu_chi_id="TC_P", proposed_finding="VIOLATED", giai_thich="vio")
    p_unk = Observation(tieu_chi_id="TC_P", proposed_finding="UNKNOWN", giai_thich="unk")
    p_sat = Observation(tieu_chi_id="TC_P", proposed_finding="SATISFIED", giai_thich="sat")
    assert resolve_fdr_fallback_observation(p_vio, row_err=None, **kw) is p_vio
    assert resolve_fdr_fallback_observation(p_unk, row_err=None, **kw) is p_unk
    agreed = resolve_fdr_fallback_observation(p_sat, row_err=None, **kw)
    assert agreed == fdr_prohib.model_copy(update={"giai_thich": "sat"})


def test_consistency_context_cross_clause_penalty_land_and_handover_signals(reasoning_case):
    from copy import deepcopy

    from legal_checker.modules.compliance.consistency_context import build_consistency_context

    _, data = reasoning_case
    data_copy = deepcopy(data)
    base_chunk = data_copy["payload"]["chunks"][0]
    data_copy["payload"]["chunks"].extend(
        [
            {
                **base_chunk,
                "doan_id": "CHUNK_PEN_1",
                "page_start": 5,
                "page_end": 5,
                "noi_dung": (
                    "Điều 12.1. Phạt vi phạm hợp đồng là 8% giá trị phần nghĩa vụ bị vi phạm."
                ),
            },
            {
                **base_chunk,
                "doan_id": "CHUNK_PEN_2",
                "page_start": 18,
                "page_end": 18,
                "noi_dung": (
                    "Điều 18.1. Bên đơn phương chấm dứt hợp đồng chịu phạt 30% giá trị hợp đồng."
                ),
            },
            {
                **base_chunk,
                "doan_id": "CHUNK_LAND_BODY",
                "page_start": 2,
                "page_end": 2,
                "noi_dung": (
                    "Thửa đất số: 11763, Tờ bản đồ số 2; diện tích thửa đất 3.823 m² tại Hà Nội."
                ),
            },
            {
                **base_chunk,
                "doan_id": "CHUNK_LAND_ANNEX",
                "page_start": 25,
                "page_end": 25,
                "noi_dung": (
                    "Số thửa đất: TEST-TD-051; Tờ bản đồ số: TEST-TB-12; "
                    "Diện tích thửa đất: 15100 m²."
                ),
            },
            {
                **base_chunk,
                "doan_id": "CHUNK_HANDOVER_DEEMED",
                "page_start": 9,
                "page_end": 9,
                "noi_dung": (
                    "Điều 8.4. Nếu quá 30 ngày Bên Mua không đến nhận thì mặc nhiên "
                    "coi như đã nhận bàn giao."
                ),
            },
        ]
    )
    request = ReasoningRequest.model_validate(data_copy)
    profile = ContractProfile(hop_dong_id=request.payload.hop_dong_id, profile=ProfileFields())
    selected = {"CHUNK_1": request.payload.chunks[0]}

    _, _, _, pen_signals, pen_extra = build_consistency_context(
        request,
        profile,
        selected,
        {"tieu_chi_id": "C_PEN", "noi_dung": "Mức phạt vi phạm và chế tài chấm dứt hợp đồng."},
    )
    assert [s["type"] for s in pen_signals] == ["PENALTY_RATE_CONFLICT"]
    assert set(pen_extra) == {"CHUNK_PEN_1", "CHUNK_PEN_2"}

    _, _, _, land_signals, land_extra = build_consistency_context(
        request,
        profile,
        selected,
        {
            "tieu_chi_id": "C_LAND",
            "noi_dung": "Thông tin thửa đất, tờ bản đồ và đặc điểm vị trí căn hộ.",
        },
    )
    assert [s["type"] for s in land_signals] == ["LAND_OR_AREA_CONFLICT"]
    assert {"CHUNK_LAND_BODY", "CHUNK_LAND_ANNEX"} <= set(land_extra)

    _, _, _, hand_signals, hand_extra = build_consistency_context(
        request,
        profile,
        selected,
        {
            "tieu_chi_id": "C_HAND",
            "noi_dung": "Điều kiện từ chối nhận bàn giao căn hộ khi không đủ hạ tầng.",
        },
    )
    assert [s["type"] for s in hand_signals] == ["HANDOVER_DEEMED_ACCEPTANCE_SIGNAL"]
    assert hand_extra == ["CHUNK_HANDOVER_DEEMED"]


def test_consistency_context_does_not_flag_normal_single_penalty_and_land(reasoning_case):
    from copy import deepcopy

    from legal_checker.modules.compliance.consistency_context import _cross_clause_signals

    _, data = reasoning_case
    data_copy = deepcopy(data)
    base_chunk = data_copy["payload"]["chunks"][0]
    data_copy["payload"]["chunks"].extend(
        [
            {
                **base_chunk,
                "doan_id": "CHUNK_OK_1",
                "noi_dung": (
                    "Điều 12.1. Phạt vi phạm hợp đồng là 8%.\n"
                    "Lãi chậm trả là 0,05%/ngày và diện tích chênh lệch cho phép 2%."
                ),
            },
            {
                **base_chunk,
                "doan_id": "CHUNK_OK_2",
                "noi_dung": (
                    "Điều 18.1. Trường hợp chậm thanh toán chịu phạt vi phạm tối đa 8%.\n"
                    "Thửa đất số 11763 thuộc quyền sử dụng hợp pháp; "
                    "diện tích đất xây dựng 2.100 m²."
                ),
            },
            {
                **base_chunk,
                "doan_id": "CHUNK_OK_3",
                "noi_dung": ("Phụ lục 01: Số thửa đất: 11763; Diện tích thửa đất: 10000 m²."),
            },
        ]
    )
    req = ReasoningRequest.model_validate(data_copy)
    signals, _ = _cross_clause_signals(req.payload.chunks, {})
    types = {s["type"] for s in signals}
    assert "PENALTY_RATE_CONFLICT" not in types
    assert "LAND_OR_AREA_CONFLICT" not in types
    assert "HANDOVER_DEEMED_ACCEPTANCE_SIGNAL" not in types


def test_consistency_context_attaches_precedence_rule_only_when_conflict_active(reasoning_case):
    from copy import deepcopy

    from legal_checker.modules.compliance.consistency_context import build_consistency_context

    _, data = reasoning_case
    data_copy = deepcopy(data)
    base_chunk = data_copy["payload"]["chunks"][0]
    data_copy["payload"]["chunks"].extend(
        [
            {
                **base_chunk,
                "doan_id": "CHUNK_PEN_1",
                "noi_dung": "Điều 12.1. Phạt vi phạm hợp đồng áp dụng mức 8%.",
            },
            {
                **base_chunk,
                "doan_id": "CHUNK_PEN_2",
                "noi_dung": "Phụ lục 02: Trường hợp chấm dứt chịu phạt vi phạm 15%.",
            },
            {
                **base_chunk,
                "doan_id": "CHUNK_PREC",
                "noi_dung": (
                    "Điều 19.3. Trường hợp có sự mâu thuẫn giữa Thân hợp đồng và Phụ lục "
                    "thì Phụ lục được ưu tiên áp dụng."
                ),
            },
        ]
    )
    req = ReasoningRequest.model_validate(data_copy)
    selected = {req.payload.chunks[0].doan_id: req.payload.chunks[0]}

    # Active penalty conflict -> attaches both PENALTY_RATE_CONFLICT and DOCUMENT_PRECEDENCE_RULE
    _, _, _, pen_signals, pen_extra = build_consistency_context(
        req,
        None,
        selected,
        {"tieu_chi_id": "TC_PEN", "noi_dung": "Mức phạt vi phạm hợp đồng không quá 8%."},
    )
    sig_types = [s["type"] for s in pen_signals]
    assert "PENALTY_RATE_CONFLICT" in sig_types
    assert "DOCUMENT_PRECEDENCE_RULE" in sig_types
    prec = next(s for s in pen_signals if s["type"] == "DOCUMENT_PRECEDENCE_RULE")
    assert prec["precedence_winner"] == "ANNEX_OR_SPECIFIC"
    assert "CHUNK_PREC" in pen_extra

    # Clean criterion without conflict -> DOCUMENT_PRECEDENCE_RULE stays silent
    _, _, _, clean_signals, _ = build_consistency_context(
        req,
        None,
        selected,
        {"tieu_chi_id": "TC_WARR", "noi_dung": "Thời hạn bảo hành nhà chung cư 60 tháng."},
    )
    assert clean_signals == []


def test_adverse_evidence_receives_consistency_signals_and_fact_sheet(reasoning_case):
    import json

    from legal_checker.modules.compliance.adverse_evidence import PROMPT, check_adverse_evidence
    from legal_checker.shared.contracts.document_intelligence import Evidence
    from legal_checker.shared.contracts.reasoning import Observation
    from legal_checker.shared.llm.types import LlmResponse

    _, data = reasoning_case
    req = ReasoningRequest.model_validate(data)
    ctx = Context(**{k: getattr(req, k) for k in Context.model_fields})
    chunk = req.payload.chunks[0]
    obs = Observation(
        tieu_chi_id="CRITERION_1",
        proposed_finding="VIOLATED",
        giai_thich="Thu 100% trước GCN trái luật.",
        evidence=[
            Evidence(
                doan_id=chunk.doan_id,
                trich_dan=chunk.noi_dung,
                ky_tu_bat_dau=0,
                ky_tu_ket_thuc=len(chunk.noi_dung),
            )
        ],
    )
    seen = {}

    class _CaptureClient:
        def complete(self, context, **kwargs):
            seen["payload"] = kwargs["payload"]
            seen["prompt_version"] = kwargs["prompt_version"]
            return LlmResponse(
                json.dumps(
                    {
                        "explanation": "Xác nhận vi phạm liên điều khoản.",
                        "supporting_quote_ids": ["E1"],
                        "verdict": "SUPPORTED",
                    }
                ),
                "test-model",
                "req_1",
                10,
                10,
            )

    pkg = {
        "criterion": {"tieu_chi_id": "CRITERION_1", "noi_dung": "Không thu quá 95% trước GCN."},
        "decision_rules": {"VIOLATED": {"predicate": "Thu quá 95% trước GCN"}},
        "cross_clause_consistency_signals": [
            {"type": "PRE_GCN_FULL_PAYMENT_CONDITION", "detail": "Đóng 100% trước GCN"}
        ],
        "document_fact_sheet": {"maintenance_ratio": "0.02"},
        "document_risk_signals": [
            {"topic": "PAYMENT_AND_PRICE", "risk_kind": "PROHIBITED_OR_UNFAIR"}
        ],
    }
    res = check_adverse_evidence(
        _CaptureClient(), ctx, obs, pkg, selected_chunks={chunk.doan_id: chunk}
    )
    assert res["verdict"] == "SUPPORTED"
    assert seen["prompt_version"] == PROMPT
    assert (
        seen["payload"]["cross_clause_consistency_signals"]
        == pkg["cross_clause_consistency_signals"]
    )
    assert seen["payload"]["document_fact_sheet"] == pkg["document_fact_sheet"]
    assert seen["payload"]["document_risk_signals"] == pkg["document_risk_signals"]


def test_fdr_global_prompt_has_no_hardcoded_criterion_ids_and_notes_exist():
    import re

    from legal_checker.modules.compliance.conditional_review import condition_review_notes
    from legal_checker.modules.compliance.document_review import INSTRUCTIONS

    assert not re.search(r"\bTC_PV_[A-Z0-9_]+\b", INSTRUCTIONS)
    for cid in ("TC_PV_DS418_01", "TC_PV_DS418_02", "TC_PV_DS435_02", "TC_PV_DS442_02"):
        assert condition_review_notes(cid)
