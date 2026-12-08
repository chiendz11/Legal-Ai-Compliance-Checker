"""Cross-encoder reranking of retrieved candidates; scores are relevance probabilities."""

import hashlib
import json
import math
import os
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from legal_checker.modules.retrieval.embedding import _effective_batch_size, load_model
from legal_checker.modules.retrieval.retriever import SearchCandidate
from legal_checker.shared.contracts.document_intelligence import Chunk

DEFAULT_RERANK_MODEL = "BAAI/bge-reranker-v2-m3"


class EvidenceReranker(Protocol):
    def rank(
        self, query: str, chunks: list[Chunk], index_version: str = ""
    ) -> list[SearchCandidate]: ...


class CrossEncoderReranker:
    is_neural: bool = True

    def __init__(
        self,
        model_name: str = DEFAULT_RERANK_MODEL,
        device: str | None = None,
        batch_size: int = 32,
        max_length: int = 1024,
        cache_dir: Path | None = None,
    ):
        self.model_name, self.device = model_name, device
        self.batch_size = _effective_batch_size(batch_size)
        self.max_length = max_length
        self.cache_dir = Path(cache_dir) if cache_dir is not None else None
        self._mem_cache: dict[str, dict[str, float]] = {}

    def rank(
        self, query: str, chunks: list[Chunk], index_version: str = ""
    ) -> list[SearchCandidate]:
        if not chunks:
            return []
        model_hash = hashlib.sha256(f"{self.model_name}\0{self.max_length}".encode()).hexdigest()[
            :12
        ]
        q_hash = hashlib.sha256(query.encode()).hexdigest()[:24]
        c_hashes = [hashlib.sha256(c.noi_dung.encode()).hexdigest()[:24] for c in chunks]
        cached = self._mem_cache.get(q_hash)
        c_path = (
            self.cache_dir / f"rerank_{model_hash}" / f"{q_hash}.json"
            if self.cache_dir is not None
            else None
        )
        if cached is None:
            if c_path is not None and c_path.is_file():
                cached = json.loads(c_path.read_text(encoding="utf-8"))
            else:
                cached = {}
        cached = dict(cached)
        missing = [i for i, h in enumerate(c_hashes) if h not in cached]
        if missing:
            model = load_model("rerank", self.model_name, self.device, self.max_length)
            raw = model.predict(
                [(query, chunks[i].noi_dung) for i in missing],
                batch_size=self.batch_size,
                show_progress_bar=False,
            )
            new_scores = [float(s) for s in raw]
            act_name = type(getattr(model, "activation_fn", None)).__name__
            # Library versions differ on the default activation; normalize logits to [0, 1].
            if act_name == "Identity" or any(s < 0 or s > 1 for s in new_scores):
                new_scores = [1 / (1 + math.exp(-s)) for s in new_scores]
            for idx, sc in zip(missing, new_scores, strict=True):
                cached[c_hashes[idx]] = sc
            if c_path is not None:
                c_path.parent.mkdir(parents=True, exist_ok=True)
                merged: dict[str, float] = {}
                if c_path.is_file():
                    try:
                        merged.update(json.loads(c_path.read_text(encoding="utf-8")))
                    except (OSError, ValueError):
                        pass
                merged.update(cached)
                cached = merged
                tmp = c_path.with_name(f"{c_path.stem}.{os.getpid()}.{uuid4().hex[:8]}.tmp")
                tmp.write_text(json.dumps(cached), encoding="utf-8")
                tmp.replace(c_path)
        self._mem_cache[q_hash] = cached
        scores = [float(cached[h]) for h in c_hashes]
        ranked = sorted(zip(scores, chunks, strict=True), key=lambda p: (-p[0], p[1].doan_id))
        return [SearchCandidate(c.doan_id, s, index_version) for s, c in ranked]
