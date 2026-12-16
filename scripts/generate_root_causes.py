"""Stage 2b: root cause and fix in plain words, written by a local LLM (MLX, Apple GPU).

Only SWE-bench tasks get it: they are the only bugs with a full fix patch.
Order: test, dev, then train, so the most used part is ready first.
Resumable: ids already in data/root_causes.jsonl are skipped. Each line keeps the
exact model input next to the answer.

Run: uv run --group llm python scripts/generate_root_causes.py [--limit N]
Stop at any time with Ctrl+C or kill; the next run continues.
"""

import argparse
import json
import time
from datetime import UTC, datetime
from pathlib import Path

import mlx.core as mx
from datasets import load_dataset
from mlx_lm import batch_generate, load

from incident_rag.root_cause import SYSTEM, build_input, parse_answer

DEFAULT_MODEL = "mlx-community/Qwen3-4B-Instruct-2507-4bit"
# MLX keeps freed GPU buffers as wired memory; without a cap it grew to ~12 GB on a
# 16 GB Mac and pushed everything else into swap.
CACHE_LIMIT_BYTES = 1 << 30
OUT = Path("data/root_causes.jsonl")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--splits", default="test,dev,train")
    parser.add_argument("--batch", type=int, default=8)
    parser.add_argument("--max-tokens", type=int, default=160)
    parser.add_argument("--limit", type=int, default=0, help="stop after N new answers")
    args = parser.parse_args()

    done: set[str] = set()
    if OUT.exists():
        done = {json.loads(line)["doc_id"] for line in OUT.open()}

    dataset = load_dataset("princeton-nlp/SWE-bench")
    todo = []
    for split in args.splits.split(","):
        for row in dataset[split]:
            if f"swebench:{row['instance_id']}" not in done:
                todo.append(row)
    if args.limit:
        todo = todo[: args.limit]
    print(f"done={len(done)} todo={len(todo)} model={args.model}", flush=True)

    mx.set_cache_limit(CACHE_LIMIT_BYTES)
    model, tokenizer = load(args.model)
    started = time.monotonic()
    with OUT.open("a") as out:
        for i in range(0, len(todo), args.batch):
            rows = todo[i : i + args.batch]
            inputs = []
            for row in rows:
                title, _, body = (row["problem_statement"] or "").partition("\n")
                inputs.append(build_input(row["repo"], title, body, row["patch"]))
            prompts = [
                tokenizer.apply_chat_template(
                    [{"role": "system", "content": SYSTEM}, {"role": "user", "content": text}],
                    add_generation_prompt=True,
                )
                for text in inputs
            ]
            answers = batch_generate(model, tokenizer, prompts, max_tokens=args.max_tokens).texts
            for row, text, answer in zip(rows, inputs, answers, strict=True):
                parsed = parse_answer(answer)
                record = {
                    "doc_id": f"swebench:{row['instance_id']}",
                    "model": args.model,
                    "generated_at": datetime.now(UTC).isoformat(),
                    "input": text,
                    "answer": answer,
                    "root_cause": parsed[0] if parsed else None,
                    "fix": parsed[1] if parsed else None,
                }
                out.write(json.dumps(record, ensure_ascii=False) + "\n")
            out.flush()
            mx.clear_cache()
            n = i + len(rows)
            rate = (time.monotonic() - started) / n
            eta_h = rate * (len(todo) - n) / 3600
            print(f"{n}/{len(todo)} {rate:.1f}s/doc eta={eta_h:.1f}h", flush=True)


if __name__ == "__main__":
    main()
