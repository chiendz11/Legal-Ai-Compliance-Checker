"""C01: intake produces a pinned assessment and an accessible source reference."""

from datetime import date, datetime
from typing import Literal

from pydantic import Field, model_serializer, model_validator

from legal_checker.shared.contracts.common import DeploymentPin, Model


class SourceDocument(Model):
    tep_id: str = Field(min_length=1)
    url_nguon: str | None = None
    object_uri: str | None = None
    mime_type: str
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")

    @model_validator(mode="after")
    def source_reference(self):
        if not self.object_uri and not self.url_nguon:
            raise ValueError("A source document needs an object URI or source URL")
        return self


class DeclaredFacts(Model):
    """What the uploader says about the deal; null means not answered. Never contract evidence."""

    muc_dich_giao_dich: Literal["TIEU_DUNG_KHONG_THUONG_MAI", "KINH_DOANH"] | None = None
    ben_ban_la_chu_dau_tu: bool | None = Field(default=None, strict=True)
    la_nha_xay_moi: bool | None = Field(default=None, strict=True)
    tinh_trang_tai_san: Literal["CO_SAN", "HINH_THANH_TRONG_TUONG_LAI"] | None = None
    la_nha_o_xa_hoi: bool | None = Field(default=None, strict=True)


class VerifiedTransitionFact(Model):
    """Lawyer-verified regime-transition fact (e.g. Article 83(5)); never raw contract text."""

    value: bool = Field(strict=True)
    basis_note: str = Field(min_length=3, max_length=1000)
    verified_by: str = Field(min_length=1, max_length=100)
    verified_at: datetime


ClientIntakeDoc = Literal[
    "THONG_BAO_DU_DIEU_KIEN_BAN",
    "THU_BAO_LANH_NGAN_HANG",
    "PHIEU_DAT_COC_BIEN_NHAN",
    "PHU_LUC_HOP_DONG",
    "CHUA_CO_GIAY_TO",
]


class ClientIntake(Model):
    """Structured just-in-time intake answers submitted with a client review request."""

    muc_dich_giao_dich: Literal["TIEU_DUNG_KHONG_THUONG_MAI", "KINH_DOANH"] | None = None
    ben_ban_la_chu_dau_tu: bool | None = Field(default=None, strict=True)
    la_nha_xay_moi: bool | None = Field(default=None, strict=True)
    tinh_trang_tai_san: Literal["CO_SAN", "HINH_THANH_TRONG_TUONG_LAI"] | None = None
    la_nha_o_xa_hoi: bool | None = Field(default=None, strict=True)
    da_ky_hop_dong: bool | None = Field(default=None, strict=True)
    da_dat_coc_hoac_dong_tien: bool | None = Field(default=None, strict=True)
    giay_to_kem_theo: list[ClientIntakeDoc] = Field(default_factory=list)


class AssessmentTiming(Model):
    ngay_danh_gia: date
    moc_ap_dung: date | None = None
    loai_moc_ap_dung: str | None = None
    review_mode: Literal["FULL_ASSESSMENT", "DRAFT_REVIEW"] = "FULL_ASSESSMENT"
    # Receipt of the contract/annex set, not human approval or proof of execution.
    document_set_complete: bool = False
    declared_facts: DeclaredFacts = Field(default_factory=DeclaredFacts)
    verified_transitions: dict[str, VerifiedTransitionFact] = Field(default_factory=dict)

    @model_serializer(mode="wrap")
    def preserve_legacy_report_bytes(self, handler):
        data = handler(self)
        # Frozen reports predating these fields must keep their original digest.
        # New database/API cases explicitly set both values and persist them.
        for name in ("review_mode", "document_set_complete"):
            if name not in self.model_fields_set:
                data.pop(name, None)
        if self.declared_facts == DeclaredFacts():
            data.pop("declared_facts", None)
        if not self.verified_transitions:
            data.pop("verified_transitions", None)
        return data


class AssessmentCase(Model):
    ca_id: str
    hop_dong_id: str
    source: SourceDocument
    assessment_context: AssessmentTiming
    deployment: DeploymentPin
    tenant_id: str
    created_by: str
