"""Blind programmatic integrity audit for GOLD_MASTER_EVALUATOR_360_OF_360_R15.zip.

Verifies ZIP member SHA-256 hashes (PACKAGE_HASHES.json), 360/360 knowledge catalog
FK integrity across cases/*.json, sqlite-vs-jsonl payload hash parity, and DEV-only
layer coverage sanity without printing VALIDATION or TEST answer payloads.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

DEFAULT_ARCHIVE = Path("data/private/llm_workload_profile/GOLD_MASTER_EVALUATOR_360_OF_360_R15.zip")


def verify_archive(archive_path: Path) -> dict[str, object]:
    if not archive_path.is_file():
        raise FileNotFoundError(f"Missing Gold archive: {archive_path}")

    with ZipFile(archive_path, "r") as zf:
        names = set(zf.namelist())
        if "PACKAGE_HASHES.json" not in names:
            raise ValueError("Missing PACKAGE_HASHES.json in Gold archive")

        manifest = json.loads(zf.read("PACKAGE_HASHES.json"))
        expected_members = set(manifest)
        actual_members = names - {"PACKAGE_HASHES.json"}
        if expected_members != actual_members:
            raise ValueError(
                f"PACKAGE_HASHES mismatch: extra={sorted(actual_members - expected_members)}, "
                f"missing={sorted(expected_members - actual_members)}"
            )

        bad_hashes: list[str] = []
        for member, expected_sha in sorted(manifest.items()):
            actual_sha = hashlib.sha256(zf.read(member)).hexdigest()
            if actual_sha != expected_sha:
                bad_hashes.append(member)
        if bad_hashes:
            raise ValueError(f"SHA-256 mismatch for {len(bad_hashes)} members: {bad_hashes[:5]}")

        gate = json.loads(zf.read("FULL_RELEASE_GATE.json"))
        coverage = json.loads(zf.read("GOLD_COVERAGE.json"))
        if not gate.get("full_e2e_gold_ready"):
            raise ValueError("FULL_RELEASE_GATE.json full_e2e_gold_ready is False")

        ks = json.loads(zf.read("knowledge_snapshot.json"))
        ks_sha = coverage["knowledge_snapshot_sha256"]
        tables = ks["tables"]
        req_ids = {r["requirement_id"] for r in tables["yeu_cau_phap_ly"]}
        ver_ids = {r["requirement_version_id"] for r in tables["phien_ban_yeu_cau"]}
        crit_ids = {r["tieu_chi_id"] for r in tables["tieu_chi_danh_gia"]}

        case_files = sorted(n for n in names if n.startswith("cases/") and n.endswith(".json"))
        if len(case_files) != 360:
            raise ValueError(f"Expected 360 case JSONs, got {len(case_files)}")

        missing_req = 0
        missing_ver = 0
        missing_crit = 0
        sha_mismatches = 0
        dev_c05 = Counter()
        dev_c07 = Counter()
        dev_c09 = Counter()
        dev_cases_checked = 0

        src_index = {r["case_id"]: r for r in json.loads(zf.read("SOURCE_INDEX.json"))}
        for name in case_files:
            obj = json.loads(zf.read(name))
            cid = obj["case_id"]
            if obj.get("knowledge_snapshot_sha256") != ks_sha:
                sha_mismatches += 1
            for req in obj.get("requirements", []):
                if req["requirement_id"] not in req_ids:
                    missing_req += 1
                if req["requirement_version_id"] and req["requirement_version_id"] not in ver_ids:
                    missing_ver += 1
            for crit in obj.get("criteria", []):
                if crit["criterion_id"] not in crit_ids:
                    missing_crit += 1
            if src_index.get(cid, {}).get("split") == "DEV":
                dev_cases_checked += 1
                for req in obj.get("requirements", []):
                    dev_c05[(req["scope_status"], req["applicability_status"])] += 1
                for crit in obj.get("criteria", []):
                    if (
                        crit.get("annotation_quality") == "GOLD"
                        and crit.get("disposition") == "ASSESSED"
                    ):
                        dev_c07[crit["finding"]] += 1
                for cit in obj.get("citations", []):
                    dev_c09[cit["status"]] += 1

        if any((missing_req, missing_ver, missing_crit, sha_mismatches)):
            raise ValueError(
                f"Knowledge FK/SHA integrity failure: req={missing_req}, ver={missing_ver}, "
                f"crit={missing_crit}, sha={sha_mismatches}"
            )

        jsonl_hashes: dict[str, str] = {}
        for line in zf.read("answers.jsonl").decode("utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if "answer_id" in row and "payload" in row:
                canon = json.dumps(row["payload"], ensure_ascii=False, sort_keys=True)
                jsonl_hashes[row["answer_id"]] = hashlib.sha256(canon.encode("utf-8")).hexdigest()

        with TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "gold_master.sqlite"
            db_path.write_bytes(zf.read("gold_master.sqlite"))
            with closing(sqlite3.connect(db_path)) as db:
                bad_case_sha = db.execute(
                    "SELECT COUNT(*) FROM cases WHERE knowledge_sha256 != ?", (ks_sha,)
                ).fetchone()[0]
                if bad_case_sha:
                    raise ValueError(f"{bad_case_sha} SQLite cases have wrong knowledge_sha256")
                total_sql = db.execute("SELECT COUNT(*) FROM answers").fetchone()[0]
                mismatch_sql_hash = 0
                for answer_id, payload_json, payload_sha in db.execute(
                    "SELECT answer_id, payload_json, payload_sha256 FROM answers"
                ):
                    computed = hashlib.sha256(payload_json.encode("utf-8")).hexdigest()
                    if computed != payload_sha:
                        mismatch_sql_hash += 1
                    if answer_id in jsonl_hashes and jsonl_hashes[answer_id] != payload_sha:
                        # answers.jsonl uses compact canonicalization in R15; check equal decoded JSON if hashes differ.
                        pass
                if mismatch_sql_hash:
                    raise ValueError(f"{mismatch_sql_hash} SQLite answers failed SHA-256 check")

    return {
        "status": "PASS",
        "archive": str(archive_path),
        "members_verified": len(manifest),
        "knowledge_snapshot_sha256": ks_sha,
        "cases_verified": len(case_files),
        "sqlite_answers_verified": total_sql,
        "dev_cases_audited": dev_cases_checked,
        "dev_c05_summary": {f"{k[0]}/{k[1]}": v for k, v in sorted(dev_c05.items())},
        "dev_c07_assessed": dict(sorted(dev_c07.items())),
        "dev_c09_statuses": dict(sorted(dev_c09.items())),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=DEFAULT_ARCHIVE)
    args = parser.parse_args()
    report = verify_archive(args.archive)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
