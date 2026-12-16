"""Build high-signal on-policy DPO preference pairs from Clean DEV raw_cases using live vLLM.

Queries the current SFT LoRA adapter (`legal-c07-v33`) in parallel (`n=3`, `temperature=0.6`)
strictly on Clean DEV train/eval splits (zero leakage from holdout or VALIDATION), pairing
each actual on-policy mistake (`rejected`) against the verified Evidence-First DEV Gold
target (`chosen`).
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import random
import re
import threading
import time
import urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from legal_checker.modules.compliance.adverse_evidence import (
    INSTRUCTIONS as ADVERSE_INSTRUCTIONS,
)
from legal_checker.modules.compliance.adverse_evidence import SupportCheck
from legal_checker.shared.llm.client import _strip_schema_titles

from scripts.build_c07_sft_dataset import resolve_adverse_quotes_and_context
from scripts.rebalance_c07_sft_dataset import (
    HOLDOUT_CASE_IDS,
    dump_safe_jsonl_line,
    load_jsonl_lines,
    to_evidence_first_record,
)

DPO_TRAIN_POOL_CAPS: tuple[tuple[str, int, str], ...] = (
    ("SATISFIED", 480, "lkt_criterion"),
    ("UNKNOWN", 360, "lkt_criterion"),
    ("VIOLATED", 360, "lkt_criterion"),
    ("MISSING", 100, "lkt_criterion"),
    ("ADVERSE_UNSUPPORTED", 180, "lkt_criterion"),
    ("ADVERSE_SUPPORTED", 100, "lkt_criterion"),
    ("ADVERSE_UNCERTAIN", 40, "lkt_criterion"),
)

DPO_EVAL_POOL_CAPS: tuple[tuple[str, int, str], ...] = (
    ("SATISFIED", 32, "lkt_criterion"),
    ("UNKNOWN", 28, "lkt_criterion"),
    ("VIOLATED", 28, "lkt_criterion"),
    ("MISSING", 10, "lkt_criterion"),
    ("ADVERSE_UNSUPPORTED", 12, "lkt_criterion"),
    ("ADVERSE_SUPPORTED", 12, "lkt_criterion"),
    ("ADVERSE_UNCERTAIN", 8, "lkt_criterion"),
)


def _strat_key(meta: dict[str, Any], trim_key: str) -> str:
    if trim_key == "lkt_criterion":
        return f"{meta.get('loai_kiem_tra', '')}::{meta.get('criterion_id', 'OTHER')}"
    return str(meta.get(trim_key, "OTHER"))


def _gold_verdict(task: str, meta_finding: str, asst_json: str) -> str | None:
    try:
        parsed = json.loads(asst_json)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None
    if task == "semantic":
        return parsed.get("proposed_finding")
    if task == "adverse":
        return parsed.get("verdict")
    return meta_finding


def _extract_pred_verdict(task: str, text: str) -> tuple[str | None, bool]:
    """Return (predicted_verdict, valid_json_structure)."""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`").removeprefix("json").strip()
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        return None, False
    if not isinstance(parsed, dict):
        return None, False
    if task == "semantic":
        v = parsed.get("proposed_finding")
        ok = (
            isinstance(v, str)
            and v in {"SATISFIED", "VIOLATED", "MISSING", "UNKNOWN"}
            and isinstance(parsed.get("evidence"), list)
            and isinstance(parsed.get("giai_thich"), str)
        )
        return (v if ok else None), ok
    if task == "adverse":
        v = parsed.get("verdict")
        ok = (
            isinstance(v, str)
            and v in {"SUPPORTED", "UNSUPPORTED", "UNCERTAIN"}
            and isinstance(parsed.get("explanation"), str)
            and isinstance(parsed.get("supporting_quote_ids"), list)
        )
        return (v if ok else None), ok
    return None, False


_PRIORITY_0_TRANSITIONS = frozenset(
    {
        "SATISFIED->VIOLATED",
        "UNKNOWN->VIOLATED",
        "MISSING->VIOLATED",
        "VIOLATED->SATISFIED",
        "UNSUPPORTED->SUPPORTED",
        "SUPPORTED->UNSUPPORTED",
    }
)
_PRIORITY_1_TRANSITIONS = frozenset(
    {
        "VIOLATED->UNKNOWN",
        "VIOLATED->MISSING",
        "UNCERTAIN->SUPPORTED",
        "SUPPORTED->UNCERTAIN",
    }
)


def select_best_rejected(
    task: str,
    gold_verdict: str,
    candidates: list[str],
) -> tuple[str | None, str]:
    """Pick the highest-signal wrong on-policy candidate, prioritizing VIOLATED FP/FN mistakes."""
    valid_wrong: list[tuple[int, str, str]] = []
    invalid_wrong: list[str] = []
    for cand in candidates:
        cand_s = (cand or "").strip()
        if not cand_s:
            continue
        pred, ok = _extract_pred_verdict(task, cand_s)
        if ok and pred != gold_verdict:
            trans = f"{gold_verdict}->{pred}"
            prio = (
                0
                if trans in _PRIORITY_0_TRANSITIONS
                else (1 if trans in _PRIORITY_1_TRANSITIONS else 2)
            )
            valid_wrong.append((prio, cand_s, trans))
        elif not ok:
            invalid_wrong.append(cand_s)
    if valid_wrong:
        valid_wrong.sort(key=lambda item: item[0])
        _, cand_s, trans = valid_wrong[0]
        return cand_s, trans
    if invalid_wrong:
        return invalid_wrong[0], f"{gold_verdict}->INVALID_JSON"
    return None, "ALL_CORRECT"


def build_onpolicy_adverse_record_from_fp(
    semantic_rec: dict[str, Any], rejected_semantic_json: str
) -> dict[str, Any] | None:
    """Build a C07_ADVERSE_EVIDENCE_V6 record from an on-policy VIOLATED false positive."""
    cleaned = (rejected_semantic_json or "").strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`").removeprefix("json").strip()
    try:
        rej_obj = json.loads(cleaned)
        user_payload = json.loads(semantic_rec["messages"][1]["content"])
        gold_target = json.loads(semantic_rec["messages"][2]["content"])
    except (json.JSONDecodeError, IndexError, KeyError, TypeError):
        return None
    if (
        not isinstance(rej_obj, dict)
        or not isinstance(user_payload, dict)
        or not isinstance(gold_target, dict)
    ):
        return None
    if rej_obj.get("proposed_finding") != "VIOLATED":
        return None
    gold_finding = gold_target.get("proposed_finding")
    if gold_finding not in {"SATISFIED", "UNKNOWN"}:
        return None
    ev_list = rej_obj.get("evidence")
    giai_thich = rej_obj.get("giai_thich")
    if not isinstance(ev_list, list) or not ev_list or not isinstance(giai_thich, str):
        return None
    violated_rule = (user_payload.get("decision_rules") or {}).get("VIOLATED")
    if violated_rule is None:
        return None
    proposed_expl = re.split(r"\s*Gợi ý sửa:", giai_thich)[0].strip()
    if not proposed_expl:
        return None

    try:
        quotes, chunk_ctx = resolve_adverse_quotes_and_context(ev_list, user_payload)
    except (ValueError, TypeError):
        return None
    if not quotes:
        return None
    for q in quotes.values():
        ctx = chunk_ctx.get(q["doan_id"])
        if not ctx or q["trich_dan"] not in ctx["full_chunk_text"]:
            return None

    adv_payload: dict[str, Any] = {
        "criterion": user_payload.get("criterion") or {},
        "violated_rule": violated_rule,
        "legal_article": user_payload.get("legal_article"),
        "related_legal_articles": user_payload.get("related_legal_articles"),
        "exceptions": user_payload.get("exceptions"),
        "interpretation_notes": user_payload.get("interpretation_notes"),
        "proposed_explanation": proposed_expl,
        "quotes": quotes,
    }
    for opt_key in (
        "state_form_sentences",
        "cross_clause_consistency_signals",
        "document_fact_sheet",
        "document_risk_signals",
    ):
        opt_val = user_payload.get(opt_key)
        if opt_val:
            adv_payload[opt_key] = opt_val
    if chunk_ctx:
        adv_payload["surrounding_chunk_context"] = chunk_ctx

    gold_expl = str(gold_target.get("giai_thich") or "").strip()
    if gold_finding == "SATISFIED":
        verdict = "UNSUPPORTED"
        meta_finding = "ADVERSE_UNSUPPORTED"
        expl = (
            "Trích dẫn và đoạn gốc không chứng minh vi phạm predicate hiện tại; "
            f"hợp đồng quy định hợp pháp: {gold_expl[:200]}"
        )
    else:
        verdict = "UNCERTAIN"
        meta_finding = "ADVERSE_UNCERTAIN"
        expl = (
            "Chưa đủ căn cứ kết luận vi phạm từ trích dẫn và đoạn gốc do còn nội dung "
            f"chưa rõ/bỏ trống hoặc mâu thuẫn: {gold_expl[:180]}"
        )
    adv_target = {
        "explanation": expl,
        "supporting_quote_ids": [],
        "decisive_text": None,
        "faulty_filled_value": None,
        "verdict": verdict,
    }
    SupportCheck.model_validate(adv_target)

    schema_str = json.dumps(
        _strip_schema_titles(SupportCheck.model_json_schema()), ensure_ascii=False
    )
    system_msg = (
        f"{ADVERSE_INSTRUCTIONS}\n\n"
        "You MUST return ONLY a valid JSON object strictly matching "
        f"the requested schema:\n{schema_str}\n"
        "Do not include any explanation or markdown formatting."
    )
    user_msg = json.dumps(adv_payload, ensure_ascii=False, allow_nan=False)
    assistant_msg = json.dumps(adv_target, ensure_ascii=False)
    meta = semantic_rec.get("metadata", {})
    return {
        "messages": [
            {"role": "system", "content": system_msg},
            {"role": "user", "content": user_msg},
            {"role": "assistant", "content": assistant_msg},
        ],
        "metadata": {
            "case_id": meta.get("case_id"),
            "group_id": meta.get("group_id"),
            "task": "adverse",
            "source": "onpolicy_semantic_fp",
            "criterion_id": meta.get("criterion_id"),
            "loai_kiem_tra": meta.get("loai_kiem_tra"),
            "finding": meta_finding,
        },
    }


def _sample_stratified(
    rows: list[dict[str, Any]],
    caps: tuple[tuple[str, int, str], ...],
    seed: int = 42,
) -> list[dict[str, Any]]:
    rng = random.Random(seed)
    by_label: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_label[row["metadata"].get("finding", "OTHER")].append(row)
    kept: list[dict[str, Any]] = []
    for label, cap, trim_key in caps:
        pool = list(by_label.get(label, []))
        if len(pool) <= cap:
            kept.extend(pool)
            continue
        by_key: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in pool:
            by_key[_strat_key(row["metadata"], trim_key)].append(row)
        for bucket in by_key.values():
            rng.shuffle(bucket)
        keys = sorted(by_key)
        rng.shuffle(keys)
        taken, idx = 0, 0
        while taken < cap:
            progressed = False
            for k in keys:
                if idx < len(by_key[k]):
                    kept.append(by_key[k][idx])
                    taken += 1
                    progressed = True
                    if taken >= cap:
                        break
            if not progressed:
                break
            idx += 1
    rng.shuffle(kept)
    return kept


def _query_vllm_n(
    *,
    base_url: str,
    api_key: str,
    model: str,
    messages: list[dict[str, Any]],
    n: int,
    temperature: float,
    max_tokens: int,
    timeout: float,
) -> list[str]:
    body = json.dumps(
        {
            "model": model,
            "messages": messages,
            "response_format": {"type": "json_object"},
            "n": n,
            "temperature": temperature,
            "top_p": 0.9,
            "max_tokens": max_tokens,
        },
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}/chat/completions",
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return [(ch.get("message", {}).get("content") or "").strip() for ch in data.get("choices", [])]


def main() -> None:
    parser = argparse.ArgumentParser(description="Build on-policy DPO pairs from Clean DEV.")
    parser.add_argument("--dataset-dir", type=pathlib.Path, required=True)
    parser.add_argument("--output-dir", type=pathlib.Path, required=True)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000/v1")
    parser.add_argument("--api-key", required=True)
    parser.add_argument("--model", default="legal-c07-v33")
    parser.add_argument("--tokenizer", default="Qwen/Qwen3-14B")
    parser.add_argument("--max-prompt-tokens", type=int, default=14000)
    parser.add_argument("--n-samples", type=int, default=3)
    parser.add_argument("--temperature", type=float, default=0.6)
    parser.add_argument("--max-tokens", type=int, default=2048)
    parser.add_argument("--workers", type=int, default=12)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    os.environ["TOKENIZERS_PARALLELISM"] = "true"
    from transformers import AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(args.tokenizer, trust_remote_code=True)
    manifest = json.loads((args.dataset_dir / "manifest.json").read_text(encoding="utf-8"))
    holdout_cases = set(manifest.get("holdout_case_ids", ())) | set(HOLDOUT_CASE_IDS)
    holdout_groups = set(manifest.get("holdout_group_ids", ()))
    eval_groups = set(manifest["eval"]["groups"])
    train_groups = set(manifest["train"]["groups"])
    assert eval_groups.isdisjoint(train_groups)
    assert eval_groups.isdisjoint(holdout_groups) and train_groups.isdisjoint(holdout_groups)

    target_tasks = {"semantic", "adverse"}
    train_raw: list[dict[str, Any]] = []
    eval_raw: list[dict[str, Any]] = []
    for path in sorted((args.dataset_dir / "raw_cases").glob("*.jsonl")):
        for rec in load_jsonl_lines(path):
            meta = rec.get("metadata", {})
            cid, gid = meta.get("case_id"), meta.get("group_id")
            if cid in holdout_cases or gid in holdout_groups:
                raise ValueError(f"Leakage error: holdout ({cid}, {gid}) in {path.name}")
            task = meta.get("task", "semantic")
            if task not in target_tasks:
                continue
            rec = to_evidence_first_record(rec)
            if gid in eval_groups:
                eval_raw.append(rec)
            else:
                train_raw.append(rec)

    def _render_prompt(msgs: list[dict[str, Any]]) -> str:
        try:
            return tokenizer.apply_chat_template(
                msgs[:-1], tokenize=False, add_generation_prompt=True, enable_thinking=False
            )
        except TypeError:
            return tokenizer.apply_chat_template(
                msgs[:-1], tokenize=False, add_generation_prompt=True
            )

    def _filter_by_prompt_len(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        kept: list[dict[str, Any]] = []
        for start in range(0, len(rows), 512):
            batch = rows[start : start + 512]
            prompts = [_render_prompt(r["messages"]) for r in batch]
            lens = [len(ids) for ids in tokenizer(prompts, add_special_tokens=False)["input_ids"]]
            for r, p_str, tok_len in zip(batch, prompts, lens, strict=True):
                if tok_len <= args.max_prompt_tokens:
                    kept.append({**r, "_prompt_str": p_str, "_prompt_tokens": tok_len})
        return kept

    print(
        f"Filtering prompt lengths <= {args.max_prompt_tokens} "
        f"(train_raw={len(train_raw)}, eval_raw={len(eval_raw)})...",
        flush=True,
    )
    train_pool = _sample_stratified(
        _filter_by_prompt_len(train_raw), DPO_TRAIN_POOL_CAPS, seed=args.seed
    )
    eval_pool = _sample_stratified(
        _filter_by_prompt_len(eval_raw), DPO_EVAL_POOL_CAPS, seed=args.seed
    )
    print(
        f"Sampled pools: train_pool={len(train_pool)} | eval_pool={len(eval_pool)} | "
        f"workers={args.workers} | n={args.n_samples}",
        flush=True,
    )

    def _mine_split(
        split_name: str, pool: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], dict]:
        t0 = time.time()
        pairs: list[dict[str, Any]] = []
        transitions: Counter[str] = Counter()
        errors = 0
        tok_lock = threading.Lock()
        bonus_lock = threading.Lock()
        bonus_cap = 140 if split_name == "TRAIN" else 16
        bonus_adverse_count = 0

        def _worker(rec: dict[str, Any]) -> list[tuple[dict[str, Any] | None, str]]:
            nonlocal bonus_adverse_count
            meta = rec["metadata"]
            task = meta.get("task", "semantic")
            gold_asst = rec["messages"][-1]["content"].strip()
            gold_v = _gold_verdict(task, meta.get("finding", ""), gold_asst)
            if not gold_v:
                return [(None, "SKIP_BAD_GOLD")]
            cands = _query_vllm_n(
                base_url=args.base_url,
                api_key=args.api_key,
                model=args.model,
                messages=rec["messages"][:-1],
                n=args.n_samples,
                temperature=args.temperature,
                max_tokens=args.max_tokens,
                timeout=240.0,
            )
            rej, trans = select_best_rejected(task, gold_v, cands)
            if rej is None:
                return [(None, "ALL_CORRECT")]
            results: list[tuple[dict[str, Any] | None, str]] = [
                (
                    {
                        "prompt": rec["_prompt_str"],
                        "chosen": gold_asst + "<|im_end|>\n",
                        "rejected": rej + "<|im_end|>\n",
                        "metadata": {
                            "task": task,
                            "finding": meta.get("finding"),
                            "criterion_id": meta.get("criterion_id"),
                            "case_id": meta.get("case_id"),
                            "group_id": meta.get("group_id"),
                            "transition": trans,
                            "prompt_tokens": rec["_prompt_tokens"],
                        },
                    },
                    trans,
                )
            ]

            if task == "semantic" and trans in {"SATISFIED->VIOLATED", "UNKNOWN->VIOLATED"}:
                with bonus_lock:
                    at_cap = bonus_adverse_count >= bonus_cap
                if not at_cap:
                    adv_rec = build_onpolicy_adverse_record_from_fp(rec, rej)
                    if adv_rec is not None:
                        with tok_lock:
                            adv_prompt = _render_prompt(adv_rec["messages"])
                            adv_toks = len(
                                tokenizer(adv_prompt, add_special_tokens=False)["input_ids"]
                            )
                        if adv_toks <= args.max_prompt_tokens:
                            adv_asst = adv_rec["messages"][-1]["content"].strip()
                            adv_gold_v = (
                                "UNSUPPORTED" if trans.startswith("SATISFIED") else "UNCERTAIN"
                            )
                            adv_cands = _query_vllm_n(
                                base_url=args.base_url,
                                api_key=args.api_key,
                                model=args.model,
                                messages=adv_rec["messages"][:-1],
                                n=args.n_samples,
                                temperature=args.temperature,
                                max_tokens=args.max_tokens,
                                timeout=240.0,
                            )
                            adv_rej, adv_trans = select_best_rejected(
                                "adverse", adv_gold_v, adv_cands
                            )
                            if adv_rej is not None:
                                adv_meta = adv_rec["metadata"]
                                with bonus_lock:
                                    can_add = bonus_adverse_count < bonus_cap
                                    if can_add:
                                        bonus_adverse_count += 1
                                if can_add:
                                    results.append(
                                        (
                                            {
                                                "prompt": adv_prompt,
                                                "chosen": adv_asst + "<|im_end|>\n",
                                                "rejected": adv_rej + "<|im_end|>\n",
                                                "metadata": {
                                                    "task": "adverse",
                                                    "finding": adv_meta.get("finding"),
                                                    "source": "onpolicy_semantic_fp",
                                                    "criterion_id": adv_meta.get("criterion_id"),
                                                    "case_id": adv_meta.get("case_id"),
                                                    "group_id": adv_meta.get("group_id"),
                                                    "transition": f"ONPOLICY_FP_{adv_trans}",
                                                    "prompt_tokens": adv_toks,
                                                },
                                            },
                                            f"ONPOLICY_FP_{adv_trans}",
                                        )
                                    )
            return results

        done = 0
        with ThreadPoolExecutor(max_workers=args.workers) as ex:
            futs = [ex.submit(_worker, rec) for rec in pool]
            for fut in as_completed(futs):
                done += 1
                try:
                    worker_items = fut.result()
                except (OSError, TimeoutError, ValueError, KeyError) as exc:
                    errors += 1
                    if errors <= 5:
                        print(f"  [{split_name}] worker error: {exc}", flush=True)
                    continue
                for pair, tag in worker_items:
                    transitions[tag] += 1
                    if pair is not None:
                        pairs.append(pair)
                if done % 100 == 0 or done == len(pool):
                    dt = time.time() - t0
                    rate = done / max(dt, 1e-3)
                    print(
                        f"  [{split_name}] {done}/{len(pool)} ({100 * done / len(pool):.1f}%) | "
                        f"pairs={len(pairs)} | errs={errors} | {rate:.2f} prompts/s | {dt:.1f}s",
                        flush=True,
                    )
        return pairs, {
            "total_queried": len(pool),
            "pairs": len(pairs),
            "onpolicy_adverse_bonus": bonus_adverse_count,
            "errors": errors,
            "transitions": dict(transitions.most_common()),
        }

    train_pairs, train_stats = _mine_split("TRAIN", train_pool)
    eval_pairs, eval_stats = _mine_split("EVAL", eval_pool)

    # Final anti-leakage assertion
    tr_g = {p["metadata"]["group_id"] for p in train_pairs}
    ev_g = {p["metadata"]["group_id"] for p in eval_pairs}
    assert tr_g.isdisjoint(ev_g)
    assert tr_g.isdisjoint(holdout_groups) and ev_g.isdisjoint(holdout_groups)

    args.output_dir.mkdir(parents=True, exist_ok=True)
    (args.output_dir / "dpo_train_pairs.jsonl").write_text(
        "\n".join(dump_safe_jsonl_line(p) for p in train_pairs) + "\n", encoding="utf-8"
    )
    (args.output_dir / "dpo_eval_pairs.jsonl").write_text(
        "\n".join(dump_safe_jsonl_line(p) for p in eval_pairs) + "\n", encoding="utf-8"
    )
    report = {"train": train_stats, "eval": eval_stats}
    (args.output_dir / "dpo_pairs_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("DPO_PAIRS_READY:", json.dumps(report, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
