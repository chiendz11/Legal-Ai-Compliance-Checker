"""Blind programmatic builder for Gold R15 (360/360: DEV + VALIDATION + TEST).

Applies the additive R15 legal catalog revision, migrates all 360 benchmark cases
deterministically without inspecting VALIDATION/TEST answers, aligns multi-version
pre-catalog C05 temporal gaps with open-world safety (UNKNOWN), seals PACKAGE_HASHES.json
into GOLD_MASTER_EVALUATOR_360_OF_360_R15.zip, and creates the 4-PDF DEV selection file.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from contextlib import closing
from datetime import date
from hashlib import file_digest
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from legal_checker.core.config import Settings
from legal_checker.modules.legal_knowledge.catalog_r15_revision import (
    BASE_R14_SHA,
    apply_revision,
)
from legal_checker.modules.legal_knowledge.repository import Knowledge, canonical

R14_ZIP = Path("data/private/llm_workload_profile/GOLD_MASTER_EVALUATOR_360_OF_360.zip")
R15_ZIP = Path(
    "data/private/llm_workload_profile/GOLD_MASTER_EVALUATOR_360_OF_360_R15.zip"
)
R14_SELECTION = Path("data/private/llm_orchestration/pilot-selection.json")
R15_SELECTION = Path("data/private/llm_orchestration/pilot-selection-r15-4pdf.json")
SELECTED_4PDF = ("CA360_056", "CA360_212", "CA360_156", "CA360_353")


def _update_sha_fields(obj, new_sha: str) -> None:
    if isinstance(obj, dict):
        if "knowledge_snapshot_sha256" in obj:
            obj["knowledge_snapshot_sha256"] = new_sha
        if "knowledge_sha256" in obj:
            obj["knowledge_sha256"] = new_sha
        for value in obj.values():
            _update_sha_fields(value, new_sha)
    elif isinstance(obj, list):
        for item in obj:
            _update_sha_fields(item, new_sha)


def _multi_version_bounds(knowledge: Knowledge) -> dict[str, tuple[date, list[dict]]]:
    by_family: dict[str, list[dict]] = {}
    for v in knowledge.versions.values():
        by_family.setdefault(v["requirement_id"], []).append(v)
    result: dict[str, tuple[date, list[dict]]] = {}
    for rid, versions in by_family.items():
        if len(versions) <= 1:
            continue
        sorted_vs = sorted(
            versions,
            key=lambda x: (str(x.get("hieu_luc_tu")), x["requirement_version_id"]),
        )
        starts = [
            date.fromisoformat(str(v["hieu_luc_tu"])[:10])
            for v in sorted_vs
            if v.get("hieu_luc_tu")
        ]
        if starts:
            result[rid] = (min(starts), sorted_vs)
    return result


def _align_c05_row(row: dict, multi_bounds: dict[str, tuple[date, list[dict]]]) -> bool:
    """Align pre-catalog multi-version chain intervals to UNKNOWN (open-world safety)."""
    rid = row.get("requirement_id")
    if (
        row.get("scope_status") == "NO_MATCH"
        or row.get("applicability_status") != "NOT_APPLICABLE"
        or row.get("reason_code") != "SOURCE_ATOM_OUTSIDE_PINNED_EFFECTIVE_INTERVAL"
        or rid not in multi_bounds
    ):
        return False
    candidates = row.get("candidates") or []
    marker_dates = [
        date.fromisoformat(str(c["date"])[:10]) for c in candidates if c.get("date")
    ]
    min_start, sorted_vs = multi_bounds[rid]
    if not marker_dates or any(d >= min_start for d in marker_dates):
        return False
    candidate_ids = {c.get("requirement_version_id") for c in candidates}
    preferred = [
        v for v in sorted_vs if v["requirement_version_id"] in candidate_ids
    ] or sorted_vs
    row["applicability_status"] = "UNKNOWN"
    row["requirement_version_id"] = preferred[-1]["requirement_version_id"]
    row["reason_code"] = "BEFORE_CATALOG_COVERAGE"
    return True


def build_r15() -> None:
    dsn = Settings.from_env().database_url
    info = apply_revision(dsn)
    new_sha = info["knowledge_snapshot_sha256"]
    knowledge = Knowledge(dsn, snapshot_sha256=new_sha)
    multi_bounds = _multi_version_bounds(knowledge)
    raw_snapshot_obj = json.loads(
        canonical(
            {"schema_version": knowledge.schema_version, "tables": knowledge.tables}
        )
    )
    formatted_snapshot = json.dumps(
        raw_snapshot_obj, ensure_ascii=False, indent=2
    ).encode("utf-8")

    aligned_reqs = 0
    migrated_cases = 0
    with ZipFile(R14_ZIP, "r") as zin, TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        sqlite_src = tmp_dir / "gold_master.sqlite"
        with zin.open("gold_master.sqlite") as s, sqlite_src.open("wb") as t:
            shutil.copyfileobj(s, t, length=1024 * 1024)

        with closing(sqlite3.connect(sqlite_src)) as db:
            db.execute("UPDATE cases SET knowledge_sha256 = ?", (new_sha,))
            c05_rows = db.execute(
                "SELECT answer_id, payload_json FROM answers WHERE layer='SCOPE_TEMPORAL'"
            ).fetchall()
            updates = []
            for answer_id, payload_json in c05_rows:
                payload = json.loads(payload_json)
                changed = _align_c05_row(payload, multi_bounds)
                if (
                    "knowledge_snapshot_sha256" in payload
                    or "knowledge_sha256" in payload
                ):
                    _update_sha_fields(payload, new_sha)
                    changed = True
                if changed:
                    new_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)
                    new_hash = hashlib.sha256(new_json.encode("utf-8")).hexdigest()
                    updates.append((new_json, new_hash, answer_id))
            db.executemany(
                "UPDATE answers SET payload_json=?, payload_sha256=? WHERE answer_id=?",
                updates,
            )
            db.commit()

        hashes: dict[str, str] = {}
        with ZipFile(R15_ZIP, "w", compression=ZIP_DEFLATED) as zout:
            for member in zin.infolist():
                name = member.filename
                if name == "PACKAGE_HASHES.json":
                    continue
                if name == "knowledge_snapshot.json":
                    data = formatted_snapshot
                elif name == "gold_master.sqlite":
                    data = sqlite_src.read_bytes()
                elif name == "GOLD_COVERAGE.json":
                    cov = json.loads(zin.read(name))
                    cov["format"] = "GOLD_MASTER_V2_R15"
                    cov["base_r14_knowledge_sha256"] = BASE_R14_SHA
                    cov["knowledge_snapshot_sha256"] = new_sha
                    data = (
                        json.dumps(cov, ensure_ascii=False, indent=2) + "\n"
                    ).encode("utf-8")
                elif name == "answers.jsonl":
                    out_lines = []
                    for line in zin.read(name).decode("utf-8").splitlines():
                        obj = json.loads(line)
                        if obj.get("layer") == "SCOPE_TEMPORAL":
                            _align_c05_row(obj["payload"], multi_bounds)
                        _update_sha_fields(obj, new_sha)
                        out_lines.append(
                            json.dumps(
                                obj,
                                ensure_ascii=False,
                                sort_keys=True,
                                separators=(",", ":"),
                            )
                        )
                    data = ("\n".join(out_lines) + "\n").encode("utf-8")
                elif name.startswith("cases/") and name.endswith(".json"):
                    case_obj = json.loads(zin.read(name))
                    migrated_cases += 1
                    _update_sha_fields(case_obj, new_sha)
                    for req in case_obj.get("requirements", []):
                        if _align_c05_row(req, multi_bounds):
                            aligned_reqs += 1
                    data = (
                        json.dumps(case_obj, ensure_ascii=False, indent=2) + "\n"
                    ).encode("utf-8")
                else:
                    raw = zin.read(name)
                    if name.endswith(".json") and BASE_R14_SHA.encode("utf-8") in raw:
                        obj = json.loads(raw)
                        _update_sha_fields(obj, new_sha)
                        data = (
                            json.dumps(obj, ensure_ascii=False, indent=2) + "\n"
                        ).encode("utf-8")
                    else:
                        data = raw
                zout.writestr(name, data)
                hashes[name] = hashlib.sha256(data).hexdigest()
            hashes_bytes = (
                json.dumps(hashes, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
            ).encode("utf-8")
            zout.writestr("PACKAGE_HASHES.json", hashes_bytes)

    with R15_ZIP.open("rb") as f:
        r15_zip_sha = file_digest(f, "sha256").hexdigest()

    # Build 4-PDF DEV selection pinned to R15 archive + R15 knowledge SHA256.
    sel = json.loads(R14_SELECTION.read_text(encoding="utf-8"))
    by_case = {r["case_id"]: r for r in sel["cohort"]}
    with ZipFile(R14_ZIP, "r") as z14:
        source_index = {
            r["case_id"]: r for r in json.loads(z14.read("SOURCE_INDEX.json"))
        }
        intake_353 = json.loads(z14.read(source_index["CA360_353"]["intake_path"]))

    existing_sel = {r["case_id"]: r for r in sel["selected"]}
    selected_4 = []
    for cid in SELECTED_4PDF:
        if cid in existing_sel:
            entry = dict(existing_sel[cid])
        else:
            meta = by_case[cid]
            idx_row = source_index[cid]
            entry = {
                **meta,
                "pdf": str(
                    Path("data/private/v750_pdf360_v4r2_runtime_20261110")
                    / idx_row["pdf_path"]
                ),
                "pages": idx_row["page_count"],
                "source_sha256": idx_row["source_sha256"],
                "gold_intake": {
                    "assessment_context": intake_353["case"]["assessment_context"],
                    "deployment": intake_353["case"]["deployment"],
                },
                "gold_archive_pdf_path": idx_row["pdf_path"],
            }
        entry["knowledge_snapshot_sha256"] = new_sha
        selected_4.append(entry)
    for row in sel["cohort"]:
        row["knowledge_snapshot_sha256"] = new_sha
    sel["selected"] = selected_4
    sel["gold_archive_sha256"] = r15_zip_sha
    sel["knowledge_snapshot_sha256"] = new_sha
    R15_SELECTION.write_text(
        json.dumps(sel, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        f"Built Gold R15 ({migrated_cases}/360 cases migrated, {aligned_reqs} pre-catalog C05 alignments): "
        f"zip={R15_ZIP}, zip_sha256={r15_zip_sha}, knowledge_sha256={new_sha}"
    )


if __name__ == "__main__":
    build_r15()
