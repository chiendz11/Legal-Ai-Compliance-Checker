"""Train DPO v3.4 directly on top of LoRA v3.3 using Unsloth + TRL DPOTrainer.

Uses `precompute_ref_log_probs=True` so the reference policy is EXACTLY LoRA v3.3 with
zero extra reference-model VRAM on A100-40GB, plus `rpo_alpha=0.2` NLL anchor to preserve
100% JSON schema & exact-quote fidelity while sharpening C07 decision boundaries.
"""

from __future__ import annotations

import argparse
import gc
import json
import os
import pathlib

import torch


def main() -> None:
    parser = argparse.ArgumentParser(description="Train DPO v3.4 on top of LoRA v3.3.")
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

    from datasets import Dataset
    from unsloth import FastLanguageModel, PatchDPOTrainer

    PatchDPOTrainer()
    from trl import DPOConfig, DPOTrainer

    assert (args.base_adapter_dir / "adapter_model.safetensors").is_file(), (
        f"Missing LoRA v3.3 adapter at {args.base_adapter_dir}"
    )
    train_path = args.pairs_dir / "dpo_train_pairs.jsonl"
    eval_path = args.pairs_dir / "dpo_eval_pairs.jsonl"
    train_rows = [
        {"prompt": r["prompt"], "chosen": r["chosen"], "rejected": r["rejected"]}
        for line in train_path.read_text(encoding="utf-8").split("\n")
        if line.strip()
        for r in [json.loads(line)]
    ]
    eval_rows = [
        {"prompt": r["prompt"], "chosen": r["chosen"], "rejected": r["rejected"]}
        for line in eval_path.read_text(encoding="utf-8").split("\n")
        if line.strip()
        for r in [json.loads(line)]
    ]
    assert len(train_rows) >= 50, f"Too few DPO train pairs: {len(train_rows)}"
    train_ds = Dataset.from_list(train_rows)
    eval_ds = Dataset.from_list(eval_rows) if eval_rows else None

    # Load LoRA v3.3 as trainable "default" AND frozen reference "ref_v33" (only +245 MB VRAM!)
    # so DPO anchors KL strictly to LoRA v3.3 instead of un-tuned Base Qwen3-14B.
    model, tokenizer = FastLanguageModel.from_pretrained(
        model_name=str(args.base_adapter_dir),
        max_seq_length=args.max_seq_length,
        dtype=None,
        load_in_4bit=True,
    )
    text_tok = getattr(tokenizer, "tokenizer", tokenizer)
    if text_tok.pad_token is None:
        text_tok.pad_token = text_tok.eos_token

    has_ref_adapter = False
    if hasattr(model, "load_adapter"):
        model.load_adapter(str(args.base_adapter_dir), adapter_name="ref_v33")
        model.set_adapter("default")
        has_ref_adapter = True

    # Ensure ONLY "default" LoRA parameters are trainable (freeze ref_v33)
    for name, param in model.named_parameters():
        if "lora_" in name and "ref_v33" not in name:
            param.requires_grad = True
        elif "ref_v33" in name:
            param.requires_grad = False
    if hasattr(model, "enable_input_require_grads"):
        model.enable_input_require_grads()
    trainable = sum(p.numel() for p in model.parameters() if p.requires_grad)
    total = sum(p.numel() for p in model.parameters())
    assert trainable > 0, "No trainable LoRA parameters found!"
    print(
        f"DPO_MODEL_READY: trainable={trainable:,}/{total:,} ({100*trainable/total:.2f}%) | "
        f"ref_adapter={has_ref_adapter} | train_pairs={len(train_rows)} | eval_pairs={len(eval_rows)}",
        flush=True,
    )

    ckpt_dir = args.output_adapter_dir / "_ckpts"
    ckpt_dir.mkdir(parents=True, exist_ok=True)
    use_bf16 = torch.cuda.is_bf16_supported()
    total_steps = max(1, int((len(train_rows) * args.epochs) // args.grad_accum))
    eval_steps = max(15, total_steps // 4)

    cfg_fields = set(DPOConfig.__dataclass_fields__)
    extra: dict = {}
    if has_ref_adapter and "model_adapter_name" in cfg_fields and "ref_adapter_name" in cfg_fields:
        extra["model_adapter_name"] = "default"
        extra["ref_adapter_name"] = "ref_v33"
    if "rpo_alpha" in cfg_fields:
        extra["rpo_alpha"] = args.rpo_alpha
    if "precompute_ref_log_probs" in cfg_fields:
        extra["precompute_ref_log_probs"] = True
    if "precompute_ref_batch_size" in cfg_fields:
        extra["precompute_ref_batch_size"] = 1
    if "max_length" in cfg_fields:
        extra["max_length"] = args.max_seq_length
    if "max_prompt_length" in cfg_fields:
        extra["max_prompt_length"] = args.max_prompt_length
    if "eval_strategy" in cfg_fields:
        extra["eval_strategy"] = "steps" if eval_ds else "no"
    elif "evaluation_strategy" in cfg_fields:
        extra["evaluation_strategy"] = "steps" if eval_ds else "no"

    dpo_args = DPOConfig(
        output_dir=str(ckpt_dir),
        beta=args.beta,
        learning_rate=args.lr,
        weight_decay=0.05,
        lr_scheduler_type="cosine",
        warmup_ratio=0.1,
        num_train_epochs=args.epochs,
        per_device_train_batch_size=1,
        gradient_accumulation_steps=args.grad_accum,
        per_device_eval_batch_size=1,
        eval_accumulation_steps=1,
        logging_steps=5,
        eval_steps=eval_steps if eval_ds else None,
        save_strategy="steps",
        save_steps=eval_steps,
        save_total_limit=3,
        load_best_model_at_end=bool(eval_ds),
        metric_for_best_model="eval_loss" if eval_ds else None,
        greater_is_better=False if eval_ds else None,
        bf16=use_bf16,
        fp16=not use_bf16,
        tf32=use_bf16,
        optim="adamw_8bit",
        gradient_checkpointing=True,
        seed=args.seed,
        report_to="none",
        **extra,
    )

    trainer_kw: dict = {
        "model": model,
        "ref_model": None,
        "args": dpo_args,
        "train_dataset": train_ds,
        "eval_dataset": eval_ds,
    }
    import inspect

    sig = inspect.signature(DPOTrainer.__init__).parameters
    if "processing_class" in sig:
        trainer_kw["processing_class"] = text_tok
    else:
        trainer_kw["tokenizer"] = text_tok

    trainer = DPOTrainer(**trainer_kw)
    print(
        f"DPO_TRAINING_START: total_steps~={total_steps} eval_steps={eval_steps} "
        f"beta={args.beta} rpo_alpha={extra.get('rpo_alpha')} "
        f"precompute_ref={extra.get('precompute_ref_log_probs')}",
        flush=True,
    )
    res = trainer.train()
    print(
        f"DPO_TRAINING_DONE: metrics={res.metrics} | "
        f"best_ckpt={trainer.state.best_model_checkpoint} | "
        f"best_eval_loss={trainer.state.best_metric}",
        flush=True,
    )

    args.output_adapter_dir.mkdir(parents=True, exist_ok=True)
    if has_ref_adapter and hasattr(model, "delete_adapter"):
        model.set_adapter("default")
        model.delete_adapter("ref_v33")
    model.save_pretrained(str(args.output_adapter_dir))
    tokenizer.save_pretrained(str(args.output_adapter_dir))
    assert (args.output_adapter_dir / "adapter_model.safetensors").is_file(), (
        "Expected top-level adapter_model.safetensors after DPO save!"
    )
    print(f"DPO_ADAPTER_SAVED: {args.output_adapter_dir}", flush=True)
    del trainer, model
    gc.collect()
    torch.cuda.empty_cache()


if __name__ == "__main__":
    main()
