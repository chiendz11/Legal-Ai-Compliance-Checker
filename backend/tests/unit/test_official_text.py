"""Published wording shown instead of a misread scan, only for the text it was checked with."""

import re
from hashlib import sha256

from legal_checker.modules.reports import official_text as module
from legal_checker.modules.reports.official_text import official_text


def test_only_the_compared_stored_text_is_replaced(monkeypatch):
    stored = "Điều 1. Quyên chuyên giao\nø) Căn cứ khác."
    source = {"name": "Cổng", "url": "https://example.gov.vn", "retrieved": "2026-12-14"}
    entry = {
        "source": "S",
        "checked_against": sha256(stored.encode()).hexdigest()[:16],
        "text": "Điều 1. Quyền chuyển giao\ng) Căn cứ khác.",
    }
    monkeypatch.setattr(
        module, "_published", lambda: {"sources": {"S": source}, "articles": {"A": entry}}
    )
    assert official_text("A", stored) == (entry["text"], source)
    assert official_text("A", stored + " (bản khác)") is None
    assert official_text("A", None) is None
    assert official_text("B", stored) is None


def test_the_catalogue_is_complete_and_free_of_scan_noise():
    published = module._published()
    for article_id, entry in published["articles"].items():
        text = entry["text"]
        assert published["sources"][entry["source"]]["url"].startswith("https://")
        assert len(entry["checked_against"]) == 16
        assert not re.search(r"[©€øØ¡ï|~ðÐ]", text), article_id
        # Nothing of the next article, chapter or web page is carried along.
        assert len(re.findall(r"(?m)^Điều \d+\. ", text)) <= 1, article_id
        assert not re.search(r"(?m)^(?:Chương|Mục|Phần) [\dIVX]+$|Góp ý|Chinhphu\.vn", text), (
            article_id
        )
    civil_code = [k for k in published["articles"] if k.startswith("ART_VB_DS_2015_")]
    assert len(civil_code) == 689
