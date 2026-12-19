"""Compose real modules for one pinned run; QA DI requires an explicit dev mode.

modules reads upload/cache/HTTP bytes and persists extraction before consumers.
modules_di_reference may use frozen DI when bytes are not local, with a distinct label.
C07 verification and external source registration are separately injected trust boundaries.
"""

import os
from collections.abc import Callable
from functools import partial
from pathlib import Path
from types import SimpleNamespace

from legal_checker.modules.applicable_law.declared_facts import DeclaredFactsScopeResolver
from legal_checker.modules.applicable_law.scope_resolver import CatalogScopeResolver
from legal_checker.modules.applicable_law.temporal_resolver import CatalogTemporalResolver
from legal_checker.modules.assessments.cases import CaseRepository
from legal_checker.modules.assessments.runs import RunRepository
from legal_checker.modules.citation_validation.service import CatalogCitationValidator
from legal_checker.modules.compliance import state_form
from legal_checker.modules.compliance.content_verifier import admit_content, content_candidates
from legal_checker.modules.compliance.document_review import FullDocumentReviewer
from legal_checker.modules.compliance.llm_observations import LLMObservationProvider
from legal_checker.modules.compliance.review_admission import admit_document_decisions
from legal_checker.modules.compliance.verification import (
    CriterionVerificationProvider,
    EvidenceRegistryProvider,
)
from legal_checker.modules.documents.ocr import OcrEngine, OcrFailedError
from legal_checker.modules.documents.parser import PdfTextReader, UnsupportedDocumentError
from legal_checker.modules.documents.repository import DocumentRepository
from legal_checker.modules.documents.semantic_extractor import SemanticDocumentExtractor
from legal_checker.modules.documents.service import PdfDocumentIntelligence, SourceMismatchError
from legal_checker.modules.legal_knowledge.repository import Knowledge
from legal_checker.modules.recommendations.personalization.contracts import (
    RecommendationPersonalizer,
)
from legal_checker.modules.retrieval.coverage import add_review_candidates
from legal_checker.modules.retrieval.embedding import release_models, unload_ollama_models
from legal_checker.modules.retrieval.repository import RetrievalDatasetRepository
from legal_checker.modules.retrieval.service import (
    LexicalRetrievalService,
    semantic_retrieval_service,
)
from legal_checker.shared.contracts.assessment import AssessmentCase, SourceDocument
from legal_checker.shared.contracts.common import Context
from legal_checker.shared.contracts.document_intelligence import (
    DocumentIntelligenceResult,
    DocumentReadCoverage,
)
from legal_checker.shared.contracts.reasoning import (
    ExternalEvidenceRegistration,
    Observation,
    ReasoningRequest,
)
from legal_checker.shared.llm import orchestration
from legal_checker.shared.llm.types import LlmClientError
from legal_checker.shared.storage.http import SourceIntegrityError, SourceStorageError
from legal_checker.shared.storage.source import SourceStorage
from legal_checker.shared.storage.uploads import UPLOAD_SCHEME
from legal_checker.workflows.assessment_workflow import DraftModules

MODULE_SOURCE = "MODULES"
REFERENCE_DI_SOURCE = "MODULES_DI_REFERENCE"


def select_fdr_absent_fallbacks(
    document_observations,
    selected_cids: set[str],
    fdr_decisions: dict[str, dict] | None,
    knowledge,
    *,
    client_configured: bool,
    escalation_configured: bool = False,
    risk_signal_cids: set[str] | None = None,
    consistency_signal_cids: set[str] | None = None,
) -> tuple[dict[str, Observation], dict[str, Observation]]:
    """Defer FDR ABSENT observations with C06 witnesses or risk/consistency signals to C07."""
    fdr_absent_predicates = {
        cid
        for cid, dec in (fdr_decisions or {}).items()
        if dec.get("review_target") == "LEGAL_PREDICATE" and dec.get("assessment") == "ABSENT"
    }
    signal_cids = (risk_signal_cids or set()) | (consistency_signal_cids or set())
    defer_cids = selected_cids | signal_cids
    prohibited_fallbacks = {}
    if client_configured or escalation_configured:
        prohibited_fallbacks = {
            o.tieu_chi_id: o
            for o in document_observations
            if o.proposed_finding == "SATISFIED"
            and o.tieu_chi_id in defer_cids
            and knowledge.criteria[o.tieu_chi_id].get("loai_kiem_tra") == "PROHIBITED_CLAUSE"
        }
    mandatory_fallbacks = {}
    if client_configured or escalation_configured:
        mandatory_cids = defer_cids if client_configured else signal_cids
        mandatory_fallbacks = {
            o.tieu_chi_id: o
            for o in document_observations
            if o.tieu_chi_id in mandatory_cids
            and o.tieu_chi_id in fdr_absent_predicates
            and o.prompt_version != "VISUAL_SOURCE_INSPECTION_20261108"
            and knowledge.criteria[o.tieu_chi_id].get("loai_kiem_tra") != "PROHIBITED_CLAUSE"
        }
    return prohibited_fallbacks, mandatory_fallbacks


def strip_deferred_external_excerpts(verifications, deferred_criterion_ids: set[str]):
    """Strip FDR ABSENT excerpts from criteria deferred to semantic review while keeping gates."""
    return [
        v.model_copy(update={"external_excerpts": []})
        if v.tieu_chi_id in deferred_criterion_ids
        else v
        for v in verifications
    ]


# The second read quoted contract text for the criterion and only the answer was refused: a
# blank field in the quote, or a breach the quote does not prove. The content is not absent.
CONTENT_WAS_FOUND = frozenset(
    {"TEMPLATE_PLACEHOLDER", "ADVERSE_EVIDENCE_NOT_SUPPORTED", "STATE_FORM_WORDING"}
)


def resolve_fdr_fallback_observation(
    obs: Observation,
    *,
    row_err: str | None,
    prohibited_fallbacks: dict[str, Observation],
    mandatory_fallbacks: dict[str, Observation],
    risk_signal_cids: set[str] | None = None,
    consistency_signal_cids: set[str] | None = None,
) -> Observation:
    """Keep grounded semantic findings on deferred FDR criteria; fall back to FDR otherwise.

    These criteria were deferred because the contract has a passage to read again. When that
    second read did not happen or gave no usable answer (quota, call limit, time-out, quote
    that is not in the contract), "absent" was never confirmed, so the criterion stays open.
    """
    deferred = obs.tieu_chi_id in prohibited_fallbacks or obs.tieu_chi_id in mandatory_fallbacks
    if deferred and row_err is not None and row_err not in CONTENT_WAS_FOUND:
        return obs
    has_adverse_signal = obs.tieu_chi_id in (
        (risk_signal_cids or set()) | (consistency_signal_cids or set())
    )
    if obs.tieu_chi_id in prohibited_fallbacks:
        if row_err is None and obs.proposed_finding in {"VIOLATED", "UNKNOWN"}:
            return obs
        if row_err == "ADVERSE_EVIDENCE_NOT_SUPPORTED" and has_adverse_signal:
            return obs
        return _explained_by(prohibited_fallbacks[obs.tieu_chi_id], obs, row_err)
    if obs.tieu_chi_id in mandatory_fallbacks:
        if row_err in CONTENT_WAS_FOUND:
            return obs
        if row_err is None and (
            obs.proposed_finding in {"SATISFIED", "VIOLATED"}
            or (obs.proposed_finding == "UNKNOWN" and bool(obs.evidence))
        ):
            return obs
        return _explained_by(mandatory_fallbacks[obs.tieu_chi_id], obs, row_err)
    return obs


def _explained_by(fallback: Observation, obs: Observation, row_err: str | None) -> Observation:
    """The full reading decides; when the second read agrees, its one explanation is shown.

    The full reading leaves one note per part of the contract ("this part says nothing about
    ..."), which repeats itself and reads as a contradiction next to a part that does mention it.
    """
    if row_err is None and obs.proposed_finding == fallback.proposed_finding:
        return fallback.model_copy(update={"giai_thich": obs.giai_thich})
    return fallback


def keep_form_content_open(
    observations: list[Observation], chunks, knowledge, signing_date
) -> tuple[list[Observation], list[str]]:
    """Turn "missing" into "no conclusion" when the contract has the clause in the form's words.

    Returns the observations and the criteria changed. Quoted text is never involved: a MISSING
    result has none, so it is the contract itself that is searched.
    """
    by_id = {c.doan_id: c for c in chunks}
    check = partial(
        state_form.form_wording, chunks=by_id, knowledge=knowledge, signing_date=signing_date
    )
    kept, changed = [], []
    for obs in observations:
        if obs.proposed_finding == "MISSING" and state_form.kept_content(
            knowledge.criteria[obs.tieu_chi_id].get("noi_dung") or "", by_id, check
        ):
            changed.append(obs.tieu_chi_id)
            obs = obs.model_copy(
                update={"proposed_finding": "UNKNOWN", "giai_thich": state_form.MISSING_MESSAGE}
            )
        kept.append(obs)
    return kept, changed


class DocumentIntelligenceUnavailable(LookupError):
    """No document-intelligence output for this case (no local bytes and no reference)."""

    reason = "DOCUMENT_INTELLIGENCE_UNAVAILABLE"


class DocumentReadError(ValueError):
    """Group A could not read this contract; `reason` names the cause for the run page."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


class IntegratedModulesSource:
    name = MODULE_SOURCE

    def __init__(
        self,
        database_url: str,
        cases: CaseRepository,
        *,
        storage: SourceStorage | None = None,
        document_semantic_extractor: SemanticDocumentExtractor | None = None,
        upload_dir: Path | None = None,
        source_cache_dir: Path | None = None,
        llm_client_factory: Callable[[], object] | None = None,
        escalation_llm_client_factory: Callable[[], object] | None = None,
        llm_max_calls: int = 0,
        llm_batch_size: int = 1,
        llm_max_context_chars: int = 80000,
        full_document_review: bool = False,
        allow_reference_documents: bool = False,
        verification_provider: CriterionVerificationProvider | None = None,
        external_registry_provider: EvidenceRegistryProvider | None = None,
        recommendation_personalizer: RecommendationPersonalizer | None = None,
        retrieval_mode: str = "lexical",
        retrieval_cache_dir: Path | None = None,
        retrieval_min_rerank_score: float = 0.25,
        ollama_base_url: str | None = None,
        llm_parallel: int = 1,
        llm_votes: int = 1,
        llm_hints: bool = False,
        ocr: OcrEngine | None = None,
    ):
        self.database_url = database_url
        self.cases = cases
        self.storage = storage
        self.document_semantic_extractor = document_semantic_extractor
        self.upload_dir = upload_dir
        self.source_cache_dir = source_cache_dir
        self.llm_client_factory = llm_client_factory
        self.escalation_llm_client_factory = escalation_llm_client_factory
        self.llm_max_calls = llm_max_calls
        self.llm_batch_size = llm_batch_size
        self.llm_max_context_chars = llm_max_context_chars
        self.full_document_review = full_document_review
        self.allow_reference_documents = allow_reference_documents
        self.verification_provider = verification_provider
        self.external_registry_provider = external_registry_provider
        self.recommendation_personalizer = recommendation_personalizer
        self.retrieval_mode = retrieval_mode
        self.retrieval_cache_dir = retrieval_cache_dir
        self.retrieval_min_rerank_score = retrieval_min_rerank_score
        self.ollama_base_url = ollama_base_url
        self.rerank_criterion_ids: set[str] | None = None
        self.llm_parallel = llm_parallel
        self.llm_votes = llm_votes
        self.llm_hints = llm_hints
        self.ocr = ocr

    def _build_retrieval_service(self, section_paths, fact_evidence):
        """Construct configured C06 retrieval service and release GPU weights when non-lexical."""
        mode = self.retrieval_mode
        if mode == "lexical":
            return LexicalRetrievalService(
                section_paths=section_paths,
                fact_evidence=fact_evidence,
                select_k=4,
                min_term_coverage=0.30,
                min_relative_score=0.55,
            )
        if mode not in {"hybrid", "bm25_rerank", "rerank"}:
            raise ValueError(f"Unknown RETRIEVAL_MODE={mode!r}")
        is_rerank = mode in {"bm25_rerank", "rerank"}
        service = semantic_retrieval_service(
            section_paths=section_paths,
            fact_evidence=fact_evidence,
            cache_dir=self.retrieval_cache_dir,
            dense=mode in {"hybrid", "rerank"},
            rerank=is_rerank,
            select_k=9 if is_rerank else 4,
            ensure_top_k=2 if is_rerank else 0,
            min_term_coverage=0.0,
            min_relative_score=0.55,
            min_rerank_score=self.retrieval_min_rerank_score,
            rerank_criterion_ids=self.rerank_criterion_ids,
        )

        def retrieve(ctx, requirements, chunks, knowledge):
            unload_ollama_models(self.ollama_base_url)
            try:
                return service.retrieve(ctx, requirements, chunks, knowledge)
            finally:
                if os.environ.get("LEGAL_CHECKER_KEEP_RETRIEVAL_MODELS") != "1":
                    release_models()

        return SimpleNamespace(retrieve=retrieve)

    def has_local_bytes(self, source: SourceDocument) -> bool:
        """The exact source is on this server, so reading it needs no network."""
        if self.storage is None:
            return False
        if source.object_uri and source.object_uri.startswith(UPLOAD_SCHEME):
            name = source.object_uri.removeprefix(UPLOAD_SCHEME)
            return self.upload_dir is not None and (self.upload_dir / name).is_file()
        cache = self.source_cache_dir
        return cache is not None and (cache / source.sha256).is_file()

    def label(self, case: AssessmentCase) -> str:
        """Which step 1–2 implementation this case's run will use (recorded on the run)."""
        return (
            REFERENCE_DI_SOURCE
            if self.allow_reference_documents and not self.has_local_bytes(case.source)
            else MODULE_SOURCE
        )

    def _extract(self, case: AssessmentCase, *, context: Context | None = None):
        if self.storage is None:
            raise DocumentReadError(
                "DOCUMENT_INTELLIGENCE_UNAVAILABLE", "Source storage is not configured"
            )
        try:
            extraction = PdfDocumentIntelligence(
                self.storage, PdfTextReader(self.ocr), semantic=self.document_semantic_extractor
            ).run(case, context=context)
        except OcrFailedError as error:
            raise DocumentReadError("OCR_FAILED", str(error)) from error
        except UnsupportedDocumentError as error:
            raise DocumentReadError("DOCUMENT_FORMAT_UNSUPPORTED", str(error)) from error
        except (SourceMismatchError, SourceIntegrityError) as error:
            raise DocumentReadError("SOURCE_INTEGRITY_FAILED", str(error)) from error
        except SourceStorageError as error:
            raise DocumentReadError("DOCUMENT_INTELLIGENCE_UNAVAILABLE", str(error)) from error
        # A scanned PDF has no text layer: without OCR nothing can be read, and assessing an
        # empty document would turn every requirement into a misleading "insufficient".
        if not extraction.result.chunks:
            pages = len(extraction.document.pages)
            unreadable = len(extraction.unreadable_pages)
            cause = (
                "OCR found no readable text either (blank or very low-quality scan)"
                if self.ocr is not None
                else "OCR is not configured (install Tesseract with Vietnamese data, see "
                "DOCUMENT_OCR in .env.example)"
            )
            raise DocumentReadError(
                "DOCUMENT_NOT_READABLE",
                f"No text could be read from {pages} page(s) ({unreadable} without a text "
                f"layer); {cause}",
            )
        # The rule catalogue only covers apartment sale contracts. A document whose type
        # cannot be recognised (a resolution, a notice, another kind of contract) would leave
        # every requirement's scope unknown and report all of them as "insufficient", which
        # reads like a finding about the contract. Say plainly that it is not handled.
        if extraction.result.contract_profile.profile.loai_hop_dong_id is None:
            raise DocumentReadError(
                "CONTRACT_TYPE_UNSUPPORTED",
                "The document is not recognised as an apartment sale contract (no "
                "'HỢP ĐỒNG MUA BÁN CĂN HỘ' title was found); only that contract type is "
                "assessed for now",
            )
        DocumentRepository(self.database_url).save(extraction)
        return extraction

    def _reference(self, case: AssessmentCase):
        # Development-only mode; a production modules run never imports QA loaders.
        from devtools.upstream_fixtures import load_document

        try:
            document = load_document(self.database_url, case.ca_id)
        except (LookupError, ValueError) as error:
            raise DocumentIntelligenceUnavailable(
                f"No document intelligence for {case.ca_id}: its source file is not on this "
                "server and the case has no dataset reference document"
            ) from error
        if document.contract_profile.hop_dong_id != case.hop_dong_id:
            raise DocumentIntelligenceUnavailable("Reference document belongs to another contract")
        return document

    def _document(self, case: AssessmentCase):
        if self.allow_reference_documents and not self.has_local_bytes(case.source):
            return self._reference(case)
        return self._extract(case).result

    def prepare(self, context: Context):
        row = self.cases.get(context.ca_id)
        if row is None:
            raise LookupError(f"Case {context.ca_id} not found")
        case = row.case
        verification_provider = self.verification_provider
        external_registry_provider = self.external_registry_provider
        if case.assessment_context.review_mode == "DRAFT_REVIEW":
            from legal_checker.modules.compliance.source_verifier import (
                SourceFactVerifier,
                SyntheticScenarioEvidence,
            )

            if verification_provider is None or isinstance(
                verification_provider, SyntheticScenarioEvidence
            ):
                verification_provider = SourceFactVerifier()
            if isinstance(external_registry_provider, SyntheticScenarioEvidence):
                external_registry_provider = None
        repository = RetrievalDatasetRepository(self.database_url)
        client = self.llm_client_factory() if self.llm_client_factory else None
        escalation_client = (
            self.escalation_llm_client_factory() if self.escalation_llm_client_factory else None
        )
        registry_candidates = (
            [
                ExternalEvidenceRegistration.model_validate(row.model_dump())
                for row in external_registry_provider.load(
                    context, case, Knowledge(self.database_url, context.knowledge_snapshot_sha256)
                )
            ]
            if external_registry_provider is not None
            else []
        )
        for row in registry_candidates:
            if row.hop_dong_id != case.hop_dong_id or any(
                getattr(row, key) != getattr(context, key)
                for key in Context.model_fields
                if key != "trace_id"
            ):
                raise ValueError("External evidence registry case/run/snapshot/contract mismatch")
        registry: list[ExternalEvidenceRegistration] = []
        active_chunks: set[str] = set()
        diagnostics: list[dict] = []
        read_coverage: DocumentReadCoverage | None = None

        def extract(item):
            nonlocal read_coverage
            cached_draft = (
                RunRepository(self.database_url).latest_completed_draft(item.ca_id)
                if self.database_url
                else None
            )
            if (
                cached_draft is not None
                and cached_draft.case.source.sha256 == item.source.sha256
                and cached_draft.chunks
            ):
                result = DocumentIntelligenceResult(
                    contract_profile=cached_draft.contract_profile,
                    chunks=cached_draft.chunks,
                    citations=cached_draft.extracted_citations,
                )
                read_coverage = DocumentReadCoverage(
                    hop_dong_id=item.hop_dong_id,
                    source_sha256=item.source.sha256,
                    extraction_version="REUSED_CACHED",
                    page_count=max((c.page_end for c in cached_draft.chunks), default=1),
                    unreadable_pages=[],
                )
                diagnostics.append(
                    {
                        "module": "C02",
                        "code": "REUSED_CACHED_CHUNKS",
                        "source_run_id": cached_draft.context.run_id,
                    }
                )
            elif self.allow_reference_documents and not self.has_local_bytes(item.source):
                result = self._reference(item)
                diagnostics.append({"module": "C02", "code": "REFERENCE_DOCUMENT_USED"})
            else:
                extraction = self._extract(item, context=context)
                diagnostics.extend({"module": "C02", **d} for d in extraction.semantic_diagnostics)
                result = extraction.result
                read_coverage = DocumentReadCoverage(
                    hop_dong_id=item.hop_dong_id,
                    source_sha256=item.source.sha256,
                    extraction_version=extraction.version,
                    page_count=len(extraction.document.pages),
                    unreadable_pages=extraction.unreadable_pages,
                )
                diagnostics.append(
                    {
                        "module": "C02",
                        "code": "DOCUMENT_EXTRACTION_PERSISTED",
                        "source_sha256": item.source.sha256,
                        "extraction_version": extraction.version,
                        "parser_version": extraction.parser_version,
                        "unreadable_pages": extraction.unreadable_pages,
                    }
                )
            active_chunks.update(chunk.doan_id for chunk in result.chunks)
            return result

        def section_paths(contract_id):
            return {
                key: value
                for key, value in repository.section_paths(contract_id).items()
                if key in active_chunks
            }

        def fact_evidence(contract_id):
            from legal_checker.modules.retrieval.fact_evidence import FactEvidence

            return [
                FactEvidence(
                    row.ten_truong, tuple(key for key in row.doan_ids if key in active_chunks)
                )
                for row in repository.fact_evidence(contract_id)
                if any(key in active_chunks for key in row.doan_ids)
            ]

        prepared = {}

        def refine(ctx, profile, requirements, retrieval, chunks, knowledge):
            owners = {
                (r.yeu_cau_ca_id, c["tieu_chi_id"])
                for r in requirements
                if r.requirement_version_id
                for c in knowledge.criteria_for(r.requirement_version_id)
            }
            registry[:] = [
                r for r in registry_candidates if (r.yeu_cau_ca_id, r.tieu_chi_id) in owners
            ]
            diagnostic = getattr(verification_provider, "diagnostic", None)
            if diagnostic:
                item = diagnostic(case.source.sha256, knowledge)
                if item:
                    diagnostics.append(item)
            verifications = []
            if verification_provider is not None:
                verifications = verification_provider.verify(
                    ctx,
                    profile,
                    requirements,
                    chunks,
                    knowledge,
                    coverage=read_coverage.model_copy(deep=True) if read_coverage else None,
                )
            else:
                diagnostics.append(
                    {"module": "C07", "code": "VERIFICATION_PROVIDER_NOT_CONFIGURED"}
                )
            prepared["verifications"] = verifications
            retrieval = add_review_candidates(
                ctx,
                requirements,
                chunks,
                retrieval,
                content_candidates(profile, requirements, chunks, knowledge),
                knowledge,
                review_sha256=read_coverage.source_sha256 if read_coverage else "REFERENCE",
                retrieval_version="VERIFIED_CONTENT_BINDING_V1",
                score_key="verified_content_binding",
            )
            content_request = ReasoningRequest(
                **ctx.model_dump(),
                payload={
                    "hop_dong_id": profile.hop_dong_id,
                    "requirements": requirements,
                    "retrieval": retrieval,
                    "chunks": chunks,
                    "external_evidence_registry": registry,
                },
            )
            prepared["content_observations"] = admit_content(
                content_request, profile, knowledge, verifications
            )
            completed_content = {o.tieu_chi_id for o in prepared["content_observations"]}
            if completed_content:
                diagnostics.append(
                    {
                        "module": "C07",
                        "code": "EXACT_CONTENT_VERIFIED",
                        "criterion_ids": sorted(completed_content),
                    }
                )
            is_local_ollama = (
                getattr(getattr(client, "settings", None), "provider", None) == "OLLAMA_LOCAL"
            )
            if self.full_document_review and client and self.source_cache_dir:
                fdr_batch_cap = 9600 if is_local_ollama else 14000
                reviewer = FullDocumentReviewer(
                    client,
                    self.source_cache_dir / "evidence",
                    max_batch_chars=min(fdr_batch_cap, max(4000, self.llm_max_context_chars)),
                    max_calls=self.llm_max_calls,
                    max_criteria_per_call=8,
                    prohibited_max_criteria=3 if is_local_ollama else 4,
                    max_parallel_calls=1 if is_local_ollama else max(1, self.llm_parallel),
                )
                try:
                    bundle = reviewer.review(
                        ctx,
                        profile,
                        requirements,
                        chunks,
                        knowledge,
                        verifications,
                        read_coverage,
                        skip_criterion_ids=completed_content,
                    )
                except LlmClientError as error:
                    # The step is named so the report can tell its reader the scan did not finish.
                    diagnostics.append(
                        {"module": "C07", "code": error.code, "step": "FULL_DOCUMENT_REVIEW"}
                    )
                    bundle = None
                prepared["review_cost"] = 0 if orchestration.workload_enabled() else reviewer.cost
                if bundle:
                    registry.extend(bundle.registrations)
                    updated = {v.tieu_chi_id: v for v in bundle.verifications}
                    prepared["verifications"] = [
                        updated.get(v.tieu_chi_id, v) for v in verifications
                    ]
                    prepared["review"] = bundle
                    diagnostics.append(bundle.diagnostic)
                    retrieval = add_review_candidates(
                        ctx,
                        requirements,
                        chunks,
                        retrieval,
                        bundle.candidates,
                        knowledge,
                        review_sha256=bundle.diagnostic["artifact_sha256"],
                    )
            risk_client = escalation_client or client
            if self.full_document_review and client and risk_client and self.source_cache_dir:
                from legal_checker.modules.compliance.document_risk_scan import (
                    DocumentRiskScanner,
                )

                is_risk_local_ollama = (
                    getattr(getattr(risk_client, "settings", None), "provider", None)
                    == "OLLAMA_LOCAL"
                )
                scanner = DocumentRiskScanner(
                    risk_client,
                    max_batch_chars=min(
                        9600 if is_risk_local_ollama else 14000,
                        max(4000, self.llm_max_context_chars),
                    ),
                    max_calls=max(1, self.llm_max_calls - prepared.get("review_cost", 0)),
                    max_parallel_calls=1 if is_risk_local_ollama else max(1, self.llm_parallel),
                )
                try:
                    risk_map = scanner.scan(ctx, profile, chunks, read_coverage)
                except LlmClientError as error:
                    diagnostics.append({"module": "C07", "code": error.code})
                    risk_map = None
                if not orchestration.workload_enabled():
                    prepared["review_cost"] = prepared.get("review_cost", 0) + scanner.calls
                if risk_map:
                    diagnostics.append(risk_map.diagnostic)
                    risk_candidates, risk_signals = risk_map.match_criteria(
                        requirements, knowledge, chunks=chunks
                    )
                    prepared["document_risk_signals"] = risk_signals
                    chunk_map_risk = {c.doan_id: c for c in chunks}
                    trimmed_risk_candidates: dict[tuple[str, str], list[str]] = {}
                    for (req_id, cid), cand_ids in risk_candidates.items():
                        sel_ids = {
                            r.doan_id
                            for r in retrieval
                            if r.yeu_cau_ca_id == req_id
                            and r.tieu_chi_id == cid
                            and r.duoc_chon
                            and r.giai_doan == "FINAL"
                            and r.doan_id in chunk_map_risk
                        }
                        room = max(0, 10 - len(sel_ids))
                        add_ids = [d for d in cand_ids if d in chunk_map_risk and d not in sel_ids][
                            : min(2, room)
                        ]
                        if add_ids:
                            trimmed_risk_candidates[(req_id, cid)] = add_ids
                    if trimmed_risk_candidates:
                        retrieval = add_review_candidates(
                            ctx,
                            requirements,
                            chunks,
                            retrieval,
                            trimmed_risk_candidates,
                            knowledge,
                            review_sha256=(
                                read_coverage.source_sha256 if read_coverage else "REFERENCE"
                            ),
                            retrieval_version="DOCUMENT_RISK_SCAN_V1",
                            score_key="document_risk_scan",
                        )
            from legal_checker.modules.compliance.consistency_context import (
                build_consistency_context,
            )

            consistency_candidates: dict[tuple[str, str], list[str]] = {}
            consistency_signal_cids: set[str] = set()
            chunk_map = {c.doan_id: c for c in chunks}
            stub_request = ReasoningRequest(
                **ctx.model_dump(),
                payload={
                    "hop_dong_id": profile.hop_dong_id,
                    "requirements": requirements,
                    "retrieval": retrieval,
                    "chunks": chunks,
                    "external_evidence_registry": registry,
                },
            )
            selected_by_key = {}
            for r in retrieval:
                if r.duoc_chon and r.giai_doan == "FINAL" and r.doan_id in chunk_map:
                    selected_by_key.setdefault((r.yeu_cau_ca_id, r.tieu_chi_id), {})[r.doan_id] = (
                        chunk_map[r.doan_id]
                    )
            for req in requirements:
                if req.version_status != "RESOLVED" or not req.requirement_version_id:
                    continue
                for crit in knowledge.criteria_for(req.requirement_version_id):
                    cid = crit["tieu_chi_id"]
                    sel_ids = selected_by_key.get((req.yeu_cau_ca_id, cid), {})
                    _, scoped_conflicts, _, matched_signals, extra_ids = build_consistency_context(
                        stub_request, profile, sel_ids, crit
                    )
                    if scoped_conflicts or matched_signals:
                        consistency_signal_cids.add(cid)
                    room = max(0, 10 - len(sel_ids))
                    add_ids = [d for d in extra_ids if d in chunk_map and d not in sel_ids][:room]
                    if add_ids:
                        consistency_candidates[(req.yeu_cau_ca_id, cid)] = add_ids
            prepared["consistency_signal_cids"] = consistency_signal_cids
            if consistency_candidates:
                retrieval = add_review_candidates(
                    ctx,
                    requirements,
                    chunks,
                    retrieval,
                    consistency_candidates,
                    knowledge,
                    review_sha256=read_coverage.source_sha256 if read_coverage else "REFERENCE",
                    retrieval_version="CONSISTENCY_CONTEXT_V1",
                    score_key="consistency_context",
                )
            return retrieval

        def analyze(ctx, profile, requirements, retrieval, chunks, knowledge):
            if "verifications" not in prepared:
                raise ValueError("Retrieval refinement must prepare verifications before C07")
            verifications = prepared["verifications"]
            request = ReasoningRequest(
                **ctx.model_dump(),
                payload={
                    "hop_dong_id": profile.hop_dong_id,
                    "requirements": requirements,
                    "retrieval": retrieval,
                    "chunks": chunks,
                    "external_evidence_registry": registry,
                },
            )
            document_observations = list(prepared.get("content_observations", []))
            bundle = prepared.get("review")
            if bundle:
                document_observations.extend(
                    admit_document_decisions(
                        request,
                        knowledge,
                        bundle.decisions,
                        verifications,
                        model_version="+".join(bundle.artifact.model_versions),
                        prompt_version=bundle.artifact.prompt_version,
                    )
                )
            visual = {
                v.tieu_chi_id: {
                    "assessment": "ABSENT",
                    "candidate_ids": [],
                    "evidence_id": v.external_excerpts[0].bang_chung_id,
                    "explanation": v.external_excerpts[0].text,
                }
                for v in verifications
                if v.facts.get("visual_absence_reviewed") and v.external_excerpts
            }
            if visual:
                document_observations.extend(
                    admit_document_decisions(
                        request,
                        knowledge,
                        visual,
                        verifications,
                        model_version="SOURCE_PINNED_VISUAL_REVIEW",
                        prompt_version="VISUAL_SOURCE_INSPECTION_20261108",
                    )
                )
                diagnostics.append(
                    {
                        "module": "C07",
                        "code": "PINNED_VISUAL_REVIEW_USED",
                        "criterion_ids": sorted(visual),
                    }
                )
            is_local_ollama = (
                getattr(getattr(client, "settings", None), "provider", None) == "OLLAMA_LOCAL"
            )
            selected_cids = {
                r.tieu_chi_id for r in retrieval if r.duoc_chon and r.giai_doan == "FINAL"
            }
            risk_signal_cids = set((prepared.get("document_risk_signals") or {}).keys())
            consistency_signal_cids = set(prepared.get("consistency_signal_cids") or ())
            prohibited_fallbacks, mandatory_fallbacks = select_fdr_absent_fallbacks(
                document_observations,
                selected_cids,
                bundle.decisions if bundle else None,
                knowledge,
                client_configured=client is not None,
                escalation_configured=escalation_client is not None,
                risk_signal_cids=risk_signal_cids,
                consistency_signal_cids=consistency_signal_cids,
            )
            deferred_to_semantic = set(prohibited_fallbacks) | set(mandatory_fallbacks)
            if deferred_to_semantic:
                document_observations = [
                    o for o in document_observations if o.tieu_chi_id not in deferred_to_semantic
                ]
            completed = {v.tieu_chi_id for v in document_observations}
            from legal_checker.modules.compliance.review_scope import (
                AGREED_BREACH,
                OUTSIDE,
                scope_receipt,
            )

            outside_ids = set()
            deferred = []
            records = {v.tieu_chi_id: v for v in verifications}
            for requirement in requirements:
                receipt = scope_receipt(
                    requirement, ctx, knowledge, contract_id=profile.hop_dong_id
                )
                if receipt:
                    outside_ids.update(
                        k
                        for k, v in receipt["criterion_targets"].items()
                        if v == OUTSIDE
                        or (
                            v == AGREED_BREACH
                            and not (
                                k in records
                                and records[k].facts.get("performance_wording_reviewed")
                            )
                        )
                    )
                    if requirement.version_status == "RESOLVED":
                        for criterion in knowledge.criteria_for(requirement.requirement_version_id):
                            key = criterion["tieu_chi_id"]
                            if key in completed or key in outside_ids:
                                continue
                            record = records.get(key)
                            reason = None
                            if not requirement.confirmed:
                                reason = "UPSTREAM_SCOPE_UNRESOLVED: " + "; ".join(
                                    requirement.reason.values()
                                )
                            elif receipt["criterion_targets"].get(key) == "UNRESOLVED_BINDING":
                                reason = (
                                    "CRITERION_BINDING_REQUIRED: "
                                    "local conditions need a registered adapter"
                                )
                            if reason:
                                deferred.append(
                                    Observation(
                                        tieu_chi_id=key,
                                        proposed_finding="UNKNOWN",
                                        giai_thich=reason,
                                        gates=record.gates if record else {},
                                        facts=record.facts if record else {},
                                        facts_verified=record.facts_verified if record else False,
                                        model_version="BACKEND_SCOPE_CHECK_V1",
                                        prompt_version="NOT_USED",
                                    )
                                )
            if outside_ids:
                diagnostics.append(
                    {
                        "module": "C07",
                        "code": "DRAFT_REVIEW_SCOPE",
                        "policy": "DRAFT_CONTENT_REVIEW_V1",
                        "outside_criterion_ids": sorted(outside_ids),
                    }
                )
            remaining = (
                {
                    c["tieu_chi_id"]
                    for r in requirements
                    if r.version_status == "RESOLVED" and r.requirement_version_id
                    for c in knowledge.criteria_for(r.requirement_version_id)
                }
                - completed
                - outside_ids
                - {o.tieu_chi_id for o in deferred}
            )
            provider_verifications = strip_deferred_external_excerpts(
                verifications, deferred_to_semantic
            )
            escalation_chars = (
                min(self.llm_max_context_chars, 22500)
                if is_local_ollama
                else self.llm_max_context_chars
            )
            provider = LLMObservationProvider(
                client=client,
                max_calls=max(0, self.llm_max_calls - prepared.get("review_cost", 0))
                if client
                else 0,
                automatic_draft_review=True,
                verify_adverse_evidence=True,
                verifications=provider_verifications,
                batch_size=self.llm_batch_size,
                max_context_chars=self.llm_max_context_chars,
                repair_invalid_batches=True,
                criterion_ids=sorted(remaining),
                escalation_client=escalation_client,
                escalation_max_context_chars=escalation_chars,
                escalate_all_semantic=(
                    os.environ.get("C07_ESCALATE_ALL_SEMANTIC", "").strip().lower()
                    in {"1", "true", "yes", "on"}
                ),
                compact_source_view=not is_local_ollama,
                document_risk_signals=prepared.get("document_risk_signals"),
                max_parallel_calls=max(1, self.llm_parallel),
                votes=self.llm_votes,
                call_unconcludable=self.llm_hints,
            )
            batch = provider.analyze(
                request,
                knowledge,
                profile=profile,
            )
            diagnostics.extend(
                {"module": "C07", "code": row.error_code, "subject_id": row.tieu_chi_id}
                for row in batch.analyses
                if row.error_code and row.tieu_chi_id in remaining
            )
            analysis_by_id = {row.tieu_chi_id: row for row in batch.analyses}
            escalated_observations = []
            for v in batch.observations:
                if v.tieu_chi_id not in remaining:
                    continue
                row_err = (
                    analysis_by_id[v.tieu_chi_id].error_code
                    if v.tieu_chi_id in analysis_by_id
                    else None
                )
                escalated_observations.append(
                    resolve_fdr_fallback_observation(
                        v,
                        row_err=row_err,
                        prohibited_fallbacks=prohibited_fallbacks,
                        mandatory_fallbacks=mandatory_fallbacks,
                        risk_signal_cids=risk_signal_cids,
                        consistency_signal_cids=consistency_signal_cids,
                    )
                )
            from legal_checker.modules.compliance.language_check import apply_language_check

            observations, kept_open = keep_form_content_open(
                document_observations + deferred + escalated_observations,
                request.payload.chunks,
                knowledge,
                profile.profile.ngay_giao_ket if profile is not None else None,
            )
            diagnostics.extend(
                {"module": "C07", "code": state_form.ERROR, "subject_id": criterion_id}
                for criterion_id in kept_open
            )
            # Measured, not judged: decided after the AI so a disagreement is caught.
            return apply_language_check(request, knowledge, observations)

        def observe(ctx, profile, requirements, retrieval, chunks, knowledge):
            try:
                return analyze(ctx, profile, requirements, retrieval, chunks, knowledge)
            finally:
                for active in (client, escalation_client):
                    close = getattr(active, "close", None)
                    if close:
                        close()
                if escalation_client is not None and self.ollama_base_url:
                    unload_ollama_models(self.ollama_base_url, force=True)

        modules = DraftModules(
            intake=SimpleNamespace(register=lambda item: item),
            documents=SimpleNamespace(extract=extract),
            scope=DeclaredFactsScopeResolver(
                CatalogScopeResolver(), case.assessment_context.declared_facts
            ),
            temporal=CatalogTemporalResolver(case=case),
            retrieval=self._build_retrieval_service(section_paths, fact_evidence),
            citations=CatalogCitationValidator(),
            observations=SimpleNamespace(observe=observe),
            diagnostics=diagnostics,
            external_evidence_registry=registry,
            retrieval_refinement=SimpleNamespace(refine=refine),
        )
        if self.recommendation_personalizer is None:
            diagnostics.append({"module": "C11", "code": "C11_PERSONALIZATION_DISABLED"})
            return case, modules, None
        from legal_checker.workflows.steps_5_7 import evaluate as evaluate_steps_5_7

        return (
            case,
            modules,
            partial(
                evaluate_steps_5_7,
                recommendation_personalizer=self.recommendation_personalizer,
            ),
        )
