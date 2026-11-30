"""Measure near-capacity local Ollama runs with concurrency one and JSONL output."""

import argparse
import csv
import ctypes
import json
import subprocess
from pathlib import Path
from threading import Event, Thread
from time import monotonic
from urllib.parse import urlsplit

import httpx


def memory_status():
    values = (ctypes.c_ulonglong * 8)()
    values[0] = ctypes.sizeof(values)
    if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(values)):
        return {"ram_total_bytes": values[1], "ram_available_bytes": values[2]}
    return {}


def gpu_sample():
    result = subprocess.run(
        [
            "nvidia-smi",
            "--query-gpu=memory.used,memory.free,utilization.gpu",
            "--format=csv,noheader,nounits",
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=5,
    )
    used, free, utilization = map(int, result.stdout.splitlines()[0].split(","))
    return {"vram_used_mib": used, "vram_free_mib": free, "gpu_pct": utilization, **memory_status()}


def performance(count, duration):
    return round(count * 1e9 / duration, 2) if count is not None and duration else None


def shared_memory_sample():
    result = subprocess.run(
        ["typeperf", r"\GPU Adapter Memory(*)\Shared Usage", "-sc", "1"],
        capture_output=True,
        text=True,
        check=True,
        timeout=12,
    )
    records = list(csv.reader(result.stdout.splitlines()))
    columns = next(row for row in records if row and row[0].startswith("(PDH-CSV"))
    values = next(row for row in records if len(row) == len(columns) and row != columns)
    return {
        key.split("GPU Adapter Memory", 1)[1]: round(float(value))
        for key, value in zip(columns[1:], values[1:], strict=True)
    }


def run_trial(client, model, context, repeat, timeout):
    baseline = gpu_sample()
    samples = []
    shared_samples = []
    done = Event()

    def sample():
        while not done.is_set():
            try:
                samples.append(gpu_sample())
            except (ValueError, subprocess.SubprocessError):
                pass
            done.wait(0.6)

    sampler = Thread(target=sample, daemon=True)
    sampler.start()

    def sample_shared():
        while not done.is_set():
            try:
                shared_samples.append(shared_memory_sample())
            except (ValueError, StopIteration, OSError, subprocess.SubprocessError):
                return
            done.wait(0.8)

    shared_sampler = Thread(target=sample_shared, daemon=True)
    shared_sampler.start()
    start = monotonic()
    # The first user line varies so warmed runs cannot reuse the long token prefix.
    synthetic = f"Measurement {repeat} for context {context}.\n"
    synthetic += "The deposit is due on the first business day. " * int(context * 0.087)
    synthetic += "\nWrite a numbered list of ten brief generic receipt-handling steps."
    try:
        reply = client.post(
            "/api/chat",
            timeout=timeout,
            json={
                "model": model,
                "stream": False,
                "think": False,
                "keep_alive": "10m",
                "messages": [{"role": "user", "content": synthetic}],
                "options": {
                    "num_ctx": context,
                    "num_predict": 256,
                    "temperature": 0,
                    "seed": 42,
                    "num_thread": 4,
                },
            },
        )
        elapsed = monotonic() - start
        data = reply.json()
        row = {
            key: data.get(key)
            for key in (
                "done",
                "done_reason",
                "prompt_eval_count",
                "prompt_eval_cached_count",
                "eval_count",
                "prompt_eval_duration",
                "eval_duration",
                "load_duration",
                "total_duration",
            )
        }
        row.update(http_status=reply.status_code, elapsed_s=round(elapsed, 3))
        if reply.is_error:
            row["error"] = data.get("error")
        row["prompt_tokens_per_s"] = performance(
            row["prompt_eval_count"], row["prompt_eval_duration"]
        )
        row["generation_tokens_per_s"] = performance(row["eval_count"], row["eval_duration"])
    except (httpx.HTTPError, ValueError) as error:
        row = {"error": type(error).__name__, "elapsed_s": round(monotonic() - start, 3)}
    finally:
        done.set()
        sampler.join(timeout=6)
        shared_sampler.join(timeout=13)
    active = client.get("/api/ps").raise_for_status().json()["models"]
    peak = max(samples, key=lambda item: item["vram_used_mib"], default=baseline)
    return {
        "context_requested": context,
        "trial": repeat,
        "baseline": baseline,
        "peak": peak,
        "min_ram_available_bytes": min(
            (item.get("ram_available_bytes", 0) for item in samples),
            default=baseline.get("ram_available_bytes"),
        ),
        "gpu_samples": len(samples),
        "active_models": active,
        **row,
        "peak_adapter_shared_bytes": {
            key: max(value.get(key, 0) for value in shared_samples) for key in shared_samples[0]
        }
        if shared_samples
        else None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:11434")
    parser.add_argument("--model", default="qwen3.5:4b-q4_K_M")
    parser.add_argument("--contexts", nargs="+", type=int, default=[16384, 32768, 65536])
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument("--timeout", type=float, default=240)
    parser.add_argument("--cache-label", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    url = urlsplit(args.url)
    if (
        url.scheme != "http"
        or url.hostname != "127.0.0.1"
        or url.username
        or url.path not in ("", "/")
    ):
        parser.error("Supply a loopback Ollama HTTP origin")
    if args.repeats < 1 or any(n not in (16384, 32768, 65536) for n in args.contexts):
        parser.error("Supply positive repeats and supported benchmark context profiles")

    with (
        httpx.Client(base_url=args.url, timeout=15, trust_env=False) as client,
        args.output.open("x", encoding="utf-8") as out,
    ):
        version = client.get("/api/version").raise_for_status().json()["version"]
        tags = client.get("/api/tags").raise_for_status().json()["models"]
        model = next(row for row in tags if row["name"] == args.model)
        if model.get("remote_host") or model.get("remote_model"):
            raise ValueError("Select an installed local model")
        for context in args.contexts:
            for repeat in range(1, args.repeats + 1):
                row = run_trial(client, args.model, context, repeat, args.timeout)
                row.update(
                    model=args.model,
                    digest=model["digest"],
                    ollama_version=version,
                    cache_label=args.cache_label,
                )
                line = json.dumps(row)
                out.write(line + "\n")
                out.flush()
                print(line, flush=True)
                if row.get("error"):
                    break


if __name__ == "__main__":
    main()
