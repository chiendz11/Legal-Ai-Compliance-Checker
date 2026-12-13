"""S3-backed Claim-Check upload storage and revision-keyed report export cache."""

import hashlib
import io
import os
import re
from pathlib import Path
from typing import Any, BinaryIO, Protocol

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from legal_checker.shared.contracts.assessment import SourceDocument
from legal_checker.shared.storage.http import SourceIntegrityError, SourceStorageError
from legal_checker.shared.storage.uploads import (
    EXTENSIONS,
    UPLOAD_SCHEME,
    StoredUpload,
    buffer_stream_with_hash,
    validate_upload_uri,
)

_SAFE_REV = re.compile(r"[^A-Za-z0-9._-]+")


def _sanitize_revision(review_revision: str) -> str:
    cleaned = _SAFE_REV.sub("_", str(review_revision).strip())
    return cleaned.strip(".") or "default"


def _normalize_prefix(prefix: str) -> str:
    cleaned = prefix.strip().strip("/")
    return f"{cleaned}/" if cleaned else ""


def _build_s3_client(region_name: str | None = None, endpoint_url: str | None = None):
    kwargs: dict[str, Any] = {}
    if region_name:
        kwargs["region_name"] = region_name
    if endpoint_url:
        kwargs["endpoint_url"] = endpoint_url
        # Custom S3-compatible endpoints (LocalStack/MinIO) require path-style addressing.
        kwargs["config"] = Config(s3={"addressing_style": "path"})
    return boto3.client("s3", **kwargs)


def _is_not_found(error: ClientError) -> bool:
    code = str(error.response.get("Error", {}).get("Code", ""))
    status = error.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    return code in {"404", "NoSuchKey", "NotFound"} or status == 404


class S3UploadStorage:
    """Content-addressed upload storage on AWS S3 or MinIO, preserving `upload://<sha>.<ext>`."""

    def __init__(
        self,
        bucket: str,
        *,
        max_bytes: int,
        prefix: str = "",
        region_name: str | None = None,
        endpoint_url: str | None = None,
        client: Any | None = None,
    ):
        if not bucket:
            raise ValueError("S3_BUCKET is required when STORAGE_BACKEND=s3")
        self.bucket = bucket
        self.max_bytes = max_bytes
        self.prefix = _normalize_prefix(prefix)
        self._client = client or _build_s3_client(
            region_name=region_name, endpoint_url=endpoint_url
        )

    def _key(self, name: str) -> str:
        return f"{self.prefix}uploads/{name}"

    def _exists(self, key: str) -> bool:
        try:
            self._client.head_object(Bucket=self.bucket, Key=key)
            return True
        except ClientError as error:
            if _is_not_found(error):
                return False
            raise SourceStorageError(f"S3 head_object failed: {error}") from error
        except BotoCoreError as error:
            raise SourceStorageError(f"S3 head_object failed: {error}") from error

    def save(self, payload: bytes) -> StoredUpload:
        return self.save_stream(io.BytesIO(payload))

    def save_stream(self, stream: BinaryIO) -> StoredUpload:
        spool, sha, mime_type, size_bytes = buffer_stream_with_hash(
            stream, max_bytes=self.max_bytes
        )
        try:
            name = f"{sha}.{EXTENSIONS[mime_type]}"
            key = self._key(name)
            if not self._exists(key):
                spool.seek(0)
                try:
                    self._client.upload_fileobj(
                        spool,
                        self.bucket,
                        key,
                        ExtraArgs={"ContentType": mime_type},
                    )
                except (ClientError, BotoCoreError) as error:
                    raise SourceStorageError(f"S3 upload failed: {error}") from error
            return StoredUpload(UPLOAD_SCHEME + name, sha, mime_type, size_bytes)
        finally:
            spool.close()

    def read(self, source: SourceDocument) -> bytes:
        name = validate_upload_uri(source)
        key = self._key(name)
        try:
            response = self._client.get_object(Bucket=self.bucket, Key=key)
            body = response["Body"]
            try:
                payload = body.read()
            finally:
                close = getattr(body, "close", None)
                if callable(close):
                    close()
        except ClientError as error:
            if _is_not_found(error):
                raise SourceStorageError("Uploaded source file is missing in S3") from error
            raise SourceStorageError(f"S3 read failed: {error}") from error
        except BotoCoreError as error:
            raise SourceStorageError(f"S3 read failed: {error}") from error
        if hashlib.sha256(payload).hexdigest() != source.sha256:
            raise SourceIntegrityError("Uploaded source does not match its SHA-256")
        return payload


class ReportExportStorage(Protocol):
    def get(self, bao_cao_id: str, review_revision: str, fmt: str) -> bytes | None: ...

    def put(
        self, bao_cao_id: str, review_revision: str, fmt: str, content: bytes, content_type: str
    ) -> str: ...


class LocalReportExportStorage:
    """Revision-scoped local cache for rendered report exports."""

    def __init__(self, root: Path):
        self.root = Path(root)

    def _path(self, bao_cao_id: str, review_revision: str, fmt: str) -> Path:
        safe_rev = _sanitize_revision(review_revision)
        return self.root / bao_cao_id / f"rev-{safe_rev}.{fmt}"

    def get(self, bao_cao_id: str, review_revision: str, fmt: str) -> bytes | None:
        path = self._path(bao_cao_id, review_revision, fmt)
        try:
            return path.read_bytes()
        except FileNotFoundError:
            return None

    def put(
        self, bao_cao_id: str, review_revision: str, fmt: str, content: bytes, content_type: str
    ) -> str:
        path = self._path(bao_cao_id, review_revision, fmt)
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_suffix(f".{os.getpid()}.part")
        partial.write_bytes(content)
        os.replace(partial, path)
        return path.as_uri()


class S3ReportExportStorage:
    """Revision-scoped S3 cache for rendered report exports."""

    def __init__(
        self,
        bucket: str,
        *,
        prefix: str = "",
        region_name: str | None = None,
        endpoint_url: str | None = None,
        client: Any | None = None,
    ):
        if not bucket:
            raise ValueError("S3_BUCKET is required when STORAGE_BACKEND=s3")
        self.bucket = bucket
        self.prefix = _normalize_prefix(prefix)
        self._client = client or _build_s3_client(
            region_name=region_name, endpoint_url=endpoint_url
        )

    def _key(self, bao_cao_id: str, review_revision: str, fmt: str) -> str:
        safe_rev = _sanitize_revision(review_revision)
        return f"{self.prefix}exports/{bao_cao_id}/rev-{safe_rev}.{fmt}"

    def get(self, bao_cao_id: str, review_revision: str, fmt: str) -> bytes | None:
        key = self._key(bao_cao_id, review_revision, fmt)
        try:
            response = self._client.get_object(Bucket=self.bucket, Key=key)
            body = response["Body"]
            try:
                return body.read()
            finally:
                close = getattr(body, "close", None)
                if callable(close):
                    close()
        except ClientError as error:
            if _is_not_found(error):
                return None
            raise SourceStorageError(f"S3 export read failed: {error}") from error
        except BotoCoreError as error:
            raise SourceStorageError(f"S3 export read failed: {error}") from error

    def put(
        self, bao_cao_id: str, review_revision: str, fmt: str, content: bytes, content_type: str
    ) -> str:
        key = self._key(bao_cao_id, review_revision, fmt)
        try:
            self._client.put_object(
                Bucket=self.bucket,
                Key=key,
                Body=content,
                ContentType=content_type,
            )
        except (ClientError, BotoCoreError) as error:
            raise SourceStorageError(f"S3 export write failed: {error}") from error
        return f"s3://{self.bucket}/{key}"
