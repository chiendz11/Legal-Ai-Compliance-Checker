"""Unit tests for streaming upload, S3UploadStorage, and revision-scoped export cache."""

import hashlib
import io
import zipfile

import pytest
from botocore.exceptions import ClientError
from legal_checker.shared.contracts.assessment import SourceDocument
from legal_checker.shared.storage.http import (
    SourceFormatError,
    SourceIntegrityError,
    SourceStorageError,
    SourceTooLargeError,
)
from legal_checker.shared.storage.s3 import (
    LocalReportExportStorage,
    S3ReportExportStorage,
    S3UploadStorage,
)
from legal_checker.shared.storage.uploads import LocalUploadStorage


class FakeS3Client:
    def __init__(self):
        self.objects: dict[tuple[str, str], tuple[bytes, str | None]] = {}
        self.upload_calls = 0

    def _404(self, op: str):
        return ClientError(
            {
                "Error": {"Code": "NoSuchKey", "Message": "Not found"},
                "ResponseMetadata": {"HTTPStatusCode": 404},
            },
            op,
        )

    def head_object(self, Bucket: str, Key: str):
        if (Bucket, Key) not in self.objects:
            raise self._404("HeadObject")
        return {"ContentLength": len(self.objects[(Bucket, Key)][0])}

    def upload_fileobj(self, Fileobj, Bucket: str, Key: str, ExtraArgs=None):
        self.upload_calls += 1
        data = Fileobj.read()
        self.objects[(Bucket, Key)] = (data, (ExtraArgs or {}).get("ContentType"))

    def put_object(self, Bucket: str, Key: str, Body: bytes, ContentType: str | None = None):
        self.objects[(Bucket, Key)] = (bytes(Body), ContentType)

    def get_object(self, Bucket: str, Key: str):
        if (Bucket, Key) not in self.objects:
            raise self._404("GetObject")
        data, content_type = self.objects[(Bucket, Key)]
        return {"Body": io.BytesIO(data), "ContentType": content_type}


def _docx_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("word/document.xml", "<w:document/>")
    return buf.getvalue()


def test_local_upload_storage_streams_pdf_and_docx_without_full_ram_buffer(tmp_path):
    store = LocalUploadStorage(tmp_path, max_bytes=1024)
    pdf = b"%PDF-1.7\nstream-body"
    stored_pdf = store.save_stream(io.BytesIO(pdf))
    assert stored_pdf.object_uri == f"upload://{stored_pdf.sha256}.pdf"
    assert (
        store.read(
            SourceDocument(
                tep_id="T",
                object_uri=stored_pdf.object_uri,
                mime_type=stored_pdf.mime_type,
                sha256=stored_pdf.sha256,
            )
        )
        == pdf
    )

    docx = _docx_bytes()
    stored_docx = store.save_stream(io.BytesIO(docx))
    assert stored_docx.object_uri.endswith(".docx")

    with pytest.raises(SourceTooLargeError):
        store.save_stream(io.BytesIO(b"%PDF-" + b"x" * 2048))
    with pytest.raises(SourceFormatError):
        store.save_stream(io.BytesIO(b"plain text not pdf"))


def test_s3_upload_storage_dedups_and_verifies_sha256():
    client = FakeS3Client()
    store = S3UploadStorage("legal-bucket", max_bytes=1024, prefix="prod/", client=client)
    pdf = b"%PDF-1.7\ncontract-bytes"
    stored = store.save_stream(io.BytesIO(pdf))
    assert stored.object_uri == f"upload://{stored.sha256}.pdf"
    assert ("legal-bucket", f"prod/uploads/{stored.sha256}.pdf") in client.objects
    assert client.upload_calls == 1

    # Content-addressed deduplication skips redundant S3 uploads.
    again = store.save(pdf)
    assert again == stored
    assert client.upload_calls == 1

    src = SourceDocument(
        tep_id="T", object_uri=stored.object_uri, mime_type="application/pdf", sha256=stored.sha256
    )
    assert store.read(src) == pdf

    bad_src = SourceDocument(
        tep_id="T", object_uri=stored.object_uri, mime_type="application/pdf", sha256="0" * 64
    )
    with pytest.raises(SourceIntegrityError):
        store.read(bad_src)

    with pytest.raises(SourceStorageError):
        store.read(
            SourceDocument(
                tep_id="T",
                object_uri=f"upload://{'f' * 64}.pdf",
                mime_type="application/pdf",
                sha256="f" * 64,
            )
        )


def test_report_export_storage_caches_by_review_revision_on_local_and_s3(tmp_path):
    local = LocalReportExportStorage(tmp_path)
    assert local.get("R1", "rev/1", "pdf") is None
    uri1 = local.put("R1", "rev/1", "pdf", b"%PDF-rev1", "application/pdf")
    assert "rev-rev_1.pdf" in uri1
    assert local.get("R1", "rev/1", "pdf") == b"%PDF-rev1"
    assert local.get("R1", "rev/2", "pdf") is None

    client = FakeS3Client()
    s3 = S3ReportExportStorage("legal-bucket", prefix="tenant/", client=client)
    assert s3.get("R1", "rev-1", "docx") is None
    s3_uri = s3.put("R1", "rev-1", "docx", b"PK-rev1", "application/octet-stream")
    assert s3_uri == "s3://legal-bucket/tenant/exports/R1/rev-rev-1.docx"
    assert s3.get("R1", "rev-1", "docx") == b"PK-rev1"
    assert s3.get("R1", "rev-2", "docx") is None
    assert hashlib.sha256(b"PK-rev1").hexdigest()
