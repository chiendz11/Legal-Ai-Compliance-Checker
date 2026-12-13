"""Group A step 2: C03 extraction of contract-authored legal citations."""

from datetime import date

from legal_checker.modules.documents.chunker import chunk_document
from legal_checker.modules.documents.citation_extractor import extract_citations
from legal_checker.modules.documents.parser import DocumentPage, DocumentText
from legal_checker.shared.contracts.assessment import AssessmentCase, SourceDocument
from legal_checker.shared.contracts.common import DeploymentPin
from legal_checker.shared.contracts.document_intelligence import (
    ContractProfile,
    DocumentIntelligenceResult,
    ProfileFields,
)
from legal_checker.workflows.handoffs import validate_document

HD = "HD_TEST"


def _citations(*pages: str):
    document = DocumentText(
        "a" * 64, tuple(DocumentPage(i, t, "TEXT", True) for i, t in enumerate(pages, 1))
    )
    chunks = chunk_document(document, hop_dong_id=HD, version="v")
    return chunks, extract_citations(chunks, version="v")


def _by_so_hieu(records):
    return {r.so_hieu: r for r in records if r.so_hieu}


def test_number_and_name_are_merged_into_one_citation():
    _, records = _citations(
        "Căn cứ Bộ luật dân sự số 91/2015/QH13;\n"
        "Căn cứ Luật Kinh Doanh Bất Động Sản số 66/2014/QH13 ngày 25/11/2014;\n"
        "Căn cứ Nghị định số 99/2015/NĐ-CP;\n"
        "Căn cứ Thông tư 02/2016/TT-BXD;\n"
    )
    by_so = _by_so_hieu(records)
    assert set(by_so) == {"91/2015/QH13", "66/2014/QH13", "99/2015/NĐ-CP", "02/2016/TT-BXD"}
    assert (by_so["91/2015/QH13"].loai_van_ban, by_so["91/2015/QH13"].ten_van_ban) == (
        "Bộ luật",
        "Bộ luật dân sự",
    )
    assert by_so["66/2014/QH13"].ten_van_ban == "Luật Kinh Doanh Bất Động Sản"
    assert by_so["99/2015/NĐ-CP"].loai_van_ban == "Nghị định"
    assert by_so["02/2016/TT-BXD"].loai_van_ban == "Thông tư"
    assert all(r.status == "EXTRACTED" and r.nam for r in by_so.values())


def test_contract_numbers_and_generic_law_phrases_are_not_citations():
    _, records = _citations(
        "Hợp đồng số TEST-070/2017/HDMB.\n"
        "Các Bên tuân thủ pháp Luật Việt Nam và quy định của pháp luật hiện hành.\n"
        "Luật sư của Bên Mua có mặt.\n"
    )
    assert records == []


def test_name_stops_before_the_rest_of_the_sentence():
    _, records = _citations("Theo quy định của Luật Nhà ở và theo thỏa thuận của các Bên.\n")
    (record,) = records
    assert (record.ten_van_ban, record.status, record.nam) == ("Luật Nhà ở", "AMBIGUOUS", None)


def test_law_with_year_and_article_reference():
    _, records = _citations(
        "Theo Khoản 1 Điều 55 của Luật Kinh doanh bất động sản 2014, Bên Bán bảo lãnh.\n"
    )
    (record,) = records
    assert record.ten_van_ban == "Luật Kinh doanh bất động sản"
    assert (record.nam, record.dieu, record.khoan, record.status) == (2014, "55", "1", "EXTRACTED")
    assert record.raw_text.startswith("Khoản 1 Điều 55")


def test_name_wrapped_onto_next_line_is_kept_whole():
    _, records = _citations("Căn cứ Luật Kinh\nDoanh Bất Động Sản số 66/2014/QH13;\n")
    (record,) = records
    assert record.ten_van_ban == "Luật Kinh Doanh Bất Động Sản"


def test_lowercase_law_name_and_full_date_give_a_year():
    _, records = _citations(
        "Căn cứ Luật bảo vệ người tiêu dùng;\n"
        "Căn cứ Luật Nhà ở ngày 25 tháng 11 năm 2014 và các văn bản hướng dẫn thi hành;\n"
    )
    by_name = {r.ten_van_ban: r for r in records}
    assert by_name["Luật bảo vệ người tiêu dùng"].status == "AMBIGUOUS"
    assert (by_name["Luật Nhà ở"].nam, by_name["Luật Nhà ở"].status) == (2014, "EXTRACTED")


def test_number_broken_after_hyphen_is_joined():
    _, records = _citations("Theo Điều 35 của Nghị định số 99/2015/NĐ-\nCP ngày 20/10/2015.\n")
    (record,) = records
    assert (record.so_hieu, record.dieu) == ("99/2015/NĐ-CP", "35")
    assert record.raw_text.endswith("NĐ-\nCP")


def test_repeated_mentions_are_grouped_with_exact_quotes():
    chunks, records = _citations(
        "ĐIỀU 1. CĂN CỨ\nTheo Luật Nhà ở.\nĐIỀU 2. BẢO TRÌ\nTheo Luật Nhà ở.\n"
    )
    (record,) = records
    assert len(record.mentions) == 2
    text = {c.doan_id: c.noi_dung for c in chunks}
    assert all(text[m.doan_id][m.start : m.end] == m.quote for m in record.mentions)
    assert len(record.to_contract().evidence) == 2


def test_unknown_future_document_is_still_extracted():
    _, records = _citations("Theo Nghị định 999/2099/NĐ-CP.\n")
    (record,) = records
    assert (record.so_hieu, record.status) == ("999/2099/NĐ-CP", "EXTRACTED")


def test_output_validates_as_document_intelligence_result():
    chunks, records = _citations(
        "Căn cứ Bộ luật dân sự số 91/2015/QH13;\nĐIỀU 1. GIÁ\nTheo Luật Nhà ở.\n"
    )
    case = AssessmentCase(
        ca_id="CA_TEST",
        hop_dong_id=HD,
        source=SourceDocument(
            tep_id="TEP", object_uri="x://HD.pdf", mime_type="application/pdf", sha256="a" * 64
        ),
        assessment_context={"ngay_danh_gia": date(2026, 11, 2)},
        deployment=DeploymentPin(phien_ban_id="P", rule_version="R", legal_knowledge_version="L"),
        tenant_id="T",
        created_by="dev",
    )
    result = DocumentIntelligenceResult(
        contract_profile=ContractProfile(hop_dong_id=HD, profile=ProfileFields()),
        chunks=[c.to_contract() for c in chunks],
        citations=[r.to_contract() for r in records],
    )
    validate_document(case, result)


def test_citation_split_by_chunker_is_joined_with_exact_source_mentions():
    import hashlib
    from dataclasses import replace

    from legal_checker.modules.documents.chunker import ChunkRecord

    left = "Căn cứ Luật Kinh doanh"
    right = " Bất động sản số 66/2014/QH13 ngày 25/11/2014;"

    def chunk(key, text, start, order):
        return ChunkRecord(
            key,
            HD,
            order,
            1,
            1,
            None,
            text,
            hashlib.sha256(text.encode()).hexdigest(),
            start,
            start + len(text),
        )

    a, b = chunk("A", left, 0, 1), chunk("B", right, len(left), 2)
    [record] = extract_citations([a, b], version="new")
    assert record.so_hieu == "66/2014/QH13"
    assert record.ten_van_ban == "Luật Kinh doanh Bất động sản"
    assert record.raw_text == "Luật Kinh doanh" + right[: right.index(" ngày")]
    assert {m.doan_id for m in record.mentions} == {"A", "B"}
    chunks = {c.doan_id: c for c in [a, b]}
    assert all(chunks[m.doan_id].noi_dung[m.start : m.end] == m.quote for m in record.mentions)
    separate = extract_citations(
        [a, replace(b, global_start=500, global_end=500 + len(right))], version="new"
    )
    assert not any(r.so_hieu and r.ten_van_ban for r in separate)


def test_dynamic_and_static_name_references_keep_distinct_context():
    _, records = _citations("Theo Luật Nhà ở hiện hành; theo Luật Nhà ở và thỏa thuận này.")
    assert len(records) == 2
    assert any("hiện hành" in r.raw_text for r in records)


def test_output_contracts_v2_populate_mention_offsets_and_flag_malformed_year():
    text = "Căn cứ Luật số 59/210/QH12 ngày 17/11/2010 và Luật số 27/2023/QH15."
    doc = DocumentText("a" * 64, (DocumentPage(1, text, "TEXT", True),))
    chunks = chunk_document(doc, hop_dong_id=HD, version="v2")
    records = extract_citations(chunks, version="v2", document=doc)
    contracts = [r.to_contract() for r in records]
    by_raw = {c.raw_text: c for c in contracts}
    malformed = next(c for raw, c in by_raw.items() if "59/210/QH12" in raw)
    assert malformed.normalized.nam is None
    assert malformed.normalized.so_hieu == "59/210/QH12"
    pos = malformed.evidence[0]
    assert pos.observed_so_hieu == "59/210/QH12"
    assert chunks[0].noi_dung[pos.ky_tu_bat_dau : pos.ky_tu_ket_thuc] == pos.mention_text


def test_nbsp_wrapped_citation_housing_regulation_and_technical_standards():
    _, wrapped = _citations(
        "Theo Điều 36 của Nghị định \nsố\xa099/2015/NĐ-CP và quy định liên quan."
    )
    assert len(wrapped) == 1
    assert wrapped[0].so_hieu == "99/2015/NĐ-CP"
    assert wrapped[0].loai_van_ban == "Nghị định"
    assert wrapped[0].dieu == "36"
    assert wrapped[0].status == "EXTRACTED"

    _, standalone_reg = _citations("Áp dụng theo Quy chế quản lý, sử dụng nhà chung cư.")
    assert len(standalone_reg) == 1
    assert standalone_reg[0].ten_van_ban == "Quy chế quản lý, sử dụng nhà chung cư"
    assert standalone_reg[0].loai_van_ban == "Thông tư"
    assert standalone_reg[0].status == "AMBIGUOUS"

    _, attached_reg = _citations(
        "Thông tư số 02/2016/TT-BXD ban hành Quy chế quản lý, sử dụng nhà chung cư."
    )
    assert len(attached_reg) == 1
    assert attached_reg[0].so_hieu == "02/2016/TT-BXD"

    _, standards = _citations(
        "Tuân thủ TCVN 2737 : 2020 và quy chuẩn QCVN 04-1:2015/BXD trong thiết kế."
    )
    by_so = _by_so_hieu(standards)
    assert set(by_so) == {"TCVN 2737:2020", "QCVN 04-1:2015/BXD"}
    assert (by_so["TCVN 2737:2020"].loai_van_ban, by_so["TCVN 2737:2020"].nam) == ("TCVN", 2020)
    assert (by_so["QCVN 04-1:2015/BXD"].loai_van_ban, by_so["QCVN 04-1:2015/BXD"].nam) == (
        "QCVN",
        2015,
    )
    assert all(r.status == "EXTRACTED" for r in by_so.values())
