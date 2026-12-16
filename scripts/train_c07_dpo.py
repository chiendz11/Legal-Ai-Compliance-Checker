"""Memory-efficient completion-only DPO + RPO trainer on top of LoRA v3.3 for A100-40GB.

Computes `lm_head` logits STRICTLY on completion tokens (~200-500 tokens instead of 14,500
prompt tokens), cutting logits VRAM by ~50x (~200 MB vs ~16 GB) while using Unsloth's smart
gradient offloading and exact precomputed LoRA v3.3 reference log-probabilities.
"""

from __future__ import annotations

import argparse
import gc
import hashlib
import json
import math
import os
import pathlib
import random
import time

import torch
import torch.nn.functional as F


def dpo_rpo_loss(
    pi_chosen: torch.Tensor,
    pi_rejected: torch.Tensor,
    ref_chosen: float,
    ref_rejected: float,
    chosen_len: int,
    *,
    beta: float = 0.1,
    rpo_alpha: float = 0.2,
) -> tuple[torch.Tensor, float, float]:
    """Exact sigmoid DPO loss + RPO NLL anchor on chosen completion."""
    chosen_rewards = beta * (pi_chosen - ref_chosen)
    rejected_rewards = beta * (pi_rejected - ref_rejected)
    margin = chosen_rewards - rejected_rewards
    dpo_term = -F.logsigmoid(margin)
    nll_term = -pi_chosen / max(1, chosen_len)
    loss = dpo_term + rpo_alpha * nll_term
    return loss, float(margin.detach().item()), float((margin.detach() > 0).float().item())


def _completion_logp(
    model: torch.nn.Module,
    prompt_ids: list[int],
    comp_ids: list[int],
    max_seq_length: int,
    device: torch.device,
) -> tuple[torch.Tensor, int]:
    """Forward backbone on [prompt + comp], run lm_head ONLY on completion positions."""
    avail_prompt = max(1, max_seq_length - len(comp_ids))
    p_ids = prompt_ids[-avail_prompt:] if len(prompt_ids) > avail_prompt else prompt_ids
    full_ids = p_ids + comp_ids
    p_len = len(p_ids)
    c_len = len(comp_ids)
    input_ids = torch.tensor([full_ids], dtype=torch.long, device=device)

    # Locate inner transformer backbone + lm_head through PeftModel / Unsloth wrappers
    base = model
    if hasattr(base, "get_base_model"):
        base = base.get_base_model()
    backbone = getattr(base, "model", None)
    lm_head = getattr(base, "lm_head", None)
    if backbone is not None and lm_head is not None:
        out = backbone(input_ids=input_ids, use_cache=False)
        hidden = out.last_hidden_state if hasattr(out, "last_hidden_state") else out[0]
        comp_hidden = hidden[:, p_len - 1 : p_len - 1 + c_len, :]
        logits = lm_head(comp_hidden).float()
    else:
        out = model(input_ids=input_ids, use_cache=False)
        logits = out.logits[:, p_len - 1 : p_len - 1 + c_len, :].float()

    labels = input_ids[:, p_len : p_len + c_len]
    log_probs = F.log_softmax(logits, dim=-1)
    tok_logp = log_probs.gather(dim=-1, index=labels.unsqueeze(-1)).squeeze(-1)
    return tok_logp.sum(), c_len


def _tokenize_pairs(
    rows: list[dict],
    tokenizer,
    max_seq_length: int,
    max_comp_length: int = 2048,
) -> list[dict]:
    items = []
    for r in rows:
        p_ids = tokenizer.encode(r["prompt"], add_special_tokens=False)
        c_ids = tokenizer.encode(r["chosen"], add_special_tokens=False)[:max_comp_length]
        r_ids = tokenizer.encode(r["rejected"], add_special_tokens=False)[:max_comp_length]
        if not p_ids or not c_ids or not r_ids:
            continue
        if len(p_ids) + max(len(c_ids), len(r_ids)) > max_seq_length:
            # Keep full completion and trim earliest prompt tokens only if slightly over budget
            pass
        items.append({"prompt_ids": p_ids, "chosen_ids": c_ids, "rejected_ids": r_ids})
    return items


@torch.no_grad()
def _precompute_ref(
    model: torch.nn.Module,
    items: list[dict],
    max_seq_length: int,
    device: torch.device,
    cache_path: pathlib.Path,
    tag: str,
) -> list[tuple[float, float]]:
    if cache_path.is_file():
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        if len(cached) == len(items):
            print(f"[{tag}] Reused cached ref log-probs ({len(cached)} pairs)", flush=True)
            return [(float(a), float(b)) for a, b in cached]
    model.eval()
    t0 = time.time()
    refs: list[tuple[float, float]] = []
    for i, it in enumerate(items, 1):
        rc, _ = _completion_logp(model, it["prompt_ids"], it["chosen_ids"], max_seq_length, device)
        rr, _ = _completion_logp(
            model, it["prompt_ids"], it["rejected_ids"], max_seq_length, device
        )
        refs.append((float(rc.item()), float(rr.item())))
        if i % 100 == 0 or i == len(items):
            dt = time.time() - t0
            print(
                f"  [{tag} REF] {i}/{len(items)} ({100 * i / len(items):.1f}%) | "
                f"{dt / i:.2f}s/pair | elapsed={dt:.1f}s",
                flush=True,
            )
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(refs), encoding="utf-8")
    return refs


@torch.no_grad()
def _evaluate(
    model: torch.nn.Module,
    eval_items: list[dict],
    eval_refs: list[tuple[float, float]],
    max_seq_length: int,
    device: torch.device,
    beta: float,
    rpo_alpha: float,
) -> dict[str, float]:
    model.eval()
    losses, margins, accs = [], [], []
    for it, (rc, rr) in zip(eval_items, eval_refs, strict=True):
        pc, clen = _completion_logp(
            model, it["prompt_ids"], it["chosen_ids"], max_seq_length, device
        )
        pr, _ = _completion_logp(
            model, it["prompt_ids"], it["rejected_ids"], max_seq_length, device
        )
        loss, margin, acc = dpo_rpo_loss(pc, pr, rc, rr, clen, beta=beta, rpo_alpha=rpo_alpha)
        losses.append(float(loss.item()))
        margins.append(margin)
        accs.append(acc)
    model.train()
    n = max(1, len(losses))
    return {
        "eval_loss": sum(losses) / n,
        "eval_margin": sum(margins) / n,
        "eval_acc": sum(accs) / n,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Completion-only DPO + RPO on LoRA v3.3.")
    parser.add_argument("--base-adapter-dir", type=pathlib.Path, required=True)
    parser.add_argument("--pairs-dir", type=pathlib.Path, required=True)
    parser.add_argument("--output-adapter-dir", type=pathlib.Path, required=True)
    parser.add_argument("--max-seq-length", type=int, default=16384)
    parser.add_argument("--max-prompt-length", type=int, default=14800)
    parser.add_argument("--beta", type=float, default=0.1)
    parser.add_argument("--rpo-alpha", type=float, default=0.2)
    parser.add_argument("--lr", type=float, default=1.5e-5)
    parser.add_argument("--epochs", type=float, default=1.0)
    parser.add_argument("--grad-accum", type=int, default=8)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    os.environ["PYTORCH_CUDA_ALLOC_CONF"] = "expandable_segments:True"
    os.environ["UNSLOTH_SKIP_TORCHVISION_CHECK"] = "1"
    random.seed(args.seed)
    torch.manual_seed(args.seed)

    import bitsandbytes as bnb
    from unsloth import FastLanguageModel

    assert (args.base_adapter_dir / "adapter_model.safetensors").is_file(), (
        f"Missing LoRA v3.3 adapter at {args.base_adapter_dir}"
    )
    train_rows = [
        json.loads(line)
        for line in (args.pairs_dir / "dpo_train_pairs.jsonl")
        .read_text(encoding="utf-8")
        .split("\n")
        if line.strip()
    ]
    eval_path = args.pairs_dir / "dpo_eval_pairs.jsonl"
    eval_rows = (
        [
            json.loads(line)
            for line in eval_path.read_text(encoding="utf-8").split("\n")
            if line.strip()
        ]
        if eval_path.is_file()
        else []
    )

    model, tokenizer = FastLanguageModel.from_pretrained(
        model_name=str(args.base_adapter_dir),
        max_seq_length=args.max_seq_length,
        dtype=None,
        load_in_4bit=True,
    )
    text_tok = getattr(tokenizer, "tokenizer", tokenizer)
    device = next(model.parameters()).device

    train_items = _tokenize_pairs(train_rows, text_tok, args.max_seq_length)
    eval_items = _tokenize_pairs(eval_rows, text_tok, args.max_seq_length)
    assert len(train_items) >= 50, f"Too few DPO train items: {len(train_items)}"

    # 1. Precompute exact SFT reference log-probs (cached per adapter SHA-256 prefix)
    h = hashlib.sha256()
    with (args.base_adapter_dir / "adapter_model.safetensors").open("rb") as fh:
        for chunk in iter(lambda: fh.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    ref_cache_dir = args.pairs_dir / f"_ref_cache_{h.hexdigest()[:12]}"
    train_refs = _precompute_ref(
        model, train_items, args.max_seq_length, device, ref_cache_dir / "train_refs.json", "TRAIN"
    )
    eval_refs = (
        _precompute_ref(
            model, eval_items, args.max_seq_length, device, ref_cache_dir / "eval_refs.json", "EVAL"
        )
        if eval_items
        else []
    )
    torch.cuda.empty_cache()

    # 2. Enable Unsloth's smart gradient checkpointing & LoRA-only training
    FastLanguageModel.for_training(model, use_gradient_checkpointing="unsloth")
    trainable_params = []
    for name, param in model.named_parameters():
        if "lora_" in name:
            param.requires_grad = True
            trainable_params.append(param)
        else:
            param.requires_grad = False
    n_train = sum(p.numel() for p in trainable_params)
    assert n_train > 0, "No trainable LoRA params!"

    optimizer = bnb.optim.AdamW8bit(trainable_params, lr=args.lr, weight_decay=0.05)
    total_examples = int(len(train_items) * args.epochs)
    total_steps = max(1, math.ceil(total_examples / args.grad_accum))
    warmup_steps = max(4, int(0.10 * total_steps))
    eval_every = max(15, total_steps // 4)

    def _lr_for_step(step: int) -> float:
        if step < warmup_steps:
            return args.lr * float(step + 1) / float(warmup_steps)
        prog = min(1.0, float(step - warmup_steps) / float(max(1, total_steps - warmup_steps)))
        return args.lr * 0.5 * (1.0 + math.cos(math.pi * prog))

    print(
        f"DPO_TRAINING_START: completion_only=True | trainable={n_train:,} | "
        f"pairs={len(train_items)} eval={len(eval_items)} | total_steps={total_steps} "
        f"eval_every={eval_every} beta={args.beta} rpo_alpha={args.rpo_alpha} lr={args.lr}",
        flush=True,
    )

    # Baseline eval at step 0
    best_eval_loss = float("inf")
    best_step = 0
    best_dir = args.output_adapter_dir / "_best_ckpt"
    if eval_items:
        ev0 = _evaluate(
            model, eval_items, eval_refs, args.max_seq_length, device, args.beta, args.rpo_alpha
        )
        best_eval_loss = ev0["eval_loss"]
        print(f"  [STEP 0/{total_steps}] {ev0}", flush=True)
        best_dir.mkdir(parents=True, exist_ok=True)
        model.save_pretrained(str(best_dir))

    indices = list(range(len(train_items)))
    random.Random(args.seed).shuffle(indices)
    indices = indices[:total_examples]

    model.train()
    optimizer.zero_grad(set_to_none=True)
    step = 0
    acc_loss = 0.0
    acc_margin = 0.0
    acc_hit = 0.0
    micro = 0
    t_train = time.time()

    for pos, idx in enumerate(indices, 1):
        it = train_items[idx]
        rc, rr = train_refs[idx]
        # Exact decoupled backward: only ONE sequence autograd graph in VRAM at any instant!
        # Step A: get scalar log-probs with no_grad for exact sigmoid weight s = sigmoid(-margin)
        with torch.no_grad():
            pc0, clen = _completion_logp(
                model, it["prompt_ids"], it["chosen_ids"], args.max_seq_length, device
            )
            pr0, _ = _completion_logp(
                model, it["prompt_ids"], it["rejected_ids"], args.max_seq_length, device
            )
            loss_val, margin_val, hit_val = dpo_rpo_loss(
                pc0, pr0, rc, rr, clen, beta=args.beta, rpo_alpha=args.rpo_alpha
            )
            s_val = float(torch.sigmoid(torch.tensor(-margin_val)).item())

        w_chosen = (-(args.beta * s_val) - (args.rpo_alpha / max(1, clen))) / args.grad_accum
        w_rejected = (args.beta * s_val) / args.grad_accum

        # Step B: backward chosen alone -> frees activation graph before rejected!
        pc, _ = _completion_logp(
            model, it["prompt_ids"], it["chosen_ids"], args.max_seq_length, device
        )
        (pc * w_chosen).backward()
        del pc

        # Step C: backward rejected alone -> frees activation graph!
        pr, _ = _completion_logp(
            model, it["prompt_ids"], it["rejected_ids"], args.max_seq_length, device
        )
        (pr * w_rejected).backward()
        del pr

        acc_loss += float(loss_val.item())
        acc_margin += margin_val
        acc_hit += hit_val
        micro += 1

        if micro == args.grad_accum or pos == len(indices):
            lr_now = _lr_for_step(step)
            for pg in optimizer.param_groups:
                pg["lr"] = lr_now
            torch.nn.utils.clip_grad_norm_(trainable_params, 1.0)
            optimizer.step()
            optimizer.zero_grad(set_to_none=True)
            step += 1
            if step % 5 == 0 or step == total_steps:
                dt = time.time() - t_train
                vram_gb = torch.cuda.max_memory_allocated(0) / (1024**3)
                print(
                    f"  [STEP {step}/{total_steps}] loss={acc_loss / micro:.4f} "
                    f"margin={acc_margin / micro:.4f} acc={acc_hit / micro:.3f} "
                    f"lr={lr_now:.2e} max_vram={vram_gb:.1f}GB elapsed={dt:.0f}s",
                    flush=True,
                )
            acc_loss = acc_margin = acc_hit = 0.0
            micro = 0

            if eval_items and (step % eval_every == 0 or step == total_steps):
                ev = _evaluate(
                    model,
                    eval_items,
                    eval_refs,
                    args.max_seq_length,
                    device,
                    args.beta,
                    args.rpo_alpha,
                )
                print(f"  [EVAL step={step}] {ev}", flush=True)
                if ev["eval_loss"] < best_eval_loss:
                    best_eval_loss = ev["eval_loss"]
                    best_step = step
                    best_dir.mkdir(parents=True, exist_ok=True)
                    model.save_pretrained(str(best_dir))
                    print(
                        f"  [NEW BEST] step={best_step} eval_loss={best_eval_loss:.4f}",
                        flush=True,
                    )

    args.output_adapter_dir.mkdir(parents=True, exist_ok=True)
    if eval_items and (best_dir / "adapter_model.safetensors").is_file():
        import shutil

        for fn in ("adapter_model.safetensors", "adapter_config.json"):
            src = best_dir / fn
            if src.is_file():
                shutil.copy2(src, args.output_adapter_dir / fn)
        tokenizer.save_pretrained(str(args.output_adapter_dir))
        print(
            f"DPO_TRAINING_DONE: best_step={best_step} best_eval_loss={best_eval_loss:.4f} "
            f"(copied from {best_dir})",
            flush=True,
        )
    else:
        model.save_pretrained(str(args.output_adapter_dir))
        tokenizer.save_pretrained(str(args.output_adapter_dir))
        print(f"DPO_TRAINING_DONE: saved final step={step}", flush=True)

    assert (args.output_adapter_dir / "adapter_model.safetensors").is_file(), (
        "Expected adapter_model.safetensors at output_adapter_dir!"
    )
    print(f"DPO_ADAPTER_SAVED: {args.output_adapter_dir}", flush=True)
    del optimizer, model
    gc.collect()
    torch.cuda.empty_cache()


if __name__ == "__main__":
    main()
