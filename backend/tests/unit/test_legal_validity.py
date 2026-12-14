from datetime import date
from types import SimpleNamespace

import pytest

from legal_checker.modules.reports.legal_basis import (
    _annex_parent,
    _document_detail,
    _relations,
    _text_note,
    validity_of,
)

OLD = {
    "van_ban_id": "OLD",
    "so_hieu": "01/2014",
    "hieu_luc_tu": "2015-07-01",
    "hieu_luc_den": "2024-08-01",
    "trang_thai": "HISTORICAL",
}
NEW = {"van_ban_id": "NEW", "hieu_luc_tu": "2024-08-01", "trang_thai": "AMENDED_PARTIAL"}
OPEN_END = {
    "van_ban_id": "OPEN",
    "hieu_luc_tu": "2016-01-01",
    "trang_thai": "HISTORICAL_CAN_XAC_MINH_NGAY_HET_HIEU_LUC",
}
CONSOLIDATED = {"van_ban_id": "HN", "trang_thai": "BAN_HOP_NHAT_KHONG_TAO_HIEU_LUC_MOI"}
ANNEX = {
    "van_ban_id": "ANNEX",
    "hieu_luc_tu": "2024-08-01",
    "trang_thai": "CURRENT",
    "loai_ban_ghi": "PHU_LUC_VAN_BAN",
    "van_ban_cha_id": "NEW",
}
KNOWLEDGE = SimpleNamespace(
    documents={d["van_ban_id"]: d for d in (OLD, NEW, OPEN_END, CONSOLIDATED, ANNEX)},
    tables={
        "quan_he_van_ban": [
            {
                "van_ban_nguon_id": "NEW",
                "van_ban_dich_id": "OLD",
                "loai_quan_he": "THAY_THE",
                "moc_hieu_luc": "2024-08-01",
                "pham_vi": "CAN_DOI_CHIEU_DIEU_KHOAN_CHUYEN_TIEP",
            }
        ]
    },
)


@pytest.mark.parametrize(
    ("document", "day", "state"),
    [
        (OLD, date(2015, 6, 30), "NOT_YET"),
        (OLD, date(2024, 7, 31), "IN_FORCE"),
        (OLD, date(2024, 8, 1), "EXPIRED"),
        (NEW, date(2026, 1, 1), "IN_FORCE"),
        (OPEN_END, date(2015, 1, 1), "NOT_YET"),
        # An empty end date on a document known to have ended is not proof it is in force.
        (OPEN_END, date(2026, 1, 1), "UNKNOWN"),
        (CONSOLIDATED, date(2026, 1, 1), "UNKNOWN"),
    ],
)
def test_validity_on_a_date(document, day, state):
    rows = validity_of(KNOWLEDGE, document, [("CONTRACT_DATE", day)])
    assert rows == [{"basis": "CONTRACT_DATE", "date": day.isoformat(), "state": state}]


def test_document_flags_never_hide_an_unconfirmed_end():
    assert _document_detail(OPEN_END)["end_unverified"] is True
    assert _document_detail(OLD)["end_unverified"] is False
    assert _document_detail(NEW)["amendment"] == "PARTIAL"
    assert _document_detail(CONSOLIDATED)["consolidated"] is True


def test_relations_are_read_from_both_sides():
    (old,) = _relations(KNOWLEDGE, "OLD")
    (new,) = _relations(KNOWLEDGE, "NEW")
    assert (old["direction"], old["document"]["van_ban_id"]) == ("INCOMING", "NEW")
    assert (new["direction"], new["document"]["van_ban_id"]) == ("OUTGOING", "OLD")
    assert old["scope"] is None  # an internal code is not shown as a sentence


def test_an_annex_shows_that_its_parent_was_amended():
    parent = _annex_parent(KNOWLEDGE, ANNEX)
    assert parent is NEW
    assert _document_detail(ANNEX, parent)["amendment"] == "PARENT"
    (row,) = _relations(KNOWLEDGE, "ANNEX")
    assert (row["relation_type"], row["document"]["van_ban_id"]) == ("PHU_LUC_CUA", "NEW")


@pytest.mark.parametrize(
    ("note", "expected"),
    [
        ("OCR chưa duyệt, chưa xác minh sửa đổi năm 2026.", "OCR"),
        ("Có thể bị cắt ở 32.000 ký tự", "MAY_BE_CUT"),
        ("Trích toàn Điều", None),
        (None, None),
    ],
)
def test_known_text_defects_are_reported(note, expected):
    assert _text_note({"ghi_chu_trich_xuat": note}) == expected
