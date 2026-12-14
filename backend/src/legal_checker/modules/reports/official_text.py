"""Clean wording of laws whose stored text was read from a scan, for display only.

The knowledge snapshot a report pinned is evidence and is never rewritten. Some of its articles
come from scanned pages and carry misread letters, or lost a clause. `official_texts.json` holds
the same articles as published in text form by state portals, each compared word by word with the
scan before it was added. An entry names the stored text it was compared with; an article whose
stored text differs (another version of the law) keeps its own wording.
"""

import json
from functools import cache
from hashlib import sha256
from importlib.resources import files
from typing import Any


@cache
def _published() -> dict[str, Any]:
    path = files("legal_checker.modules.reports") / "official_texts.json"
    return json.loads(path.read_text(encoding="utf-8"))


def official_text(article_id: str, stored: str | None) -> tuple[str, dict[str, str]] | None:
    """The published wording and where it was taken from; None when the stored text stands."""
    entry = _published()["articles"].get(article_id)
    if not entry or not stored:
        return None
    # A snapshot revised with the published wording (clean_text_revision.py) keeps its source.
    checked = sha256(stored.encode()).hexdigest()[:16] == entry["checked_against"]
    if not checked and stored != entry["text"]:
        return None
    return entry["text"], _published()["sources"][entry["source"]]
