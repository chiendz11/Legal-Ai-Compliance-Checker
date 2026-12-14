"""Rule names reach readers without the catalogue's internal marks."""

import pytest
from legal_checker.modules.reports.legal_basis import plain_title


@pytest.mark.parametrize(
    ("stored", "shown"),
    [
        (
            "Phải quy định phương thức giải quyết tranh chấp. [nguồn KDBDS]",
            "Phải quy định phương thức giải quyết tranh chấp (theo Luật Kinh doanh bất động sản)",
        ),
        ("Phải ghi giá bán. [nguồn NHAO]", "Phải ghi giá bán (theo Luật Nhà ở)"),
        ("NOXH: đối tượng được mua", "Nhà ở xã hội: đối tượng được mua"),
        ("Chuyển nhượng NOXH theo Điều 62", "Chuyển nhượng nhà ở xã hội theo Điều 62"),
        ("Hợp đồng phải có giá mua bán.", "Hợp đồng phải có giá mua bán."),
        ("FAM_NOXH_INCOME_CONDITION", None),
        (None, None),
    ],
)
def test_plain_title(stored, shown):
    assert plain_title(stored) == shown
