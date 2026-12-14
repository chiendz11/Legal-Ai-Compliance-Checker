"""Published law text replaces a scan only in a new snapshot, and only the text compared with it."""

from copy import deepcopy
from hashlib import sha256

import pytest
from legal_checker.modules.legal_knowledge.clean_text_revision import REVISION, revised_content
from legal_checker.modules.legal_knowledge.repository import canonical
from legal_checker.modules.reports import official_text

SOURCE = {"name": "Cổng", "url": "https://example.gov.vn/x", "retrieved": "2026-12-14"}
PUBLISHED = {
    "sources": {"S": SOURCE},
    "articles": {
        "ART_1": {
            "text": "Điều 1. Nghĩa vụ dân sự",
            "source": "S",
            "checked_against": sha256("Điều 1. Nghiã vu dân sư".encode()).hexdigest()[:16],
        }
    },
}


def snapshot(text):
    row = {"noi_dung_nguon": text, "trang_thai_xac_minh": "HUMAN_VERIFIED"}
    other = {"dieu_khoan_id": "ART_2", "noi_dung_nguon": "Điều 2", "trang_thai_xac_minh": "X"}
    return {"tables": {"dieu_khoan_phap_ly": [{"dieu_khoan_id": "ART_1", **row}, other]}}


def test_only_the_compared_text_is_replaced_and_marked(monkeypatch):
    monkeypatch.setattr(official_text, "_published", lambda: PUBLISHED)
    base = snapshot("Điều 1. Nghiã vu dân sư")
    before = deepcopy(base)
    result, changed = revised_content(base)
    assert base == before and changed == 1
    first, second = result["tables"]["dieu_khoan_phap_ly"]
    assert first["noi_dung_nguon"] == "Điều 1. Nghĩa vụ dân sự"
    assert first["trang_thai_xac_minh"] == "SOURCE_CHECKED"  # no person read the new wording yet
    assert second == before["tables"]["dieu_khoan_phap_ly"][1]
    assert result["catalog_revision"] == REVISION
    assert result["parent_snapshot_sha256"] == sha256(canonical(base).encode()).hexdigest()
    # The report still names where the wording was published.
    assert official_text.official_text("ART_1", first["noi_dung_nguon"])[1]["name"] == "Cổng"


def test_another_version_of_the_law_keeps_its_own_text(monkeypatch):
    monkeypatch.setattr(official_text, "_published", lambda: PUBLISHED)
    with pytest.raises(ValueError, match="No article"):
        revised_content(snapshot("Điều 1. Nội dung đã sửa đổi"))
