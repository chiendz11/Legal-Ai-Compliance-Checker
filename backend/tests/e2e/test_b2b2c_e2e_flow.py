"""End-to-end B2B2C test: S3 upload, privacy isolation, review request, publish, export cache."""

from __future__ import annotations

import io
from dataclasses import replace
from types import SimpleNamespace

from botocore.exceptions import ClientError
from fastapi.testclient import TestClient
from fpdf import FPDF
from legal_checker.api.dependencies import Services
from legal_checker.core.config import Settings
from legal_checker.core.postgres import connect_postgres
from legal_checker.modules.accounts.repository import UserRepository
from legal_checker.modules.accounts.security import SessionSigner
from legal_checker.modules.assessments.cases import CaseRepository, DeploymentCatalog
from legal_checker.modules.assessments.contracts import ContractRepository
from legal_checker.modules.assessments.repository import Store
from legal_checker.modules.assessments.runs import RunRepository
from legal_checker.modules.assessments.service import AssessmentService
from legal_checker.modules.notifications.repository import NotificationRepository
from legal_checker.modules.reports.repository import PostgresReportStore
from legal_checker.modules.review_requests.service import ReviewRequestService
from legal_checker.modules.reviews.repository import ReviewRepository
from legal_checker.shared.contracts.assessment import AssessmentCase
from legal_checker.shared.contracts.document_intelligence import (
    ContractProfile,
    DocumentIntelligenceResult,
)
from legal_checker.shared.contracts.scope import ScopeResolution
from legal_checker.shared.storage.http import CachedHttpSourceStorage
from legal_checker.shared.storage.s3 import S3ReportExportStorage, S3UploadStorage
from legal_checker.shared.storage.uploads import RoutingSourceStorage
from legal_checker.workflows.assessment_workflow import DraftModules
from legal_checker.workflows.runner import AssessmentRunner


class _InMemoryS3:
    def __init__(self):
        self.objects: dict[tuple[str, str], tuple[bytes, str | None]] = {}

    def _not_found(self, op: str) -> ClientError:
        return ClientError(
            {
                "Error": {"Code": "NoSuchKey", "Message": "Not found"},
                "ResponseMetadata": {"HTTPStatusCode": 404},
            },
            op,
        )

    def head_object(self, Bucket: str, Key: str):
        if (Bucket, Key) not in self.objects:
            raise self._not_found("HeadObject")
        return {"ContentLength": len(self.objects[(Bucket, Key)][0])}

    def upload_fileobj(self, Fileobj, Bucket: str, Key: str, ExtraArgs=None):
        self.objects[(Bucket, Key)] = (Fileobj.read(), (ExtraArgs or {}).get("ContentType"))

    def put_object(self, Bucket: str, Key: str, Body: bytes, ContentType: str | None = None):
        self.objects[(Bucket, Key)] = (bytes(Body), ContentType)

    def get_object(self, Bucket: str, Key: str):
        if (Bucket, Key) not in self.objects:
            raise self._not_found("GetObject")
        data, content_type = self.objects[(Bucket, Key)]
        return {"Body": io.BytesIO(data), "ContentType": content_type}


class _OfflineWorkflowSource:
    name = "E2E_TEST"

    def __init__(self, database_url: str, request_factory):
        self.cases = CaseRepository(database_url)
        self.request_factory = request_factory

    def prepare(self, context):
        row = self.cases.get(context.ca_id)
        assert row is not None
        req = self.request_factory(
            mutate=lambda data: data.update(
                ca_id=context.ca_id,
                run_id=context.run_id,
                trace_id=context.trace_id,
                payload={
                    **data["payload"],
                    "hop_dong_id": row.case.hop_dong_id,
                    "chunks": [
                        {**chunk, "hop_dong_id": row.case.hop_dong_id}
                        for chunk in data["payload"]["chunks"]
                    ],
                    "requirements": [
                        {**item, "ca_id": context.ca_id} for item in data["payload"]["requirements"]
                    ],
                    "retrieval": [
                        {**item, "lan_chay_id": context.run_id}
                        for item in data["payload"]["retrieval"]
                    ],
                },
            )
        )
        case = AssessmentCase(
            ca_id=context.ca_id,
            hop_dong_id=row.case.hop_dong_id,
            source=row.case.source,
            assessment_context=row.case.assessment_context,
            deployment={
                k: getattr(context, k)
                for k in ("phien_ban_id", "rule_version", "legal_knowledge_version")
            },
            tenant_id=row.case.tenant_id,
            created_by=row.case.created_by,
        )
        doc = DocumentIntelligenceResult(
            contract_profile=ContractProfile(hop_dong_id=row.case.hop_dong_id, profile={}),
            chunks=req.payload.chunks,
            citations=[],
        )
        scopes = [
            ScopeResolution(
                yeu_cau_ca_id=r.yeu_cau_ca_id,
                ca_id=r.ca_id,
                requirement_id=r.requirement_id,
                scope_status=r.scope_status,
                scope_reason="E2E fixture scope",
            )
            for r in req.payload.requirements
        ]
        modules = DraftModules(
            intake=SimpleNamespace(register=lambda item: item),
            documents=SimpleNamespace(extract=lambda item: doc),
            scope=SimpleNamespace(resolve=lambda *args: scopes),
            temporal=SimpleNamespace(resolve=lambda *args: req.payload.requirements),
            retrieval=SimpleNamespace(retrieve=lambda *args: req.payload.retrieval),
            citations=SimpleNamespace(validate=lambda *args: []),
            observations=SimpleNamespace(observe=lambda *args: req.payload.observations),
        )
        return case, modules, None


class _InlineRunnerQueue:
    def __init__(self, runner: AssessmentRunner):
        self.runner = runner

    def enqueue(self, ca_id: str, run_id: str) -> None:
        self.runner.execute(ca_id, run_id)


def _sample_pdf() -> bytes:
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=12)
    pdf.multi_cell(0, 10, "Legal Checker E2E synthetic contract PDF.")
    return bytes(pdf.output())


def test_b2b2c_end_to_end_s3_privacy_review_publish_and_export_cache(
    app_factory, database_url, knowledge, request_factory, tmp_path
):
    with connect_postgres(database_url) as connection:
        connection.execute(
            "INSERT INTO knowledge.phien_ban_trien_khai (phien_ban_id) VALUES ('DEPLOY_TEST') "
            "ON CONFLICT DO NOTHING"
        )
    s3 = _InMemoryS3()
    uploads = S3UploadStorage("e2e-bucket", max_bytes=5 * 1024 * 1024, client=s3)
    report_exports = S3ReportExportStorage("e2e-bucket", client=s3)
    settings = Settings(
        database_url=database_url,
        auth_mode="on",
        auth_secret="s" * 48,
        storage_backend="s3",
        s3_bucket="e2e-bucket",
        smtp_host="smtp.test",
        app_public_base_url="https://app.example.test",
        deployment_rule_version="RULE_TEST",
        deployment_legal_knowledge_version="LEGAL_TEST",
    )
    cases = CaseRepository(database_url)
    runs = RunRepository(database_url)
    reports = PostgresReportStore(database_url)
    runner = AssessmentRunner(
        runs=runs,
        reports=reports,
        knowledge=knowledge,
        source=_OfflineWorkflowSource(database_url, request_factory),
    )
    users = UserRepository(database_url)
    users.create(
        "client_e2e", "TENANT_TEST", "Khách E2E", ["viewer", "uploader"], "pass1234", "c@e2e.test"
    )
    users.create(
        "lawyer_e2e",
        "TENANT_TEST",
        "Luật sư E2E",
        ["viewer", "reviewer", "publisher"],
        "pass1234",
        "l@e2e.test",
    )
    sessions = SessionSigner(settings.auth_secret, 3600)
    notifications = NotificationRepository(database_url)
    dispatched: list[str] = []

    services = Services(
        knowledge=knowledge,
        assessments=Store(database_url),
        source_storage=CachedHttpSourceStorage(tmp_path / "http"),
        settings=settings,
        cases=cases,
        reports=reports,
        runner=runner,
        assessment_service=AssessmentService(
            cases=cases,
            runs=runs,
            reports=reports,
            knowledge=knowledge,
            queue=_InlineRunnerQueue(runner),
            module_source="E2E_TEST",
            reviews=ReviewRepository(database_url),
        ),
        contracts=ContractRepository(database_url),
        uploads=uploads,
        report_exports=report_exports,
        document_sources=RoutingSourceStorage(uploads, CachedHttpSourceStorage(tmp_path / "http")),
        deployments=DeploymentCatalog(
            database_url,
            rule_version="RULE_TEST",
            legal_knowledge_version="LEGAL_TEST",
        ),
        users=users,
        sessions=sessions,
        review_requests=ReviewRequestService(database_url, email_enabled=True),
        notifications=notifications,
        email_dispatcher=SimpleNamespace(enqueue=dispatched.append),
    )
    app = app_factory(settings=replace(settings), services=services)

    client = TestClient(app, headers={"Authorization": f"Bearer {sessions.issue('client_e2e')}"})
    lawyer = TestClient(app, headers={"Authorization": f"Bearer {sessions.issue('lawyer_e2e')}"})

    assert client.get("/health").status_code == 200
    assert client.get("/ready").status_code == 200

    # 1. Client uploads PDF to S3, creates case, runs assessment offline.
    up = client.post(
        "/api/v1/contracts",
        files={"file": ("e2e-contract.pdf", _sample_pdf(), "application/pdf")},
    )
    assert up.status_code == 201, up.text
    hop_dong_id = up.json()["hop_dong_id"]
    assert any(key.startswith("uploads/") and key.endswith(".pdf") for _, key in s3.objects)

    created = client.post(
        "/api/v1/cases", json={"hop_dong_id": hop_dong_id, "ngay_danh_gia": "2026-11-10"}
    )
    assert created.status_code == 201, created.text
    ca_id = created.json()["case"]["ca_id"]

    run = client.post(f"/api/v1/cases/{ca_id}/runs", headers={"Idempotency-Key": "e2e-run-1"})
    assert run.status_code == 202, run.text
    run_id = run.json()["context"]["run_id"]
    status_body = client.get(f"/api/v1/cases/{ca_id}/runs/{run_id}/status").json()
    assert status_body["status"] == "COMPLETED", (
        f"error={status_body.get('error')} stages={status_body.get('stages')}"
    )

    # 2. Private draft isolation: lawyer gets 404 before client shares.
    assert lawyer.get(f"/api/v1/cases/{ca_id}").status_code == 404
    assert lawyer.get(f"/api/v1/contracts/{hop_dong_id}").status_code == 404

    # 3. Client shares with consent -> lawyer accepts -> confirms all -> publishes.
    req = client.post(
        f"/api/v1/cases/{ca_id}/review-requests",
        json={
            "run_id": run_id,
            "client_note": "Kiểm tra điều khoản thanh toán",
            "consent_shared": True,
        },
    )
    assert req.status_code == 201, req.text
    request_id = req.json()["request_id"]

    assert lawyer.get(f"/api/v1/cases/{ca_id}").status_code == 200
    assert (
        lawyer.post(
            f"/api/v1/review-requests/{request_id}/accept",
            json={"conflict_check_note": "Không có xung đột"},
        ).status_code
        == 200
    )
    base = f"/api/v1/cases/{ca_id}/runs/{run_id}"
    assert (
        lawyer.post(
            f"{base}/reviews/bulk-confirm",
            json={"scope": "ALL_UNREVIEWED_NON_VIOLATED", "reason": "Xác nhận nhóm đạt chuẩn"},
        ).status_code
        == 200
    )
    for target in lawyer.get(f"{base}/review-state").json()["targets"]:
        if target["latest_decision"] is None:
            assert (
                lawyer.post(
                    f"{base}/reviews",
                    json={
                        "target": {
                            "doi_tuong_loai": target["doi_tuong_loai"],
                            "doi_tuong_id": target["doi_tuong_id"],
                        },
                        "action": "CONFIRM",
                        "reason": "Đã kiểm tra chi tiết",
                        "expected_target_sha256": target["target_sha256"],
                    },
                ).status_code
                == 201
            )
    rev = lawyer.get(f"{base}/review-state").json()["review_revision"]
    rebuilt = lawyer.post(f"{base}/reports").json()
    report_id = rebuilt["report"]["bao_cao_id"]
    published = lawyer.post(
        f"/api/v1/reports/{report_id}/publish",
        json={"expected_review_revision": rev, "lawyer_summary_note": "Đủ điều kiện ký."},
    )
    assert published.status_code == 200, published.text

    # 4. Client receives publication notification and exports twice (MISS -> HIT via S3 cache).
    inbox = client.get("/api/v1/notifications").json()
    assert any(item["kind"] == "REPORT_PUBLISHED" for item in inbox["items"])
    assert len(dispatched) == 1

    first = client.get(f"/api/v1/reports/{report_id}/export?format=json")
    second = client.get(f"/api/v1/reports/{report_id}/export?format=json")
    assert first.status_code == 200 and first.headers["X-Export-Cache"] == "MISS"
    assert second.status_code == 200 and second.headers["X-Export-Cache"] == "HIT"
    assert first.content == second.content
