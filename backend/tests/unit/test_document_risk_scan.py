"""Unit tests for DocumentRiskScanner and universal topic matching."""

from __future__ import annotations

import json
from datetime import date
from types import SimpleNamespace

from legal_checker.modules.compliance.document_risk_scan import (
    DocumentRiskScanner,
    infer_criterion_topics,
)
from legal_checker.modules.compliance.llm_observations import LLMObservationProvider
from legal_checker.shared.contracts.common import Context
from legal_checker.shared.contracts.document_intelligence import (
    Chunk,
    ContractProfile,
    DocumentReadCoverage,
    ProfileFields,
)
from legal_checker.shared.contracts.reasoning import ReasoningRequest
from legal_checker.shared.contracts.retrieval import RetrievalEvidence
from legal_checker.shared.contracts.temporal import ApplicableRequirement
from legal_checker.shared.llm.types import LlmClientError, LlmResponse

SNAPSHOT = "a" * 64
SRC_SHA = "b" * 64


def _ctx() -> Context:
    return Context(
        contract_version="1.0",
        ca_id="CA_RS",
        phien_ban_id="DEP_1",
        rule_version="R1",
        legal_knowledge_version="V1",
        knowledge_snapshot_sha256=SNAPSHOT,
        run_id="RUN_RS",
        trace_id="TRACE_RS",
    )


def _profile() -> ContractProfile:
    return ContractProfile(
        hop_dong_id="HD_RS",
        profile=ProfileFields(),
        subjects=[],
        time_markers=[],
        facts=[],
        evidence=[],
    )


def _chunks() -> list[Chunk]:
    return [
        Chunk(
            doan_id="D_OK",
            hop_dong_id="HD_RS",
            page_start=1,
            page_end=1,
            noi_dung="Điều 1. Giải thích từ ngữ hợp đồng.",
        ),
        Chunk(
            doan_id="D_TRAP",
            hop_dong_id="HD_RS",
            page_start=8,
            page_end=8,
            noi_dung="Điều 9.8 Bên Bán được miễn trừ trách nhiệm bảo hành đối với bên thứ ba.",
        ),
    ]


def _coverage() -> DocumentReadCoverage:
    return DocumentReadCoverage(
        hop_dong_id="HD_RS",
        source_sha256=SRC_SHA,
        page_count=8,
        extraction_version="RULES_V1",
    )


def test_scanner_indexes_clauses_and_matches_topics_without_hardcoded_ids():
    class FakeClient:
        def complete(
            self, context, *, instructions, payload, schema, prompt_version, schema_version
        ):
            return LlmResponse(
                json.dumps(
                    {
                        "reviewed_chunks": [c["chunk_alias"] for c in payload["chunks"]],
                        "flagged_clauses": [
                            {
                                "chunk_alias": "D2",
                                "summary": "Miễn trừ trách nhiệm bảo hành với bên thứ ba.",
                                "topic": "WARRANTY_AND_QUALITY",
                                "risk_kind": "EXEMPTION_OR_LIMITATION",
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                "FAKE_MODEL",
                "req_1",
                10,
                10,
            )

    scanner = DocumentRiskScanner(FakeClient())
    risk_map = scanner.scan(_ctx(), _profile(), _chunks(), _coverage())
    assert risk_map is not None
    assert risk_map.diagnostic["code"] == "DOCUMENT_RISK_SCAN_COMPLETED"
    assert len(risk_map.flagged) == 1
    assert risk_map.flagged[0].doan_id == "D_TRAP"

    knowledge = SimpleNamespace(
        versions={"PV_BH": {"requirement_id": "REQ_BH"}, "PV_TAX": {"requirement_id": "REQ_TAX"}},
        tables={
            "yeu_cau_phap_ly": [
                {"requirement_id": "REQ_BH", "ten_nhom_yeu_cau": "Bảo hành nhà ở"},
                {"requirement_id": "REQ_TAX", "ten_nhom_yeu_cau": "Thuế và phí"},
            ]
        },
        criteria_for=lambda v: (
            [
                {
                    "tieu_chi_id": "TC_BH",
                    "requirement_version_id": "PV_BH",
                    "noi_dung": "Bảo hành tối thiểu 60 tháng đối với kết cấu chính.",
                }
            ]
            if v == "PV_BH"
            else [
                {
                    "tieu_chi_id": "TC_TAX",
                    "requirement_version_id": "PV_TAX",
                    "noi_dung": "Nghĩa vụ nộp lệ phí trước bạ theo pháp luật.",
                }
            ]
        ),
    )
    reqs = [
        SimpleNamespace(
            yeu_cau_ca_id="YC_BH", version_status="RESOLVED", requirement_version_id="PV_BH"
        ),
        SimpleNamespace(
            yeu_cau_ca_id="YC_TAX", version_status="RESOLVED", requirement_version_id="PV_TAX"
        ),
    ]
    cands, sigs = risk_map.match_criteria(reqs, knowledge)
    assert cands == {("YC_BH", "TC_BH"): ["D_TRAP"]}
    assert "TC_BH" in sigs
    assert sigs["TC_BH"][0]["risk_kind"] == "EXEMPTION_OR_LIMITATION"
    assert "TC_TAX" not in sigs
    assert "LIABILITY_AND_EXEMPTION" in infer_criterion_topics(
        {"noi_dung": "Không được miễn trừ trách nhiệm."}
    )


def test_scanner_recovers_on_malformed_or_failed_llm_call():
    class FlakyClient:
        def __init__(self):
            self.n = 0

        def complete(self, *args, **kwargs):
            self.n += 1
            if self.n == 1:
                raise LlmClientError("PROVIDER_ERROR")
            return LlmResponse("not json", "FAKE", "req", 1, 1)

    scanner = DocumentRiskScanner(FlakyClient())
    risk_map = scanner.scan(_ctx(), _profile(), _chunks(), _coverage())
    assert risk_map is not None
    assert risk_map.flagged == []


def test_document_risk_signals_injected_into_semantic_payload_and_protected():
    ctx = _ctx()
    req = ApplicableRequirement(
        yeu_cau_ca_id="YC_1",
        ca_id="CA_RS",
        requirement_id="REQ_1",
        requirement_version_id="PV_1",
        version_status="RESOLVED",
        scope_status="MATCH",
        applicability_status="CONFIRMED",
        moc_ap_dung=date(2024, 1, 1),
        phien_ban_id="DEP_1",
    )
    chunks = _chunks()
    retrieval = [
        RetrievalEvidence(
            truy_xuat_id="TR_1",
            yeu_cau_ca_id="YC_1",
            tieu_chi_id="TC_1",
            doan_id="D_OK",
            giai_doan="FINAL",
            scores={"bm25": 1.0},
            thu_hang=1,
            duoc_chon=True,
            query_text="q",
            retrieval_version="BM25",
            index_version="V1",
            lan_chay_id="RUN_RS",
        ),
        RetrievalEvidence(
            truy_xuat_id="TR_2",
            yeu_cau_ca_id="YC_1",
            tieu_chi_id="TC_1",
            doan_id="D_TRAP",
            giai_doan="FINAL",
            scores={"document_risk_scan": 1.0},
            thu_hang=2,
            duoc_chon=True,
            query_text="q",
            retrieval_version="DOCUMENT_RISK_SCAN_V1",
            index_version="V1",
            lan_chay_id="RUN_RS",
        ),
    ]
    cond_tpl = {
        "enabled": True,
        "gate": {
            "scope_confirmed": True,
            "source_available": True,
            "version_resolved": True,
            "evidence_validated": True,
            "exceptions_resolved": True,
            "no_unresolved_conflict": True,
        },
        "predicate": "Rule predicate.",
        "numeric_rule": None,
        "scope_of_facts": "CURRENT_CRITERION",
        "criterion_target_only": True,
    }
    rules_rows = [
        {
            "quy_tac_id": f"RULE_TC1_{f}",
            "tieu_chi_id": "TC_1",
            "finding": f,
            "dieu_kien_json": dict(cond_tpl),
            "human_verified": True,
            "trang_thai": "HUMAN_VERIFIED",
            "rule_version": "R1",
        }
        for f in ("SATISFIED", "VIOLATED", "MISSING", "UNKNOWN")
    ]
    knowledge = SimpleNamespace(
        sha256=SNAPSHOT,
        versions={
            "PV_1": {
                "requirement_version_id": "PV_1",
                "requirement_id": "REQ_1",
                "hieu_luc_tu": "2020-01-01",
                "hieu_luc_den": None,
                "source_van_ban_id": "DOC_1",
                "dieu_khoan_id": "ART_1",
                "noi_dung": "Bảo hành",
                "ten_yeu_cau": "Bảo hành",
                "trang_thai_ra_soat": "HUMAN_VERIFIED",
            }
        },
        criteria={
            "TC_1": {
                "tieu_chi_id": "TC_1",
                "requirement_version_id": "PV_1",
                "noi_dung": "Không miễn trừ bảo hành.",
                "loai_kiem_tra": "PROHIBITED_CLAUSE",
                "bat_buoc": True,
                "human_verified": True,
                "trang_thai": "HUMAN_VERIFIED",
                "trang_thai_nguon": "VERIFIED",
                "source_dieu_khoan_id": "ART_1",
            }
        },
        articles={
            "ART_1": {
                "dieu_khoan_id": "ART_1",
                "van_ban_id": "DOC_1",
                "so_hieu": "85",
                "noi_dung": "Luật",
            }
        },
        documents={"DOC_1": {"van_ban_id": "DOC_1", "so_hieu": "65/2014", "ten_van_ban": "LNO"}},
        tables={"quy_tac_quyet_dinh": rules_rows, "ngoai_le_ap_dung": []},
        criteria_for=lambda v: [knowledge.criteria["TC_1"]],
        rules_for=lambda cid: rules_rows,
        decision=lambda cid, f: next(r for r in rules_rows if r["finding"] == f),
    )
    seen_payloads = []

    class CaptureClient:
        def complete(
            self, context, *, instructions, payload, schema, prompt_version, schema_version
        ):
            seen_payloads.append(payload)
            return LlmResponse(
                json.dumps(
                    {
                        "tieu_chi_id": "TC_1",
                        "giai_thich": "Điều khoản miễn trừ bảo hành với bên thứ ba là vi phạm.",
                        "checked_conditions": ["Đã kiểm tra Điều 9.8."],
                        "missing_conditions": [],
                        "proposed_finding": "VIOLATED",
                        "verification_requirements": [],
                        "evidence": [
                            {
                                "doan_id": "D_TRAP",
                                "trich_dan": "",
                                "ky_tu_bat_dau": None,
                                "quote_id": "Q2",
                            }
                        ],
                        "external_evidence_ids": [],
                        "candidate_facts": [],
                    },
                    ensure_ascii=False,
                ),
                "FAKE",
                "req_s",
                10,
                10,
            )

    provider = LLMObservationProvider(
        CaptureClient(),
        verify_adverse_evidence=False,
        document_risk_signals={
            "TC_1": [
                {
                    "topic": "WARRANTY_AND_QUALITY",
                    "risk_kind": "EXEMPTION_OR_LIMITATION",
                    "doan_id": "D_TRAP",
                    "page_start": 8,
                    "summary": "Miễn trừ bảo hành bên thứ ba.",
                }
            ]
        },
    )
    req_obj = ReasoningRequest(
        **ctx.model_dump(),
        payload={
            "hop_dong_id": "HD_RS",
            "requirements": [req],
            "retrieval": retrieval,
            "chunks": chunks,
        },
    )
    batch = provider.analyze(req_obj, knowledge, profile=_profile())
    assert batch.analyses[0].error_code is None
    assert len(seen_payloads) == 1
    assert "document_risk_signals" in seen_payloads[0]
    assert seen_payloads[0]["document_risk_signals"][0]["doan_id"] == "D_TRAP"


def test_risk_routing_blocks_other_risk_broadcast_and_disjoint_subtopics():
    calls = 0

    class CountingClient:
        def complete(self, *args, **kwargs):
            nonlocal calls
            calls += 1
            payload = kwargs["payload"]
            return LlmResponse(
                json.dumps(
                    {
                        "reviewed_chunks": [c["chunk_alias"] for c in payload["chunks"]],
                        "flagged_clauses": [
                            {
                                "chunk_alias": "D1",
                                "summary": (
                                    "Yêu cầu nộp kinh phí bảo trì 2% vào tài khoản thường "
                                    "của bên bán."
                                ),
                                "topic": "PAYMENT_AND_PRICE",
                                "risk_kind": "PROHIBITED_OR_UNFAIR",
                            },
                            {
                                "chunk_alias": "D2",
                                "summary": (
                                    "Quy định riêng về lưu trữ bản chính hồ sơ thiết kế nội thất."
                                ),
                                "topic": "OTHER_RISK",
                                "risk_kind": "INCOMPLETE_OR_BLANK",
                            },
                        ],
                    },
                    ensure_ascii=False,
                ),
                "REAL_VLLM_MODEL",
                "req_cache",
                10,
                10,
            )

    scanner = DocumentRiskScanner(CountingClient())
    first_map = scanner.scan(_ctx(), _profile(), _chunks(), _coverage())
    assert first_map is not None
    assert calls == 1

    # Each scan reads the contract again: a stored answer would hide how much the model varies.
    scanner_cached = DocumentRiskScanner(CountingClient())
    second_map = scanner_cached.scan(_ctx(), _profile(), _chunks(), _coverage())
    assert second_map is not None
    assert calls == 2
    assert second_map.calls == 1

    knowledge = SimpleNamespace(
        versions={"PV_FIN": {"requirement_id": "REQ_FIN"}},
        tables={
            "yeu_cau_phap_ly": [
                {"requirement_id": "REQ_FIN", "ten_nhom_yeu_cau": "Thanh toán và kinh phí"}
            ],
            "quy_tac_quyet_dinh": [],
        },
        criteria_for=lambda _: [
            {
                "tieu_chi_id": "TC_BAO_TRI",
                "requirement_version_id": "PV_FIN",
                "noi_dung": "Việc thu và quản lý kinh phí bảo trì phần sở hữu chung 2%.",
                "loai_kiem_tra": "DOI_CHIEU_CO_DIEU_KIEN",
            },
            {
                "tieu_chi_id": "TC_DAT_COC",
                "requirement_version_id": "PV_FIN",
                "noi_dung": "Tiền đặt cọc không vượt quá 5% giá bán căn hộ.",
                "loai_kiem_tra": "DOI_CHIEU_CO_DIEU_KIEN",
            },
            {
                "tieu_chi_id": "TC_NOI_THAT",
                "requirement_version_id": "PV_FIN",
                "noi_dung": "Quy định bàn giao hồ sơ thiết kế nội thất căn hộ.",
                "loai_kiem_tra": "NOI_DUNG_BAT_BUOC",
            },
        ],
    )
    reqs = [
        SimpleNamespace(
            yeu_cau_ca_id="YC_FIN", version_status="RESOLVED", requirement_version_id="PV_FIN"
        )
    ]
    cands, sigs = second_map.match_criteria(reqs, knowledge, chunks=_chunks())
    # Maintenance-fee risk matches TC_BAO_TRI, NOT deposit criterion TC_DAT_COC
    assert "TC_BAO_TRI" in sigs
    assert sigs["TC_BAO_TRI"][0]["doan_id"] == "D_OK"
    assert "TC_DAT_COC" not in sigs
    assert ("YC_FIN", "TC_DAT_COC") not in cands
    # OTHER_RISK only matches TC_NOI_THAT where compound bigram overlaps ("ho_so", "thiet_ke")
    assert "TC_NOI_THAT" in sigs
    assert any(s["topic"] == "OTHER_RISK" for s in sigs["TC_NOI_THAT"])
    assert all(s["topic"] != "OTHER_RISK" for s in sigs["TC_BAO_TRI"])


def test_parallel_scan_gives_the_sequential_result():
    import threading
    import time

    class SlowFirstClient:
        """Answers the first part last, and needs a second try for one part."""

        def __init__(self):
            self.lock, self.running, self.most, self.failed = threading.Lock(), 0, 0, False

        def complete(self, context, *, payload, **kwargs):
            with self.lock:
                self.running += 1
                self.most = max(self.most, self.running)
                fail = payload["batch_id"] == "R2" and not self.failed
                self.failed = self.failed or fail
            time.sleep(0.2 if payload["batch_id"] == "R1" else 0.05)
            with self.lock:
                self.running -= 1
            if fail:
                raise LlmClientError("TIMEOUT")
            answer = {
                "reviewed_chunks": [c["chunk_alias"] for c in payload["chunks"]],
                "flagged_clauses": [
                    {
                        "chunk_alias": "D1",
                        "summary": payload["chunks"][0]["text"][:20],
                        "topic": "WARRANTY_AND_QUALITY",
                        "risk_kind": "EXEMPTION_OR_LIMITATION",
                    }
                ],
            }
            return LlmResponse(json.dumps(answer), "FAKE_MODEL", "req", 10, 10)

    chunks = [
        Chunk(
            doan_id=f"D_{i}",
            hop_dong_id="HD_RS",
            page_start=i,
            page_end=i,
            noi_dung=f"Điều {i}. " + "nội dung " * 400,
        )
        for i in range(1, 6)
    ]

    def scan(parallel, **kwargs):
        client = SlowFirstClient()
        scanner = DocumentRiskScanner(
            client,
            max_batch_chars=4000,
            max_parallel_calls=parallel,
            **kwargs,
        )
        return client, scanner.scan(_ctx(), _profile(), chunks, _coverage())

    (one, expected), (many, got) = scan(1), scan(4)
    assert (one.most, many.most) == (1, 4)
    assert len(expected.flagged) == 5
    assert (got.flagged, got.calls, got.diagnostic) == (
        expected.flagged,
        expected.calls,
        expected.diagnostic,
    )
    # A short budget still bounds how many parts are sent.
    assert len(scan(4, max_calls=2)[1].flagged) == 2


class _Reads:
    """One prepared answer per read of the single part."""

    def __init__(self, *answers):
        self.answers, self.calls = list(answers), 0

    def complete(self, context, *, payload, **_):
        flagged = self.answers[self.calls]
        self.calls += 1
        body = {
            "reviewed_chunks": [c["chunk_alias"] for c in payload["chunks"]],
            "flagged_clauses": [
                {"chunk_alias": alias, "summary": "Rủi ro.", "topic": topic, "risk_kind": kind}
                for alias, topic, kind in flagged
            ],
        }
        return LlmResponse(json.dumps(body, ensure_ascii=False), "FAKE_MODEL", "req", 1, 1)


def test_only_clauses_most_reads_flag_are_kept():
    warranty = ("D2", "WARRANTY_AND_QUALITY", "EXEMPTION_OR_LIMITATION")
    other_label = ("D2", "LIABILITY_AND_EXEMPTION", "EXEMPTION_OR_LIMITATION")
    chance = ("D1", "OTHER_RISK", "INCOMPLETE_OR_BLANK")
    client = _Reads([warranty, chance], [warranty], [other_label])
    risk_map = DocumentRiskScanner(client, reads=3).scan(_ctx(), _profile(), _chunks(), _coverage())
    assert client.calls == risk_map.calls == 3
    assert [(f.doan_id, f.topic) for f in risk_map.flagged] == [("D_TRAP", "WARRANTY_AND_QUALITY")]


def test_a_clause_stays_when_reads_agree_on_it_but_not_on_its_label():
    labels = ["WARRANTY_AND_QUALITY", "LIABILITY_AND_EXEMPTION", "OTHER_RISK"]
    client = _Reads(*([("D2", topic, "PROHIBITED_OR_UNFAIR")] for topic in labels))
    risk_map = DocumentRiskScanner(client, reads=3).scan(_ctx(), _profile(), _chunks(), _coverage())
    assert [f.doan_id for f in risk_map.flagged] == ["D_TRAP"]


def test_a_short_budget_reads_each_part_once():
    client = _Reads([], [], [])
    DocumentRiskScanner(client, reads=3, max_calls=2).scan(
        _ctx(), _profile(), _chunks(), _coverage()
    )
    assert client.calls == 1
