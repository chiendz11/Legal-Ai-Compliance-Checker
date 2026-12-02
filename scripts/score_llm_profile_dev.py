"""Freeze Gold-pinned DEV outputs and run the R14 scorer on a scoped Gold view."""

import argparse
import json
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from hashlib import file_digest
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from scripts.run_benchmark import read_json, write_json

GOLD_SHA256 = "bef754251299d71deccc8903e3c048fa76619ce2ebe9de96ad98466495530c7c"


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def freeze(run, selected, variant, split="DEV"):
    cohort = [
        row
        for row in read_json(run / "workload-summary.json")
        if row["variant"] == variant
    ]
    receipts = [row["receipt"] for row in cohort]
    if {row["case_id"] for row in receipts} != set(selected) or len(receipts) != len(
        selected
    ):
        raise ValueError(f"{split} run does not cover the selected Gold cohort")
    folder = run / variant.replace(":", "-")
    manifest = {}
    for row in receipts:
        case_id = row["case_id"]
        case_folder = folder / case_id
        if row["status"] != "COMPLETED" or row["split"] != split:
            raise ValueError(f"{split} run did not complete: {case_id}")
        prediction = read_json(case_folder / "prediction.json")
        pinned = selected[case_id]
        intake = pinned["gold_intake"]
        if (
            prediction["case"]["source"]["sha256"] != pinned["source_sha256"]
            or prediction["context"]["run_id"] != row["run_id"]
            or prediction["context"]["knowledge_snapshot_sha256"]
            != pinned["knowledge_snapshot_sha256"]
            or any(
                prediction["case"][key] != expected for key, expected in intake.items()
            )
        ):
            raise ValueError(
                f"DEV prediction has a Gold C01 binding mismatch: {case_id}"
            )
        manifest[case_id] = {
            name: digest(case_folder / name)
            for name in (
                "accepted.json",
                "status.json",
                "receipt.json",
                "prediction.json",
                "reports.json",
            )
        }
    write_json(
        folder / "plan.json",
        {"split": split, "cases": [row["case_id"] for row in receipts]},
    )
    write_json(folder / "runs.json", receipts)
    write_json(folder / "prediction-manifest.json", {"split": split, "cases": manifest})
    return folder


def scoped_gold(archive_path, out, selected, split="DEV"):
    out.mkdir(parents=True, exist_ok=False)
    (out / "cases").mkdir()
    placeholders = ",".join("?" for _ in selected)
    ids = tuple(selected)
    with ZipFile(archive_path) as archive:
        index = {
            row["case_id"]: row
            for row in json.loads(archive.read("SOURCE_INDEX.json"))
            if row["split"] == split
        }
        if any(
            cid not in index or index[cid]["source_sha256"] != row["source_sha256"]
            for cid, row in selected.items()
        ):
            raise ValueError("Selected inputs do not match the Gold DEV index")
        for name in ("FULL_RELEASE_GATE.json", "GOLD_COVERAGE.json"):
            (out / name).write_bytes(archive.read(name))
        for cid in ids:
            name = f"cases/{cid}.json"
            (out / name).write_bytes(archive.read(name))
        with TemporaryDirectory(dir=out) as temp:
            master = Path(temp) / "gold_master.sqlite"
            with archive.open("gold_master.sqlite") as src, master.open("wb") as target:
                shutil.copyfileobj(src, target, length=1024 * 1024)
            with closing(
                sqlite3.connect(
                    master.resolve().as_uri() + "?mode=ro&immutable=1", uri=True
                )
            ) as db:
                cases = db.execute(
                    "SELECT case_id,split,source_sha256,knowledge_sha256 FROM cases "
                    f"WHERE split=? AND case_id IN ({placeholders})",
                    (split, *ids),
                ).fetchall()
                if set(ids) != {row[0] for row in cases}:
                    raise ValueError(
                        f"Gold SQLite does not contain all selected {split} cases"
                    )
                rows = db.execute(
                    "SELECT a.case_id,a.layer,a.payload_json FROM benchmark_answers a "
                    "JOIN cases c ON c.case_id=a.case_id WHERE c.split=? "
                    f"AND a.case_id IN ({placeholders}) AND a.layer='RETRIEVAL_JUDGED_POOL'",
                    (split, *ids),
                ).fetchall()
                with sqlite3.connect(out / "gold_dev_validation.sqlite") as target:
                    target.execute(
                        "CREATE TABLE cases(case_id, split, source_sha256, knowledge_sha256)"
                    )
                    target.execute(
                        "CREATE TABLE benchmark_answers(case_id, layer, payload_json)"
                    )
                    target.executemany("INSERT INTO cases VALUES (?,?,?,?)", cases)
                    target.executemany(
                        "INSERT INTO benchmark_answers VALUES (?,?,?)", rows
                    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gold-archive", type=Path, required=True)
    parser.add_argument("--gold-sha256", default=None)
    parser.add_argument("--selection", type=Path, required=True)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--variant", default="1:4096")
    parser.add_argument("--gold-dev-view", type=Path, required=True)
    parser.add_argument("--metrics", type=Path, required=True)
    parser.add_argument("--split", default="DEV", choices=["DEV", "VALIDATION"])
    args = parser.parse_args()
    selection = read_json(args.selection)
    expected_gold_sha = args.gold_sha256 or selection.get(
        "gold_archive_sha256", GOLD_SHA256
    )
    if (
        selection["provenance"] != "GOLD_R14_DEV_INPUT_BINDING"
        or digest(args.gold_archive) != expected_gold_sha
    ):
        raise ValueError(
            "The scorer requires the pinned R14/R15 archive and matched DEV selection"
        )
    selected = {row["case_id"]: row for row in selection["selected"]}
    predictions = freeze(args.run, selected, args.variant, split=args.split)
    scoped_gold(args.gold_archive, args.gold_dev_view, selected, split=args.split)
    subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.score_benchmark",
            "--gold",
            str(args.gold_dev_view),
            "--predictions",
            str(predictions),
            "--output",
            str(args.metrics),
        ],
        check=True,
    )


if __name__ == "__main__":
    main()
