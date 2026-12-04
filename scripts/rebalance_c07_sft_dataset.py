"""Token-first v3.2 SFT dataset re-balancer from cached Clean DEV raw_cases.

Solves the post-balance token-drop skew observed in v3 (where dropping >12,288-token
rows *after* capping starved SATISFIED down to 45% of semantic rows and left ADVERSE
at an artificial 1:1 ratio). Reuses all 206 cached Clean DEV raw_cases/*.jsonl without
re-running PDF capture or retrieval.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import random
import statistics
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from typing import Any

HOLDOUT_CASE_IDS = frozenset({"CA360_056", "CA360_212", "CA360_156", "CA360_353"})

# Calibrated v3.2 multi-task caps applied *after* exact token-length filtering (4,200 rows):
# - Semantic (2,380): 56.7% SATISFIED, 18.9% UNKNOWN, 16.8% VIOLATED, 7.6% MISSING
# - Adverse (920): 2.5:1 UNSUPPORTED:SUPPORTED + UNCERTAIN to prevent false VIOLATED approval
# - FDR (480): 2.4:1 PRESENT:ABSENT to preserve PROHIBITED_CLAUSE recall
# - Risk Scan (420): 3.2:1 NONEMPTY:EMPTY
V32_TRAIN_CAPS: tuple[tuple[str, int, str], ...] = (
    ("SATISFIED", 1350, "lkt_criterion"),
    ("UNKNOWN", 450, "lkt_criterion"),
    ("VIOLATED", 400, "lkt_criterion"),
    ("MISSING", 180, "lkt_criterion"),
    ("ADVERSE_UNSUPPORTED", 550, "lkt_criterion"),
    ("ADVERSE_SUPPORTED", 220, "lkt_criterion"),
    ("ADVERSE_UNCERTAIN", 150, "lkt_criterion"),
    ("FDR_PRESENT", 340, "group_id"),
    ("FDR_ABSENT", 140, "group_id"),
    ("RISK_SCAN_NONEMPTY", 320, "group_id"),
    ("RISK_SCAN_EMPTY", 100, "group_id"),
)

# Calibrated v3.3 anti-memorization + evidence-first caps (4,200 rows):
# - Semantic (2,450): 55.1% SATISFIED, 21.2% VIOLATED (+30% recall), 17.1% UNKNOWN, 6.5% MISSING
# - Adverse (850): boosts SUPPORTED (+27%) so true violations are not overturned
# - FDR (540): 460 PRESENT (prioritizing multi-PRESENT batches) vs 80 ABSENT to break ABSENT bias
# - Risk Scan (360): 280 NONEMPTY vs 80 EMPTY
V33_TRAIN_CAPS: tuple[tuple[str, int, str], ...] = (
    ("SATISFIED", 1350, "lkt_criterion"),
    ("VIOLATED", 520, "lkt_criterion"),
    ("UNKNOWN", 420, "lkt_criterion"),
    ("MISSING", 160, "lkt_criterion"),
    ("ADVERSE_UNSUPPORTED", 450, "lkt_criterion"),
    ("ADVERSE_SUPPORTED", 280, "lkt_criterion"),
    ("ADVERSE_UNCERTAIN", 120, "lkt_criterion"),
    ("FDR_PRESENT", 460, "group_id"),
    ("FDR_ABSENT", 80, "group_id"),
    ("RISK_SCAN_NONEMPTY", 280, "group_id"),
    ("RISK_SCAN_EMPTY", 80, "group_id"),
)

EVIDENCE_FIRST_SEMANTIC_KEYS: tuple[str, ...] = (
    "tieu_chi_id",
    "evidence",
    "external_evidence_ids",
    "checked_conditions",
    "missing_conditions",
    "giai_thich",
    "proposed_finding",
    "verification_requirements",
    "candidate_facts",
)

V32_EVAL_RARE_CAPS: tuple[tuple[str, int], ...] = (
    ("VIOLATED", 24),
    ("MISSING", 16),
    ("UNKNOWN", 24),
    ("FDR_PRESENT", 14),
    ("FDR_ABSENT", 8),
    ("RISK_SCAN_NONEMPTY", 14),
    ("RISK_SCAN_EMPTY", 6),
    ("ADVERSE_SUPPORTED", 10),
    ("ADVERSE_UNSUPPORTED", 12),
    ("ADVERSE_UNCERTAIN", 8),
)


def dump_safe_jsonl_line(obj: dict[str, Any]) -> str:
    """Serialize JSONL line escaping Unicode line separators so splitlines() never breaks."""
    return (
        json.dumps(obj, ensure_ascii=False)
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
        .replace("\u0085", "\\u0085")
    )


def load_jsonl_lines(path: pathlib.Path) -> list[dict[str, Any]]:
    """Load JSONL strictly splitting on LF so embedded U+2028/U+2029 never break strings."""
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").split("\n")
        if line.strip()
    ]


def _strat_key(meta: dict[str, Any], trim_key: str) -> str:
    if trim_key == "lkt_criterion":
        return f"{meta.get('loai_kiem_tra', '')}::{meta.get('criterion_id', 'OTHER')}"
    return str(meta.get(trim_key, "OTHER"))


def _percentiles(values: list[int]) -> dict[str, int]:
    if not values:
        return {"n": 0, "p50": 0, "p95": 0, "p99": 0, "max": 0}
    s = sorted(values)
    n = len(s)
    return {
        "n": n,
        "p50": int(statistics.median(s)),
        "p95": s[int(0.95 * (n - 1))],
        "p99": s[int(0.99 * (n - 1))],
        "max": s[-1],
    }


def filter_by_token_budget(
    records: Iterable[dict[str, Any]],
    *,
    render_fn: Callable[[list[dict[str, Any]]], str],
    count_tokens_batch_fn: Callable[[list[str]], list[int]],
    max_seq_length: int = 16384,
    chunk_size: int = 512,
) -> tuple[list[dict[str, Any]], dict[str, int], dict[str, dict[str, int]]]:
    """Render chat messages, collect per-task token stats, and filter <= max_seq_length."""
    rows = list(records)
    kept: list[dict[str, Any]] = []
    dropped_by_finding: Counter[str] = Counter()
    raw_lens_by_task: dict[str, list[int]] = defaultdict(list)
    for start in range(0, len(rows), chunk_size):
        batch_rows = rows[start : start + chunk_size]
        batch_texts = [render_fn(r["messages"]) for r in batch_rows]
        batch_lens = count_tokens_batch_fn(batch_texts)
        for row, text, tok_len in zip(batch_rows, batch_texts, batch_lens, strict=True):
            meta = row.get("metadata", {})
            raw_lens_by_task[meta.get("task", "semantic")].append(tok_len)
            if tok_len <= max_seq_length:
                kept.append(
                    {
                        "text": text,
                        "token_len": tok_len,
                        "metadata": meta,
                    }
                )
            else:
                dropped_by_finding[meta.get("finding", "OTHER")] += 1
    stats_by_task = {task: _percentiles(vals) for task, vals in sorted(raw_lens_by_task.items())}
    return kept, dict(dropped_by_finding), stats_by_task


def _reorder_dict_keys(obj: dict[str, Any], key_order: tuple[str, ...]) -> dict[str, Any]:
    ordered = {k: obj[k] for k in key_order if k in obj}
    for k, v in obj.items():
        if k not in ordered:
            ordered[k] = v
    return ordered


def _reorder_system_schema_evidence_first(system_text: str) -> str:
    """Reorder embedded SemanticProposal JSON schema properties/required to evidence-first."""
    marker = "the requested schema:\n"
    idx = system_text.find(marker)
    if idx < 0:
        return system_text
    json_start = idx + len(marker)
    tail_marker = "\nDo not include any explanation"
    json_end = system_text.find(tail_marker, json_start)
    if json_end < 0:
        return system_text
    raw_schema = system_text[json_start:json_end]
    try:
        schema = json.loads(raw_schema)
    except json.JSONDecodeError:
        return system_text
    if not isinstance(schema, dict) or not isinstance(schema.get("properties"), dict):
        return system_text
    if "proposed_finding" not in schema["properties"] or "evidence" not in schema["properties"]:
        return system_text
    schema["properties"] = _reorder_dict_keys(schema["properties"], EVIDENCE_FIRST_SEMANTIC_KEYS)
    if isinstance(schema.get("required"), list):
        req_set = set(schema["required"])
        new_req = [k for k in EVIDENCE_FIRST_SEMANTIC_KEYS if k in req_set]
        new_req.extend(k for k in schema["required"] if k not in new_req)
        schema["required"] = new_req
    new_schema_str = json.dumps(schema, ensure_ascii=False, separators=(",", ":"))
    return system_text[:json_start] + new_schema_str + system_text[json_end:]


def to_evidence_first_record(rec: dict[str, Any]) -> dict[str, Any]:
    """Rewrite semantic SFT record so quotes (`evidence`) precede reasoning and verdict."""
    meta = rec.get("metadata", {})
    if meta.get("task", "semantic") != "semantic":
        return rec
    msgs = rec.get("messages") or []
    if len(msgs) < 3:
        return rec
    new_msgs = []
    for msg in msgs:
        role = msg.get("role")
        content = msg.get("content", "")
        if role == "system" and isinstance(content, str):
            new_msgs.append({**msg, "content": _reorder_system_schema_evidence_first(content)})
        elif role == "assistant" and isinstance(content, str):
            try:
                parsed = json.loads(content)
            except json.JSONDecodeError:
                new_msgs.append(msg)
                continue
            if (
                isinstance(parsed, dict)
                and "proposed_finding" in parsed
                and "evidence" in parsed
            ):
                reordered = _reorder_dict_keys(parsed, EVIDENCE_FIRST_SEMANTIC_KEYS)
                new_msgs.append(
                    {**msg, "content": json.dumps(reordered, ensure_ascii=False)}
                )
            else:
                new_msgs.append(msg)
        else:
            new_msgs.append(msg)
    return {**rec, "messages": new_msgs}


def _fdr_present_item_count(row: dict[str, Any]) -> int:
    text = row.get("text", "")
    asst = text.split("<|im_start|>assistant\n")[-1]
    return asst.count('"PRESENT"') + asst.count('"UNCERTAIN"')


def balance_token_filtered_v32(
    rows: list[dict[str, Any]],
    *,
    caps: tuple[tuple[str, int, str], ...] = V32_TRAIN_CAPS,
    seed: int = 42,
    prioritize_dense_fdr: bool = False,
) -> list[dict[str, Any]]:
    """Stratified round-robin sampling *after* token-length filtering."""
    rng = random.Random(seed)
    by_label: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_label[row.get("metadata", {}).get("finding", "OTHER")].append(row)

    kept: list[dict[str, Any]] = []
    for label, cap, trim_key in caps:
        pool = list(by_label.get(label, []))
        if len(pool) <= cap:
            kept.extend(pool)
            continue
        by_key: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in pool:
            by_key[_strat_key(row.get("metadata", {}), trim_key)].append(row)
        for bucket in by_key.values():
            rng.shuffle(bucket)
            if prioritize_dense_fdr and label == "FDR_PRESENT":
                bucket.sort(key=_fdr_present_item_count, reverse=True)
        keys = sorted(by_key)
        rng.shuffle(keys)
        taken = 0
        idx = 0
        while taken < cap:
            progressed = False
            for key in keys:
                if idx < len(by_key[key]):
                    kept.append(by_key[key][idx])
                    taken += 1
                    progressed = True
                    if taken >= cap:
                        break
            if not progressed:
                break
            idx += 1
    rng.shuffle(kept)
    return kept


def stratify_eval_v32(
    rows: list[dict[str, Any]],
    *,
    cap: int = 140,
    rare_caps: tuple[tuple[str, int], ...] = V32_EVAL_RARE_CAPS,
    seed: int = 42,
) -> list[dict[str, Any]]:
    """Stratified held-out-group eval subset preserving all 11 multi-task labels."""
    if len(rows) <= cap:
        return list(rows)
    rng = random.Random(seed)
    by_label: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_label[row.get("metadata", {}).get("finding", "OTHER")].append(row)
    for bucket in by_label.values():
        rng.shuffle(bucket)

    kept: list[dict[str, Any]] = []
    for label, rcap in rare_caps:
        rare_rows = by_label.pop(label, [])
        kept.extend(rare_rows[:rcap])
    other_keys = sorted(by_label)
    idx = 0
    while len(kept) < cap:
        progressed = False
        for key in other_keys:
            if idx < len(by_label[key]):
                kept.append(by_label[key][idx])
                progressed = True
                if len(kept) >= cap:
                    break
        if not progressed:
            break
        idx += 1
    rng.shuffle(kept)
    return kept


def rebalance_from_raw_cases(
    *,
    dataset_dir: pathlib.Path,
    output_dir: pathlib.Path,
    render_fn: Callable[[list[dict[str, Any]]], str],
    count_tokens_batch_fn: Callable[[list[str]], list[int]],
    train_model: str = "unsloth/Qwen3-14B-unsloth-bnb-4bit",
    adapter_dir: str = "/content/drive/MyDrive/legal_a100_v2/checkpoints/qwen3-14b-legal-c07-multitask-v32-a100-lora",
    max_seq_length: int = 16384,
    eval_cap: int = 140,
    seed: int = 42,
    caps: tuple[tuple[str, int, str], ...] = V32_TRAIN_CAPS,
    evidence_first: bool = False,
    prioritize_dense_fdr: bool = False,
) -> dict[str, Any]:
    """Build token-filtered, calibrated train/eval JSONL directly from raw_cases/*.jsonl."""
    manifest_path = dataset_dir / "manifest.json"
    raw_dir = dataset_dir / "raw_cases"
    if not manifest_path.is_file() or not raw_dir.is_dir():
        raise FileNotFoundError(f"Expected manifest.json and raw_cases/ under {dataset_dir}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    holdout_cases = set(manifest.get("holdout_case_ids", ())) | set(HOLDOUT_CASE_IDS)
    holdout_groups = set(manifest.get("holdout_group_ids", ()))
    eval_groups = set(manifest["eval"]["groups"])
    train_groups = set(manifest["train"]["groups"])

    if not eval_groups.isdisjoint(train_groups):
        raise ValueError("Leakage error: eval_groups and train_groups overlap in manifest")
    if not eval_groups.isdisjoint(holdout_groups) or not train_groups.isdisjoint(holdout_groups):
        raise ValueError("Leakage error: holdout_groups present in train or eval")

    train_raw: list[dict[str, Any]] = []
    eval_raw: list[dict[str, Any]] = []
    raw_files = sorted(raw_dir.glob("*.jsonl"))
    if not raw_files:
        raise FileNotFoundError(f"No raw_cases/*.jsonl found in {raw_dir}")

    for path in raw_files:
        for rec in load_jsonl_lines(path):
            meta = rec.get("metadata", {})
            cid = meta.get("case_id")
            gid = meta.get("group_id")
            if cid in holdout_cases or gid in holdout_groups:
                raise ValueError(f"Leakage error: holdout record found ({cid}, {gid}) in {path.name}")
            if evidence_first:
                rec = to_evidence_first_record(rec)
            if gid in eval_groups:
                eval_raw.append(rec)
            else:
                train_raw.append(rec)

    if not train_raw or not eval_raw:
        raise ValueError(f"Unexpected empty split: train_raw={len(train_raw)}, eval_raw={len(eval_raw)}")

    probe_text = render_fn(train_raw[0]["messages"])
    response_part = (
        "<|im_start|>assistant\n<think>\n\n</think>\n"
        if "<|im_start|>assistant\n<think>\n\n</think>\n" in probe_text
        else "<|im_start|>assistant\n"
    )
    instruction_part = "<|im_start|>user\n"

    filtered_train, train_dropped, raw_train_tok_stats = filter_by_token_budget(
        train_raw,
        render_fn=render_fn,
        count_tokens_batch_fn=count_tokens_batch_fn,
        max_seq_length=max_seq_length,
    )
    filtered_eval, eval_dropped, raw_eval_tok_stats = filter_by_token_budget(
        eval_raw,
        render_fn=render_fn,
        count_tokens_batch_fn=count_tokens_batch_fn,
        max_seq_length=max_seq_length,
    )

    bal_train = balance_token_filtered_v32(
        filtered_train,
        caps=caps,
        seed=seed,
        prioritize_dense_fdr=prioritize_dense_fdr,
    )
    bal_eval = stratify_eval_v32(filtered_eval, cap=eval_cap, seed=seed)

    # Final anti-leakage verification on selected rows.
    bal_train_groups = {r["metadata"].get("group_id") for r in bal_train}
    bal_eval_groups = {r["metadata"].get("group_id") for r in bal_eval}
    assert bal_train_groups.isdisjoint(bal_eval_groups)
    assert bal_train_groups.isdisjoint(holdout_groups)
    assert bal_eval_groups.isdisjoint(holdout_groups)

    output_dir.mkdir(parents=True, exist_ok=True)
    ready_train = output_dir / "v3_train_ready.jsonl"
    ready_eval = output_dir / "v3_eval_ready.jsonl"
    ready_meta = output_dir / "v3_train_meta.json"
    report_path = output_dir / "v32_rebalance_report.json"

    ready_train.write_text(
        "\n".join(dump_safe_jsonl_line({"text": r["text"]}) for r in bal_train) + "\n",
        encoding="utf-8",
    )
    ready_eval.write_text(
        "\n".join(dump_safe_jsonl_line({"text": r["text"]}) for r in bal_eval) + "\n",
        encoding="utf-8",
    )
    ready_meta.write_text(
        json.dumps(
            {
                "train_model": train_model,
                "max_seq_length": max_seq_length,
                "instruction_part": instruction_part,
                "response_part": response_part,
                "adapter_dir": adapter_dir,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    lengths = sorted(r["token_len"] for r in bal_train)
    train_counts = dict(Counter(r["metadata"].get("finding", "OTHER") for r in bal_train))
    eval_counts = dict(Counter(r["metadata"].get("finding", "OTHER") for r in bal_eval))
    task_counts = dict(Counter(r["metadata"].get("task", "semantic") for r in bal_train))
    eligible_counts = dict(Counter(r["metadata"].get("finding", "OTHER") for r in filtered_train))
    kept_lens_by_task: dict[str, list[int]] = defaultdict(list)
    for r in bal_train:
        kept_lens_by_task[r["metadata"].get("task", "semantic")].append(r["token_len"])
    report = {
        "max_seq_length": max_seq_length,
        "raw_files": len(raw_files),
        "raw_train_total": len(train_raw),
        "raw_eval_total": len(eval_raw),
        "raw_train_token_stats_by_task": raw_train_tok_stats,
        "raw_eval_token_stats_by_task": raw_eval_tok_stats,
        "eligible_train_total": len(filtered_train),
        "eligible_train_counts": eligible_counts,
        "dropped_train_gt_max_seq": train_dropped,
        "dropped_eval_gt_max_seq": eval_dropped,
        "prepared_train_rows": len(bal_train),
        "prepared_eval_rows": len(bal_eval),
        "train_task_counts": task_counts,
        "train_label_counts": train_counts,
        "eval_label_counts": eval_counts,
        "prepared_train_token_stats_by_task": {
            t: _percentiles(v) for t, v in sorted(kept_lens_by_task.items())
        },
        "token_len_p50": int(statistics.median(lengths)) if lengths else 0,
        "token_len_p95": lengths[int(0.95 * (len(lengths) - 1))] if lengths else 0,
        "token_len_max": lengths[-1] if lengths else 0,
        "response_part": response_part,
        "adapter_dir": adapter_dir,
    }
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Token-first v3.2 SFT dataset re-balancer.")
    parser.add_argument("--dataset-dir", type=pathlib.Path, required=True)
    parser.add_argument("--output-dir", type=pathlib.Path, default=pathlib.Path("/content"))
    parser.add_argument("--tokenizer", default="Qwen/Qwen3-14B")
    parser.add_argument("--train-model", default="unsloth/Qwen3-14B-unsloth-bnb-4bit")
    parser.add_argument(
        "--adapter-dir",
        default="/content/drive/MyDrive/legal_a100_v2/checkpoints/qwen3-14b-legal-c07-multitask-v32-a100-lora",
    )
    parser.add_argument("--max-seq-length", type=int, default=16384)
    parser.add_argument("--eval-cap", type=int, default=140)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--profile", choices=["v32", "v33"], default="v32")
    args = parser.parse_args()

    from transformers import AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(args.tokenizer, trust_remote_code=True)

    def _render(msgs: list[dict[str, Any]]) -> str:
        try:
            return tokenizer.apply_chat_template(
                msgs, tokenize=False, add_generation_prompt=False, enable_thinking=False
            )
        except TypeError:
            return tokenizer.apply_chat_template(msgs, tokenize=False, add_generation_prompt=False)

    def _count_batch(texts: list[str]) -> list[int]:
        return [len(ids) for ids in tokenizer(texts, add_special_tokens=False)["input_ids"]]

    is_v33 = args.profile == "v33"
    report = rebalance_from_raw_cases(
        dataset_dir=args.dataset_dir,
        output_dir=args.output_dir,
        render_fn=_render,
        count_tokens_batch_fn=_count_batch,
        train_model=args.train_model,
        adapter_dir=args.adapter_dir,
        max_seq_length=args.max_seq_length,
        eval_cap=args.eval_cap,
        seed=args.seed,
        caps=V33_TRAIN_CAPS if is_v33 else V32_TRAIN_CAPS,
        evidence_first=is_v33,
        prioritize_dense_fdr=is_v33,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
