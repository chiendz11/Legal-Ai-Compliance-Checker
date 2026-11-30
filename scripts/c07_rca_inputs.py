"""Read pinned DEV artifacts and reconstruct native C07 inputs without changing runtime state."""

import hashlib
import json
from collections import defaultdict
from unittest.mock import patch

from legal_checker.core.config import Settings
from legal_checker.modules.compliance import document_review
from legal_checker.modules.compliance.input_repository import readonly_database
from legal_checker.modules.compliance.source_verifier import SourceFactVerifier
from legal_checker.modules.legal_knowledge.repository import Knowledge
from legal_checker.shared.contracts.common import Context
from legal_checker.shared.contracts.document_intelligence import (
    ContractProfile,
    DocumentReadCoverage,
)
from legal_checker.shared.contracts.reasoning import ReasoningRequest

from scripts.run_benchmark import read_json

ARMS = ("A-static", "B-workload")
SNAPSHOT = "4ab2d7ea296ea908e25c09fcb6d5f073f1ebe1917678b36390f803b1c725804a"
MODEL = "qwen3.5:4b-q4_K_M"
MODEL_DIGEST = "d8b0f5e9760cd1682034f292d7ef72ec46f432149be0df7574bf2d6e92e38c04"


def sha_file(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def sha_text(text):
    return hashlib.sha256(text.encode()).hexdigest()


def records(path, *, log=False):
    with path.open(encoding="utf-8") as stream:
        return [json.loads(line) for line in stream if not log or line.startswith("{")]


def case_path(root, arm, cid):
    return root / arm / "1-4096" / cid


def diagnostics(prediction, code):
    return [
        row
        for row in prediction["evaluation"]["payload"]["diagnostics"]
        if row["code"] == code
    ]


def knowledge():
    with readonly_database():
        return Knowledge(Settings.from_env().database_url, snapshot_sha256=SNAPSHOT)


def reconstruct(prediction, catalog, page_count):
    ctx = Context.model_validate(prediction["context"])
    profile = ContractProfile.model_validate(prediction["contract_profile"])
    (extraction,) = diagnostics(prediction, "DOCUMENT_EXTRACTION_PERSISTED")
    coverage = DocumentReadCoverage(
        hop_dong_id=profile.hop_dong_id,
        source_sha256=prediction["case"]["source"]["sha256"],
        extraction_version=extraction["extraction_version"],
        page_count=page_count,
        unreadable_pages=extraction["unreadable_pages"],
    )
    request = ReasoningRequest(
        **ctx.model_dump(),
        payload={
            "hop_dong_id": profile.hop_dong_id,
            "requirements": prediction["requirements"],
            "chunks": prediction["chunks"],
            "retrieval": prediction["retrieval"],
        },
    )
    verified = SourceFactVerifier().verify(
        ctx,
        profile,
        request.payload.requirements,
        request.payload.chunks,
        catalog,
        coverage=coverage,
    )
    return ctx, profile, request, coverage, verified


class CapturedFirstTile(Exception):
    pass


class ReviewFixture:
    """Replay saved tile checks through the current full-review verifier."""

    def __init__(self, artifact, targets, groups):
        self.parts = {p["batch_id"]: p for p in artifact["parts"]} if artifact else {}
        self.model = "+".join(artifact["model_versions"]) if artifact else None
        self.targets = targets
        self.groups = groups
        self.tiles = []

    def complete(self, context, *, payload, **_):
        self.tiles.append(
            tuple(item["criterion_alias"] for item in payload["criteria"])
        )
        if not self.parts:
            raise CapturedFirstTile
        from types import SimpleNamespace

        chunk_aliases = {
            chunk.doan_id: f"D{i}"
            for i, chunk in enumerate(self.groups[int(payload["batch_id"][1:]) - 1], 1)
        }
        rows = {
            row["tieu_chi_id"]: row for row in self.parts[payload["batch_id"]]["checks"]
        }
        checks = []
        for alias in self.tiles[-1]:
            row = rows[self.targets[int(alias[1:]) - 1]]
            checks.append(
                {
                    "criterion_alias": alias,
                    "assessment": row["assessment"],
                    "candidate_chunk_aliases": [
                        chunk_aliases[c] for c in row["candidate_chunk_ids"]
                    ],
                    "explanation": row["explanation"],
                }
            )
        return SimpleNamespace(
            content=json.dumps(
                {"reviewed_chunks": list(chunk_aliases.values()), "checks": checks}
            ),
            model_version=self.model,
        )


def review_state(root, arm, prediction, prepared, catalog, scratch):
    ctx, profile, request, coverage, verified = prepared
    receipt = diagnostics(prediction, "FULL_DOCUMENT_REVIEW_COMPLETED")
    artifact = None
    artifact_path = None
    if receipt:
        digest = receipt[0]["artifact_sha256"]
        artifact_path = root / arm / "1-4096" / "cache" / "evidence" / f"{digest}.json"
        if sha_file(artifact_path) != digest:
            raise ValueError("Full-review artifact has changed")
        artifact = read_json(artifact_path)
        if any(artifact[key] != val for key, val in ctx.model_dump().items()):
            raise ValueError("Full-review artifact ownership mismatch")
        if (
            artifact["chunk_manifest"]
            != {c.doan_id: sha_text(c.noi_dung) for c in request.payload.chunks}
            or artifact["source_sha256"] != coverage.source_sha256
        ):
            raise ValueError("Full-review source or chunk manifest mismatch")
    exact = set().union(
        *(
            row["criterion_ids"]
            for row in diagnostics(prediction, "EXACT_CONTENT_VERIFIED")
        )
    )
    groups = list(document_review._groups(request.payload.chunks, 8000))
    targets = []
    fixture = ReviewFixture(artifact, targets, groups)
    original = document_review.load_decision_rule

    def capture(key, finding, snapshot):
        targets.append(key)
        return original(key, finding, snapshot)

    reviewer = document_review.FullDocumentReviewer(
        fixture, scratch, max_batch_chars=8000, max_calls=1692, max_criteria_per_call=12
    )
    bundle = None
    with patch.object(document_review, "load_decision_rule", capture):
        try:
            bundle = reviewer.review(
                ctx,
                profile,
                request.payload.requirements,
                request.payload.chunks,
                catalog,
                verified,
                coverage,
                skip_criterion_ids=exact,
            )
        except CapturedFirstTile:
            pass
    if artifact and (bundle is None or targets != artifact["criterion_ids"]):
        raise ValueError("Full-review target inventory differs from frozen artifact")
    return {
        "target_ids": targets,
        "groups": groups,
        "artifact": artifact,
        "artifact_path": artifact_path,
        "bundle": bundle,
        "rebuilt_hash_matches": bool(
            bundle and bundle.diagnostic["artifact_sha256"] == digest
        ),
    }


def runtime_rows(prediction):
    by_owner = {row["yeu_cau_ca_id"]: row for row in prediction["requirements"]}
    return {
        (
            by_owner[row["yeu_cau_ca_id"]]["requirement_id"],
            by_owner[row["yeu_cau_ca_id"]]["requirement_version_id"],
            row["tieu_chi_id"],
        ): row
        for row in prediction["evaluation"]["payload"]["criterion_results"]
    }


def retrieval_rows(prediction):
    result = defaultdict(list)
    for row in prediction["retrieval"]:
        result[row["yeu_cau_ca_id"], row["tieu_chi_id"]].append(row)
    return result
