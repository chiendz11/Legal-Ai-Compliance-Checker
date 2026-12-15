"""Additive revision: scanned law text replaced by the same articles published as text.

Only `noi_dung_nguon` of articles in reports/official_texts.json changes, and only where the
stored text is the one that was compared with the published wording. The parent snapshot, every
pin and every report stay as they are. The replaced articles are marked SOURCE_CHECKED, not
HUMAN_VERIFIED: nobody has read the new wording against the gazette.
"""

import hashlib
from copy import deepcopy
from typing import Any

from psycopg.types.json import Jsonb

from legal_checker.core.postgres import connect_postgres
from legal_checker.modules.legal_knowledge.repository import canonical
from legal_checker.modules.reports.official_text import official_text

REVISION = "V750_CLEAN_LAW_TEXT_20261214"


def revised_content(base: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """The revised snapshot content and how many articles changed."""
    result = deepcopy(base)
    changed = 0
    for row in result["tables"]["dieu_khoan_phap_ly"]:
        found = official_text(row["dieu_khoan_id"], row.get("noi_dung_nguon"))
        if not found or found[0] == row["noi_dung_nguon"]:
            continue
        text, source = found
        row.update(
            noi_dung_nguon=text,
            trang_thai_xac_minh="SOURCE_CHECKED",
            ghi_chu_trich_xuat=f"Chữ đăng tại {source['url']}, lấy ngày {source['retrieved']}",
        )
        changed += 1
    if not changed:
        raise ValueError("No article of this snapshot matches the published texts")
    result["parent_snapshot_sha256"] = hashlib.sha256(canonical(base).encode()).hexdigest()
    result["catalog_revision"] = REVISION
    return result, changed


def apply_revision(database_url: str, parent_sha256: str) -> dict[str, Any]:
    """Insert the revised snapshot beside its parent; new runs use it only once it is pinned."""
    with connect_postgres(database_url) as conn:
        row = conn.execute(
            "SELECT content FROM knowledge.knowledge_snapshots WHERE sha256=%s", (parent_sha256,)
        ).fetchone()
        if row is None:
            raise ValueError("Unknown parent snapshot")
        content, changed = revised_content(row["content"])
        if content["parent_snapshot_sha256"] != parent_sha256:
            raise ValueError("Stored knowledge snapshot checksum is invalid")
        sha = hashlib.sha256(canonical(content).encode()).hexdigest()
        conn.execute(
            "INSERT INTO knowledge.knowledge_snapshots "
            "(sha256, schema_version, content, review_status) "
            "VALUES (%s, %s, %s, 'SOURCE_CHECKED') ON CONFLICT (sha256) DO NOTHING",
            (sha, content["schema_version"], Jsonb(content)),
        )
    return {
        "revision": REVISION,
        "knowledge_snapshot_sha256": sha,
        "parent_snapshot_sha256": parent_sha256,
        "articles_changed": changed,
        "review_status": "SOURCE_CHECKED",
    }
