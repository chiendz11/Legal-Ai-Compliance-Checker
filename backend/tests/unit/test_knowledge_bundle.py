import gzip
import hashlib
import io
import json
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from psycopg.types.json import Jsonb

from legal_checker.modules.legal_knowledge.bundle import (
    BUNDLE_FORMAT,
    METADATA_TABLE_KEYS,
    R15_SNAPSHOT_SHA256,
    KnowledgeBundleError,
    _write_deterministic_gzip,
    download_knowledge_bundle,
    load_and_verify_bundle,
    read_manifest,
    seed_knowledge_bundle,
    sha256_file,
)
from legal_checker.modules.legal_knowledge.repository import TABLE_KEYS, canonical

REPO_ROOT = Path(__file__).resolve().parents[3]
REAL_BUNDLE = REPO_ROOT / "data/private/knowledge/knowledge_r15_v750_20261126.json.gz"
REAL_MANIFEST = REPO_ROOT / "configs/knowledge_r15.json"


def _synthetic_bundle(tmp_path: Path, name: str = "kb.json.gz") -> tuple[Path, dict]:
    tables = {t: [] for t in TABLE_KEYS}
    tables["van_ban_phap_ly"] = [
        {"van_ban_id": "VB1", "ten_van_ban": "Luat Nha o 2023", "so_hieu": "27/2023/QH15"}
    ]
    tables["tieu_chi_danh_gia"] = [
        {
            "tieu_chi_id": "TC1",
            "dieu_kien": {"op": "EQ", "field": "x", "value": 1},
            "can_khac_phuc_json": None,
            "human_verified": True,
        }
    ]
    snapshot_content = {"schema_version": "v7.4.9", "tables": tables}
    snap_sha = hashlib.sha256(canonical(snapshot_content).encode("utf-8")).hexdigest()
    metadata_tables = {t: [] for t in METADATA_TABLE_KEYS}
    metadata_tables["phien_ban_trien_khai"] = [
        {"phien_ban_id": "V750_TEST", "trang_thai": "ACTIVE"}
    ]
    payload = {
        "bundle_format": BUNDLE_FORMAT,
        "revision": "TEST_REV",
        "review_status": "HUMAN_VERIFIED",
        "knowledge_snapshot_sha256": snap_sha,
        "parent_snapshot_sha256": None,
        "snapshot_content": snapshot_content,
        "metadata_tables": metadata_tables,
    }
    path = tmp_path / name
    _write_deterministic_gzip(path, payload)
    return path, payload


def test_load_and_verify_bundle_validations(tmp_path):
    path, payload = _synthetic_bundle(tmp_path)
    file_sha = sha256_file(path)

    loaded = load_and_verify_bundle(
        path,
        expected_file_sha256=file_sha,
        expected_snapshot_sha256=payload["knowledge_snapshot_sha256"],
    )
    assert loaded["revision"] == "TEST_REV"
    assert loaded["_file_sha256"] == file_sha

    with pytest.raises(KnowledgeBundleError, match="file SHA-256 differs"):
        load_and_verify_bundle(path, expected_file_sha256="0" * 64)

    # Tamper canonical snapshot content without updating claimed snapshot SHA
    bad_payload = json.loads(gzip.decompress(path.read_bytes()).decode("utf-8"))
    bad_payload["snapshot_content"]["tables"]["van_ban_phap_ly"][0]["so_hieu"] = "MODIFIED"
    bad_path = tmp_path / "tampered.json.gz"
    _write_deterministic_gzip(bad_path, bad_payload)
    with pytest.raises(KnowledgeBundleError, match="snapshot SHA-256 mismatch"):
        load_and_verify_bundle(bad_path)

    # Missing required engine table
    incomplete = json.loads(gzip.decompress(path.read_bytes()).decode("utf-8"))
    del incomplete["snapshot_content"]["tables"]["quy_tac_quyet_dinh"]
    inc_path = tmp_path / "incomplete.json.gz"
    _write_deterministic_gzip(inc_path, incomplete)
    with pytest.raises(KnowledgeBundleError, match="missing tables: quy_tac_quyet_dinh"):
        load_and_verify_bundle(inc_path)


def test_download_knowledge_bundle_s3_drive_https_and_validation(tmp_path, monkeypatch):
    src_bundle, payload = _synthetic_bundle(tmp_path, "src.json.gz")
    raw_bytes = src_bundle.read_bytes()
    file_sha = sha256_file(src_bundle)
    snap_sha = payload["knowledge_snapshot_sha256"]

    # 1) S3 download with path-style endpoint config
    captured: dict = {}

    class FakeS3Client:
        def head_object(self, Bucket, Key):
            captured["head"] = (Bucket, Key)
            return {"ContentLength": len(raw_bytes)}

        def get_object(self, Bucket, Key):
            captured["get"] = (Bucket, Key)
            return {"Body": io.BytesIO(raw_bytes)}

    fake_boto3 = SimpleNamespace(
        client=lambda service, **kw: (captured.setdefault("boto_kw", kw), FakeS3Client())[1]
    )
    monkeypatch.setitem(sys.modules, "boto3", fake_boto3)

    dest_s3 = tmp_path / "out_s3/kb.json.gz"
    res = download_knowledge_bundle(
        "s3://legal-bucket/knowledge/r15.json.gz",
        dest_s3,
        expected_file_sha256=file_sha,
        expected_snapshot_sha256=snap_sha,
        s3_endpoint_url="http://localstack:4566",
        s3_region="us-east-1",
    )
    assert res["status"] == "downloaded"
    assert captured["head"] == ("legal-bucket", "knowledge/r15.json.gz")
    assert captured["boto_kw"]["endpoint_url"] == "http://localstack:4566"
    assert captured["boto_kw"]["config"].s3["addressing_style"] == "path"

    # Re-running when file already matches returns already_present without downloading
    monkeypatch.setitem(
        sys.modules,
        "boto3",
        SimpleNamespace(client=lambda *a, **kw: pytest.fail("Should not call S3")),
    )
    res_cached = download_knowledge_bundle(
        "s3://legal-bucket/knowledge/r15.json.gz",
        dest_s3,
        expected_file_sha256=file_sha,
        expected_snapshot_sha256=snap_sha,
    )
    assert res_cached["status"] == "already_present"

    # 2) Google Drive download via gdown
    def fake_gdown_download(*, url, output, **kwargs):
        assert "drive.google.com" in url
        Path(output).write_bytes(raw_bytes)
        return output

    monkeypatch.setitem(sys.modules, "gdown", SimpleNamespace(download=fake_gdown_download))
    dest_drive = tmp_path / "out_drive/kb.json.gz"
    res_drive = download_knowledge_bundle(
        "https://drive.google.com/file/d/abc123/view",
        dest_drive,
        expected_file_sha256=file_sha,
    )
    assert res_drive["status"] == "downloaded"

    # 3) Generic HTTPS download via httpx.stream
    @contextmanager
    def fake_stream(method, url, **kwargs):
        assert method == "GET"
        assert url == "https://cdn.example.com/r15.json.gz"
        yield SimpleNamespace(
            raise_for_status=lambda: None,
            iter_bytes=lambda chunk_size=1024: [raw_bytes],
        )

    monkeypatch.setattr("legal_checker.modules.legal_knowledge.bundle.httpx.stream", fake_stream)
    dest_https = tmp_path / "out_https/kb.json.gz"
    res_https = download_knowledge_bundle(
        "https://cdn.example.com/r15.json.gz",
        dest_https,
        expected_file_sha256=file_sha,
    )
    assert res_https["status"] == "downloaded"

    # 4) Error cases: empty URI, insecure http://, oversized payload
    with pytest.raises(KnowledgeBundleError, match="No knowledge bundle URI"):
        download_knowledge_bundle("", tmp_path / "empty.json.gz")
    with pytest.raises(KnowledgeBundleError, match="Unsupported URI scheme"):
        download_knowledge_bundle("http://example.com/kb.json.gz", tmp_path / "http.json.gz")
    with pytest.raises(KnowledgeBundleError, match="exceeds max bundle size"):
        download_knowledge_bundle(
            "https://cdn.example.com/r15.json.gz",
            tmp_path / "oversized.json.gz",
            max_bytes=16,
        )


def test_seed_knowledge_bundle_idempotent_and_upsert_sql(tmp_path, monkeypatch):
    bundle_path, payload = _synthetic_bundle(tmp_path)
    snap_sha = payload["knowledge_snapshot_sha256"]

    monkeypatch.setattr(
        "legal_checker.modules.legal_knowledge.bundle.upgrade_database",
        lambda url: None,
    )

    # Case 1: already seeded short-circuits without writes
    class AlreadySeededConn:
        def execute(self, query, params=None):
            q = str(query)
            if "FROM knowledge.knowledge_snapshots" in q:
                return SimpleNamespace(fetchone=lambda: {"review_status": "HUMAN_VERIFIED"})
            if "FROM knowledge.van_ban_phap_ly" in q:
                return SimpleNamespace(fetchone=lambda: {"c": 1})
            if "FROM knowledge.tieu_chi_danh_gia" in q:
                return SimpleNamespace(fetchone=lambda: {"c": 1})
            if "FROM knowledge.phien_ban_trien_khai" in q:
                return SimpleNamespace(fetchone=lambda: {"c": 1})
            return SimpleNamespace(fetchone=lambda: None)

    @contextmanager
    def fake_connect_already(url):
        yield AlreadySeededConn()

    monkeypatch.setattr(
        "legal_checker.modules.legal_knowledge.bundle.connect_postgres",
        fake_connect_already,
    )
    res_skip = seed_knowledge_bundle("postgresql://u:p@localhost:5433/db", bundle_path)
    assert res_skip["status"] == "already_seeded"
    assert res_skip["knowledge_snapshot_sha256"] == snap_sha
    assert res_skip["inserted_or_updated"] == 0

    # Case 2: fresh DB upserts rows with Jsonb wrapping + ON CONFLICT + snapshot insert
    recorded_exec: list[tuple[str, object]] = []
    inserted_snapshot = {"present": False}

    class FreshCursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def executemany(self, stmt, params):
            recorded_exec.append((repr(stmt), params))

    class FreshConn:
        def cursor(self):
            return FreshCursor()

        def execute(self, query, params=None):
            q = str(query)
            if "INSERT INTO knowledge.knowledge_snapshots" in q:
                inserted_snapshot["present"] = True
                return SimpleNamespace(fetchone=lambda: None)
            if "FROM knowledge.knowledge_snapshots" in q:
                row = {"review_status": "HUMAN_VERIFIED"} if inserted_snapshot["present"] else None
                return SimpleNamespace(fetchone=lambda: row)
            recorded_exec.append((q, params))
            return SimpleNamespace(fetchone=lambda: None)

    @contextmanager
    def fake_connect_fresh(url):
        yield FreshConn()

    monkeypatch.setattr(
        "legal_checker.modules.legal_knowledge.bundle.connect_postgres",
        fake_connect_fresh,
    )
    res_seed = seed_knowledge_bundle("postgresql://u:p@localhost:5433/db", bundle_path)
    assert res_seed["status"] == "seeded"
    assert res_seed["inserted_or_updated"] == 3
    assert inserted_snapshot["present"] is True

    tc_execs = [p for sql_str, p in recorded_exec if "tieu_chi_danh_gia" in sql_str]
    assert len(tc_execs) == 1
    tc_row_params = tc_execs[0][0]
    assert any(isinstance(val, Jsonb) for val in tc_row_params)


@pytest.mark.skipif(
    not REAL_BUNDLE.is_file() or not REAL_MANIFEST.is_file(),
    reason="Private R15 exported bundle not present in workspace",
)
def test_exported_real_r15_bundle_matches_manifest():
    manifest = read_manifest(REAL_MANIFEST)
    bundle = load_and_verify_bundle(
        REAL_BUNDLE,
        expected_file_sha256=manifest["bundle"]["sha256"],
        expected_snapshot_sha256=R15_SNAPSHOT_SHA256,
    )
    assert bundle["revision"] == "V750_CATALOG_R15_20261126"
    assert len(bundle["snapshot_content"]["tables"]["van_ban_phap_ly"]) == 67
    assert len(bundle["snapshot_content"]["tables"]["quan_he_van_ban"]) == 35
    assert len(bundle["snapshot_content"]["tables"]["tieu_chi_danh_gia"]) == 479
    assert len(bundle["metadata_tables"]["phien_ban_trien_khai"]) >= 1
