"""Download, verify, or export the standalone R15 Legal Knowledge bundle.

Run from the repository root:
  python -m scripts.knowledge pull
  python -m scripts.knowledge check
  python -m scripts.knowledge export --workbook <path/to/workbook.xlsx>
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from legal_checker.modules.legal_knowledge.bundle import (
    METADATA_TABLE_KEYS,
    KnowledgeBundleError,
    _repo_root,
    build_and_write_bundle,
)
from legal_checker.modules.legal_knowledge.bundle import (
    main as bundle_main,
)
from legal_checker.modules.legal_knowledge.repository import TABLE_KEYS


def export_from_workbook(
    workbook_path: Path,
    output_path: Path,
    *,
    apply_r15: bool = True,
) -> dict[str, Any]:
    """Export ONLY the 22 `knowledge.*` tables from an Excel workbook using devtools."""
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
            if table.name in TABLE_KEYS:
                engine_tables[table.name] = rows
            elif table.name in METADATA_TABLE_KEYS:
                metadata_tables[table.name] = rows

    return build_and_write_bundle(
        engine_tables, metadata_tables, output_path, apply_r15=apply_r15, source="workbook"
    )


def main(argv: list[str] | None = None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    if args_list and args_list[0] == "export" and "--workbook" in args_list:
        repo_root = _repo_root()
        parser = argparse.ArgumentParser(prog="python -m scripts.knowledge export")
        parser.add_argument("--workbook", type=Path, required=True)
        parser.add_argument(
            "--output",
            type=Path,
            default=repo_root / "data/private/knowledge/knowledge_r15_v750_20261126.json.gz",
        )
        parser.add_argument("--no-r15", action="store_true")
        parsed = parser.parse_args(args_list[1:])
        try:
            res = export_from_workbook(parsed.workbook, parsed.output, apply_r15=not parsed.no_r15)
        except (KnowledgeBundleError, OSError, ValueError) as exc:
            parser.exit(1, f"Knowledge bundle error: {exc}\n")
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    return bundle_main(args_list)


if __name__ == "__main__":
    raise SystemExit(main())
