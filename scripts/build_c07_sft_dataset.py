"""Build a zero-leakage DEV-only SFT dataset matching production Reasoning-First prompts."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import shutil
import subprocess
import sys
import unicodedata
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
from dataclasses import dataclass, replace
from functools import lru_cache
from hashlib import file_digest
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from zipfile import ZipFile

from fastapi.testclient import TestClient
from legal_checker.core.config import Settings
from legal_checker.core.postgres import connect_postgres
from legal_checker.main import create_app
from legal_checker.modules.compliance.adverse_evidence import (
    INSTRUCTIONS as ADVERSE_INSTRUCTIONS,
)
from legal_checker.modules.compliance.adverse_evidence import (
    PROMPT as ADVERSE_PROMPT,
)
from legal_checker.modules.compliance.adverse_evidence import (
    SupportCheck,
)
from legal_checker.modules.compliance.conditional_review import (
    CONDITIONS,
    condition_spec,
)
from legal_checker.modules.compliance.document_review import (
    PROMPT as DOC_REVIEW_PROMPT,
)
from legal_checker.modules.compliance.document_risk_scan import (
    PROMPT as RISK_SCAN_PROMPT,
)
from legal_checker.modules.compliance.document_risk_scan import (
    DocumentRiskScanBatch,
    infer_criterion_topics,
)
from legal_checker.modules.compliance.llm_contracts import SemanticProposal
from legal_checker.modules.compliance.llm_observations import (
    PROMPT_VERSION as SEMANTIC_PROMPT,
)
from legal_checker.modules.compliance.subject_grounding import subject_supported
from legal_checker.modules.retrieval.fact_evidence import fold
from legal_checker.shared.contracts.document_intelligence import Evidence
from legal_checker.shared.llm.client import _strip_schema_titles
from legal_checker.shared.llm.types import LlmResponse

from scripts.profile_llm_workload import intake
from scripts.run_benchmark import run_case, write_json

DEFAULT_GOLD_ARCHIVE = Path(
    "data/private/llm_workload_profile/GOLD_MASTER_EVALUATOR_360_OF_360_R15.zip"
)
DEFAULT_GOLD_SHA256 = "931e87dd8c9aa6602ebcf28c2b80d26bc7f359645fdc031a04500c6a00d5cc2c"
DEFAULT_PDF_ROOT = Path("data/private/v750_pdf360_v4r2_runtime_20261110")
HOLDOUT_CASE_IDS = frozenset({"CA360_056", "CA360_212", "CA360_156", "CA360_353"})
ASSESSED_FINDINGS = ("SATISFIED", "VIOLATED", "MISSING", "UNKNOWN")


@lru_cache(maxsize=8192)
def _norm(text: str) -> str:
    """Fold Vietnamese Unicode & whitespace for fuzzy quote alignment."""
    nfkd = unicodedata.normalize("NFKD", text)
    stripped = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    return " ".join(stripped.replace("đ", "d").replace("Đ", "D").casefold().split())


@lru_cache(maxsize=8192)
def _tokens(text: str) -> frozenset[str]:
    return frozenset(tok for tok in re.findall(r"[a-z0-9]{2,}", _norm(text)))


def _key(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", _norm(text)))


def resolve_active_snapshot_sha256(database_url: str, requested: str | None = None) -> str:
    """Resolve active knowledge snapshot SHA-256 from PostgreSQL (default: latest snapshot)."""
    with connect_postgres(database_url) as db:
        db.execute("SET TRANSACTION READ ONLY")
        if requested:
            row = db.execute(
                "SELECT sha256 FROM knowledge.knowledge_snapshots WHERE sha256 = %s",
                (requested,),
            ).fetchone()
            if not row:
                raise ValueError(f"Knowledge snapshot not found in DB: {requested}")
            return row["sha256"]
        row = db.execute(
            "SELECT sha256 FROM knowledge.knowledge_snapshots ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
        if not row:
            raise ValueError("No knowledge_snapshots found in PostgreSQL")
        return row["sha256"]


def load_criterion_text_lookup(
    database_url: str, *, snapshot_sha256: str | None = None
) -> dict[str, Any]:
    """Load read-only normalized criterion-text -> tieu_chi_id index for FDR oracle alignment."""
    by_text: dict[str, list[tuple[str, str]]] = defaultdict(list)
    rows: list[dict[str, Any]] = []
    with connect_postgres(database_url) as db:
        db.execute("SET TRANSACTION READ ONLY")
        if snapshot_sha256:
            snap_row = db.execute(
                "SELECT content->'tables'->'tieu_chi_danh_gia' AS tc "
                "FROM knowledge.knowledge_snapshots WHERE sha256 = %s",
                (snapshot_sha256,),
            ).fetchone()
            if snap_row and isinstance(snap_row["tc"], list):
                rows = snap_row["tc"]
        if not rows:
            rows = db.execute(
                "SELECT tieu_chi_id, noi_dung, loai_kiem_tra FROM knowledge.tieu_chi_danh_gia"
            ).fetchall()
    by_id: dict[str, dict[str, Any]] = {}
    for row in rows:
        cid = row.get("tieu_chi_id")
        if cid:
            by_id[cid] = dict(row)
        key = _key(row.get("noi_dung") or "")
        if key:
            by_text[key].append((row["tieu_chi_id"], row.get("loai_kiem_tra") or ""))
    cond_by_text: dict[str, list[str]] = defaultdict(list)
    for cid, (question, _) in CONDITIONS.items():
        cond_by_text[_key(question)].append(cid)
    return {"by_text": dict(by_text), "by_id": by_id, "cond_by_text": dict(cond_by_text)}


def resolve_fdr_criterion_ids(item: dict[str, Any], lookup: dict[str, Any] | None) -> list[str]:
    """Resolve an FDR item's criterion text + meaning to matching tieu_chi_id candidates."""
    meaning = item.get("meaning")
    norm_text = _key(item.get("criterion") or "")
    if not norm_text:
        return []
    if meaning == "LOCAL_CONDITION":
        cond_map = (lookup or {}).get("cond_by_text") or {
            _key(q): [cid] for cid, (q, _) in CONDITIONS.items()
        }
        return list(cond_map.get(norm_text, []))
    if not lookup:
        return []
    candidates = (lookup.get("by_text") or {}).get(norm_text, [])
    if meaning == "PROHIBITED_CLAUSE":
        matched = [cid for cid, loai in candidates if loai == "PROHIBITED_CLAUSE"]
        return matched or [cid for cid, _ in candidates]
    matched = [cid for cid, loai in candidates if loai != "PROHIBITED_CLAUSE"]
    return matched or [cid for cid, _ in candidates]


def load_clean_dev_index(
    gold_archive: Path,
    *,
    pdf_root: Path = DEFAULT_PDF_ROOT,
    holdout_ids: frozenset[str] = HOLDOUT_CASE_IDS,
) -> tuple[list[dict[str, Any]], set[str]]:
    """Read ONLY DEV rows from R15 archive, excluding holdout cases and their template groups."""
    with ZipFile(gold_archive) as zf:
        index = json.loads(zf.read("SOURCE_INDEX.json").decode("utf-8"))
        dev_rows = [row for row in index if row.get("split") == "DEV"]
        holdout_groups = {row["group_id"] for row in dev_rows if row["case_id"] in holdout_ids}
        clean: list[dict[str, Any]] = []
        for row in dev_rows:
            cid = row["case_id"]
            gid = row["group_id"]
            if cid in holdout_ids or gid in holdout_groups:
                continue
            case_obj = json.loads(zf.read(f"cases/{cid}.json").decode("utf-8"))
            if case_obj.get("case_id") != cid:
                raise ValueError(f"Mismatched case_id inside archive for {cid}")
            criteria_map = {c["criterion_id"]: c for c in case_obj.get("criteria", [])}
            rare_count = sum(
                1
                for c in criteria_map.values()
                if c.get("disposition") == "ASSESSED"
                and c.get("finding") in {"VIOLATED", "MISSING"}
            )
            pdf_path = pdf_root / row["pdf_path"]
            clean.append(
                {
                    "case_id": cid,
                    "group_id": gid,
                    "source_sha256": row["source_sha256"],
                    "pdf": pdf_path,
                    "rare_count": rare_count,
                    "criteria_map": criteria_map,
                }
            )
    return clean, holdout_groups


def select_clean_dev_cases(
    clean_rows: list[dict[str, Any]],
    *,
    per_group: int = 1,
    eval_groups: int = 6,
    extra_rare_cases: int = 0,
    max_groups: int | None = None,
    seed: int = 42,
) -> tuple[list[dict[str, Any]], set[str], set[str]]:
    """Pick clean DEV contracts with a strictly group-disjoint train/eval split."""
    by_group: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in clean_rows:
        by_group[row["group_id"]].append(row)
    group_ids = sorted(by_group)
    if max_groups is not None:
        group_ids = sorted(
            by_group,
            key=lambda gid: (-max(r["rare_count"] for r in by_group[gid]), gid),
        )[:max_groups]

    rng = random.Random(seed)
    shuffled_groups = list(group_ids)
    rng.shuffle(shuffled_groups)
    n_eval = min(eval_groups, max(1, len(shuffled_groups) // 5)) if len(shuffled_groups) > 1 else 0
    eval_group_set = set(shuffled_groups[:n_eval])
    train_group_set = set(shuffled_groups[n_eval:])

    selected: list[dict[str, Any]] = []
    extra_pool: list[dict[str, Any]] = []
    for gid in group_ids:
        variants = sorted(by_group[gid], key=lambda r: (-r["rare_count"], r["case_id"]))
        chosen = variants[:per_group]
        selected.extend(chosen)
        if gid in train_group_set:
            extra_pool.extend(variants[per_group:])

    if extra_rare_cases > 0 and extra_pool:
        extra_pool.sort(key=lambda r: (-r["rare_count"], r["case_id"]))
        selected.extend(extra_pool[:extra_rare_cases])

    selected_ids = {r["case_id"] for r in selected}
    assert len(selected_ids) == len(selected)
    assert not (train_group_set & eval_group_set)
    return selected, train_group_set, eval_group_set


def _align_gold_quotes(
    gold_item: dict[str, Any], payload: dict[str, Any], *, max_quotes: int = 2
) -> list[dict[str, Any]]:
    """Map Gold evidence quotes to valid (doan_id, quote_id, trich_dan) entries in quote_catalog."""
    page_by_chunk = {
        row["doan_id"]: (row.get("page_start"), row.get("page_end"))
        for row in payload.get("selected_contract_evidence", [])
        if isinstance(row, dict) and row.get("doan_id")
    }
    catalog_entries: list[tuple[str, str, str, str, set[str]]] = []
    for group in payload.get("quote_catalog", []):
        did = group.get("doan_id")
        for q in group.get("quotes", []):
            if isinstance(q, dict):
                qid, text = q.get("quote_id"), q.get("text", "")
            elif isinstance(q, (list, tuple)) and len(q) >= 2:
                qid, text = q[0], q[1]
            else:
                continue
            if did and qid and text:
                catalog_entries.append((did, qid, text, _norm(text), _tokens(text)))
    if not catalog_entries:
        return []

    chosen: list[dict[str, Any]] = []
    used_qids: set[str] = set()
    for ev in gold_item.get("evidence") or []:
        ev_quote = (ev.get("quote") or "").strip()
        if not ev_quote:
            continue
        ev_norm = _norm(ev_quote)
        ev_toks = _tokens(ev_quote)
        ev_page = ev.get("page")
        best_score = 0.0
        best_entry = None
        for did, qid, raw_text, q_norm, q_toks in catalog_entries:
            if qid in used_qids:
                continue
            score = 0.0
            if len(ev_norm) >= 12 and (ev_norm in q_norm or q_norm in ev_norm):
                score = 1.0 + min(len(q_norm), len(ev_norm)) / max(len(q_norm), len(ev_norm), 1)
            elif ev_toks and q_toks:
                inter = len(ev_toks & q_toks)
                union = len(ev_toks | q_toks)
                if union:
                    score = inter / union
            p_bounds = page_by_chunk.get(did)
            if (
                ev_page is not None
                and p_bounds
                and p_bounds[0] is not None
                and p_bounds[1] is not None
                and p_bounds[0] <= ev_page <= p_bounds[1]
            ):
                score += 0.15
            if score > best_score:
                best_score = score
                best_entry = (did, qid, raw_text)
        if best_entry is not None and best_score >= 0.35:
            did, qid, _raw_text = best_entry
            used_qids.add(qid)
            chosen.append(
                {
                    "doan_id": did,
                    "quote_id": qid,
                    "trich_dan": "",
                    "ky_tu_bat_dau": None,
                }
            )
            if len(chosen) >= max_quotes:
                break
    return chosen


def _build_checked_conditions(
    payload: dict[str, Any],
    evidence: list[dict[str, Any]],
    ext_ids: list[str],
) -> list[str]:
    """Build concise, deterministic premise checks grounded in criterion payload."""
    crit = payload.get("criterion") or {}
    criterion_id = str(crit.get("tieu_chi_id") or "")
    lkt = str(crit.get("loai_kiem_tra") or "SEMANTIC")
    crit_text = " ".join(str(crit.get("noi_dung") or "").split())[:100]
    items: list[str] = [
        f"Kiểm tra {criterion_id} ({lkt}): {crit_text}"
        if crit_text
        else f"Kiểm tra điều kiện áp dụng tiêu chí {criterion_id} ({lkt})."
    ]

    rules = payload.get("decision_rules") or {}
    sat_pred = _extract_rule_predicate(rules.get("SATISFIED") or {})[:85]
    vio_pred = _extract_rule_predicate(rules.get("VIOLATED") or {})[:85]
    if sat_pred and vio_pred:
        items.append(f"Đối chiếu điều kiện đạt ('{sat_pred}') và ngưỡng vi phạm ('{vio_pred}').")
    elif vio_pred:
        items.append(f"Đối chiếu ngưỡng vi phạm được ghim: '{vio_pred}'.")
    elif sat_pred:
        items.append(f"Đối chiếu điều kiện đạt được ghim: '{sat_pred}'.")

    sig_tags: list[str] = []
    for s in payload.get("cross_clause_consistency_signals") or []:
        if isinstance(s, dict) and s.get("type"):
            sig_tags.append(str(s["type"]))
    for c in payload.get("conflicting_c02_facts") or []:
        if isinstance(c, dict) and c.get("ten_truong"):
            sig_tags.append(f"C02:{c['ten_truong']}")
    for r in payload.get("document_risk_signals") or []:
        if isinstance(r, dict) and r.get("risk_kind"):
            sig_tags.append(f"{r['risk_kind']}@{r.get('doan_id', '')}")
    if sig_tags:
        dedup_tags = list(dict.fromkeys(sig_tags))[:3]
        items.append(f"Rà soát tín hiệu xung đột/ngoại lệ: {', '.join(dedup_tags)}.")

    if evidence:
        refs = ", ".join(
            f"{ev.get('quote_id') or 'Q'}@{ev.get('doan_id') or 'D'}" for ev in evidence[:2]
        )
        items.append(f"Đối chiếu nguyên văn bằng chứng hợp đồng ({refs}).")
    elif ext_ids:
        items.append(f"Đối chiếu bằng chứng rà soát toàn văn ({', '.join(ext_ids[:2])}).")
    else:
        items.append("Rà soát các đoạn trích hợp đồng được chọn trong quote_catalog.")
    return items


def build_semantic_target(
    payload: dict[str, Any], gold_item: dict[str, Any]
) -> dict[str, Any] | None:
    """Build and schema-validate a SemanticProposal target from Gold R15 DEV adjudication."""
    if gold_item.get("disposition") != "ASSESSED":
        return None
    finding = gold_item.get("finding")
    if finding not in ASSESSED_FINDINGS:
        return None
    criterion_id = payload["criterion"]["tieu_chi_id"]
    reason = (gold_item.get("reason") or "").strip()
    if not reason:
        return None

    evidence = _align_gold_quotes(gold_item, payload)
    ext_rows = payload.get("external_registry_metadata_only") or []
    ext_ids: list[str] = []
    if finding == "MISSING" and not evidence and ext_rows:
        first_ext = ext_rows[0]
        ext_id = first_ext.get("external_alias") or first_ext.get("bang_chung_id")
        if ext_id:
            ext_ids = [ext_id]

    if finding in {"SATISFIED", "VIOLATED"} and not evidence and not ext_ids:
        return None

    checked = _build_checked_conditions(payload, evidence, ext_ids)
    missing_conds = [] if finding in {"SATISFIED", "VIOLATED"} else [reason[:220]]
    explanation = reason
    if finding == "VIOLATED" and "Gợi ý sửa:" not in reason:
        sat_pred = _extract_rule_predicate(
            (payload.get("decision_rules") or {}).get("SATISFIED") or {}
        )[:120].strip(" .;")
        repair_hint = (
            f"Gợi ý sửa: Điều chỉnh điều khoản tương ứng trong hợp đồng để đáp ứng yêu cầu: {sat_pred}."
            if sat_pred
            else "Gợi ý sửa: Điều chỉnh hoặc lược bỏ nội dung trái quy định tại điều khoản này để bảo đảm phù hợp yêu cầu của tiêu chí."
        )
        explanation = f"{reason.rstrip()} {repair_hint}"

    target = {
        "tieu_chi_id": criterion_id,
        "evidence": evidence,
        "external_evidence_ids": ext_ids,
        "checked_conditions": checked,
        "missing_conditions": missing_conds,
        "giai_thich": explanation,
        "proposed_finding": finding,
        "verification_requirements": [],
        "candidate_facts": [],
    }
    SemanticProposal.model_validate(target)
    return target


def _fdr_oracle_matrix(
    payload: dict[str, Any],
    criteria_map: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Return a valid FullDocumentReview batch matrix aligned with clean DEV Gold."""
    chunks = payload.get("chunks", [])
    chunk_norms = [
        (
            ch["chunk_alias"],
            ch.get("page_start"),
            ch.get("page_end"),
            _norm(ch.get("text", "")),
            ch.get("text", ""),
        )
        for ch in chunks
    ]
    checks = []
    for item in payload.get("criteria", []):
        alias = item["criterion_alias"]
        real_id = item.get("tieu_chi_id") or next(
            (cid for cid in criteria_map if item.get("criterion") and cid in str(item)),
            None,
        )
        # Note: FullDocumentReviewer strips tieu_chi_id to criterion_alias; derive via schema/alias if passed
        gold = criteria_map.get(real_id) if real_id else None
        meaning = item.get("meaning")
        assessment = "ABSENT"
        cand_aliases: list[str] = []
        expl = "Không phát hiện nội dung khớp điều kiện trong batch hiện tại."

        if gold is not None:
            finding = gold.get("finding")
            disp = gold.get("disposition")
            if meaning == "LOCAL_CONDITION":
                cond = condition_spec(real_id) if real_id else None
                want_present = (
                    (disp == "ASSESSED") == cond["applies_when_present"] if cond else False
                )
                if want_present and chunk_norms:
                    matched_alias = _match_batch_chunk(gold, chunk_norms) or chunk_norms[0][0]
                    assessment = "PRESENT"
                    cand_aliases = [matched_alias]
                    expl = "Điều kiện cục bộ xuất hiện trong batch."
            elif meaning == "PROHIBITED_CLAUSE":
                if finding == "VIOLATED":
                    matched_alias = _match_batch_chunk(gold, chunk_norms)
                    if matched_alias is not None:
                        raw_txt = next(c[4] for c in chunk_norms if c[0] == matched_alias)
                        if subject_supported(real_id, raw_txt):
                            assessment = "PRESENT"
                            cand_aliases = [matched_alias]
                            expl = "Phát hiện điều khoản cần kiểm tra sâu ở C07."
            elif meaning == "MANDATORY_CONTENT":
                if finding != "MISSING":
                    matched_alias = _match_batch_chunk(gold, chunk_norms)
                    if matched_alias is not None:
                        assessment = "PRESENT"
                        cand_aliases = [matched_alias]
                        expl = "Đã có nội dung cụ thể trong batch."

        checks.append(
            {
                "criterion_alias": alias,
                "explanation": expl,
                "candidate_chunk_aliases": cand_aliases,
                "assessment": assessment,
            }
        )
    return {
        "reviewed_chunks": [ch["chunk_alias"] for ch in chunks],
        "checks": checks,
    }


def _match_batch_chunk(
    gold: dict[str, Any], chunk_norms: list[tuple[str, int | None, int | None, str, str]]
) -> str | None:
    for ev in gold.get("evidence") or []:
        ev_norm = _norm(ev.get("quote") or "")
        if len(ev_norm) >= 10:
            for alias, _, _, cnorm, _ in chunk_norms:
                if ev_norm[:32] in cnorm:
                    return alias
        ev_page = ev.get("page")
        if ev_page is not None:
            for alias, p0, p1, _, _ in chunk_norms:
                if p0 is not None and p1 is not None and p0 <= ev_page <= p1:
                    return alias
    return None


_FALSE_CLAIM_TEMPLATES = (
    'Nội dung hợp đồng quy định "{snippet}", dẫn đến không bảo đảm yêu cầu pháp lý và vi phạm quy tắc: {predicate}.',
    'Điều khoản thỏa thuận "{snippet}" chưa đáp ứng đúng giới hạn bắt buộc ({criterion_summary}), cấu thành vi phạm: {predicate}.',
    'Qua đối chiếu câu chữ "{snippet}", hợp đồng áp đặt điều kiện bất lợi hoặc vượt ngưỡng cho phép, trái với quy định: {predicate}.',
    'Quy định tại điều khoản liên quan ("{snippet}") mâu thuẫn với yêu cầu "{criterion_summary}" và kích hoạt ngưỡng vi phạm: {predicate}.',
    'Thỏa thuận "{snippet}" trong hợp đồng không loại trừ trường hợp luật cấm, xâm phạm trực tiếp nguyên tắc: {predicate}.',
    'Cách diễn đạt "{snippet}" tạo quyền đơn phương hoặc nghĩa vụ lệch chuẩn đối với yêu cầu "{criterion_summary}", vi phạm điều kiện: {predicate}.',
)


def _extract_rule_predicate(rule: dict[str, Any]) -> str:
    if not isinstance(rule, dict):
        return ""
    return str(
        rule.get("predicate") or (rule.get("conditions") or {}).get("predicate") or ""
    ).strip()


def mask_prohibited_fdr_shortcut(
    payload: dict[str, Any], case_id: str, criterion_id: str
) -> dict[str, Any]:
    """Deterministically strip `prohibited_clause_found` on ~65% of PROHIBITED_CLAUSE SATISFIED rows."""
    crit = payload.get("criterion") or {}
    if crit.get("loai_kiem_tra") != "PROHIBITED_CLAUSE":
        return payload
    bv = payload.get("backend_verification")
    if not isinstance(bv, dict):
        return payload
    digest = hashlib.sha256(f"fdr_mask:{case_id}:{criterion_id}".encode()).digest()
    if digest[0] % 20 >= 13:
        return payload
    out = deepcopy(payload)
    out_bv = out["backend_verification"]
    out_bv.pop("prohibited_clause_found", None)
    gates = out_bv.get("gates")
    if isinstance(gates, dict) and "absence_verified" in gates:
        gates["absence_verified"] = False
    facts = out_bv.get("facts")
    if isinstance(facts, dict) and facts.get("condition_review_assessment") == "ABSENT":
        facts["condition_review_assessment"] = "PRESENT" if (digest[1] % 2 == 0) else "UNCERTAIN"
    return out


def resolve_adverse_quotes_and_context(
    evidence: list[dict[str, Any]], payload: dict[str, Any]
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Resolve ProposedQuote references into runtime Evidence dicts + surrounding chunk context."""
    quote_by_id: dict[str, tuple[str, str]] = {}
    full_text_by_doan: dict[str, str] = {}
    for group in payload.get("quote_catalog") or []:
        if not isinstance(group, dict):
            continue
        did = str(group.get("doan_id") or "")
        parts: list[str] = []
        for item in group.get("quotes") or []:
            if isinstance(item, dict):
                qid = item.get("quote_id")
                qtxt = str(item.get("text") or "")
            elif isinstance(item, (list, tuple)) and len(item) >= 2:
                qid = item[0]
                qtxt = str(item[1] or "")
            else:
                continue
            if qtxt:
                parts.append(qtxt)
            if isinstance(qid, str) and qid and qtxt.strip():
                quote_by_id[qid] = (did, qtxt)
        if did and parts:
            full_text_by_doan[did] = "\n".join(parts)

    section_by_doan: dict[str, Any] = {}
    for row in payload.get("selected_contract_evidence") or []:
        if not isinstance(row, dict):
            continue
        did = str(row.get("doan_id") or "")
        if not did:
            continue
        section_by_doan[did] = row.get("section_path")
        if (
            did not in full_text_by_doan
            and isinstance(row.get("noi_dung"), str)
            and row["noi_dung"]
        ):
            full_text_by_doan[did] = row["noi_dung"]

    quotes: dict[str, dict[str, Any]] = {}
    cited_ids: list[str] = []
    idx = 1
    for ev in evidence:
        if not isinstance(ev, dict):
            continue
        did = str(ev.get("doan_id") or "")
        raw_text = str(ev.get("trich_dan") or "").strip()
        qid = ev.get("quote_id")
        if isinstance(qid, str) and qid in quote_by_id:
            cat_did, cat_text = quote_by_id[qid]
            if cat_did and (not did or did == cat_did or not raw_text):
                did = cat_did
            if not raw_text:
                raw_text = cat_text.strip()
        if not did or not raw_text:
            continue
        chunk_text = full_text_by_doan.get(did, "")
        pos = chunk_text.find(raw_text) if chunk_text else -1
        start = pos if pos >= 0 else 0
        end = start + len(raw_text)
        validated = Evidence(
            doan_id=did,
            trich_dan=raw_text,
            ky_tu_bat_dau=start,
            ky_tu_ket_thuc=end,
        )
        quotes[f"E{idx}"] = validated.model_dump(mode="json")
        idx += 1
        if did not in cited_ids:
            cited_ids.append(did)

    chunk_ctx = {
        did: {
            "section_path": section_by_doan.get(did),
            "full_chunk_text": full_text_by_doan[did],
        }
        for did in cited_ids
        if full_text_by_doan.get(did)
    }
    return quotes, chunk_ctx


def _build_false_violation_claim(
    case_id: str,
    criterion: dict[str, Any],
    violated_rule: dict[str, Any],
    evidence: list[dict[str, Any]],
) -> str:
    """Synthesize a realistic accusatory claim without leaking Gold SATISFIED/UNKNOWN reasoning."""
    criterion_id = str(criterion.get("tieu_chi_id") or "")
    predicate = _extract_rule_predicate(violated_rule)[:160] or "yêu cầu tuân thủ pháp luật"
    criterion_summary = " ".join(str(criterion.get("noi_dung") or "nội dung tiêu chí").split())[
        :120
    ]
    first_ev = evidence[0] if evidence else {}
    snippet = " ".join(str(first_ev.get("trich_dan") or "").split())[:100]
    digest = hashlib.sha256(f"{case_id}:{criterion_id}".encode()).digest()
    tmpl = _FALSE_CLAIM_TEMPLATES[digest[0] % len(_FALSE_CLAIM_TEMPLATES)]
    return tmpl.format(
        criterion_summary=criterion_summary,
        predicate=predicate,
        snippet=snippet,
    )


def _pick_decisive_text(payload: dict[str, Any]) -> str | None:
    """Pick the shortest verbatim violating quote text, preferring non-form sentences."""
    texts = [
        str(ev.get("trich_dan") or "").strip()
        for ev in (payload.get("quotes") or {}).values()
        if isinstance(ev, dict) and str(ev.get("trich_dan") or "").strip()
    ]
    if not texts:
        return None
    form_sentences = [
        str(item.get("sentence") or "").strip()
        for item in (payload.get("state_form_sentences") or [])
        if isinstance(item, dict) and str(item.get("sentence") or "").strip()
    ]
    non_form = [t for t in texts if not any(t in s or s in t for s in form_sentences)]
    pool = non_form or texts
    return min(pool, key=len)


@dataclass
class CaseOracleRecorder:
    """Capture production Multi-Task C07 prompts while returning valid Gold-backed responses."""

    case_id: str
    group_id: str
    criteria_map: dict[str, dict[str, Any]]
    max_total_chars: int = 36000
    fdr_alias_map: dict[str, str] | None = None
    criterion_lookup: dict[str, Any] | None = None
    include_multitask: bool = True

    def __post_init__(self) -> None:
        self.records: list[dict[str, Any]] = []
        self.skipped_no_quote = 0
        self.skipped_too_long = 0
        self.seen_criteria: set[str] = set()
        self.seen_adverse: set[str] = set()

    def _append_chat_record(
        self,
        *,
        instructions: str,
        payload: dict[str, Any],
        schema: dict[str, Any],
        target: dict[str, Any],
        task: str,
        criterion_id: str,
        finding: str,
        loai_kiem_tra: str = "",
        max_chars: int,
    ) -> None:
        schema_str = json.dumps(_strip_schema_titles(schema), ensure_ascii=False)
        system_msg = (
            f"{instructions}\n\n"
            "You MUST return ONLY a valid JSON object strictly matching "
            f"the requested schema:\n{schema_str}\n"
            "Do not include any explanation or markdown formatting."
        )
        user_msg = json.dumps(payload, ensure_ascii=False, allow_nan=False)
        assistant_msg = json.dumps(target, ensure_ascii=False)
        total_chars = len(system_msg) + len(user_msg) + len(assistant_msg)
        if total_chars > max_chars:
            self.skipped_too_long += 1
            return
        self.records.append(
            {
                "messages": [
                    {"role": "system", "content": system_msg},
                    {"role": "user", "content": user_msg},
                    {"role": "assistant", "content": assistant_msg},
                ],
                "metadata": {
                    "case_id": self.case_id,
                    "group_id": self.group_id,
                    "task": task,
                    "criterion_id": criterion_id,
                    "loai_kiem_tra": loai_kiem_tra,
                    "finding": finding,
                    "total_chars": total_chars,
                },
            }
        )

    def _maybe_add_synthetic_adverse_negative(
        self, payload: dict[str, Any], target: dict[str, Any]
    ) -> None:
        if not self.include_multitask:
            return
        crit = payload.get("criterion") or {}
        criterion_id = crit.get("tieu_chi_id", "")
        loai_kiem_tra = crit.get("loai_kiem_tra") or ""
        proposed = target.get("proposed_finding")
        if proposed not in {"SATISFIED", "UNKNOWN"} or criterion_id in self.seen_adverse:
            return
        evidence = target.get("evidence") or []
        violated_rule = (payload.get("decision_rules") or {}).get("VIOLATED")
        if not evidence or violated_rule is None:
            return
        quotes, chunk_ctx = resolve_adverse_quotes_and_context(evidence, payload)
        if not quotes:
            return
        adv_payload: dict[str, Any] = {
            "criterion": crit,
            "violated_rule": violated_rule,
            "legal_article": payload.get("legal_article"),
            "related_legal_articles": payload.get("related_legal_articles"),
            "exceptions": payload.get("exceptions"),
            "interpretation_notes": payload.get("interpretation_notes"),
            "proposed_explanation": _build_false_violation_claim(
                self.case_id, crit, violated_rule, list(quotes.values())
            ),
            "quotes": quotes,
        }
        for opt_key in (
            "state_form_sentences",
            "cross_clause_consistency_signals",
            "document_fact_sheet",
            "document_risk_signals",
        ):
            opt_val = payload.get(opt_key)
            if opt_val:
                adv_payload[opt_key] = opt_val
        if chunk_ctx:
            adv_payload["surrounding_chunk_context"] = chunk_ctx
        if proposed == "SATISFIED":
            verdict = "UNSUPPORTED"
            meta_finding = "ADVERSE_UNSUPPORTED"
            expl = (
                "Trích dẫn và đoạn gốc không chứng minh vi phạm predicate hiện tại; "
                f"hợp đồng quy định hợp pháp: {target['giai_thich'][:200]}"
            )
        else:
            verdict = "UNCERTAIN"
            meta_finding = "ADVERSE_UNCERTAIN"
            expl = (
                "Chưa đủ căn cứ kết luận vi phạm từ trích dẫn và đoạn gốc do còn nội dung "
                f"chưa rõ/bỏ trống hoặc mâu thuẫn: {target['giai_thich'][:180]}"
            )
        adv_target = {
            "explanation": expl,
            "supporting_quote_ids": [],
            "decisive_text": None,
            "faulty_filled_value": None,
            "verdict": verdict,
        }
        SupportCheck.model_validate(adv_target)
        before = len(self.records)
        self._append_chat_record(
            instructions=ADVERSE_INSTRUCTIONS,
            payload=adv_payload,
            schema=SupportCheck.model_json_schema(),
            target=adv_target,
            task="adverse",
            criterion_id=criterion_id,
            finding=meta_finding,
            loai_kiem_tra=loai_kiem_tra,
            max_chars=self.max_total_chars,
        )
        if len(self.records) > before:
            self.seen_adverse.add(criterion_id)

    def complete(
        self,
        context,
        *,
        instructions: str,
        payload: dict[str, Any],
        schema: dict[str, Any],
        prompt_version: str,
        schema_version: str,
    ) -> LlmResponse:
        if prompt_version.startswith("C07_FULL_DOCUMENT_REVIEW"):
            matrix, all_resolved = _fdr_oracle_matrix_from_schema(
                payload, schema, self.criteria_map, criterion_lookup=self.criterion_lookup
            )
            if (
                self.include_multitask
                and prompt_version in {DOC_REVIEW_PROMPT, "C07_FULL_DOCUMENT_REVIEW_V10"}
                and all_resolved
            ):
                has_signal = any(
                    c["assessment"] in {"PRESENT", "UNCERTAIN"} for c in matrix["checks"]
                )
                self._append_chat_record(
                    instructions=instructions,
                    payload=payload,
                    schema=schema,
                    target=matrix,
                    task="fdr",
                    criterion_id=f"FDR_{payload.get('batch_id', 'B')}_{len(matrix['checks'])}",
                    finding="FDR_PRESENT" if has_signal else "FDR_ABSENT",
                    loai_kiem_tra="FDR",
                    max_chars=max(self.max_total_chars, 42000),
                )
            return LlmResponse(
                json.dumps(matrix, ensure_ascii=False), "GOLD_ORACLE", "rec_fdr", 1, 1
            )

        if prompt_version.startswith("C07_DOC_RISK_SCAN"):
            scan_out = _risk_scan_oracle_batch(
                payload, self.criteria_map, criterion_lookup=self.criterion_lookup
            )
            DocumentRiskScanBatch.model_validate(scan_out)
            if self.include_multitask and prompt_version == RISK_SCAN_PROMPT:
                flagged_n = len(scan_out["flagged_clauses"])
                self._append_chat_record(
                    instructions=instructions,
                    payload=payload,
                    schema=schema,
                    target=scan_out,
                    task="risk_scan",
                    criterion_id=f"RISK_{payload.get('batch_id', 'R')}_{len(scan_out['reviewed_chunks'])}",
                    finding="RISK_SCAN_NONEMPTY" if flagged_n else "RISK_SCAN_EMPTY",
                    loai_kiem_tra="RISK_SCAN",
                    max_chars=max(self.max_total_chars, 42000),
                )
            return LlmResponse(
                json.dumps(scan_out, ensure_ascii=False), "GOLD_ORACLE", "rec_risk", 1, 1
            )

        if prompt_version.startswith("C07_ADVERSE_EVIDENCE"):
            crit = payload.get("criterion") or {}
            criterion_id = crit.get("tieu_chi_id", "")
            loai_kiem_tra = crit.get("loai_kiem_tra") or ""
            gold = self.criteria_map.get(criterion_id, {})
            quote_ids = list((payload.get("quotes") or {}).keys())
            is_violated = (
                gold.get("disposition") == "ASSESSED"
                and gold.get("finding") == "VIOLATED"
                and bool(quote_ids)
            )
            reason = (gold.get("reason") or "").strip()
            stub = {
                "explanation": (
                    (
                        reason[:240]
                        if reason
                        else "Bằng chứng trích dẫn phù hợp với quy tắc vi phạm."
                    )
                    if is_violated
                    else (
                        f"Trích dẫn và đoạn gốc không chứng minh vi phạm predicate hiện tại: {reason[:160]}"
                        if reason
                        else "Trích dẫn không đủ căn cứ chứng minh hành vi vi phạm theo quy tắc."
                    )
                ),
                "supporting_quote_ids": quote_ids if is_violated else [],
                "decisive_text": _pick_decisive_text(payload) if is_violated else None,
                "faulty_filled_value": None,
                "verdict": "SUPPORTED" if is_violated else "UNSUPPORTED",
            }
            SupportCheck.model_validate(stub)
            if (
                self.include_multitask
                and prompt_version in {ADVERSE_PROMPT, "C07_ADVERSE_EVIDENCE_V1"}
                and criterion_id
                and criterion_id not in self.seen_adverse
            ):
                before = len(self.records)
                self._append_chat_record(
                    instructions=instructions,
                    payload=payload,
                    schema=schema,
                    target=stub,
                    task="adverse",
                    criterion_id=criterion_id,
                    finding="ADVERSE_SUPPORTED" if is_violated else "ADVERSE_UNSUPPORTED",
                    loai_kiem_tra=loai_kiem_tra,
                    max_chars=self.max_total_chars,
                )
                if len(self.records) > before:
                    self.seen_adverse.add(criterion_id)
            return LlmResponse(json.dumps(stub, ensure_ascii=False), "GOLD_ORACLE", "rec_adv", 1, 1)

        if prompt_version.startswith("C07_MICRO_NLG"):
            stub = {"giai_thich": "Điều khoản đã được đối chiếu theo ngưỡng pháp luật."}
            return LlmResponse(json.dumps(stub, ensure_ascii=False), "GOLD_ORACLE", "rec_nlg", 1, 1)

        crit = payload["criterion"]
        criterion_id = crit["tieu_chi_id"]
        loai_kiem_tra = crit.get("loai_kiem_tra") or ""
        gold = self.criteria_map.get(criterion_id, {})
        target = build_semantic_target(payload, gold)

        if (
            prompt_version in {SEMANTIC_PROMPT, "C07_SEMANTIC_V22"}
            and target is not None
            and criterion_id not in self.seen_criteria
        ):
            before = len(self.records)
            recorded_payload = (
                mask_prohibited_fdr_shortcut(payload, self.case_id, criterion_id)
                if loai_kiem_tra == "PROHIBITED_CLAUSE"
                and target["proposed_finding"] == "SATISFIED"
                else payload
            )
            self._append_chat_record(
                instructions=instructions,
                payload=recorded_payload,
                schema=schema,
                target=target,
                task="semantic",
                criterion_id=criterion_id,
                finding=target["proposed_finding"],
                loai_kiem_tra=loai_kiem_tra,
                max_chars=self.max_total_chars,
            )
            if len(self.records) > before:
                self.seen_criteria.add(criterion_id)
                self._maybe_add_synthetic_adverse_negative(payload, target)
        elif (
            prompt_version in {SEMANTIC_PROMPT, "C07_SEMANTIC_V22"}
            and gold.get("disposition") == "ASSESSED"
        ):
            self.skipped_no_quote += 1

        if target is None:
            # Valid fallback response so assessment finishes cleanly without error.
            target = {
                "tieu_chi_id": criterion_id,
                "giai_thich": "Chưa đủ trích dẫn khớp trực tiếp trong ngữ cảnh rút gọn.",
                "checked_conditions": ["Đã kiểm tra ngữ cảnh rút gọn."],
                "missing_conditions": ["Thiếu đoạn trích khớp nguyên văn."],
                "proposed_finding": "UNKNOWN",
                "verification_requirements": [],
                "evidence": [],
                "external_evidence_ids": [],
                "candidate_facts": [],
            }
        return LlmResponse(json.dumps(target, ensure_ascii=False), "GOLD_ORACLE", "rec_sem", 1, 1)


def _risk_scan_oracle_batch(
    payload: dict[str, Any],
    criteria_map: dict[str, dict[str, Any]],
    *,
    criterion_lookup: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a schema-valid DocumentRiskScanBatch oracle aligned with clean DEV Gold."""
    chunks = payload.get("chunks", [])
    chunk_norms = [
        (
            ch["chunk_alias"],
            ch.get("page_start"),
            ch.get("page_end"),
            _norm(ch.get("text", "")),
            ch.get("text", ""),
        )
        for ch in chunks
    ]
    by_id = (criterion_lookup or {}).get("by_id") or {}
    flagged: list[dict[str, str]] = []
    seen_keys: set[tuple[str, str, str]] = set()
    for cid in sorted(criteria_map):
        row = criteria_map[cid]
        finding = row.get("finding")
        if row.get("disposition") != "ASSESSED" or finding not in {"VIOLATED", "UNKNOWN"}:
            continue
        m_alias = _match_batch_chunk(row, chunk_norms)
        if m_alias is None:
            continue
        reason_raw = (row.get("reason") or "").strip()
        reason_folded = fold(reason_raw)
        if finding == "VIOLATED":
            if any(k in reason_folded for k in ("mien tru", "mien trach", "loai tru", "han che")):
                risk_kind = "EXEMPTION_OR_LIMITATION"
            elif any(k in reason_folded for k in ("phu luc", "thay the", "mau thu")):
                risk_kind = "CONFLICT_OR_OVERRIDE"
            else:
                risk_kind = "PROHIBITED_OR_UNFAIR"
        else:
            if any(
                k in reason_folded
                for k in ("mau thuan", "khong nhat quan", "xung dot", "khac nhau")
            ):
                risk_kind = "CONFLICT_OR_OVERRIDE"
            else:
                risk_kind = "INCOMPLETE_OR_BLANK"
        crit_meta = by_id.get(cid) or {"noi_dung": reason_raw or cid}
        topics = sorted(infer_criterion_topics(crit_meta))
        topic = topics[0] if topics else "OTHER_RISK"
        key = (m_alias, topic, risk_kind)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        flagged.append(
            {
                "chunk_alias": m_alias,
                "summary": _short_fdr_expl(
                    reason_raw, "Điều khoản cần đối chiếu kỹ do có rủi ro hoặc chưa rõ ràng."
                ),
                "topic": topic,
                "risk_kind": risk_kind,
            }
        )
        if len(flagged) >= 12:
            break
    return {
        "reviewed_chunks": [ch["chunk_alias"] for ch in chunks],
        "flagged_clauses": flagged,
    }


def _short_fdr_expl(reason: str | None, default: str) -> str:
    txt = " ".join((reason or "").split()).strip()
    if not txt:
        return default
    return txt[:155].rstrip()


def _fdr_oracle_matrix_from_schema(
    payload: dict[str, Any],
    schema: dict[str, Any],
    criteria_map: dict[str, dict[str, Any]],
    *,
    criterion_lookup: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], bool]:
    """Build a schema-valid FullDocumentReviewer matrix aligned with clean DEV Gold."""
    chunks = payload.get("chunks", [])
    chunk_norms = [
        (
            ch["chunk_alias"],
            ch.get("page_start"),
            ch.get("page_end"),
            _norm(ch.get("text", "")),
            ch.get("text", ""),
        )
        for ch in chunks
    ]
    raw_by_alias = {c[0]: c[4] for c in chunk_norms}
    checks = []
    all_resolved = True

    for item in payload.get("criteria", []):
        alias = item["criterion_alias"]
        meaning = item.get("meaning")
        cand_cids = resolve_fdr_criterion_ids(item, criterion_lookup)
        matched_cids = [cid for cid in cand_cids if cid in criteria_map]
        if not matched_cids:
            all_resolved = False

        assessment = "ABSENT"
        cand_aliases: list[str] = []
        expl = "Không phát hiện nội dung liên quan trong batch."

        if meaning == "PROHIBITED_CLAUSE":
            for cid in matched_cids:
                row = criteria_map[cid]
                if row.get("disposition") == "ASSESSED" and row.get("finding") == "VIOLATED":
                    m_alias = _match_batch_chunk(row, chunk_norms)
                    if m_alias is not None and subject_supported(cid, raw_by_alias[m_alias]):
                        assessment = "PRESENT"
                        cand_aliases = [m_alias]
                        expl = _short_fdr_expl(
                            row.get("reason"), "Phát hiện điều khoản cần đối chiếu sâu ở C07."
                        )
                        break
            if assessment == "ABSENT":
                for cid in matched_cids:
                    row = criteria_map[cid]
                    if row.get("disposition") == "ASSESSED" and row.get("finding") == "UNKNOWN":
                        m_alias = _match_batch_chunk(row, chunk_norms)
                        if m_alias is not None:
                            assessment = "UNCERTAIN"
                            cand_aliases = []
                            expl = _short_fdr_expl(
                                row.get("reason"),
                                "Điều khoản có nội dung liên quan nhưng cần kiểm tra sâu ở C07.",
                            )
                            break
        elif meaning == "MANDATORY_CONTENT":
            crit_fold = fold(item.get("criterion") or "")
            for cid in matched_cids:
                row = criteria_map[cid]
                if row.get("disposition") == "ASSESSED" and row.get("finding") in {
                    "SATISFIED",
                    "VIOLATED",
                }:
                    m_alias = _match_batch_chunk(row, chunk_norms)
                    if m_alias is not None:
                        if "thua dat" in crit_fold:
                            txt_fold = fold(raw_by_alias[m_alias])
                            if not any(
                                t in txt_fold
                                for t in ("thua dat", "khu dat", "quyen su dung dat", "to ban do")
                            ):
                                continue
                        assessment = "PRESENT"
                        cand_aliases = [m_alias]
                        expl = _short_fdr_expl(
                            row.get("reason"), "Đã có nội dung cụ thể trong batch."
                        )
                        break
            if assessment == "ABSENT":
                for cid in matched_cids:
                    row = criteria_map[cid]
                    if row.get("disposition") == "ASSESSED" and row.get("finding") == "UNKNOWN":
                        m_alias = _match_batch_chunk(row, chunk_norms)
                        if m_alias is not None:
                            assessment = "UNCERTAIN"
                            cand_aliases = []
                            expl = _short_fdr_expl(
                                row.get("reason"),
                                "Có đề cập nội dung nhưng còn bỏ trống hoặc mâu thuẫn, cần đối chiếu C07.",
                            )
                            break
        elif meaning == "LOCAL_CONDITION":
            for cid in matched_cids:
                row = criteria_map[cid]
                cond = condition_spec(cid)
                if cond is None:
                    continue
                want_present = (row.get("disposition") == "ASSESSED") == cond[
                    "applies_when_present"
                ]
                if want_present:
                    m_alias = _match_batch_chunk(row, chunk_norms)
                    if m_alias is not None:
                        assessment = "PRESENT"
                        cand_aliases = [m_alias]
                        expl = _short_fdr_expl(
                            row.get("reason"), "Điều kiện cục bộ xuất hiện trong batch."
                        )
                        break

        checks.append(
            {
                "criterion_alias": alias,
                "explanation": expl,
                "candidate_chunk_aliases": cand_aliases,
                "assessment": assessment,
            }
        )

    matrix = {
        "reviewed_chunks": [ch["chunk_alias"] for ch in chunks],
        "checks": checks,
    }
    return matrix, all_resolved


def _strat_key(rec: dict[str, Any], key_name: str) -> str:
    meta = rec["metadata"]
    if key_name == "lkt_criterion":
        return f"{meta.get('loai_kiem_tra', '')}::{meta.get('criterion_id', 'OTHER')}"
    return str(meta.get(key_name, "OTHER"))


def _trim_by_key(
    pool: list[dict[str, Any]],
    cap: int,
    *,
    key_name: str,
    rng: random.Random,
) -> list[dict[str, Any]]:
    if len(pool) <= cap:
        return list(pool)
    by_key: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for rec in pool:
        by_key[_strat_key(rec, key_name)].append(rec)
    for bucket in by_key.values():
        rng.shuffle(bucket)
    keys = sorted(by_key)
    rng.shuffle(keys)
    picked: list[dict[str, Any]] = []
    idx = 0
    while len(picked) < cap:
        added = False
        for k in keys:
            if idx < len(by_key[k]):
                picked.append(by_key[k][idx])
                added = True
                if len(picked) >= cap:
                    break
        if not added:
            break
        idx += 1
    return picked


def balance_and_split_records(
    records: list[dict[str, Any]],
    *,
    eval_groups: set[str],
    seed: int = 42,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split by disjoint group_id and balance Multi-Task C07 classes cleanly."""
    train_raw: list[dict[str, Any]] = []
    eval_recs: list[dict[str, Any]] = []
    for rec in records:
        if rec["metadata"]["group_id"] in eval_groups:
            eval_recs.append(rec)
        else:
            train_raw.append(rec)

    rng = random.Random(seed)
    by_label: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for rec in train_raw:
        by_label[rec["metadata"]["finding"]].append(rec)

    caps = {
        "SATISFIED": (1300, "lkt_criterion"),
        "UNKNOWN": (800, "lkt_criterion"),
        "VIOLATED": (650, "lkt_criterion"),
        "MISSING": (220, "lkt_criterion"),
        "FDR_PRESENT": (420, "group_id"),
        "FDR_ABSENT": (150, "group_id"),
        "RISK_SCAN_NONEMPTY": (400, "group_id"),
        "RISK_SCAN_EMPTY": (120, "group_id"),
        "ADVERSE_SUPPORTED": (300, "lkt_criterion"),
        "ADVERSE_UNSUPPORTED": (300, "lkt_criterion"),
        "ADVERSE_UNCERTAIN": (120, "lkt_criterion"),
    }

    balanced: list[dict[str, Any]] = []
    for label, (cap, trim_key) in caps.items():
        pool = by_label.get(label, [])
        if pool:
            balanced.extend(_trim_by_key(pool, cap, key_name=trim_key, rng=rng))

    rng.shuffle(balanced)
    rng.shuffle(eval_recs)
    return balanced, eval_recs


def _lkt_finding_counts(records: list[dict[str, Any]]) -> dict[str, int]:
    return dict(
        sorted(
            Counter(
                f"{r['metadata'].get('loai_kiem_tra') or r['metadata'].get('task', 'semantic')}::{r['metadata']['finding']}"
                for r in records
            ).items()
        )
    )


def shard_cases(
    selected: list[dict[str, Any]], num_shards: int, shard_index: int
) -> list[tuple[int, dict[str, Any]]]:
    """Partition selected DEV contracts deterministically across disjoint worker shards."""
    if num_shards < 1:
        raise ValueError("num_shards must be >= 1")
    if not 0 <= shard_index < num_shards:
        raise ValueError(f"shard_index {shard_index} out of range for num_shards={num_shards}")
    return [
        (idx, case) for idx, case in enumerate(selected, 1) if (idx - 1) % num_shards == shard_index
    ]


def _run_parallel_capture_workers(
    *,
    args: argparse.Namespace,
    active_snapshot: str,
    n_workers: int,
) -> None:
    """Spawn disjoint shard subprocesses to capture raw_cases/*.jsonl in parallel."""
    base_cmd = [
        sys.executable,
        "-m",
        "scripts.build_c07_sft_dataset",
        "--gold-archive",
        str(args.gold_archive),
        "--gold-sha256",
        str(args.gold_sha256),
        "--pdf-root",
        str(args.pdf_root),
        "--output",
        str(args.output),
        "--retrieval-cache-dir",
        str(args.retrieval_cache_dir),
        "--retrieval-mode",
        str(args.retrieval_mode),
        "--per-group",
        str(args.per_group),
        "--eval-groups",
        str(args.eval_groups),
        "--extra-rare-cases",
        str(args.extra_rare_cases),
        "--max-context-chars",
        str(args.max_context_chars),
        "--max-total-chars",
        str(args.max_total_chars),
        "--device",
        str(args.device),
        "--case-timeout",
        str(args.case_timeout),
        "--snapshot-sha256",
        active_snapshot,
        "--seed",
        str(args.seed),
        "--workers",
        "1",
        "--num-shards",
        str(n_workers),
        "--capture-only",
    ]
    if args.max_groups is not None:
        base_cmd.extend(["--max-groups", str(args.max_groups)])
    if args.available_pdfs_only:
        base_cmd.append("--available-pdfs-only")

    def _run_shard(w_idx: int) -> None:
        cmd = [*base_cmd, "--shard-index", str(w_idx)]
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            env={**os.environ, "PYTHONUNBUFFERED": "1"},
        )
        tail: list[str] = []
        assert proc.stdout is not None
        for line in proc.stdout:
            clean = line.rstrip("\r\n")
            tail.append(clean)
            if len(tail) > 40:
                tail.pop(0)
            print(f"[W{w_idx + 1}/{n_workers}] {clean}", flush=True)
        rc = proc.wait()
        if rc != 0:
            joined = "\n".join(tail[-25:])
            raise RuntimeError(f"Dataset worker shard {w_idx} failed (exit={rc}):\n{joined}")

    with ThreadPoolExecutor(max_workers=n_workers) as pool:
        futs = [pool.submit(_run_shard, w) for w in range(n_workers)]
        for fut in as_completed(futs):
            fut.result()

    for w_idx in range(n_workers):
        shutil.rmtree(args.output / f"source_cache_w{w_idx}", ignore_errors=True)
        shutil.rmtree(args.output / f"uploads_w{w_idx}", ignore_errors=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gold-archive", type=Path, default=DEFAULT_GOLD_ARCHIVE)
    parser.add_argument("--gold-sha256", default=DEFAULT_GOLD_SHA256)
    parser.add_argument("--pdf-root", type=Path, default=DEFAULT_PDF_ROOT)
    parser.add_argument("--output", type=Path, default=Path("data/private/sft_c07_r15"))
    parser.add_argument(
        "--retrieval-cache-dir",
        type=Path,
        default=Path("data/private/sft_c07_r15/retrieval-cache"),
    )
    parser.add_argument(
        "--retrieval-mode",
        choices=["rerank", "bm25", "hybrid"],
        default="rerank",
    )
    parser.add_argument("--per-group", type=int, default=1)
    parser.add_argument("--eval-groups", type=int, default=6)
    parser.add_argument("--extra-rare-cases", type=int, default=0)
    parser.add_argument("--max-groups", type=int, default=None)
    parser.add_argument("--available-pdfs-only", action="store_true")
    parser.add_argument("--max-context-chars", type=int, default=22000)
    parser.add_argument("--max-total-chars", type=int, default=36000)
    parser.add_argument(
        "--device",
        choices=["auto", "cuda", "cpu"],
        default="auto",
    )
    parser.add_argument("--case-timeout", type=int, default=1800)
    parser.add_argument("--snapshot-sha256", default=None)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--num-shards", type=int, default=1)
    parser.add_argument("--shard-index", type=int, default=0)
    parser.add_argument("--capture-only", action="store_true")
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("--workers must be >= 1")

    with args.gold_archive.open("rb") as f:
        if file_digest(f, "sha256").hexdigest() != args.gold_sha256:
            raise ValueError("Gold R15 archive SHA-256 mismatch")

    current = Settings.from_env()
    db_url = urlsplit(current.database_url)
    if db_url.hostname != "127.0.0.1" or db_url.path != "/legal_checker_benchmark_r14":
        raise SystemExit("Use the dedicated local benchmark database (127.0.0.1:15433)")

    active_snapshot = resolve_active_snapshot_sha256(current.database_url, args.snapshot_sha256)
    print(f"Active knowledge snapshot: {active_snapshot}", flush=True)

    clean_rows, holdout_groups = load_clean_dev_index(args.gold_archive, pdf_root=args.pdf_root)
    if args.available_pdfs_only:
        clean_rows = [row for row in clean_rows if Path(row["pdf"]).is_file()]
        if not clean_rows:
            raise SystemExit("No clean DEV PDFs found on disk under --pdf-root")
    selected, _train_groups, eval_groups = select_clean_dev_cases(
        clean_rows,
        per_group=args.per_group,
        eval_groups=args.eval_groups,
        extra_rare_cases=args.extra_rare_cases,
        max_groups=args.max_groups,
        seed=args.seed,
    )

    resolved_device = args.device
    if resolved_device == "auto":
        import torch

        resolved_device = "cuda" if torch.cuda.is_available() else "cpu"
    os.environ["LEGAL_CHECKER_ML_DEVICE"] = resolved_device
    if resolved_device == "cuda":
        import torch

        vram_gb = torch.cuda.get_device_properties(0).total_memory / (1024**3)
        os.environ["LEGAL_CHECKER_ML_FP16"] = "1"
        os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
        if vram_gb >= 12.0:
            os.environ.setdefault("LEGAL_CHECKER_KEEP_RETRIEVAL_MODELS", "1")
        if vram_gb < 6.0:
            os.environ.setdefault("LEGAL_CHECKER_ML_LOW_VRAM", "1")
            os.environ.setdefault("LEGAL_CHECKER_EMBED_DEVICE", "cuda")
            os.environ.setdefault("LEGAL_CHECKER_RERANK_DEVICE", "cuda")
            os.environ.setdefault("LEGAL_CHECKER_ML_BATCH_SIZE", "12")
    else:
        os.environ.pop("LEGAL_CHECKER_ML_FP16", None)
    print(
        f"Retrieval device={resolved_device} fp16={os.environ.get('LEGAL_CHECKER_ML_FP16', '0')} "
        f"embed={os.environ.get('LEGAL_CHECKER_EMBED_DEVICE', resolved_device)} "
        f"rerank={os.environ.get('LEGAL_CHECKER_RERANK_DEVICE', resolved_device)} "
        f"batch_size={os.environ.get('LEGAL_CHECKER_ML_BATCH_SIZE', '32')}",
        flush=True,
    )
    args.output.mkdir(parents=True, exist_ok=True)
    raw_dir = args.output / "raw_cases"
    raw_dir.mkdir(parents=True, exist_ok=True)

    uncached_all = [
        case for case in selected if not (raw_dir / f"{case['case_id']}.jsonl").is_file()
    ]
    if (
        args.workers > 1
        and args.num_shards == 1
        and not args.capture_only
        and len(uncached_all) > 1
    ):
        n_workers = min(args.workers, len(uncached_all))
        print(
            f"Parallel dataset capture: spawning {n_workers} workers across "
            f"{len(uncached_all)}/{len(selected)} uncached PDFs...",
            flush=True,
        )
        _run_parallel_capture_workers(
            args=args,
            active_snapshot=active_snapshot,
            n_workers=n_workers,
        )

    work_items = shard_cases(selected, args.num_shards, args.shard_index)
    need_live_capture = any(
        not (raw_dir / f"{case['case_id']}.jsonl").is_file() for _, case in work_items
    )

    all_records: list[dict[str, Any]] = []
    skipped_stats = Counter()

    if need_live_capture:
        criterion_lookup = load_criterion_text_lookup(
            current.database_url, snapshot_sha256=active_snapshot
        )
        with connect_postgres(current.database_url) as db:
            db.execute("SET TRANSACTION READ ONLY")
            sources = {
                case["case_id"]: intake(db, case, "DRAFT_REVIEW", active_snapshot)
                for _, case in work_items
                if not (raw_dir / f"{case['case_id']}.jsonl").is_file()
            }

        shard_suffix = f"_w{args.shard_index}" if args.num_shards > 1 else ""
        settings = replace(
            current,
            llm_orchestration=None,
            assessment_modules="modules",
            assessment_queue="inline",
            auth_mode="off",
            knowledge_snapshot_sha256=active_snapshot,
            synthetic_scenario_path=None,
            documents_extractor="rules",
            retrieval_mode=args.retrieval_mode,
            retrieval_min_rerank_score=0.05,
            retrieval_cache_dir=args.retrieval_cache_dir.resolve(),
            assessment_llm="openai",
            assessment_full_document_review=True,
            assessment_llm_batch_size=1,
            assessment_llm_max_calls=5000,
            assessment_llm_max_context_chars=args.max_context_chars,
            c07_llm_max_output_tokens=6144,
            c11_personalization="off",
            run_lease_seconds=1800,
            source_cache_dir=args.output.resolve() / f"source_cache{shard_suffix}",
            upload_dir=args.output.resolve() / f"uploads{shard_suffix}",
        )

        with TestClient(create_app(settings=settings), raise_server_exceptions=False) as client:
            knowledge = client.get("/api/v1/knowledge").raise_for_status().json()
            if knowledge["knowledge_snapshot_sha256"] != active_snapshot:
                raise ValueError(
                    f"Unexpected live API snapshot: {knowledge['knowledge_snapshot_sha256']} != {active_snapshot}"
                )
            runner_source = client.app.state.services.runner.source
            for i, case in work_items:
                cid = case["case_id"]
                cache_file = raw_dir / f"{cid}.jsonl"
                stats_file = raw_dir / f"{cid}.stats.json"
                if cache_file.is_file():
                    print(f"[{i}/{len(selected)}] {cid} ALREADY_CACHED", flush=True)
                    continue

                recorder = CaseOracleRecorder(
                    case_id=cid,
                    group_id=case["group_id"],
                    criteria_map=case["criteria_map"],
                    max_total_chars=args.max_total_chars,
                    criterion_lookup=criterion_lookup,
                )
                runner_source.llm_client_factory = lambda rec=recorder: rec
                runner_source.escalation_llm_client_factory = None
                runner_source.rerank_criterion_ids = {
                    k
                    for k, v in case["criteria_map"].items()
                    if v.get("disposition") in {"ASSESSED", "NOT_TRIGGERED"}
                }

                pdf = Path(case["pdf"])
                with pdf.open("rb") as stream:
                    if file_digest(stream, "sha256").hexdigest() != case["source_sha256"]:
                        raise ValueError(f"PDF SHA-256 mismatch: {cid}")

                case_dir = args.output / "runs" / cid
                case_dir.mkdir(parents=True, exist_ok=True)
                row = {**case, "split": "DEV"}
                receipt = run_case(
                    client, row, pdf, sources[cid], case_dir, timeout=args.case_timeout
                )
                if receipt["status"] != "COMPLETED":
                    raise RuntimeError(f"Case failed during capture: {cid} -> {receipt}")

                tmp_jsonl = cache_file.with_name(f"{cid}.{os.getpid()}.tmp.jsonl")
                tmp_jsonl.write_text(
                    "\n".join(json.dumps(r, ensure_ascii=False) for r in recorder.records)
                    + ("\n" if recorder.records else ""),
                    encoding="utf-8",
                )
                tmp_jsonl.replace(cache_file)

                tmp_stats = stats_file.with_name(f"{cid}.{os.getpid()}.tmp.stats.json")
                tmp_stats.write_text(
                    json.dumps(
                        {
                            "no_quote": recorder.skipped_no_quote,
                            "too_long": recorder.skipped_too_long,
                        }
                    ),
                    encoding="utf-8",
                )
                tmp_stats.replace(stats_file)

                counts = Counter(r["metadata"]["finding"] for r in recorder.records)
                print(
                    f"[{i}/{len(selected)}] {cid} OK elapsed={receipt['elapsed_seconds']}s "
                    f"records={len(recorder.records)} {dict(counts)}",
                    flush=True,
                )

    if args.capture_only:
        return

    for i, case in enumerate(selected, 1):
        cid = case["case_id"]
        cache_file = raw_dir / f"{cid}.jsonl"
        stats_file = raw_dir / f"{cid}.stats.json"
        if not cache_file.is_file():
            raise RuntimeError(f"Missing captured raw_cases file for {cid}: {cache_file}")
        cached = [
            json.loads(line)
            for line in cache_file.read_text(encoding="utf-8").split("\n")
            if line.strip()
        ]
        all_records.extend(cached)
        if stats_file.is_file():
            st = json.loads(stats_file.read_text(encoding="utf-8"))
            skipped_stats["no_quote"] += int(st.get("no_quote", 0))
            skipped_stats["too_long"] += int(st.get("too_long", 0))
        if not need_live_capture and (i == 1 or i == len(selected) or i % 25 == 0):
            print(f"[MERGE {i}/{len(selected)}] {cid} records={len(cached)}", flush=True)

    train_records, eval_records = balance_and_split_records(
        all_records, eval_groups=eval_groups, seed=args.seed
    )

    def _dump_jsonl_line(rec: dict[str, Any]) -> str:
        return (
            json.dumps(rec, ensure_ascii=False)
            .replace("\u2028", "\\u2028")
            .replace("\u2029", "\\u2029")
            .replace("\u0085", "\\u0085")
        )

    train_path = args.output / "train.jsonl"
    eval_path = args.output / "eval.jsonl"
    train_path.write_text(
        "\n".join(_dump_jsonl_line(r) for r in train_records) + "\n",
        encoding="utf-8",
    )
    eval_path.write_text(
        "\n".join(_dump_jsonl_line(r) for r in eval_records) + "\n",
        encoding="utf-8",
    )

    train_case_ids = {r["metadata"]["case_id"] for r in train_records}
    eval_case_ids = {r["metadata"]["case_id"] for r in eval_records}
    train_group_ids = {r["metadata"]["group_id"] for r in train_records}
    eval_group_ids = {r["metadata"]["group_id"] for r in eval_records}

    assert not (train_case_ids & HOLDOUT_CASE_IDS)
    assert not (eval_case_ids & HOLDOUT_CASE_IDS)
    assert not (train_group_ids & holdout_groups)
    assert not (eval_group_ids & holdout_groups)
    assert not (train_group_ids & eval_group_ids)

    manifest = {
        "gold_archive_sha256": args.gold_sha256,
        "snapshot_sha256": active_snapshot,
        "retrieval_mode": args.retrieval_mode,
        "max_context_chars": args.max_context_chars,
        "max_total_chars": args.max_total_chars,
        "holdout_case_ids": sorted(HOLDOUT_CASE_IDS),
        "holdout_group_ids": sorted(holdout_groups),
        "selected_cases": len(selected),
        "raw_records_total": len(all_records),
        "raw_counts": dict(Counter(r["metadata"]["finding"] for r in all_records)),
        "skipped": dict(skipped_stats),
        "train": {
            "count": len(train_records),
            "groups": sorted(train_group_ids),
            "cases": sorted(train_case_ids),
            "task_counts": dict(
                Counter(r["metadata"].get("task", "semantic") for r in train_records)
            ),
            "counts": dict(Counter(r["metadata"]["finding"] for r in train_records)),
            "loai_kiem_tra_finding_counts": _lkt_finding_counts(train_records),
            "sha256": hashlib.sha256(train_path.read_bytes()).hexdigest(),
        },
        "eval": {
            "count": len(eval_records),
            "groups": sorted(eval_group_ids),
            "cases": sorted(eval_case_ids),
            "task_counts": dict(
                Counter(r["metadata"].get("task", "semantic") for r in eval_records)
            ),
            "counts": dict(Counter(r["metadata"]["finding"] for r in eval_records)),
            "loai_kiem_tra_finding_counts": _lkt_finding_counts(eval_records),
            "sha256": hashlib.sha256(eval_path.read_bytes()).hexdigest(),
        },
    }
    write_json(args.output / "manifest.json", manifest)
    print(
        "DONE:",
        f"train={len(train_records)} {manifest['train']['counts']}",
        f"eval={len(eval_records)} {manifest['eval']['counts']}",
    )


if __name__ == "__main__":
    main()
