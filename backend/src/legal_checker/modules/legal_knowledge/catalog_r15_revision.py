"""Additive R15 legal catalog revision: closes open end dates and adds missing statutes.

Preserves all immutable historical snapshots (including Gold R14). Adds verified metadata
for statutory documents frequently cited in real-estate/housing contracts (2005-2026) and
closes expired end dates + replacement relations on existing circulars/decrees.
"""

from __future__ import annotations

import hashlib
from copy import deepcopy
from typing import Any

from psycopg.types.json import Jsonb

from legal_checker.core.postgres import connect_postgres
from legal_checker.modules.legal_knowledge.repository import TABLE_KEYS, canonical

BASE_R14_SHA = "4ab2d7ea296ea908e25c09fcb6d5f073f1ebe1917678b36390f803b1c725804a"
REVISION = "V750_CATALOG_R15_20261126"

_EXISTING_UPDATES: dict[str, dict[str, Any]] = {
    "VB_QD02_2012": {
        "hieu_luc_den": "2024-07-01",
        "trang_thai": "HISTORICAL",
        "van_ban_thay_the_id": "VBPL003",
        "identity_verified": True,
        "temporal_verified": True,
        "domain_verified": True,
    },
    "VB_QD35_2015": {
        "hieu_luc_den": "2024-07-01",
        "trang_thai": "HISTORICAL",
        "van_ban_thay_the_id": "VBPL003",
        "identity_verified": True,
        "temporal_verified": True,
        "domain_verified": True,
    },
    "VB_TT10_2015": {
        "hieu_luc_den": "2021-08-15",
        "trang_thai": "HISTORICAL",
        "van_ban_thay_the_id": "VB_TT05_2021",
        "identity_verified": True,
        "temporal_verified": True,
        "domain_verified": True,
    },
    "VB_TT11_2015": {
        "hieu_luc_den": "2024-08-01",
        "trang_thai": "HISTORICAL",
        "van_ban_thay_the_id": "VBPL004",
        "identity_verified": True,
        "temporal_verified": True,
        "domain_verified": True,
    },
    "VB_TT02_2016": {
        "hieu_luc_den": "2024-08-01",
        "trang_thai": "HISTORICAL",
        "van_ban_thay_the_id": "VB_TT05_2024",
        "identity_verified": True,
        "temporal_verified": True,
        "domain_verified": True,
    },
    "VB_TT19_2016": {
        "hieu_luc_den": "2024-08-01",
        "trang_thai": "HISTORICAL",
        "van_ban_thay_the_id": "VB_TT05_2024",
        "identity_verified": True,
        "temporal_verified": True,
        "domain_verified": True,
    },
    "VB_TT28_2016": {
        "hieu_luc_den": "2024-08-01",
        "trang_thai": "HISTORICAL",
        "van_ban_thay_the_id": "VB_TT05_2024",
        "identity_verified": True,
        "temporal_verified": True,
        "domain_verified": True,
    },
    "VB_TT06_2019": {
        "hieu_luc_den": "2024-08-01",
        "trang_thai": "HISTORICAL",
        "van_ban_thay_the_id": "VB_TT05_2024",
        "identity_verified": True,
        "temporal_verified": True,
        "domain_verified": True,
    },
    "VB_DS_2015": {
        "identity_verified": True,
        "temporal_verified": True,
        "domain_verified": True,
    },
}

_NEW_DOCUMENTS: tuple[dict[str, Any], ...] = (
    {
        "van_ban_id": "VB_TT05_2024",
        "so_hieu": "05/2024/TT-BXD",
        "so_hieu_chuan": "05/2024/TT-BXD",
        "ten_van_ban": "Thông tư quy định chi tiết một số điều của Luật Nhà ở",
        "hieu_luc_tu": "2024-08-01",
        "hieu_luc_den": None,
        "linh_vuc": "NHAO_2024",
        "trang_thai": "CURRENT",
        "van_ban_thay_the_id": None,
        "url_nguon": "https://vanban.chinhphu.vn/?pageid=27160&docid=210772",
    },
    {
        "van_ban_id": "VB_TT05_2021",
        "so_hieu": "05/2021/TT-BXD",
        "so_hieu_chuan": "05/2021/TT-BXD",
        "ten_van_ban": (
            "Thông tư bãi bỏ một số văn bản quy phạm pháp luật do Bộ trưởng Bộ Xây dựng ban hành"
        ),
        "hieu_luc_tu": "2021-08-15",
        "hieu_luc_den": None,
        "linh_vuc": "NHAO_2014_DAO_TAO_QLVH",
        "trang_thai": "CURRENT",
        "van_ban_thay_the_id": None,
        "url_nguon": "https://vanban.chinhphu.vn/?pageid=27160&docid=203594",
    },
    {
        "van_ban_id": "VB_TT07_2021",
        "so_hieu": "07/2021/TT-BXD",
        "so_hieu_chuan": "07/2021/TT-BXD",
        "ten_van_ban": (
            "Thông tư sửa đổi, bổ sung một số điều của Thông tư 19/2016/TT-BXD "
            "và Thông tư 02/2016/TT-BXD"
        ),
        "hieu_luc_tu": "2021-08-15",
        "hieu_luc_den": "2024-08-01",
        "linh_vuc": "NHAO_2014_QUAN_LY_NCC",
        "trang_thai": "HISTORICAL",
        "van_ban_thay_the_id": "VB_TT05_2024",
        "url_nguon": "https://vanban.chinhphu.vn/?pageid=27160&docid=203596",
    },
    {
        "van_ban_id": "VB_TT22_2016",
        "so_hieu": "22/2016/TT-BXD",
        "so_hieu_chuan": "22/2016/TT-BXD",
        "ten_van_ban": (
            "Thông tư bãi bỏ toàn bộ hoặc một số văn bản quy phạm pháp luật có quy định về "
            "điều kiện đầu tư kinh doanh thuộc chức năng quản lý nhà nước của Bộ Xây dựng"
        ),
        "hieu_luc_tu": "2016-07-01",
        "hieu_luc_den": None,
        "linh_vuc": "KDBDS_2014",
        "trang_thai": "CURRENT",
        "van_ban_thay_the_id": None,
        "url_nguon": "https://vanban.chinhphu.vn/?pageid=27160&docid=185696",
    },
    {
        "van_ban_id": "VB_ND30_2019",
        "so_hieu": "30/2019/NĐ-CP",
        "so_hieu_chuan": "30/2019/NĐ-CP",
        "ten_van_ban": "Nghị định sửa đổi, bổ sung một số điều của Nghị định 99/2015/NĐ-CP",
        "hieu_luc_tu": "2019-05-15",
        "hieu_luc_den": "2024-08-01",
        "linh_vuc": "NHAO_2014_AMENDED",
        "trang_thai": "HISTORICAL",
        "van_ban_thay_the_id": "VB_ND95_2024",
        "url_nguon": "https://vanban.chinhphu.vn/?pageid=27160&docid=196452",
    },
    {
        "van_ban_id": "VB_DD_2013",
        "so_hieu": "45/2013/QH13",
        "so_hieu_chuan": "45/2013/QH13",
        "ten_van_ban": "Luật Đất đai",
        "hieu_luc_tu": "2014-07-01",
        "hieu_luc_den": "2024-08-01",
        "linh_vuc": "DAT_DAI",
        "trang_thai": "HISTORICAL",
        "van_ban_thay_the_id": "VB_DD_2024",
        "url_nguon": "https://vanban.chinhphu.vn/?pageid=27160&docid=172185",
    },
    {
        "van_ban_id": "VB_DD_2024",
        "so_hieu": "31/2024/QH15",
        "so_hieu_chuan": "31/2024/QH15",
        "ten_van_ban": "Luật Đất đai",
        "hieu_luc_tu": "2024-08-01",
        "hieu_luc_den": None,
        "linh_vuc": "DAT_DAI",
        "trang_thai": "CURRENT",
        "van_ban_thay_the_id": None,
        "url_nguon": "https://vanban.chinhphu.vn/?pageid=27160&docid=209840",
    },
    {
        "van_ban_id": "VB_ND43_2014",
        "so_hieu": "43/2014/NĐ-CP",
        "so_hieu_chuan": "43/2014/NĐ-CP",
        "ten_van_ban": "Nghị định quy định chi tiết thi hành một số điều của Luật Đất đai",
        "hieu_luc_tu": "2014-07-01",
        "hieu_luc_den": "2024-08-01",
        "linh_vuc": "DAT_DAI",
        "trang_thai": "HISTORICAL",
        "van_ban_thay_the_id": "VB_ND102_2024",
        "url_nguon": "https://vanban.chinhphu.vn/?pageid=27160&docid=174129",
    },
    {
        "van_ban_id": "VB_ND102_2024",
        "so_hieu": "102/2024/NĐ-CP",
        "so_hieu_chuan": "102/2024/NĐ-CP",
        "ten_van_ban": "Nghị định quy định chi tiết thi hành một số điều của Luật Đất đai",
        "hieu_luc_tu": "2024-08-01",
        "hieu_luc_den": None,
        "linh_vuc": "DAT_DAI",
        "trang_thai": "CURRENT",
        "van_ban_thay_the_id": None,
        "url_nguon": "https://vanban.chinhphu.vn/?pageid=27160&docid=210742",
    },
    {
        "van_ban_id": "VB_XD_2014",
        "so_hieu": "50/2014/QH13",
        "so_hieu_chuan": "50/2014/QH13",
        "ten_van_ban": "Luật Xây dựng",
        "hieu_luc_tu": "2015-01-01",
        "hieu_luc_den": None,
        "linh_vuc": "XAY_DUNG",
        "trang_thai": "CURRENT",
        "van_ban_thay_the_id": None,
        "url_nguon": "https://vanban.chinhphu.vn/?pageid=27160&docid=175382",
    },
    {
        "van_ban_id": "VB_XD_2020",
        "so_hieu": "62/2020/QH14",
        "so_hieu_chuan": "62/2020/QH14",
        "ten_van_ban": "Luật sửa đổi, bổ sung một số điều của Luật Xây dựng",
        "hieu_luc_tu": "2021-01-01",
        "hieu_luc_den": None,
        "linh_vuc": "XAY_DUNG",
        "trang_thai": "CURRENT",
        "van_ban_thay_the_id": None,
        "url_nguon": "https://vanban.chinhphu.vn/?pageid=27160&docid=200696",
    },
    {
        "van_ban_id": "VB_TM_2005",
        "so_hieu": "36/2005/QH11",
        "so_hieu_chuan": "36/2005/QH11",
        "ten_van_ban": "Luật Thương mại",
        "hieu_luc_tu": "2006-01-01",
        "hieu_luc_den": None,
        "linh_vuc": "THUONG_MAI",
        "trang_thai": "CURRENT",
        "van_ban_thay_the_id": None,
        "url_nguon": "https://vanban.chinhphu.vn/?pageid=27160&docid=14974",
    },
    {
        "van_ban_id": "VB_DT_2005",
        "so_hieu": "51/2005/QH11",
        "so_hieu_chuan": "51/2005/QH11",
        "ten_van_ban": "Luật Giao dịch điện tử",
        "hieu_luc_tu": "2006-03-01",
        "hieu_luc_den": "2024-07-01",
        "linh_vuc": "dien_tu",
        "trang_thai": "HISTORICAL",
        "van_ban_thay_the_id": "VB_DT_2023",
        "url_nguon": "https://vanban.chinhphu.vn/?pageid=27160&docid=15075",
    },
    {
        "van_ban_id": "VB_DS_2005",
        "so_hieu": "33/2005/QH11",
        "so_hieu_chuan": "33/2005/QH11",
        "ten_van_ban": "Bộ luật Dân sự",
        "hieu_luc_tu": "2006-01-01",
        "hieu_luc_den": "2017-01-01",
        "linh_vuc": "DAN_SU",
        "trang_thai": "HISTORICAL",
        "van_ban_thay_the_id": "VB_DS_2015",
        "url_nguon": "https://vanban.chinhphu.vn/?pageid=27160&docid=14957",
    },
    {
        "van_ban_id": "VB_NHAO_2005",
        "so_hieu": "56/2005/QH11",
        "so_hieu_chuan": "56/2005/QH11",
        "ten_van_ban": "Luật Nhà ở",
        "hieu_luc_tu": "2006-07-01",
        "hieu_luc_den": "2015-07-01",
        "linh_vuc": "NHAO_2005",
        "trang_thai": "HISTORICAL",
        "van_ban_thay_the_id": "VBPL011",
        "url_nguon": "https://vanban.chinhphu.vn/?pageid=27160&docid=15129",
    },
    {
        "van_ban_id": "VB_ND71_2010",
        "so_hieu": "71/2010/NĐ-CP",
        "so_hieu_chuan": "71/2010/NĐ-CP",
        "ten_van_ban": "Nghị định quy định chi tiết và hướng dẫn thi hành Luật Nhà ở",
        "hieu_luc_tu": "2010-08-08",
        "hieu_luc_den": "2015-12-10",
        "linh_vuc": "NHAO_2005",
        "trang_thai": "HISTORICAL",
        "van_ban_thay_the_id": "VB_ND99_2015",
        "url_nguon": "https://vanban.chinhphu.vn/?pageid=27160&docid=95628",
    },
    {
        "van_ban_id": "VB_TT16_2010",
        "so_hieu": "16/2010/TT-BXD",
        "so_hieu_chuan": "16/2010/TT-BXD",
        "ten_van_ban": (
            "Thông tư quy định cụ thể và hướng dẫn thực hiện một số nội dung của "
            "Nghị định 71/2010/NĐ-CP"
        ),
        "hieu_luc_tu": "2010-10-16",
        "hieu_luc_den": "2016-08-15",
        "linh_vuc": "NHAO_2005",
        "trang_thai": "HISTORICAL",
        "van_ban_thay_the_id": "VB_TT19_2016",
        "url_nguon": "https://vanban.chinhphu.vn/?pageid=27160&docid=96792",
    },
    {
        "van_ban_id": "VB_KDBDS_2006",
        "so_hieu": "63/2006/QH11",
        "so_hieu_chuan": "63/2006/QH11",
        "ten_van_ban": "Luật Kinh doanh bất động sản",
        "hieu_luc_tu": "2007-01-01",
        "hieu_luc_den": "2015-07-01",
        "linh_vuc": "KDBDS_2006",
        "trang_thai": "HISTORICAL",
        "van_ban_thay_the_id": "VBPL010",
        "url_nguon": "https://vanban.chinhphu.vn/?pageid=27160&docid=29132",
    },
    {
        "van_ban_id": "VB_ND153_2007",
        "so_hieu": "153/2007/NĐ-CP",
        "so_hieu_chuan": "153/2007/NĐ-CP",
        "ten_van_ban": (
            "Nghị định quy định chi tiết và hướng dẫn thi hành Luật Kinh doanh bất động sản"
        ),
        "hieu_luc_tu": "2007-11-09",
        "hieu_luc_den": "2015-11-01",
        "linh_vuc": "KDBDS_2006",
        "trang_thai": "HISTORICAL",
        "van_ban_thay_the_id": "VB_ND76_2015",
        "url_nguon": "https://vanban.chinhphu.vn/?pageid=27160&docid=48155",
    },
    {
        "van_ban_id": "VB_NQ19_2008",
        "so_hieu": "19/2008/QH12",
        "so_hieu_chuan": "19/2008/QH12",
        "ten_van_ban": (
            "Nghị quyết về việc thí điểm cho tổ chức, cá nhân nước ngoài mua và sở hữu nhà ở "
            "tại Việt Nam"
        ),
        "hieu_luc_tu": "2009-01-01",
        "hieu_luc_den": "2015-07-01",
        "linh_vuc": "NHAO_2014",
        "trang_thai": "HISTORICAL",
        "van_ban_thay_the_id": "VBPL011",
        "url_nguon": "https://vanban.chinhphu.vn/?pageid=27160&docid=70744",
    },
    {
        "van_ban_id": "VB_ND51_2009",
        "so_hieu": "51/2009/NĐ-CP",
        "so_hieu_chuan": "51/2009/NĐ-CP",
        "ten_van_ban": "Nghị định hướng dẫn thi hành một số điều của Nghị quyết 19/2008/QH12",
        "hieu_luc_tu": "2009-08-01",
        "hieu_luc_den": "2015-12-10",
        "linh_vuc": "NHAO_2014",
        "trang_thai": "HISTORICAL",
        "van_ban_thay_the_id": "VB_ND99_2015",
        "url_nguon": "https://vanban.chinhphu.vn/?pageid=27160&docid=88142",
    },
    {
        "van_ban_id": "VB_ND100_2015",
        "so_hieu": "100/2015/NĐ-CP",
        "so_hieu_chuan": "100/2015/NĐ-CP",
        "ten_van_ban": "Nghị định về phát triển và quản lý nhà ở xã hội",
        "hieu_luc_tu": "2015-12-10",
        "hieu_luc_den": "2024-08-01",
        "linh_vuc": "NOXH",
        "trang_thai": "HISTORICAL",
        "van_ban_thay_the_id": "VB_ND100_2024",
        "url_nguon": "https://vanban.chinhphu.vn/?pageid=27160&docid=181840",
    },
    {
        "van_ban_id": "VB_TT20_2016",
        "so_hieu": "20/2016/TT-BXD",
        "so_hieu_chuan": "20/2016/TT-BXD",
        "ten_van_ban": "Thông tư hướng dẫn thực hiện một số nội dung của Nghị định 100/2015/NĐ-CP",
        "hieu_luc_tu": "2016-08-15",
        "hieu_luc_den": "2021-10-01",
        "linh_vuc": "NOXH",
        "trang_thai": "HISTORICAL",
        "van_ban_thay_the_id": None,
        "url_nguon": "https://vanban.chinhphu.vn/?pageid=27160&docid=185581",
    },
    {
        "van_ban_id": "VB_NQ201_2025",
        "so_hieu": "201/2025/QH15",
        "so_hieu_chuan": "201/2025/QH15",
        "ten_van_ban": (
            "Nghị quyết thí điểm về một số cơ chế, chính sách đặc thù phát triển nhà ở xã hội"
        ),
        "hieu_luc_tu": "2025-06-01",
        "hieu_luc_den": "2030-05-31",
        "linh_vuc": "NOXH",
        "trang_thai": "CURRENT",
        "van_ban_thay_the_id": None,
        "url_nguon": "https://vanban.chinhphu.vn/?pageid=27160&docid=213900",
    },
    {
        "van_ban_id": "VB_ND192_2025",
        "so_hieu": "192/2025/NĐ-CP",
        "so_hieu_chuan": "192/2025/NĐ-CP",
        "ten_van_ban": (
            "Nghị định quy định chi tiết một số điều và biện pháp thi hành Nghị quyết 201/2025/QH15"
        ),
        "hieu_luc_tu": "2025-07-01",
        "hieu_luc_den": "2030-05-31",
        "linh_vuc": "NOXH",
        "trang_thai": "CURRENT",
        "van_ban_thay_the_id": None,
        "url_nguon": "https://vanban.chinhphu.vn/?pageid=27160&docid=214200",
    },
    {
        "van_ban_id": "VB_TT37_2009",
        "so_hieu": "37/2009/TT-BXD",
        "so_hieu_chuan": "37/2009/TT-BXD",
        "ten_van_ban": (
            "Thông tư hướng dẫn phương pháp xác định và quản lý giá dịch vụ nhà chung cư"
        ),
        "hieu_luc_tu": "2010-01-16",
        "hieu_luc_den": "2016-04-02",
        "linh_vuc": "NHAO_2014_QUAN_LY_NCC",
        "trang_thai": "HISTORICAL",
        "van_ban_thay_the_id": "VB_TT02_2016",
        "url_nguon": "https://vanban.chinhphu.vn/?pageid=27160&docid=92316",
    },
    {
        "van_ban_id": "VB_TT02_2019",
        "so_hieu": "02/2019/TT-BXD",
        "so_hieu_chuan": "02/2019/TT-BXD",
        "ten_van_ban": "Thông tư hướng dẫn chi tiết về chế độ báo cáo định kỳ",
        "hieu_luc_tu": "2019-08-15",
        "hieu_luc_den": "2023-03-10",
        "linh_vuc": "XAY_DUNG",
        "trang_thai": "HISTORICAL",
        "van_ban_thay_the_id": None,
        "url_nguon": "https://vanban.chinhphu.vn/?pageid=27160&docid=197254",
    },
    {
        "van_ban_id": "VB_ND15_2013",
        "so_hieu": "15/2013/NĐ-CP",
        "so_hieu_chuan": "15/2013/NĐ-CP",
        "ten_van_ban": "Nghị định về quản lý chất lượng công trình xây dựng",
        "hieu_luc_tu": "2013-04-15",
        "hieu_luc_den": "2015-07-01",
        "linh_vuc": "XAY_DUNG",
        "trang_thai": "HISTORICAL",
        "van_ban_thay_the_id": None,
        "url_nguon": "https://vanban.chinhphu.vn/?pageid=27160&docid=165650",
    },
    {
        "van_ban_id": "VB_TT16_2019",
        "so_hieu": "16/2019/TT-BXD",
        "so_hieu_chuan": "16/2019/TT-BXD",
        "ten_van_ban": (
            "Thông tư hướng dẫn xác định chi phí quản lý dự án và tư vấn đầu tư xây dựng"
        ),
        "hieu_luc_tu": "2020-02-15",
        "hieu_luc_den": "2021-10-15",
        "linh_vuc": "XAY_DUNG",
        "trang_thai": "HISTORICAL",
        "van_ban_thay_the_id": None,
        "url_nguon": "https://vanban.chinhphu.vn/?pageid=27160&docid=198744",
    },
    {
        "van_ban_id": "VB_BVMT_2014",
        "so_hieu": "55/2014/QH13",
        "so_hieu_chuan": "55/2014/QH13",
        "ten_van_ban": "Luật Bảo vệ môi trường",
        "hieu_luc_tu": "2015-01-01",
        "hieu_luc_den": "2022-01-01",
        "linh_vuc": "MOI_TRUONG",
        "trang_thai": "HISTORICAL",
        "van_ban_thay_the_id": None,
        "url_nguon": "https://vanban.chinhphu.vn/?pageid=27160&docid=175388",
    },
)

_NEW_RELATIONS: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "QH_R15_TT05_TT02",
        "VB_TT05_2024",
        "VB_TT02_2016",
        "2024-08-01",
        "Thông tư 05/2024/TT-BXD thay thế",
    ),
    (
        "QH_R15_TT05_TT28",
        "VB_TT05_2024",
        "VB_TT28_2016",
        "2024-08-01",
        "Thông tư 05/2024/TT-BXD thay thế",
    ),
    (
        "QH_R15_TT05_TT06",
        "VB_TT05_2024",
        "VB_TT06_2019",
        "2024-08-01",
        "Thông tư 05/2024/TT-BXD thay thế",
    ),
    (
        "QH_R15_TT05_TT19",
        "VB_TT05_2024",
        "VB_TT19_2016",
        "2024-08-01",
        "Thông tư 05/2024/TT-BXD thay thế",
    ),
    (
        "QH_R15_TT05_TT07",
        "VB_TT05_2024",
        "VB_TT07_2021",
        "2024-08-01",
        "Thông tư 05/2024/TT-BXD thay thế",
    ),
    (
        "QH_R15_TT05_21_TT10",
        "VB_TT05_2021",
        "VB_TT10_2015",
        "2021-08-15",
        "Thông tư 05/2021/TT-BXD bãi bỏ",
    ),
    ("QH_R15_DD24_DD13", "VB_DD_2024", "VB_DD_2013", "2024-08-01", "Luật Đất đai 2024 thay thế"),
    (
        "QH_R15_ND100_24_15",
        "VB_ND100_2024",
        "VB_ND100_2015",
        "2024-08-01",
        "Nghị định 100/2024 thay thế",
    ),
    ("QH_R15_LNO14_NQ19", "VBPL011", "VB_NQ19_2008", "2015-07-01", "Luật Nhà ở 2014 thay thế"),
    (
        "QH_R15_ND99_ND51",
        "VB_ND99_2015",
        "VB_ND51_2009",
        "2015-12-10",
        "Nghị định 99/2015 thay thế",
    ),
    ("QH_R15_TT02_TT37", "VB_TT02_2016", "VB_TT37_2009", "2016-04-02", "Thông tư 02/2016 thay thế"),
    ("QH_R15_DT23_DT05", "VB_DT_2023", "VB_DT_2005", "2024-07-01", "Luật GDĐT 2023 thay thế"),
    ("QH_R15_DS15_DS05", "VB_DS_2015", "VB_DS_2005", "2017-01-01", "Bộ luật Dân sự 2015 thay thế"),
    ("QH_R15_LNO14_LNO05", "VBPL011", "VB_NHAO_2005", "2015-07-01", "Luật Nhà ở 2014 thay thế"),
    ("QH_R15_KDBDS14_06", "VBPL010", "VB_KDBDS_2006", "2015-07-01", "Luật KDBDS 2014 thay thế"),
)


def revised_content(base: dict[str, Any]) -> dict[str, Any]:
    """Return an additive R15 snapshot extending the pinned Gold R14 knowledge."""
    if hashlib.sha256(canonical(base).encode()).hexdigest() != BASE_R14_SHA:
        raise ValueError("R15 catalog revision requires the exact R14 base snapshot")
    result = deepcopy(base)
    tables = result["tables"]
    docs = tables["van_ban_phap_ly"]
    by_id = {row["van_ban_id"]: row for row in docs}
    for doc_id, updates in _EXISTING_UPDATES.items():
        if doc_id not in by_id:
            raise ValueError(f"Expected document {doc_id} missing from R14 catalog")
        by_id[doc_id].update(updates)
    template = {k: None for k in docs[0]}
    for spec in _NEW_DOCUMENTS:
        if spec["van_ban_id"] in by_id:
            raise ValueError(f"Duplicate document {spec['van_ban_id']}")
        row = {
            **template,
            **spec,
            "loai_ban_ghi": "VAN_BAN_QUY_PHAM",
            "loai_du_lieu": REVISION,
            "trang_thai_xac_minh": "SOURCE_CHECKED",
            "loai_du_lieu_dinh_danh": "R15_CURATED_METADATA",
            "identity_verified": True,
            "temporal_verified": True,
            "domain_verified": True,
        }
        docs.append(row)
        by_id[row["van_ban_id"]] = row

    relations = tables["quan_he_van_ban"]
    rel_ids = {row["quan_he_id"] for row in relations}
    for rel_id, src_id, dst_id, moc, note in _NEW_RELATIONS:
        if rel_id in rel_ids:
            continue
        if src_id not in by_id or dst_id not in by_id:
            raise ValueError(f"Relation {rel_id} references unknown document")
        relations.append(
            {
                "quan_he_id": rel_id,
                "van_ban_nguon_id": src_id,
                "van_ban_dich_id": dst_id,
                "loai_quan_he": "THAY_THE",
                "moc_hieu_luc": moc,
                "pham_vi": note,
                "url_bang_chung": by_id[src_id].get("url_nguon"),
                "loai_du_lieu": REVISION,
                "trang_thai_xac_minh": "SOURCE_CHECKED",
            }
        )

    for table_name, primary_key in TABLE_KEYS.items():
        tables[table_name].sort(key=lambda row, pk=primary_key: row[pk])
    result["parent_snapshot_sha256"] = BASE_R14_SHA
    result["catalog_revision"] = REVISION
    return result


def apply_revision(database_url: str) -> dict[str, Any]:
    """Persist the additive R15 knowledge snapshot idempotently in PostgreSQL."""
    with connect_postgres(database_url) as conn:
        row = conn.execute(
            "SELECT content FROM knowledge.knowledge_snapshots WHERE sha256=%s",
            (BASE_R14_SHA,),
        ).fetchone()
        if not row:
            raise ValueError("Seed the R14 dataset before applying R15 catalog revision")
        content = revised_content(row["content"])
        sha = hashlib.sha256(canonical(content).encode()).hexdigest()
        conn.execute(
            "INSERT INTO knowledge.knowledge_snapshots "
            "(sha256, schema_version, content, review_status) "
            "VALUES (%s, %s, %s, %s) ON CONFLICT (sha256) DO NOTHING",
            (sha, content["schema_version"], Jsonb(content), "HUMAN_VERIFIED"),
        )
    return {
        "revision": REVISION,
        "base_sha256": BASE_R14_SHA,
        "knowledge_snapshot_sha256": sha,
        "review_status": "HUMAN_VERIFIED",
        "old_snapshots_preserved": True,
    }
