"""Local PostgreSQL schema and workbook seed CLI. Run from repository root."""

import argparse
import json
import os
from pathlib import Path

import psycopg
from devtools.database_schema import TABLES
from devtools.database_seed import database_counts, read_workbook, seed_database
from devtools.database_update import update_database
from dotenv import load_dotenv
from legal_checker.core.postgres import connect_postgres
from legal_checker.migrations.manager import upgrade_database
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

DEFAULT_DATABASE_URL = "postgresql://legal_checker:legal_checker_local_only@127.0.0.1:5433/legal_checker_dev_pdfv4r2_20261110"


def main() -> None:
    load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=False)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--database-url", default=os.environ.get("DATABASE_URL", DEFAULT_DATABASE_URL)
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="Create database if absent and upgrade Alembic to head")
    for command in ("seed", "preview"):
        child = commands.add_parser(command)
        child.add_argument("--workbook", type=Path, default=os.environ.get("SEED_WORKBOOK_PATH"))
    update = commands.add_parser(
        "update", help="Upgrade matching baseline rows; preserve run history"
    )
    update.add_argument("--previous-workbook", type=Path, required=True)
    update.add_argument("--workbook", type=Path, default=os.environ.get("SEED_WORKBOOK_PATH"))
    update.add_argument("--legal-knowledge-version")
    update.add_argument("--knowledge-snapshot-sha256")
    update.add_argument("--dry-run", action="store_true", help="Plan in a rolled-back transaction")
    commands.add_parser("check", help="Show record counts and sample case IDs")
    seed_kb = commands.add_parser(
        "seed-knowledge",
        help="Idempotently seed ONLY the R15 legal knowledge base (no mock contracts or QA tables)",
    )
    seed_kb.add_argument(
        "--bundle",
        type=Path,
        default=os.environ.get("KNOWLEDGE_BUNDLE_PATH"),
        help="Path to local knowledge_r15_v750_20261126.json.gz bundle",
    )
    seed_kb.add_argument(
        "--uri",
        default=os.environ.get("KNOWLEDGE_BUNDLE_URI"),
        help="Google Drive HTTPS, generic HTTPS, or AWS s3://bundle-uri",
    )
    seed_kb.add_argument(
        "--manifest",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "configs/knowledge_r15.json",
    )
    commands.add_parser("align-runtime", help="Create additive TEAM catalog revision for runtime")
    commands.add_parser(
        "apply-r15",
        help="Create additive R15 legal catalog revision (closes expired statutes & adds 2005-2026 refs)",
    )
    defaults = commands.add_parser(
        "align-content-defaults", help="Create source-checked Civil Code default-rule revision"
    )
    defaults.add_argument("--parent-sha256", required=True)
    clean = commands.add_parser(
        "apply-clean-text", help="Create a revision with published law text in place of scans"
    )
    clean.add_argument("--parent-sha256", required=True)
    args = parser.parse_args()
    manifest = json.loads(
        (Path(__file__).resolve().parents[1] / "configs/dataset_dev_validation.json").read_text()
    )
    if args.command == "align-runtime":
        from legal_checker.modules.legal_knowledge.runtime_alignment import (
            apply_revision,
        )

        print(json.dumps(apply_revision(args.database_url), indent=2))
        return
    if args.command == "seed-knowledge":
        from legal_checker.modules.legal_knowledge.bundle import main as bundle_main

        kb_args = ["seed", "--database-url", args.database_url, "--manifest", str(args.manifest)]
        if args.bundle is not None:
            kb_args.extend(["--bundle", str(args.bundle)])
        if args.uri:
            kb_args.extend(["--uri", args.uri])
        raise SystemExit(bundle_main(kb_args))
    if args.command == "apply-r15":
        from legal_checker.modules.legal_knowledge.catalog_r15_revision import (
            apply_revision,
        )

        print(json.dumps(apply_revision(args.database_url), indent=2))
        return
    if args.command == "apply-clean-text":
        from legal_checker.modules.legal_knowledge.clean_text_revision import (
            apply_revision,
        )

        print(json.dumps(apply_revision(args.database_url, args.parent_sha256), indent=2))
        return
    if args.command == "align-content-defaults":
        from legal_checker.modules.legal_knowledge.content_defaults_revision import (
            apply_revision,
        )

        print(json.dumps(apply_revision(args.database_url, args.parent_sha256), indent=2))
        return
    if args.command == "init":
        database = conninfo_to_dict(args.database_url).get("dbname")
        if not database or database in ("postgres", "template0", "template1"):
            parser.error("Use a named application database, not postgres/template databases")
        with psycopg.connect(
            make_conninfo(args.database_url, dbname="postgres"),
            autocommit=True,
            connect_timeout=10,
        ) as connection:
            exists = connection.execute(
                "SELECT 1 FROM pg_database WHERE datname=%s", (database,)
            ).fetchone()
            if not exists:
                connection.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
        upgrade_database(args.database_url)
        print(f"Database {database}: Alembic head ready, {len(TABLES)} workbook tables")
    elif args.command in ("seed", "preview"):
        if args.workbook is None:
            parser.error("Provide --workbook or SEED_WORKBOOK_PATH in .env")
        pinned = manifest if args.workbook.name == manifest["workbook"] else {}
        if args.command == "preview" and args.workbook.stat().st_size > 64 * 1024 * 1024:
            from devtools.database_schema import BY_NAME
            from devtools.qa_schema import QA_TABLES
            from devtools.workbook_stream import StreamWorkbook

            with StreamWorkbook(args.workbook) as workbook:
                if pinned and workbook.sha256 != pinned["required_files"][pinned["workbook"]]:
                    parser.error("Workbook checksum differs from the pinned release")
                counts = {
                    table.name: sum(1 for _ in workbook.records(table.name, table))
                    for table in BY_NAME.values()
                }
                qa_counts = {
                    table.name: sum(1 for _ in workbook.records(sheet, table))
                    for table in QA_TABLES
                    if (sheet := "QA_" + table.name.upper()) in workbook.sheets
                }
                print(
                    json.dumps(
                        {
                            "source_sha256": workbook.sha256,
                            "tables": counts,
                            "qa_tables": qa_counts,
                            "streaming": True,
                        },
                        indent=2,
                    )
                )
            return
        if args.command == "seed" and args.workbook.stat().st_size > 64 * 1024 * 1024:
            from devtools.database_stream_seed import seed_large_workbook

            result = seed_large_workbook(
                args.database_url,
                args.workbook,
                expected_source_sha256=pinned.get("required_files", {}).get(pinned.get("workbook")),
                expected_knowledge_sha256=pinned.get("knowledge_snapshot_sha256"),
                knowledge_review_status=pinned.get(
                    "knowledge_review_status",
                    "HUMAN_VERIFIED" if pinned.get("review_revision") else "DEV_UNVERIFIED",
                ),
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return
        seed = read_workbook(args.workbook)
        if pinned and seed.source_sha256 != pinned["required_files"][pinned["workbook"]]:
            parser.error("Workbook checksum differs from the pinned release")
        if args.command == "preview":
            print(
                json.dumps(
                    {
                        "source_sha256": seed.source_sha256,
                        "tables": seed.counts,
                        "qa_tables": seed.qa_counts,
                    },
                    indent=2,
                )
            )
        else:
            print(
                json.dumps(
                    seed_database(
                        args.database_url,
                        seed,
                        reviewed_knowledge_sha256=(
                            pinned.get("knowledge_snapshot_sha256")
                            if pinned.get("review_revision")
                            else None
                        ),
                        expected_knowledge_sha256=pinned.get("knowledge_snapshot_sha256"),
                        knowledge_review_status=pinned.get(
                            "knowledge_review_status", "DEV_UNVERIFIED"
                        ),
                    ),
                    indent=2,
                )
            )
    elif args.command == "update":
        if args.workbook is None:
            parser.error("Provide --workbook or SEED_WORKBOOK_PATH in .env")
        pinned = manifest if args.workbook.name == manifest["workbook"] else {}
        if pinned.get("migration_strategy") == "FRESH_DATABASE_REQUIRED":
            parser.error(
                "This release rebuilds requirement/runtime identities. "
                "Seed a fresh local database and keep the old database/history."
            )
        version = args.legal_knowledge_version or pinned.get("legal_knowledge_version")
        if not version:
            parser.error("Provide --legal-knowledge-version or use the pinned release workbook")
        result = update_database(
            args.database_url,
            args.previous_workbook,
            args.workbook,
            legal_knowledge_version=version,
            expected_knowledge_sha256=(
                args.knowledge_snapshot_sha256 or pinned.get("knowledge_snapshot_sha256")
            ),
            dry_run=args.dry_run,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        counts = database_counts(args.database_url)
        with connect_postgres(args.database_url) as connection:
            cases = connection.execute("""
                SELECT ca_id, hop_dong_id, trang_thai, loai_du_lieu
                FROM runtime.ca_danh_gia ORDER BY ca_id
            """).fetchall()
            imports = connection.execute("""
                SELECT source_sha256, imported_at FROM dev_meta.seed_imports
            """).fetchall()
            updates = connection.execute("""
                SELECT previous_source_sha256,source_sha256,knowledge_snapshot_sha256,
                       legal_knowledge_version,applied_at
                FROM dev_meta.dataset_updates ORDER BY sequence
            """).fetchall()
        print(
            json.dumps(
                {
                    "tables": counts,
                    "total_rows": sum(counts.values()),
                    "cases": cases,
                    "imports": imports,
                    "updates": updates,
                },
                indent=2,
                default=str,
            )
        )


if __name__ == "__main__":
    main()
