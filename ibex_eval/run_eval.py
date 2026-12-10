"""Run a VLM on EVA-Bench items with vLLM and write one prediction per item.

Resumable: items already in --out are skipped, results are appended after every batch.

    python run_eval.py --data-dir data/v3 --model Qwen/Qwen3-VL-32B-Instruct --out outputs/qwen3vl32b.jsonl
    python run_eval.py --data-dir data/v3 --out outputs/dry.jsonl --dry-run --limit 4   # no model, checks inputs
"""
import argparse
import base64
import json
import re
import time
from pathlib import Path


def load_items(data_dir, conditions):
    items = []
    with open(data_dir / "items.jsonl", encoding="utf-8") as f:
        for line in f:
            it = json.loads(line)
            if it["condition"] in conditions:
                items.append(it)
    items.sort(key=lambda it: (it["condition"], it["item_id"]))
    return items


def load_done(out):
    done = set()
    if out.exists():
        with open(out, encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    done.add(json.loads(line)["item_id"])
    return done


def image_data_uri(path):
    mime = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
    return f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode()


def build_messages(it, data_dir):
    if it["condition"] == "image":
        content = [
            {"type": "image_url", "image_url": {"url": image_data_uri(data_dir / it["image"])}},
            {"type": "text", "text": it["prompt"]},
        ]
    else:
        content = it["prompt"]
    return [{"role": "user", "content": content}]


def parse_letter(text, letters):
    """The chosen option letter, or None. Prefers the JSON field the prompt asks for."""
    m = re.search(r'"action_id"\s*:\s*"\s*([A-Za-z])\b', text)
    if m and m.group(1).upper() in letters:
        return m.group(1).upper()
    m = re.search(r"action_id\W{0,6}([A-Za-z])\b", text)
    if m and m.group(1).upper() in letters:
        return m.group(1).upper()
    found = {x for x in re.findall(r"\b([A-D])\b", text) if x in letters}
    return found.pop() if len(found) == 1 else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", type=Path, default=Path("data/v3"))
    ap.add_argument("--model", default="Qwen/Qwen3-VL-32B-Instruct")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--conditions", nargs="+", default=["image", "text"], choices=["image", "text"])
    ap.add_argument("--limit", type=int, default=0, help="only the first N items per condition (smoke test)")
    ap.add_argument("--batch-size", type=int, default=16)
    ap.add_argument("--max-tokens", type=int, default=256)
    ap.add_argument("--max-model-len", type=int, default=8192)
    ap.add_argument("--tp", type=int, default=1, help="tensor parallel size (number of GPUs)")
    ap.add_argument("--gpu-mem", type=float, default=0.90, help="vLLM gpu_memory_utilization")
    ap.add_argument("--dry-run", action="store_true", help="build inputs only, no model")
    ap.add_argument("--hf-overrides", type=json.loads, default=None,
                    help='JSON passed to vLLM as hf_overrides, e.g. \'{"text_config": {"num_hidden_layers": 30}}\'')
    ap.add_argument("--chat-template-kwargs", type=json.loads, default=None,
                    help='JSON passed to the chat template, e.g. \'{"enable_thinking": false}\'')
    ap.add_argument("--trust-remote-code", action="store_true", help="vLLM trust_remote_code (e.g. InternVL)")
    args = ap.parse_args()

    items = load_items(args.data_dir, set(args.conditions))
    if args.limit:
        kept, per = [], {}
        for it in items:
            if per.get(it["condition"], 0) < args.limit:
                kept.append(it)
                per[it["condition"]] = per.get(it["condition"], 0) + 1
        items = kept
    done = load_done(args.out)
    todo = [it for it in items if it["item_id"] not in done]
    print(f"[eval] {len(items)} items, {len(done)} already done, {len(todo)} to run", flush=True)
    if not todo:
        return
    args.out.parent.mkdir(parents=True, exist_ok=True)

    llm = sampling = None
    if not args.dry_run:
        from vllm import LLM, SamplingParams
        extra = {"hf_overrides": args.hf_overrides} if args.hf_overrides else {}
        if args.trust_remote_code:
            extra["trust_remote_code"] = True
        llm = LLM(model=args.model, tensor_parallel_size=args.tp, max_model_len=args.max_model_len,
                  gpu_memory_utilization=args.gpu_mem, limit_mm_per_prompt={"image": 1}, seed=0, **extra)
        sampling = SamplingParams(temperature=0.0, max_tokens=args.max_tokens)

    t0 = time.time()
    for i in range(0, len(todo), args.batch_size):
        batch = todo[i:i + args.batch_size]
        convs = [build_messages(it, args.data_dir) for it in batch]
        if args.dry_run:
            texts = ['{"action_id": "A", "reason": "dry run"}'] * len(batch)
        else:
            chat_extra = {"chat_template_kwargs": args.chat_template_kwargs} if args.chat_template_kwargs else {}
            texts = [o.outputs[0].text for o in llm.chat(convs, sampling, use_tqdm=False, **chat_extra)]
        with open(args.out, "a", encoding="utf-8") as f:
            for it, text in zip(batch, texts):
                letters = {o["id"] for o in it["options"]}
                letter = parse_letter(text, letters)
                f.write(json.dumps({
                    "item_id": it["item_id"], "condition": it["condition"], "model": args.model,
                    "letter": letter, "valid": letter is not None, "raw": text,
                }, ensure_ascii=False) + "\n")
        n = min(i + args.batch_size, len(todo))
        print(f"[eval] {n}/{len(todo)} done, {time.time() - t0:.0f}s", flush=True)


if __name__ == "__main__":
    main()
