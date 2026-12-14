"""Standalone R15 legal knowledge bundle: export, pull (Drive/S3/HTTPS), verify & seed."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
import shutil
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from typing import Any
from urllib.parse import urlparse

import httpx
from botocore.config import Config as BotoConfig
from dotenv import load_dotenv
from psycopg import sql
from psycopg.types.json import Jsonb

from legal_checker.core.postgres import connect_postgres
from legal_checker.migrations.manager import upgrade_database
from legal_checker.modules.legal_knowledge.repository import TABLE_KEYS, canonical

BUNDLE_FORMAT = 1
R15_SNAPSHOT_SHA256 = "b4b5598922f0c705c1d57eaf735e4109fa75b20af630745d1d364ffa06304505"
DEFAULT_MAX_BUNDLE_BYTES = 50 * 1024 * 1024
_ALLOWED_REVIEW_STATUSES = frozenset({"DEV_UNVERIFIED", "SOURCE_CHECKED", "HUMAN_VERIFIED"})
_IDENTIFIER_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

METADATA_TABLE_KEYS: dict[str, str] = {
    "phien_ban_trien_khai": "phien_ban_id",
    "duyet_tri_thuc": "duyet_id",
    "nhat_ky_ra_soat": "ra_soat_id",
    "khoang_trong_tri_thuc": "gap_id",
}

JSONB_COLUMNS: dict[str, tuple[str, ...]] = {
    "pham_vi_ap_dung": ("dieu_kien_json",),
    "ngoai_le_ap_dung": ("dieu_kien_json",),
    "tieu_chi_danh_gia": ("dieu_kien", "can_khac_phuc_json"),
    "quy_tac_quyet_dinh": ("dieu_kien_json",),
    "chinh_sach_bang_chung": ("dieu_kien_json",),
    "quy_tac_tong_hop": ("dieu_kien_json", "thu_tu_uu_tien_json"),
    "quy_tac_rui_ro": ("trigger_json",),
    "danh_muc_khuyen_nghi": ("required_elements_json", "gioi_han_sinh_json"),
}


class KnowledgeBundleError(ValueError):
    """Raised when a knowledge bundle or manifest fails validation or retrieval."""


def sha256_file(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(block)
    return hasher.hexdigest()


def _validate_sha256(value: str, label: str) -> str:
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise KnowledgeBundleError(f"Invalid SHA-256 for {label}")
    return value


def read_manifest(path: Path) -> dict[str, Any]:
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest.get("manifest_version") != 1:
        raise KnowledgeBundleError("Unsupported knowledge manifest version")
    _validate_sha256(
        manifest.get("knowledge_snapshot_sha256", ""), "knowledge_snapshot_sha256"
    )
    bundle = manifest.get("bundle")
    if not isinstance(bundle, dict) or not bundle.get("filename"):
        raise KnowledgeBundleError("Manifest missing bundle specification")
    _validate_sha256(bundle.get("sha256", ""), "bundle.sha256")
    if not isinstance(bundle.get("bytes"), int) or bundle["bytes"] <= 0:
        raise KnowledgeBundleError("Manifest contains invalid bundle.bytes")
    if not manifest.get("destination"):
        raise KnowledgeBundleError("Manifest missing destination path")
    return manifest


def _normalize_json_ready(obj: Any) -> Any:
    return json.loads(canonical(obj))


def _write_deterministic_gzip(path: Path, payload: dict[str, Any]) -> None:
    if path.is_symlink():
        raise KnowledgeBundleError(f"Refusing to overwrite symlink: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    raw_bytes = json.dumps(
        payload,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    with NamedTemporaryFile(
        mode="wb", dir=path.parent, prefix=".knowledge_", suffix=".tmp", delete=False
    ) as tmp:
        tmp_path = Path(tmp.name)
        try:
            with gzip.GzipFile(filename="", mode="wb", fileobj=tmp, mtime=0) as gz:
                gz.write(raw_bytes)
            tmp.flush()
            os.fsync(tmp.fileno())
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
    tmp_path.replace(path)


def load_and_verify_bundle(
    bundle_path: Path,
    *,
    expected_file_sha256: str | None = None,
    expected_snapshot_sha256: str | None = None,
) -> dict[str, Any]:
    """Load a `.json` or `.json.gz` knowledge bundle and verify file & content SHA-256."""
    if bundle_path.is_symlink() or not bundle_path.is_file():
        raise KnowledgeBundleError(f"Knowledge bundle not found: {bundle_path}")
    actual_file_sha = sha256_file(bundle_path)
    if expected_file_sha256:
        _validate_sha256(expected_file_sha256, "expected_file_sha256")
        if actual_file_sha != expected_file_sha256:
            raise KnowledgeBundleError(
                f"Knowledge bundle file SHA-256 differs from manifest ({actual_file_sha})"
            )
    try:
        if bundle_path.name.endswith(".gz") or bundle_path.read_bytes()[:2] == b"\x1f\x8b":
            with gzip.open(bundle_path, "rt", encoding="utf-8") as stream:
                bundle = json.load(stream)
        else:
            bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise KnowledgeBundleError(f"Invalid knowledge bundle format: {exc}") from exc

    if not isinstance(bundle, dict) or bundle.get("bundle_format") != BUNDLE_FORMAT:
        raise KnowledgeBundleError("Unsupported knowledge bundle_format")
    review_status = bundle.get("review_status")
    if review_status not in _ALLOWED_REVIEW_STATUSES:
        raise KnowledgeBundleError(f"Unsupported review_status: {review_status}")
    snapshot = bundle.get("snapshot_content")
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("tables"), dict):
        raise KnowledgeBundleError("Knowledge bundle missing snapshot_content.tables")
    missing_tables = [t for t in TABLE_KEYS if t not in snapshot["tables"]]
    if missing_tables:
        raise KnowledgeBundleError(f"Knowledge bundle missing tables: {', '.join(missing_tables)}")
    metadata_tables = bundle.get("metadata_tables", {})
    if not isinstance(metadata_tables, dict):
        raise KnowledgeBundleError("Invalid metadata_tables in bundle")

    claimed_sha = _validate_sha256(
        bundle.get("knowledge_snapshot_sha256", ""), "bundle.knowledge_snapshot_sha256"
    )
    computed_sha = hashlib.sha256(canonical(snapshot).encode("utf-8")).hexdigest()
    if computed_sha != claimed_sha:
        raise KnowledgeBundleError(
            f"Bundle snapshot SHA-256 mismatch: expected {claimed_sha}, got {computed_sha}"
        )
    if expected_snapshot_sha256:
        _validate_sha256(expected_snapshot_sha256, "expected_snapshot_sha256")
        if computed_sha != expected_snapshot_sha256:
            raise KnowledgeBundleError(
                f"Snapshot SHA-256 mismatch: expected {expected_snapshot_sha256}, "
                f"got {computed_sha}"
            )
    bundle["_file_sha256"] = actual_file_sha
    bundle["_file_bytes"] = bundle_path.stat().st_size
    return bundle


def export_from_workbook(
    workbook_path: Path,
    output_path: Path,
    *,
    apply_r15: bool = True,
) -> dict[str, Any]:
    """Export ONLY the 22 `knowledge.*` tables from an Excel workbook into a standalone bundle."""
    from devtools.database_schema import TABLES
    from devtools.workbook_stream import StreamWorkbook

    if not workbook_path.is_file():
        raise KnowledgeBundleError(f"Workbook not found: {workbook_path}")

    engine_tables: dict[str, list[dict[str, Any]]] = {}
    metadata_tables: dict[str, list[dict[str, Any]]] = {}
    with StreamWorkbook(workbook_path) as workbook:
        for table in TABLES:
            if table.schema != "knowledge":
                continue
            rows = list(workbook.records(table.name, table))
            rows.sort(key=lambda row, pk=table.primary_key: row[pk])
            if table.name in TABLE_KEYS:
                engine_tables[table.name] = rows
            elif table.name in METADATA_TABLE_KEYS:
                metadata_tables[table.name] = rows

    base_snapshot = _normalize_json_ready({"schema_version": "v7.4.9", "tables": engine_tables})
    if apply_r15:
        from legal_checker.modules.legal_knowledge.catalog_r15_revision import (
            REVISION,
            revised_content,
        )

        snapshot_content = _normalize_json_ready(revised_content(base_snapshot))
        revision = REVISION
        review_status = "HUMAN_VERIFIED"
        parent_sha = hashlib.sha256(canonical(base_snapshot).encode("utf-8")).hexdigest()
    else:
        snapshot_content = base_snapshot
        revision = "V750_BASE_WORKBOOK"
        review_status = "HUMAN_VERIFIED"
        parent_sha = None

    snapshot_sha = hashlib.sha256(canonical(snapshot_content).encode("utf-8")).hexdigest()
    payload = {
        "bundle_format": BUNDLE_FORMAT,
        "revision": revision,
        "review_status": review_status,
        "knowledge_snapshot_sha256": snapshot_sha,
        "parent_snapshot_sha256": parent_sha,
        "snapshot_content": snapshot_content,
        "metadata_tables": _normalize_json_ready(metadata_tables),
    }
    _write_deterministic_gzip(output_path, payload)
    file_sha = sha256_file(output_path)
    return {
        "status": "exported",
        "source": "workbook",
        "output_path": str(output_path.resolve()),
        "bytes": output_path.stat().st_size,
        "file_sha256": file_sha,
        "revision": revision,
        "review_status": review_status,
        "knowledge_snapshot_sha256": snapshot_sha,
        "table_counts": {k: len(v) for k, v in snapshot_content["tables"].items()},
        "metadata_counts": {k: len(v) for k, v in payload["metadata_tables"].items()},
    }


def export_from_database(
    database_url: str,
    output_path: Path,
    *,
    snapshot_sha256: str = R15_SNAPSHOT_SHA256,
) -> dict[str, Any]:
    """Export a PostgreSQL knowledge snapshot and metadata tables into a standalone bundle."""
    _validate_sha256(snapshot_sha256, "snapshot_sha256")
    with connect_postgres(database_url) as connection:
        snap = connection.execute(
            "SELECT content, review_status FROM knowledge.knowledge_snapshots WHERE sha256=%s",
            (snapshot_sha256,),
        ).fetchone()
        if snap is None:
            raise KnowledgeBundleError(
                f"Snapshot {snapshot_sha256} not found in knowledge.knowledge_snapshots"
            )
        metadata_tables = {
            name: connection.execute(
                sql.SQL("SELECT * FROM {} ORDER BY {}").format(
                    sql.Identifier("knowledge", name), sql.Identifier(pk)
                )
            ).fetchall()
            for name, pk in METADATA_TABLE_KEYS.items()
        }

    snapshot_content = _normalize_json_ready(snap["content"])
    computed_sha = hashlib.sha256(canonical(snapshot_content).encode("utf-8")).hexdigest()
    if computed_sha != snapshot_sha256:
        raise KnowledgeBundleError("Stored DB snapshot checksum is invalid")
    payload = {
        "bundle_format": BUNDLE_FORMAT,
        "revision": snapshot_content.get("catalog_revision", "CUSTOM"),
        "review_status": snap["review_status"],
        "knowledge_snapshot_sha256": snapshot_sha256,
        "parent_snapshot_sha256": snapshot_content.get("parent_snapshot_sha256"),
        "snapshot_content": snapshot_content,
        "metadata_tables": _normalize_json_ready(metadata_tables),
    }
    _write_deterministic_gzip(output_path, payload)
    return {
        "status": "exported",
        "source": "database",
        "output_path": str(output_path.resolve()),
        "bytes": output_path.stat().st_size,
        "file_sha256": sha256_file(output_path),
        "revision": payload["revision"],
        "review_status": payload["review_status"],
        "knowledge_snapshot_sha256": snapshot_sha256,
        "table_counts": {k: len(v) for k, v in snapshot_content["tables"].items()},
        "metadata_counts": {k: len(v) for k, v in payload["metadata_tables"].items()},
    }


def _s3_client(*, endpoint_url: str | None = None, region_name: str | None = None):
    import boto3

    kwargs: dict[str, Any] = {}
    if region_name:
        kwargs["region_name"] = region_name
    if endpoint_url:
        kwargs["endpoint_url"] = endpoint_url
        kwargs["config"] = BotoConfig(s3={"addressing_style": "path"})
    return boto3.client("s3", **kwargs)


def _download_from_s3(
    bucket: str,
    key: str,
    target: Path,
    *,
    max_bytes: int,
    endpoint_url: str | None = None,
    region_name: str | None = None,
) -> None:
    if not bucket or not key:
        raise KnowledgeBundleError("Invalid S3 URI; expected s3://<bucket>/<key>")
    client = _s3_client(endpoint_url=endpoint_url, region_name=region_name)
    head = client.head_object(Bucket=bucket, Key=key)
    length = int(head.get("ContentLength", 0))
    if length <= 0 or length > max_bytes:
        raise KnowledgeBundleError(
            f"S3 object size ({length} bytes) exceeds limit ({max_bytes} bytes)"
        )
    obj = client.get_object(Bucket=bucket, Key=key)
    body = obj["Body"]
    written = 0
    with target.open("wb") as out:
        for chunk in iter(lambda: body.read(1024 * 1024), b""):
            written += len(chunk)
            if written > max_bytes:
                raise KnowledgeBundleError("Downloaded S3 stream exceeds max bundle size")
            out.write(chunk)


def _download_from_drive(url: str, target: Path, *, max_bytes: int) -> None:
    try:
        import gdown
    except ImportError as exc:
        raise KnowledgeBundleError(
            "Install dataset tools for Google Drive downloads: "
            "pip install -e './backend[dataset]' -c constraints.txt"
        ) from exc

    def _progress(size: int, _total: int | None) -> None:
        if size > max_bytes:
            raise KnowledgeBundleError("Google Drive download exceeds max bundle size")

    try:
        result = gdown.download(
            url=url,
            output=str(target),
            use_cookies=False,
            quiet=False,
            timeout=60,
            retries=2,
            progress=_progress,
        )
    except Exception as exc:
        raise KnowledgeBundleError(
            f"Google Drive download failed ({exc}). "
            "Download manually in browser and pass --file <path>."
        ) from exc
    if not result or not target.is_file() or target.stat().st_size == 0:
        raise KnowledgeBundleError("Google Drive did not return a valid knowledge bundle file")


def _download_from_https(url: str, target: Path, *, max_bytes: int) -> None:
    written = 0
    with httpx.stream(
        "GET",
        url,
        follow_redirects=True,
        timeout=60.0,
        headers={"User-Agent": "LegalChecker-Knowledge/1.0"},
    ) as response:
        response.raise_for_status()
        with target.open("wb") as out:
            for chunk in response.iter_bytes(chunk_size=1024 * 1024):
                written += len(chunk)
                if written > max_bytes:
                    raise KnowledgeBundleError("HTTPS download exceeds max bundle size")
                out.write(chunk)


def download_knowledge_bundle(
    uri: str,
    output_path: Path,
    *,
    expected_file_sha256: str | None = None,
    expected_snapshot_sha256: str | None = None,
    max_bytes: int = DEFAULT_MAX_BUNDLE_BYTES,
    s3_endpoint_url: str | None = None,
    s3_region: str | None = None,
) -> dict[str, Any]:
    """Download and verify a knowledge bundle from Google Drive, AWS S3 (`s3://`), or HTTPS."""
    if not uri or not uri.strip():
        raise KnowledgeBundleError(
            "No knowledge bundle URI configured. Set KNOWLEDGE_BUNDLE_URI, pass --uri, "
            "or pass --file <local_bundle.json.gz>."
        )
    if output_path.is_symlink():
        raise KnowledgeBundleError(f"Output path must not be a symlink: {output_path}")
    if output_path.is_file() and expected_file_sha256:
        if sha256_file(output_path) == expected_file_sha256:
            bundle = load_and_verify_bundle(
                output_path,
                expected_file_sha256=expected_file_sha256,
                expected_snapshot_sha256=expected_snapshot_sha256,
            )
            return {
                "status": "already_present",
                "output_path": str(output_path.resolve()),
                "bytes": bundle["_file_bytes"],
                "file_sha256": bundle["_file_sha256"],
                "knowledge_snapshot_sha256": bundle["knowledge_snapshot_sha256"],
            }

    parsed = urlparse(uri.strip())
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(
        dir=output_path.parent, prefix=".knowledge_dl_", suffix=".tmp", delete=False
    ) as tmp:
        tmp_path = Path(tmp.name)

    try:
        if parsed.scheme == "s3":
            _download_from_s3(
                parsed.netloc,
                parsed.path.lstrip("/"),
                tmp_path,
                max_bytes=max_bytes,
                endpoint_url=s3_endpoint_url,
                region_name=s3_region,
            )
        elif parsed.scheme == "https":
            if parsed.hostname in {"drive.google.com", "docs.google.com"}:
                _download_from_drive(uri.strip(), tmp_path, max_bytes=max_bytes)
            else:
                _download_from_https(uri.strip(), tmp_path, max_bytes=max_bytes)
        else:
            raise KnowledgeBundleError(
                f"Unsupported URI scheme {parsed.scheme!r}; use s3:// or https://"
            )

        bundle = load_and_verify_bundle(
            tmp_path,
            expected_file_sha256=expected_file_sha256,
            expected_snapshot_sha256=expected_snapshot_sha256,
        )
        tmp_path.replace(output_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    return {
        "status": "downloaded",
        "uri": uri.strip(),
        "output_path": str(output_path.resolve()),
        "bytes": bundle["_file_bytes"],
        "file_sha256": bundle["_file_sha256"],
        "knowledge_snapshot_sha256": bundle["knowledge_snapshot_sha256"],
    }


def _wrap_column_value(table_name: str, col_name: str, value: Any) -> Any:
    if value is None:
        return None
    if col_name in JSONB_COLUMNS.get(table_name, ()):
        parsed = json.loads(value) if isinstance(value, str) else value
        return Jsonb(parsed)
    if isinstance(value, (date, datetime, Decimal)):
        return value
    return value


def _upsert_rows(connection, table_name: str, primary_key: str, rows: list[dict[str, Any]]) -> int:
    if not rows:
        return 0
    if not _IDENTIFIER_RE.fullmatch(table_name) or not _IDENTIFIER_RE.fullmatch(primary_key):
        raise KnowledgeBundleError(f"Invalid SQL identifier for {table_name}")
    columns = list(rows[0].keys())
    for col in columns:
        if not _IDENTIFIER_RE.fullmatch(col):
            raise KnowledgeBundleError(f"Invalid column identifier {table_name}.{col}")
    if primary_key not in columns:
        raise KnowledgeBundleError(f"Missing primary key {primary_key} in {table_name}")

    non_pk_cols = [col for col in columns if col != primary_key]
    col_idents = [sql.Identifier(col) for col in columns]
    placeholders = [sql.Placeholder() for _ in columns]
    target = sql.Identifier("knowledge", table_name)

    if non_pk_cols:
        assignments = sql.SQL(", ").join(
            sql.SQL("{} = EXCLUDED.{}").format(sql.Identifier(col), sql.Identifier(col))
            for col in non_pk_cols
        )
        statement = sql.SQL(
            "INSERT INTO {} ({}) VALUES ({}) ON CONFLICT ({}) DO UPDATE SET {}"
        ).format(
            target,
            sql.SQL(", ").join(col_idents),
            sql.SQL(", ").join(placeholders),
            sql.Identifier(primary_key),
            assignments,
        )
    else:
        statement = sql.SQL(
            "INSERT INTO {} ({}) VALUES ({}) ON CONFLICT ({}) DO NOTHING"
        ).format(
            target,
            sql.SQL(", ").join(col_idents),
            sql.SQL(", ").join(placeholders),
            sql.Identifier(primary_key),
        )

    params = [
        tuple(_wrap_column_value(table_name, col, row.get(col)) for col in columns)
        for row in rows
    ]
    with connection.cursor() as cursor:
        cursor.executemany(statement, params)
    return len(rows)


def seed_knowledge_bundle(
    database_url: str,
    bundle_path: Path,
    *,
    expected_file_sha256: str | None = None,
    expected_snapshot_sha256: str | None = None,
    run_migrations: bool = True,
) -> dict[str, Any]:
    """Idempotently seed ONLY `knowledge.*` tables + snapshot from a verified bundle."""
    bundle = load_and_verify_bundle(
        bundle_path,
        expected_file_sha256=expected_file_sha256,
        expected_snapshot_sha256=expected_snapshot_sha256,
    )
    snapshot = bundle["snapshot_content"]
    snapshot_sha = bundle["knowledge_snapshot_sha256"]
    review_status = bundle["review_status"]
    engine_tables: dict[str, list[dict[str, Any]]] = snapshot["tables"]
    metadata_tables: dict[str, list[dict[str, Any]]] = bundle.get("metadata_tables", {})

    if run_migrations:
        upgrade_database(database_url)

    with connect_postgres(database_url) as connection:
        connection.execute("SELECT pg_advisory_xact_lock(743250)")
        existing = connection.execute(
            "SELECT review_status FROM knowledge.knowledge_snapshots WHERE sha256=%s",
            (snapshot_sha,),
        ).fetchone()
        if existing is not None:
            if existing["review_status"] != review_status:
                raise KnowledgeBundleError(
                    "Existing immutable snapshot has conflicting review_status"
                )
            doc_count = connection.execute(
                "SELECT count(*) AS c FROM knowledge.van_ban_phap_ly"
            ).fetchone()["c"]
            crit_count = connection.execute(
                "SELECT count(*) AS c FROM knowledge.tieu_chi_danh_gia"
            ).fetchone()["c"]
            rel_count = connection.execute(
                "SELECT count(*) AS c FROM knowledge.phien_ban_trien_khai"
            ).fetchone()["c"]
            if (
                doc_count >= len(engine_tables["van_ban_phap_ly"])
                and crit_count >= len(engine_tables["tieu_chi_danh_gia"])
                and rel_count >= len(metadata_tables.get("phien_ban_trien_khai", []))
            ):
                return {
                    "status": "already_seeded",
                    "revision": bundle.get("revision"),
                    "knowledge_snapshot_sha256": snapshot_sha,
                    "review_status": review_status,
                    "inserted_or_updated": 0,
                }

        table_counts: dict[str, int] = {}
        for table_name, pk in TABLE_KEYS.items():
            table_counts[table_name] = _upsert_rows(
                connection, table_name, pk, engine_tables[table_name]
            )

        metadata_counts: dict[str, int] = {}
        for table_name, pk in METADATA_TABLE_KEYS.items():
            metadata_counts[table_name] = _upsert_rows(
                connection, table_name, pk, metadata_tables.get(table_name, [])
            )

        connection.execute("SET CONSTRAINTS ALL IMMEDIATE")
        connection.execute(
            """INSERT INTO knowledge.knowledge_snapshots
                (sha256, schema_version, content, review_status)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (sha256) DO NOTHING""",
            (snapshot_sha, snapshot["schema_version"], Jsonb(snapshot), review_status),
        )
        stored = connection.execute(
            "SELECT review_status FROM knowledge.knowledge_snapshots WHERE sha256=%s",
            (snapshot_sha,),
        ).fetchone()
        if stored is None or stored["review_status"] != review_status:
            raise KnowledgeBundleError("Existing immutable snapshot has conflicting metadata")

    return {
        "status": "seeded",
        "revision": bundle.get("revision"),
        "knowledge_snapshot_sha256": snapshot_sha,
        "review_status": review_status,
        "inserted_or_updated": sum(table_counts.values()) + sum(metadata_counts.values()),
        "table_counts": table_counts,
        "metadata_counts": metadata_counts,
    }


def _install_local_archive(
    source_file: Path, destination: Path, manifest: dict[str, Any]
) -> dict[str, Any]:
    bundle = load_and_verify_bundle(
        source_file,
        expected_file_sha256=manifest["bundle"]["sha256"],
        expected_snapshot_sha256=manifest["knowledge_snapshot_sha256"],
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    if source_file.resolve() != destination.resolve():
        shutil.copy2(source_file, destination)
    return {
        "status": "installed_from_file",
        "output_path": str(destination.resolve()),
        "bytes": bundle["_file_bytes"],
        "file_sha256": bundle["_file_sha256"],
        "knowledge_snapshot_sha256": bundle["knowledge_snapshot_sha256"],
    }


def _repo_root() -> Path:
    for start in (Path.cwd().resolve(), Path(__file__).resolve().parent):
        for candidate in (start, *start.parents):
            if (candidate / "configs" / "knowledge_r15.json").is_file() or (
                candidate / ".env.example"
            ).is_file():
                return candidate
    return Path.cwd().resolve()


def main(argv: list[str] | None = None) -> int:
    repo_root = _repo_root()
    load_dotenv(repo_root / ".env", override=False)
    default_manifest = repo_root / "configs/knowledge_r15.json"

    parser = argparse.ArgumentParser(description="Manage standalone Legal Knowledge R15 bundles")
    sub = parser.add_subparsers(dest="command", required=True)

    exp = sub.add_parser("export", help="Export knowledge.* tables from workbook or DB")
    exp_src = exp.add_mutually_exclusive_group(required=True)
    exp_src.add_argument("--workbook", type=Path)
    exp_src.add_argument("--database-url")
    exp.add_argument(
        "--output",
        type=Path,
        default=repo_root / "data/private/knowledge/knowledge_r15_v750_20261126.json.gz",
    )
    exp.add_argument("--snapshot-sha256", default=R15_SNAPSHOT_SHA256)
    exp.add_argument("--no-r15", action="store_true")

    pull = sub.add_parser("pull", help="Download and verify knowledge bundle from Drive/S3/HTTPS")
    pull.add_argument("--manifest", type=Path, default=default_manifest)
    pull.add_argument("--uri")
    pull.add_argument("--file", type=Path, help="Install from an already-downloaded local bundle")
    pull.add_argument("--output", type=Path)

    chk = sub.add_parser("check", help="Verify local knowledge bundle against manifest")
    chk.add_argument("--manifest", type=Path, default=default_manifest)
    chk.add_argument("--bundle", type=Path)

    seed = sub.add_parser("seed", help="Seed verified knowledge.* tables into PostgreSQL")
    seed.add_argument("--database-url", default=os.getenv("DATABASE_URL"))
    seed.add_argument("--manifest", type=Path, default=default_manifest)
    seed.add_argument("--bundle", type=Path, default=os.getenv("KNOWLEDGE_BUNDLE_PATH"))
    seed.add_argument("--uri", default=os.getenv("KNOWLEDGE_BUNDLE_URI"))
    seed.add_argument("--skip-migrations", action="store_true")

    args = parser.parse_args(argv)
    try:
        if args.command == "export":
            if args.workbook is not None:
                result = export_from_workbook(
                    args.workbook, args.output, apply_r15=not args.no_r15
                )
            else:
                result = export_from_database(
                    args.database_url, args.output, snapshot_sha256=args.snapshot_sha256
                )
        elif args.command == "pull":
            manifest = read_manifest(args.manifest)
            dest = args.output or (repo_root / manifest["destination"])
            if args.file is not None:
                result = _install_local_archive(args.file, dest, manifest)
            else:
                uri = (
                    args.uri
                    or os.getenv("KNOWLEDGE_BUNDLE_URI")
                    or manifest["bundle"].get("url", "")
                )
                result = download_knowledge_bundle(
                    uri,
                    dest,
                    expected_file_sha256=manifest["bundle"]["sha256"],
                    expected_snapshot_sha256=manifest["knowledge_snapshot_sha256"],
                    s3_endpoint_url=os.getenv("S3_ENDPOINT_URL") or None,
                    s3_region=os.getenv("S3_REGION") or None,
                )
        elif args.command == "check":
            manifest = read_manifest(args.manifest)
            bundle_path = args.bundle or (
                repo_root / (os.getenv("KNOWLEDGE_BUNDLE_PATH") or manifest["destination"])
            )
            bundle = load_and_verify_bundle(
                bundle_path,
                expected_file_sha256=manifest["bundle"]["sha256"],
                expected_snapshot_sha256=manifest["knowledge_snapshot_sha256"],
            )
            result = {
                "status": "verified",
                "bundle_path": str(bundle_path.resolve()),
                "bytes": bundle["_file_bytes"],
                "file_sha256": bundle["_file_sha256"],
                "revision": bundle.get("revision"),
                "knowledge_snapshot_sha256": bundle["knowledge_snapshot_sha256"],
                "review_status": bundle["review_status"],
                "database_changed": False,
            }
        else:
            if not args.database_url:
                raise KnowledgeBundleError("Provide --database-url or set DATABASE_URL")
            manifest = read_manifest(args.manifest) if args.manifest.is_file() else None
            exp_file_sha = manifest["bundle"]["sha256"] if manifest else None
            exp_snap_sha = (
                manifest["knowledge_snapshot_sha256"] if manifest else R15_SNAPSHOT_SHA256
            )
            if args.bundle is not None:
                bundle_path = Path(args.bundle)
                if not bundle_path.is_absolute() and not bundle_path.exists():
                    bundle_path = repo_root / bundle_path
                if not bundle_path.is_file():
                    uri = args.uri or (manifest["bundle"].get("url", "") if manifest else "")
                    if uri:
                        download_knowledge_bundle(
                            uri,
                            bundle_path,
                            expected_file_sha256=exp_file_sha,
                            expected_snapshot_sha256=exp_snap_sha,
                            s3_endpoint_url=os.getenv("S3_ENDPOINT_URL") or None,
                            s3_region=os.getenv("S3_REGION") or None,
                        )
                    else:
                        raise KnowledgeBundleError(
                            f"Knowledge bundle not found at {bundle_path}. "
                            "Run `python -m scripts.knowledge pull` or set KNOWLEDGE_BUNDLE_URI."
                        )
                result = seed_knowledge_bundle(
                    args.database_url,
                    bundle_path,
                    expected_file_sha256=exp_file_sha,
                    expected_snapshot_sha256=exp_snap_sha,
                    run_migrations=not args.skip_migrations,
                )
            elif args.uri or (manifest and manifest["bundle"].get("url")):
                uri = args.uri or manifest["bundle"]["url"]
                with TemporaryDirectory(prefix="knowledge_seed_") as tmp_dir:
                    tmp_bundle = Path(tmp_dir) / (
                        manifest["bundle"]["filename"] if manifest else "knowledge.json.gz"
                    )
                    download_knowledge_bundle(
                        uri,
                        tmp_bundle,
                        expected_file_sha256=exp_file_sha,
                        expected_snapshot_sha256=exp_snap_sha,
                        s3_endpoint_url=os.getenv("S3_ENDPOINT_URL") or None,
                        s3_region=os.getenv("S3_REGION") or None,
                    )
                    result = seed_knowledge_bundle(
                        args.database_url,
                        tmp_bundle,
                        expected_file_sha256=exp_file_sha,
                        expected_snapshot_sha256=exp_snap_sha,
                        run_migrations=not args.skip_migrations,
                    )
            else:
                default_bundle = repo_root / (
                    manifest["destination"]
                    if manifest
                    else "data/private/knowledge/knowledge_r15_v750_20261126.json.gz"
                )
                if not default_bundle.is_file():
                    raise KnowledgeBundleError(
                        f"Knowledge bundle not found at {default_bundle}. "
                        "Run `python -m scripts.knowledge pull` or pass --bundle / --uri."
                    )
                result = seed_knowledge_bundle(
                    args.database_url,
                    default_bundle,
                    expected_file_sha256=exp_file_sha,
                    expected_snapshot_sha256=exp_snap_sha,
                    run_migrations=not args.skip_migrations,
                )
    except (KnowledgeBundleError, OSError, KeyError, ValueError) as exc:
        parser.exit(1, f"Knowledge bundle error: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
