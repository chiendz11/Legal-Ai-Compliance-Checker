"""Streaming contract upload and MIME sniffing, plus UploadStorage / LocalUploadStorage."""

import hashlib
import io
import os
import shutil
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Protocol

from legal_checker.shared.contracts.assessment import SourceDocument
from legal_checker.shared.storage.http import (
    SourceFormatError,
    SourceIntegrityError,
    SourceStorageError,
    SourceTooLargeError,
)
from legal_checker.shared.storage.source import SourceStorage

UPLOAD_SCHEME = "upload://"
PDF = "application/pdf"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
EXTENSIONS = {PDF: "pdf", DOCX: "docx"}
_STREAM_CHUNK_BYTES = 1024 * 1024
_SPOOL_BYTES = 2 * 1024 * 1024


@dataclass(frozen=True)
class StoredUpload:
    object_uri: str
    sha256: str
    mime_type: str
    size_bytes: int


class UploadStorage(Protocol):
    max_bytes: int

    def save(self, payload: bytes) -> StoredUpload: ...

    def save_stream(self, stream: BinaryIO) -> StoredUpload: ...

    def read(self, source: SourceDocument) -> bytes: ...


def sniff_mime_type_from_file(stream: BinaryIO) -> str:
    """Inspect magic bytes from a seekable binary stream without loading all bytes into RAM."""
    stream.seek(0)
    header = stream.read(5)
    stream.seek(0)
    if header.startswith(b"%PDF-"):
        return PDF
    if header.startswith(b"PK"):
        try:
            with zipfile.ZipFile(stream) as archive:
                if "word/document.xml" in archive.namelist():
                    stream.seek(0)
                    return DOCX
        except zipfile.BadZipFile:
            pass
        finally:
            stream.seek(0)
    raise SourceFormatError("Only PDF or DOCX contracts are accepted")


def sniff_mime_type(payload: bytes) -> str:
    """Trust the bytes, not the client's filename or Content-Type."""
    return sniff_mime_type_from_file(io.BytesIO(payload))


def buffer_stream_with_hash(stream: BinaryIO, *, max_bytes: int) -> tuple[BinaryIO, str, str, int]:
    """Stream chunks into a spooled temp file, enforcing max_bytes and computing SHA-256."""
    spool: BinaryIO = tempfile.SpooledTemporaryFile(max_size=_SPOOL_BYTES)
    digest = hashlib.sha256()
    total = 0
    stream.seek(0)
    try:
        while True:
            chunk = stream.read(_STREAM_CHUNK_BYTES)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise SourceTooLargeError(f"File exceeds {max_bytes} bytes")
            digest.update(chunk)
            spool.write(chunk)
        if total == 0:
            raise SourceFormatError("The uploaded file is empty")
        mime_type = sniff_mime_type_from_file(spool)
        spool.seek(0)
        return spool, digest.hexdigest(), mime_type, total
    except Exception:
        spool.close()
        raise


def validate_upload_uri(source: SourceDocument) -> str:
    if not source.object_uri or not source.object_uri.startswith(UPLOAD_SCHEME):
        raise SourceStorageError("Not an uploaded source")
    name = source.object_uri.removeprefix(UPLOAD_SCHEME)
    if "/" in name or "\\" in name or name.startswith(".") or not name:
        raise SourceStorageError("Invalid upload reference")
    return name


class LocalUploadStorage:
    def __init__(self, root: Path, *, max_bytes: int):
        self.root = Path(root)
        self.max_bytes = max_bytes

    def save(self, payload: bytes) -> StoredUpload:
        return self.save_stream(io.BytesIO(payload))

    def save_stream(self, stream: BinaryIO) -> StoredUpload:
        spool, sha, mime_type, size_bytes = buffer_stream_with_hash(
            stream, max_bytes=self.max_bytes
        )
        try:
            name = f"{sha}.{EXTENSIONS[mime_type]}"
            path = self.root / name
            if not path.exists():
                self.root.mkdir(parents=True, exist_ok=True)
                partial = path.with_suffix(f".{os.getpid()}.part")
                with partial.open("wb") as target:
                    shutil.copyfileobj(spool, target, length=_STREAM_CHUNK_BYTES)
                os.replace(partial, path)  # atomic: readers never see a partial file
            return StoredUpload(UPLOAD_SCHEME + name, sha, mime_type, size_bytes)
        finally:
            spool.close()

    def read(self, source: SourceDocument) -> bytes:
        name = validate_upload_uri(source)
        try:
            payload = (self.root / name).read_bytes()
        except FileNotFoundError as error:
            raise SourceStorageError("Uploaded source file is missing") from error
        if hashlib.sha256(payload).hexdigest() != source.sha256:
            raise SourceIntegrityError("Uploaded source does not match its SHA-256")
        return payload


class RoutingSourceStorage:
    """`upload://` sources from upload storage, everything else from the HTTP(S) cache."""

    def __init__(self, uploads: UploadStorage, remote: SourceStorage):
        self.uploads = uploads
        self.remote = remote

    def read(self, source: SourceDocument) -> bytes:
        if source.object_uri and source.object_uri.startswith(UPLOAD_SCHEME):
            return self.uploads.read(source)
        return self.remote.read(source)
