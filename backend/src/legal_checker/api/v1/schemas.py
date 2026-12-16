"""HTTP response bodies matching docs/openapi.design.json; domain DTOs stay in shared/contracts."""

from datetime import date, datetime
from typing import Any, Generic, Literal, TypeVar

from pydantic import Field

from legal_checker.shared.contracts.assessment import AssessmentCase, DeclaredFacts, SourceDocument
from legal_checker.shared.contracts.common import Context, Model
from legal_checker.shared.contracts.presentation import ReportPresentation
from legal_checker.shared.contracts.report import FinalReport
from legal_checker.workflows.states import RunStatus, Stage, StageStatus

T = TypeVar("T")


class KnowledgeInfo(Model):
    schema_version: str
    knowledge_snapshot_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    counts: dict[str, int]
    review_status: Literal["HUMAN_VERIFIED", "SOURCE_CHECKED", "PENDING_HUMAN_REVIEW"]


class Page(Model, Generic[T]):
    items: list[T]
    page: int = Field(ge=1)
    page_size: int = Field(ge=1, le=100)
    total: int = Field(ge=0)


class CaseRecord(Model):
    case: AssessmentCase
    latest_run_id: str | None = None
    latest_run_status: RunStatus | None = None
    # History view: contract title and the latest report's requirement-status counts.
    ten_tai_lieu: str | None = None
    latest_report_id: str | None = None
    requirement_status_counts: dict[str, int] = Field(default_factory=dict)
    # Points to review in the latest report; only filled when the list asks with_attention.
    attention_count: int | None = Field(default=None, ge=0)
    # B2B2C portal: lawyer-review state of the case and whether its latest report is official.
    review_request_status: Literal["NONE", "SUBMITTED", "IN_REVIEW", "DECLINED", "COMPLETED"] = (
        "NONE"
    )
    latest_report_status: Literal["DRAFT", "REVIEW_REQUIRED", "PUBLISHED"] | None = None


class CaseCreate(Model):
    """Backend derives actor, tenant and knowledge pins; an unknown relevant date stays null."""

    hop_dong_id: str = Field(min_length=1)
    ngay_danh_gia: date
    moc_ap_dung: date | None = None
    loai_moc_ap_dung: str | None = None
    review_mode: Literal["FULL_ASSESSMENT", "DRAFT_REVIEW"] = "DRAFT_REVIEW"
    document_set_complete: bool = False
    declared_facts: DeclaredFacts = Field(
        default_factory=DeclaredFacts,
        description="What the uploader says about the deal; used where the contract is silent.",
    )
    phien_ban_id: str | None = Field(
        default=None, description="Omit to let backend select an allowed deployment release."
    )


class TransitionDecisionInput(Model):
    """Lawyer-verified transition input; non-null value requires a short basis note."""

    value: bool | None = Field(default=None, strict=True)
    basis_note: str | None = Field(default=None, max_length=1000)


class CaseTriageRequest(Model):
    declared_facts: DeclaredFacts = Field(default_factory=DeclaredFacts)
    review_mode: Literal["FULL_ASSESSMENT", "DRAFT_REVIEW"] | None = None
    future_sale_eligible_before_20240801: TransitionDecisionInput | None = None
    housing_social_process_before_20240801: TransitionDecisionInput | None = None
    rerun: bool = True


class ContractRecord(Model):
    hop_dong_id: str = Field(min_length=1)
    ten_tai_lieu: str = Field(min_length=1)
    source: SourceDocument
    created_at: datetime


class RunAccepted(Model):
    context: Context
    status: Literal["QUEUED"] = "QUEUED"
    status_url: str
    results_url: str


class CaseTriageResponse(Model):
    case: CaseRecord
    run: RunAccepted | None = None


class StageProgress(Model):
    stage: Stage
    status: StageStatus
    started_at: datetime | None = None
    finished_at: datetime | None = None


class ApiErrorDetail(Model):
    code: str
    message: str = Field(min_length=1)
    trace_id: str = Field(min_length=1)
    details: list[dict[str, Any]] = Field(default_factory=list)


class RunProgress(Model):
    context: Context
    status: RunStatus
    stages: list[StageProgress]
    updated_at: datetime
    error: ApiErrorDetail | None = None


class LegalDocumentRef(Model):
    van_ban_id: str
    so_hieu: str | None = None
    ten_van_ban: str | None = None


class LegalValidity(Model):
    """Whether a document was in force on one date, from the snapshot the report pinned."""

    basis: Literal["CONTRACT_DATE", "ASSESSMENT_DATE"]
    date: str
    state: Literal["IN_FORCE", "NOT_YET", "EXPIRED", "UNKNOWN"]


class LegalBasisItem(Model):
    """Display record for one cited ID; verification flags are shown, never upgraded."""

    id: str
    kind: Literal["DOCUMENT", "ARTICLE", "REQUIREMENT_VERSION", "UNKNOWN"]
    title: str
    label: str | None = None  # the line it is cited by: "Điều 46, Luật Nhà ở 2023"
    number: str | None = None
    excerpt: str | None = None
    requirement_id: str | None = None
    article_id: str | None = None
    effective_from: str | None = None
    effective_to: str | None = None
    status: str | None = None
    pages: list[int | None] | None = None
    url: str | None = None
    verification: str | None = None
    document: LegalDocumentRef | None = None
    validity: list[LegalValidity] = Field(default_factory=list)


class LegalBasisList(Model):
    knowledge_snapshot_sha256: str
    items: list[LegalBasisItem]


class LegalDocumentDetail(LegalDocumentRef):
    effective_from: str | None = None
    effective_to: str | None = None
    end_unverified: bool
    amendment: Literal["NONE", "PARTIAL", "UNVERIFIED", "PARENT"]
    consolidated: bool
    url: str | None = None
    checked_at: str | None = None


class LegalRelation(Model):
    """INCOMING: the other document changed this one. OUTGOING: this one changed it."""

    relation_type: str
    direction: Literal["INCOMING", "OUTGOING"]
    effective_from: str | None = None
    scope: str | None = None
    document: LegalDocumentDetail


class LegalArticleRef(Model):
    id: str
    title: str


class LegalTextSource(Model):
    """Where the published wording shown instead of a misread scan was taken from."""

    name: str
    url: str
    retrieved: str


class LegalSourceDetail(Model):
    """One law opened for reading: the stored text, or its published wording (text_source)."""

    id: str
    kind: Literal["DOCUMENT", "ARTICLE"]
    title: str
    text: str | None = None
    text_note: Literal["OCR", "MAY_BE_CUT"] | None = None
    text_source: LegalTextSource | None = None
    pages: list[int | None] | None = None
    url: str | None = None
    verification: str | None = None
    document: LegalDocumentDetail | None = None
    validity: list[LegalValidity]
    relations: list[LegalRelation]
    cited_articles: list[LegalArticleRef]


class RequirementName(Model):
    """Plain-language name of one legal requirement, so screens never show only its code."""

    requirement_id: str
    title: str
    obligation_group: str | None = None


class RequirementNameList(Model):
    knowledge_snapshot_sha256: str
    items: list[RequirementName]


class ReportRecord(Model):
    run_id: str = Field(min_length=1)
    review_revision: str = Field(min_length=1)
    report: FinalReport
    presentation: ReportPresentation | None = None
