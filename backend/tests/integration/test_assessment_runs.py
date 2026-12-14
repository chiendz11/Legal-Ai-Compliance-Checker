"""Group D run lifecycle: API → queue → runner → workflow → C13 draft → versions/export.

Step implementations are synthetic fixtures (no legal quality is claimed); the tests cover
orchestration, persistence, idempotency, failure recording and report/run scoping.
"""

import hashlib
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import psycopg
import pytest
from fastapi.testclient import TestClient
from legal_checker.api.dependencies import Services
from legal_checker.core.config import Settings
from legal_checker.core.exceptions import ConflictError
from legal_checker.core.postgres import connect_postgres
from legal_checker.modules.assessments.cases import CaseRepository, DeploymentCatalog
from legal_checker.modules.assessments.contracts import ContractRepository
from legal_checker.modules.assessments.runs import RunRepository
from legal_checker.modules.assessments.service import AssessmentService
from legal_checker.modules.legal_knowledge.repository import Knowledge
from legal_checker.modules.reports.repository import PostgresReportStore
from legal_checker.modules.reviews.repository import ReviewRepository
from legal_checker.shared.contracts.assessment import AssessmentCase
from legal_checker.shared.contracts.document_intelligence import (
    ContractProfile,
    DocumentIntelligenceResult,
)
from legal_checker.shared.contracts.pipeline import PipelineResponse, PipelineResult
from legal_checker.shared.contracts.scope import ScopeResolution
from legal_checker.shared.storage.uploads import LocalUploadStorage, RoutingSourceStorage
from legal_checker.workflows.assessment_workflow import DraftModules
from legal_checker.workflows.runner import (
    AssessmentRunner,
    TransientRunError,
    UnconfiguredModules,
)
from legal_checker.workflows.states import STAGES

CASE = "CA_TEST"


def register_case(database_url):
    with connect_postgres(database_url) as connection:
        connection.execute(
            "INSERT INTO knowledge.phien_ban_trien_khai (phien_ban_id) VALUES ('DEPLOY_TEST') "
            "ON CONFLICT DO NOTHING"
        )
        connection.execute(
            "INSERT INTO runtime.hop_dong (hop_dong_id, tep_nguon_id) VALUES ('HD_TEST', 'TEP')"
        )
        connection.execute(
            """INSERT INTO runtime.tep_nguon (tep_id, hop_dong_id, object_uri, mime_type, sha256)
               VALUES ('TEP', 'HD_TEST', 'fixture://contract.pdf', 'application/pdf', %s)""",
            ("a" * 64,),
        )
        connection.execute(
            """INSERT INTO runtime.ca_danh_gia
               (ca_id, hop_dong_id, ngay_danh_gia, phien_ban_id, rule_version,
                legal_knowledge_version, tenant_id, created_by)
               VALUES (%s, 'HD_TEST', '2026-10-12', 'DEPLOY_TEST', 'RULE_TEST', 'LEGAL_TEST',
                       'TENANT_TEST', 'USER_TEST')""",
            (CASE,),
        )


class FixtureSource:
    """Synthetic step adapters; `fail_with` injects one failure on the next prepare()."""

    name = "TEST_FIXTURE"

    def __init__(self, request_factory):
        self.request_factory = request_factory
        self.fail_with = None
        self.foreign_profile = False
        self.real_steps_5_7 = False  # group C's evaluate instead of an empty response

    def prepare(self, context):
        if self.fail_with:
            error, self.fail_with = self.fail_with, None
            raise error

        def bind(data):
            data.update(ca_id=context.ca_id, run_id=context.run_id, trace_id=context.trace_id)
            # The workflow validates C06 run ownership against the run's envelope.
            for item in data["payload"]["retrieval"]:
                item["lan_chay_id"] = context.run_id

        request = self.request_factory(mutate=bind)
        case = AssessmentCase(
            ca_id=context.ca_id,
            hop_dong_id="HD_TEST",
            source={
                "tep_id": "TEP",
                "object_uri": "fixture://contract.pdf",
                "mime_type": "application/pdf",
                "sha256": "a" * 64,
            },
            assessment_context={"ngay_danh_gia": "2026-10-12"},
            deployment={
                k: getattr(context, k)
                for k in ("phien_ban_id", "rule_version", "legal_knowledge_version")
            },
            tenant_id="TENANT_TEST",
            created_by="USER_TEST",
        )
        profile_owner = "FOREIGN" if self.foreign_profile else case.hop_dong_id
        document = DocumentIntelligenceResult(
            contract_profile=ContractProfile(hop_dong_id=profile_owner, profile={}),
            chunks=request.payload.chunks,
            citations=[],
        )
        scopes = [
            ScopeResolution(
                yeu_cau_ca_id=r.yeu_cau_ca_id,
                ca_id=r.ca_id,
                requirement_id=r.requirement_id,
                scope_status=r.scope_status,
                scope_reason="Fixture scope",
            )
            for r in request.payload.requirements
        ]
        modules = DraftModules(
            intake=SimpleNamespace(register=lambda item: item),
            documents=SimpleNamespace(extract=lambda item: document),
            scope=SimpleNamespace(resolve=lambda *args: scopes),
            temporal=SimpleNamespace(resolve=lambda *args: request.payload.requirements),
            retrieval=SimpleNamespace(retrieve=lambda *args: request.payload.retrieval),
            citations=SimpleNamespace(validate=lambda *args: []),
            observations=SimpleNamespace(observe=lambda *args: request.payload.observations),
        )

        def evaluator(pipeline_request, knowledge):
            # Transport-only response: orchestration is under test, not legal reasoning.
            return PipelineResponse(
                **pipeline_request.model_dump(exclude={"contract_name", "payload"}),
                produced_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                payload=PipelineResult(
                    criterion_results=[],
                    requirement_results=[],
                    risks=[],
                    recommendations=[],
                    excluded_requirements=[],
                ),
            )

        return case, modules, (None if self.real_steps_5_7 else evaluator)


class SyncQueue:
    def __init__(self):
        self.runner = None
        self.enqueued = []

    def enqueue(self, ca_id, run_id):
        self.enqueued.append((ca_id, run_id))
        if self.runner:
            self.runner.execute(ca_id, run_id)


def test_initial_report_and_completion_roll_back_together(env, monkeypatch):
    save = env.reports.save_version

    def fail_after_insert(*args, **kwargs):
        save(*args, **kwargs)
        raise ValueError("simulated report finalization failure")

    monkeypatch.setattr(env.reports, "save_version", fail_after_insert)
    accepted = env.client.post(
        f"/api/v1/cases/{CASE}/runs", headers={"Idempotency-Key": "atomic-report"}
    )
    assert accepted.status_code == 202
    record = env.runs.get(CASE, accepted.json()["context"]["run_id"])
    assert record.status == "FAILED"
    assert env.runs.draft(CASE, record.run_id) is None
    assert env.reports.list_for_run(CASE, record.run_id, offset=0, limit=10)[1] == 0


@pytest.fixture
def env(database_url, request_factory, tmp_path):
    register_case(database_url)
    knowledge = Knowledge(database_url)
    runs = RunRepository(database_url)
    reports = PostgresReportStore(database_url)
    source = FixtureSource(request_factory)
    queue = SyncQueue()
    runner = AssessmentRunner(runs=runs, reports=reports, knowledge=knowledge, source=source)
    queue.runner = runner
    cases = CaseRepository(database_url)
    service = AssessmentService(
        cases=cases,
        runs=runs,
        reports=reports,
        knowledge=knowledge,
        queue=queue,
        module_source=source.name,
        reviews=ReviewRepository(database_url),
    )
    settings = replace(
        Settings.from_env(),
        database_url=database_url,
        report_export_dir=tmp_path / "exports",
        dev_tenant_id="TENANT_TEST",
        dev_actor_id="USER_TEST",
    )
    uploads = LocalUploadStorage(tmp_path / "uploads", max_bytes=4096)
    document_sources = RoutingSourceStorage(uploads, SimpleNamespace(read=None))
    services = Services(
        knowledge=knowledge,
        assessments=None,
        settings=settings,
        cases=cases,
        reports=reports,
        runner=runner,
        assessment_service=service,
        contracts=ContractRepository(database_url),
        uploads=uploads,
        document_sources=document_sources,
        deployments=DeploymentCatalog(database_url),
    )
    from legal_checker.main import create_app

    app = create_app(settings=settings, services=services)
    client = TestClient(app)
    return SimpleNamespace(
        app=app,
        client=client,
        runs=runs,
        reports=reports,
        runner=runner,
        source=source,
        queue=queue,
        service=service,
        database_url=database_url,
        upload_dir=tmp_path / "uploads",
        document_sources=document_sources,
    )


def start(client, key="key-1"):
    response = client.post(f"/api/v1/cases/{CASE}/runs", headers={"Idempotency-Key": key})
    assert response.status_code == 202, response.text
    return response.json()


def test_review_scope_round_trips_api_database_and_document_intake(env):
    from legal_checker.modules.documents.repository import DocumentRepository

    response = env.client.post(
        "/api/v1/cases",
        json={
            "hop_dong_id": "HD_TEST",
            "ngay_danh_gia": "2026-11-09",
            "review_mode": "DRAFT_REVIEW",
            "document_set_complete": True,
            "declared_facts": {"ben_ban_la_chu_dau_tu": True},
        },
    )
    assert response.status_code == 201, response.text
    case = AssessmentCase.model_validate(response.json()["case"])
    assert case.assessment_context.review_mode == "DRAFT_REVIEW"
    assert case.assessment_context.document_set_complete
    assert case.assessment_context.declared_facts.ben_ban_la_chu_dau_tu is True
    loaded = DocumentRepository(env.database_url).load_case(case.ca_id)
    assert loaded == case
    legacy = env.client.get(f"/api/v1/cases/{CASE}").json()["case"]["assessment_context"]
    assert legacy["review_mode"] == "FULL_ASSESSMENT"
    assert legacy["document_set_complete"] is False
    assert "declared_facts" not in legacy


def test_run_completes_with_progress_results_and_one_report(env):
    accepted = start(env.client)
    run_id = accepted["context"]["run_id"]
    assert accepted["status"] == "QUEUED"
    assert accepted["status_url"] == f"/api/v1/cases/{CASE}/runs/{run_id}/status"

    status = env.client.get(accepted["status_url"]).json()
    assert status["status"] == "COMPLETED" and status["error"] is None
    assert [s["stage"] for s in status["stages"]] == list(STAGES)
    assert all(s["status"] == "COMPLETED" and s["finished_at"] for s in status["stages"])

    results = env.client.get(accepted["results_url"])
    assert results.status_code == 200
    assert results.json()["context"]["run_id"] == run_id

    listing = env.client.get(f"/api/v1/cases/{CASE}/runs/{run_id}/reports").json()
    assert listing["total"] == 1
    report = listing["items"][0]["report"]
    assert report["report_status"] == "DRAFT" and report["review_status"] == "PENDING"
    assert report["report_json"]["audit"]["module_source"] == "TEST_FIXTURE"
    assert report["report_json"]["audit"]["context"]["run_id"] == run_id

    again = env.client.get(f"/api/v1/reports/{report['bao_cao_id']}").json()
    assert again["report"] == report and again["run_id"] == run_id

    rebuilt = env.client.post(f"/api/v1/cases/{CASE}/runs/{run_id}/reports")
    assert rebuilt.status_code == 201
    assert rebuilt.json()["report"]["bao_cao_id"] == report["bao_cao_id"]
    assert env.client.get(f"/api/v1/cases/{CASE}/runs/{run_id}/reports").json()["total"] == 1

    case = env.client.get(f"/api/v1/cases/{CASE}").json()
    assert case["latest_run_id"] == run_id and case["latest_run_status"] == "COMPLETED"
    assert case["case"]["deployment"]["rule_version"] == "RULE_TEST"


def test_progress_stream_sends_state_and_closes_when_run_ends(env):
    run_id = start(env.client)["context"]["run_id"]
    url = f"/api/v1/cases/{CASE}/runs/{run_id}/events"
    with env.client.stream("GET", url) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        body = "".join(response.iter_text())  # returns because the run is already COMPLETED
    events = [block for block in body.split("\n\n") if block.startswith("event: progress")]
    assert len(events) == 1
    data = json.loads(events[0].split("data: ", 1)[1])
    assert data["status"] == "COMPLETED" and data["context"]["run_id"] == run_id
    assert env.client.get(f"/api/v1/cases/{CASE}/runs/NOPE/events").status_code == 404


def test_same_idempotency_key_returns_original_run_without_rerunning(env):
    first = start(env.client, "same")
    second = start(env.client, "same")
    assert first["context"] == second["context"]
    other = start(env.client, "different")
    assert other["context"]["run_id"] != first["context"]["run_id"]
    status = env.runs.get(CASE, first["context"]["run_id"])
    assert status.attempts == 1


def test_unconfigured_modules_fail_clearly_without_report(env):
    env.runner.source = UnconfiguredModules()
    accepted = start(env.client)
    status = env.client.get(accepted["status_url"]).json()
    assert status["status"] == "FAILED"
    assert status["error"]["code"] == "PROCESSING_FAILED"
    assert status["error"]["details"] == [{"reason": "MODULE_NOT_IMPLEMENTED"}]
    assert status["error"]["trace_id"] == accepted["context"]["trace_id"]
    results = env.client.get(accepted["results_url"])
    assert results.status_code == 409
    assert results.json()["error"]["code"] == "RESULT_NOT_READY"
    run_id = accepted["context"]["run_id"]
    assert env.client.get(f"/api/v1/cases/{CASE}/runs/{run_id}/reports").json()["total"] == 0
    rebuild = env.client.post(f"/api/v1/cases/{CASE}/runs/{run_id}/reports")
    assert rebuild.status_code == 409


def test_real_modules_stop_at_document_intelligence_without_source_or_reference(env):
    from legal_checker.modules.assessments.cases import CaseRepository
    from legal_checker.workflows.integrated import IntegratedModulesSource

    env.runner.source = IntegratedModulesSource(env.database_url, CaseRepository(env.database_url))
    status = env.client.get(start(env.client)["status_url"]).json()
    stages = {s["stage"]: s["status"] for s in status["stages"]}
    assert status["status"] == "FAILED"
    assert status["error"]["details"] == [{"reason": "DOCUMENT_INTELLIGENCE_UNAVAILABLE"}]
    assert stages["INTAKE"] == "COMPLETED" and stages["DOCUMENT_INTELLIGENCE"] == "FAILED"


def test_handoff_violation_marks_the_failing_stage(env):
    env.source.foreign_profile = True
    status = env.client.get(start(env.client)["status_url"]).json()
    stages = {s["stage"]: s["status"] for s in status["stages"]}
    assert status["status"] == "FAILED"
    assert status["error"]["details"] == [{"reason": "HANDOFF_VALIDATION_FAILED"}]
    assert stages["INTAKE"] == "COMPLETED"
    assert stages["DOCUMENT_INTELLIGENCE"] == "FAILED"
    assert stages["SCOPE_RESOLUTION"] == "PENDING"


def test_transient_failure_releases_run_and_retry_completes(env):
    env.queue.runner = None  # accept only; execute manually
    accepted = start(env.client)
    run_id = accepted["context"]["run_id"]
    env.source.fail_with = psycopg.OperationalError("database restarting")
    with pytest.raises(TransientRunError):
        env.runner.execute(CASE, run_id)
    assert env.runs.get(CASE, run_id).status == "QUEUED"
    assert env.runner.execute(CASE, run_id).status == "COMPLETED"
    assert env.runs.get(CASE, run_id).attempts == 2


def test_claim_is_exclusive_and_expired_lease_is_recoverable(env):
    env.queue.runner = None
    run_id = start(env.client)["context"]["run_id"]
    assert env.runs.claim(CASE, run_id, timedelta(minutes=10)).status == "RUNNING"
    assert env.runs.claim(CASE, run_id, timedelta(minutes=10)) is None
    assert env.runs.recoverable(timedelta(minutes=5), timedelta(minutes=10)) == []
    assert env.runs.recoverable(timedelta(minutes=5), timedelta(0)) == [(CASE, run_id)]
    assert env.runs.claim(CASE, run_id, timedelta(0)).attempts == 2


def test_lost_enqueue_is_recovered_once_queued_long_enough(env):
    env.queue.runner = None
    run_id = start(env.client)["context"]["run_id"]
    env.queue.enqueued.clear()
    assert env.service.recover(timedelta(minutes=5), timedelta(minutes=10)) == []
    assert env.service.recover(timedelta(0), timedelta(minutes=10)) == [(CASE, run_id)]
    assert env.queue.enqueued == [(CASE, run_id)]


def test_report_versions_are_immutable_and_scoped_to_their_run(env):
    accepted = start(env.client)
    run_id = accepted["context"]["run_id"]
    stored = env.reports.list_for_run(CASE, run_id, offset=0, limit=10)[0][0]
    assert env.reports.save_version(run_id, stored.report).version_no == 1
    changed = stored.report.model_copy(update={"review_status": "CHANGED"})
    with pytest.raises(ConflictError):
        env.reports.save_version(run_id, changed)
    with connect_postgres(env.database_url) as connection:
        with pytest.raises(psycopg.errors.RaiseException, match="immutable"):
            connection.execute(
                "UPDATE runtime.report_versions SET report_json='{}'::jsonb WHERE bao_cao_id=%s",
                (stored.report.bao_cao_id,),
            )
    other = start(env.client, "other")["context"]["run_id"]
    other_reports, _ = env.reports.list_for_run(CASE, other, offset=0, limit=10)
    assert [r.run_id for r in other_reports] == [other]
    assert other_reports[0].report.bao_cao_id != stored.report.bao_cao_id


def test_errors_use_the_documented_envelope(env):
    missing = ("/api/v1/cases/NOPE", "/api/v1/reports/NOPE", f"/api/v1/cases/{CASE}/runs/X/status")
    for url in missing:
        response = env.client.get(url)
        assert response.status_code == 404
        error = response.json()["error"]
        assert error["code"] == "NOT_FOUND" and error["trace_id"] and error["message"]
    missing_case = env.client.post("/api/v1/cases/NOPE/runs", headers={"Idempotency-Key": "k"})
    assert missing_case.status_code == 404
    assert env.client.post(f"/api/v1/cases/{CASE}/runs").status_code == 422


def test_case_listing_pages_registered_cases(env):
    page = env.client.get("/api/v1/cases", params={"page": 1, "page_size": 1}).json()
    assert page["total"] == 1 and page["page_size"] == 1
    assert page["items"][0]["case"]["source"]["tep_id"] == "TEP"
    assert page["items"][0]["latest_run_id"] is None
    assert env.client.get("/api/v1/cases", params={"page_size": 101}).status_code == 422


def test_case_listing_counts_points_to_review_on_request(env):
    """One point per requirement, however many risks it carries; same rule as the report page."""
    env.source.real_steps_5_7 = True
    run_id = start(env.client)["context"]["run_id"]
    reports = env.client.get(f"/api/v1/cases/{CASE}/runs/{run_id}/reports").json()["items"]
    body = reports[0]["report"]["report_json"]
    requirement_of = {
        c["ket_qua_id"]: c["yeu_cau_ca_id"] for c in body["compliance"]["criterion_results"]
    }
    points = {
        r["yeu_cau_ca_id"]
        for r in body["compliance"]["requirement_results"]
        if r["status"] in ("NON_COMPLIANT", "PARTIAL")
    }
    loose = 0
    for risk in body["risks"]["compliance"]:
        requirement = requirement_of.get(risk["source"]["ket_qua_tieu_chi_id"])
        if requirement:
            points.add(requirement)
        else:
            loose += 1
    expected = len(points) + loose + len(body["risks"]["citation"])

    def listed(**params):
        return env.client.get("/api/v1/cases", params=params).json()["items"][0]

    assert listed()["attention_count"] is None
    assert listed(with_attention=True)["attention_count"] == expected


def test_legal_basis_is_described_from_the_pinned_snapshot(env):
    run_id = start(env.client)["context"]["run_id"]
    report = env.client.get(f"/api/v1/cases/{CASE}/runs/{run_id}/reports").json()["items"][0][
        "report"
    ]
    response = env.client.get(f"/api/v1/reports/{report['bao_cao_id']}/legal-basis")
    assert response.status_code == 200
    body = response.json()
    pinned = report["report_json"]["audit"]["context"]["knowledge_snapshot_sha256"]
    assert body["knowledge_snapshot_sha256"] == pinned
    items = {item["id"]: item for item in body["items"]}
    version = items["PV_GYC005"]
    assert version["kind"] == "REQUIREMENT_VERSION" and version["title"]
    # The source document and article of every requirement result are described too.
    for result in report["report_json"]["compliance"]["requirement_results"]:
        snapshot = result["requirement_snapshot_json"]
        pinned_version = snapshot.get("version") or snapshot.get("requirement_version") or {}
        for key in ("source_van_ban_id", "dieu_khoan_id"):
            if pinned_version.get(key):
                assert pinned_version[key] in items
    assert env.client.get("/api/v1/reports/NOPE/legal-basis").status_code == 404


def test_legal_source_opens_the_full_stored_text(env):
    run_id = start(env.client)["context"]["run_id"]
    report = env.client.get(f"/api/v1/cases/{CASE}/runs/{run_id}/reports").json()["items"][0][
        "report"
    ]
    base = f"/api/v1/reports/{report['bao_cao_id']}/legal-basis"
    items = env.client.get(base).json()["items"]
    knowledge = env.runner.knowledge
    # The seed report cites catalogue entries and documents; open one of each kind.
    article_id, article = next((k, a) for k, a in knowledge.articles.items() if a["noi_dung_nguon"])
    body = env.client.get(f"{base}/{article_id}").json()
    assert body["kind"] == "ARTICLE" and body["text"] == article["noi_dung_nguon"]
    assert body["document"]["van_ban_id"] == article["van_ban_id"]
    version_id = next(
        k for k, v in knowledge.versions.items() if v["dieu_khoan_id"] in knowledge.articles
    )
    opened = env.client.get(f"{base}/{version_id}").json()
    assert opened["id"] == knowledge.versions[version_id]["dieu_khoan_id"]
    body = env.client.get(f"{base}/{article['van_ban_id']}").json()
    assert body["kind"] == "DOCUMENT" and body["text"] is None
    listed = next(i for i in items if (i["document"] or {}).get("van_ban_id"))
    opened = env.client.get(f"{base}/{listed['document']['van_ban_id']}").json()
    assert opened["validity"] == listed["validity"] != []
    assert env.client.get(f"{base}/NOT_A_SOURCE").status_code == 404
    assert env.client.get("/api/v1/reports/NOPE/legal-basis/NOT_A_SOURCE").status_code == 404


def test_requirement_names_come_from_the_pinned_snapshot(env):
    run_id = start(env.client)["context"]["run_id"]
    report = env.client.get(f"/api/v1/cases/{CASE}/runs/{run_id}/reports").json()["items"][0][
        "report"
    ]
    response = env.client.get(f"/api/v1/reports/{report['bao_cao_id']}/requirements")
    assert response.status_code == 200
    body = response.json()
    content = report["report_json"]
    assert (
        body["knowledge_snapshot_sha256"]
        == content["audit"]["context"]["knowledge_snapshot_sha256"]
    )
    listed = {a["requirement_id"] for a in content["applicable_legal_scope"]}
    assert {item["requirement_id"] for item in body["items"]} >= listed
    named = [item for item in body["items"] if item["title"] != item["requirement_id"]]
    assert named, "requirements in the snapshot must get a plain-language title"
    assert env.client.get("/api/v1/reports/NOPE/requirements").status_code == 404


def test_unknown_legal_ids_stay_visible_and_snapshot_must_match(env):
    from legal_checker.modules.reports import legal_basis

    knowledge = env.runner.knowledge
    assert legal_basis.describe(knowledge, "NOT_A_SOURCE") == {
        "id": "NOT_A_SOURCE",
        "kind": "UNKNOWN",
        "title": "NOT_A_SOURCE",
    }
    run_id = start(env.client)["context"]["run_id"]
    stored = env.reports.list_for_run(CASE, run_id, offset=0, limit=1)[0][0]
    content = stored.report.report_json
    audit = {
        **content.audit,
        "context": {**content.audit["context"], "knowledge_snapshot_sha256": "b" * 64},
    }
    foreign = stored.report.model_copy(
        update={"report_json": content.model_copy(update={"audit": audit})}
    )
    with pytest.raises(ValueError, match="pinned"):
        legal_basis.legal_basis_for(foreign, knowledge)


def test_export_returns_the_exact_version_and_records_it(env):
    accepted = start(env.client)
    run_id = accepted["context"]["run_id"]
    report_id = env.client.get(f"/api/v1/cases/{CASE}/runs/{run_id}/reports").json()["items"][0][
        "report"
    ]["bao_cao_id"]
    docx = env.client.get(f"/api/v1/reports/{report_id}/export", params={"format": "docx"})
    assert docx.status_code == 200
    assert docx.content[:2] == b"PK"
    assert report_id in docx.headers["content-disposition"]
    assert "docx" in env.reports.get(report_id).exports
    assert env.client.get(f"/api/v1/reports/{report_id}/export?format=html").status_code == 422


def test_json_export_carries_a_stamp_that_verifies_against_the_stored_version(env):
    accepted = start(env.client)
    run_id = accepted["context"]["run_id"]
    report_id = env.client.get(f"/api/v1/cases/{CASE}/runs/{run_id}/reports").json()["items"][0][
        "report"
    ]["bao_cao_id"]
    exported = env.client.get(f"/api/v1/reports/{report_id}/export", params={"format": "json"})
    assert exported.status_code == 200
    assert exported.headers["content-type"].startswith("application/json")
    body = exported.json()
    stamp = body["verification"]
    assert stamp["bao_cao_id"] == report_id and stamp["run_id"] == run_id
    assert stamp["review_revision"] == "none" and stamp["exported_by"] == "USER_TEST"
    # Anyone holding the file can recompute the digest of the stored version.
    stored = env.client.get(f"/api/v1/reports/{report_id}").json()["report"]
    digest = hashlib.sha256(
        json.dumps(stored, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
    assert body["report"] == stored
    assert stamp["report_sha256"] == digest == exported.headers["x-report-sha256"]


def test_the_short_export_is_kept_apart_from_the_full_one(env):
    accepted = start(env.client)
    run_id = accepted["context"]["run_id"]
    report_id = env.client.get(f"/api/v1/cases/{CASE}/runs/{run_id}/reports").json()["items"][0][
        "report"
    ]["bao_cao_id"]
    url = f"/api/v1/reports/{report_id}/export"
    full = env.client.get(url, params={"format": "docx"})
    short = env.client.get(url, params={"format": "docx", "detail": "summary"})
    assert short.status_code == 200 and short.content[:2] == b"PK"
    assert len(short.content) < len(full.content)
    assert "-rut-gon.docx" in short.headers["content-disposition"]
    assert short.headers["x-report-sha256"] == full.headers["x-report-sha256"]
    assert {"docx", "docx-rut-gon"} <= set(env.reports.get(report_id).exports)
    # JSON is the exact stored report whatever the detail; an unknown detail is refused.
    exact = env.client.get(url, params={"format": "json", "detail": "summary"}).json()
    assert exact["report"] == env.client.get(f"/api/v1/reports/{report_id}").json()["report"]
    assert env.client.get(url, params={"detail": "brief"}).status_code == 422
