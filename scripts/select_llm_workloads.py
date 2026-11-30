"""Select DEV PDF workloads from runtime structure with optional Gold input pins."""

import argparse
from hashlib import file_digest
from pathlib import Path

from devtools.dataset_download import read_manifest
from legal_checker.core.config import Settings
from legal_checker.core.postgres import connect_postgres
from pypdf import PdfReader

from scripts.run_benchmark import inputs, write_json

WORKLOAD = """
WITH dev AS (
    SELECT case_id, hop_dong_id, group_id, knowledge_snapshot_sha256
    FROM qa.case_manifest WHERE split='DEV' AND case_kind='CORPUS'
), chunks AS (
    SELECT hop_dong_id, count(*) AS chunks, count(DISTINCT section_path) AS sections,
           sum(length(noi_dung)) AS document_chars, max(length(noi_dung)) AS max_chunk_chars
    FROM runtime.doan_hop_dong JOIN dev USING (hop_dong_id) GROUP BY hop_dong_id
), criteria AS (
    SELECT r.ca_id, count(c.tieu_chi_id) AS resolved_criteria,
           sum(coalesce(length(a.noi_dung_nguon), 0)) AS legal_chars,
           count(*) FILTER (WHERE c.dieu_kien IS NOT NULL) AS conditional_criteria,
           sum((SELECT count(*) FROM knowledge.ngoai_le_ap_dung e
                WHERE e.tieu_chi_id=c.tieu_chi_id OR
                (e.tieu_chi_id IS NULL AND e.requirement_version_id=r.requirement_version_id)))
                AS exceptions
    FROM dev JOIN runtime.yeu_cau_ap_dung r ON r.ca_id=dev.case_id
    JOIN knowledge.tieu_chi_danh_gia c USING(requirement_version_id)
    LEFT JOIN knowledge.dieu_khoan_phap_ly a ON a.dieu_khoan_id=c.source_dieu_khoan_id
    WHERE r.version_status='RESOLVED' GROUP BY r.ca_id
), evidence AS (
    SELECT r.ca_id, count(DISTINCT t.tieu_chi_id) AS criteria_with_witness,
           count(*) AS evidence_links, sum(length(c.noi_dung)) AS contract_evidence_chars
    FROM dev JOIN runtime.yeu_cau_ap_dung r ON r.ca_id=dev.case_id
    JOIN runtime.ket_qua_truy_xuat t USING(yeu_cau_ca_id)
    JOIN runtime.doan_hop_dong c ON c.doan_id=t.doan_id AND c.hop_dong_id=dev.hop_dong_id
    WHERE t.giai_doan='FINAL' AND t.duoc_chon IS TRUE GROUP BY r.ca_id
)
SELECT dev.*, chunks.chunks, sections, document_chars, max_chunk_chars,
       resolved_criteria, legal_chars, conditional_criteria, exceptions,
       criteria_with_witness, evidence_links, contract_evidence_chars
FROM dev LEFT JOIN chunks USING (hop_dong_id)
LEFT JOIN criteria ON criteria.ca_id=dev.case_id
LEFT JOIN evidence ON evidence.ca_id=dev.case_id
ORDER BY case_id
"""

MEASURES = (
    "sections",
    "chunks",
    "max_chunk_chars",
    "resolved_criteria",
    "criteria_with_witness",
    "contract_evidence_chars",
    "legal_chars",
    "conditional_criteria",
    "exceptions",
)


def choose(rows):
    for key in MEASURES:
        values = [int(row.get(key) or 0) for row in rows]
        for row, value in zip(rows, values, strict=True):
            row[key] = value
            row.setdefault("score", 0.0)
            row["score"] += sum(other < value or other == value and 0.5 for other in values) / len(
                values
            )
    rows.sort(key=lambda row: (row["score"], row["case_id"]))
    bands = ("small", "medium", "large")
    picked = []
    known = {"CA360_001", "CA360_322"}
    for i, name in enumerate(bands):
        band = rows[len(rows) * i // 3 : len(rows) * (i + 1) // 3]
        selected = [row for row in band if row["case_id"] in known]
        for rank in (0.19, 0.50, 0.81, 0.05, 0.94):
            candidate = band[round(rank * (len(band) - 1))]
            if len(selected) < 3 and candidate not in selected:
                selected.append(candidate)
        for row in selected:
            row["band"] = name
            picked.append(row)
    return picked


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--gold", type=Path, help="Extracted Gold input index with DEV PDFs")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    settings = Settings.from_env()
    manifest = read_manifest(Path("configs/dataset_dev_validation.json"))
    with connect_postgres(settings.database_url) as db:
        db.execute("SET TRANSACTION READ ONLY")
        rows = db.execute(WORKLOAD).fetchall()
    if args.gold:
        gold = {
            row["case_id"]: (pdf, row["source_sha256"], source)
            for row, pdf, source in inputs(args.gold, None, "DEV")
        }
        rows = [row for row in rows if row["case_id"] in gold]
    for row in rows:
        row["exceptions"] = int(row["exceptions"] or 0)
        for key in ("document_chars", *MEASURES):
            row[key] = int(row.get(key) or 0)
        row["estimated_evidence_tokens_heuristic"] = round(
            (row["contract_evidence_chars"] + row["legal_chars"]) / 3
        )
    selected = choose(rows)
    for row in selected:
        relative = f"sources/pdf/HD360_{row['case_id'].rsplit('_', 1)[1]}.pdf"
        if args.gold:
            pdf, expected, source = gold[row["case_id"]]
            row["gold_intake"] = {
                "assessment_context": source["case"]["assessment_context"],
                "deployment": source["case"]["deployment"],
            }
        else:
            pdf, expected = args.runtime / relative, manifest["required_files"][relative]
        with pdf.open("rb") as stream:
            digest = file_digest(stream, "sha256").hexdigest()
        if digest != expected:
            raise ValueError(f"Manifest PDF digest mismatch: {row['case_id']}")
        row.update(pdf=str(pdf), pages=len(PdfReader(pdf).pages), source_sha256=digest)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    write_json(
        args.output,
        {
            "provenance": "GOLD_R14_DEV_INPUT_BINDING"
            if args.gold
            else "PINNED_PDF360_V4R2_RUNTIME_DEV",
            "cohort_size": len(rows),
            "ranked_measures": list(MEASURES),
            "selected": selected,
            "cohort": rows,
        },
    )
    for row in selected:
        print(row["band"], row["case_id"], row["pages"], round(row["score"], 3), flush=True)


if __name__ == "__main__":
    main()
