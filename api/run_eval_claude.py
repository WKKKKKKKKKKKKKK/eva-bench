"""Run EVA-Bench items through a Claude model (Anthropic Messages API) and write predictions in the
format of run_eval.py / run_eval_api.py.

Same prompts, images and answer parsing as every other model: the messages come from
ibex_eval/run_eval.py's build_messages (converted from the OpenAI image_url form to Anthropic image
blocks, same order: image, then prompt) and answers go through its parse_letter. The key is
CLAUDE_API_KEY from ~/claudeapi/.env (api/providers.py); it is never printed or written.

    python api/run_eval_claude.py MODEL sync --limit 10       # smoke test: first 10 image + 10 text items
    python api/run_eval_claude.py MODEL sync --ids A B ...    # only these items
    python api/run_eval_claude.py MODEL batch-submit          # Message Batches API for everything not done
    python api/run_eval_claude.py MODEL batch-collect         # poll; write ended batches into the output
MODEL is a key of MODELS below. Batch state is kept in api/state/MODEL.json, raw results in api/batch_raw/.

Settings: thinking is always on for Claude Fable 5.2 (adaptive; it cannot be turned off), depth set by
output_config.effort. display "summarized" only makes a summary of the reasoning visible (recorded in
"reasoning"); it does not change what the model does. No temperature (rejected by this model). No
refusal fallbacks: a fallback would answer with a different model; a refused item is recorded with
finish_reason "refusal" and counts as unanswered (wrong), as for every model.
"""
import argparse
import concurrent.futures as cf
import json
import sys
import threading
import time
from pathlib import Path

import anthropic

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "ibex_eval"))
sys.path.insert(0, str(HERE))
from run_eval import build_messages, load_done, parse_letter  # noqa: E402
from providers import read_env  # noqa: E402
from run_eval_api import DATA, MAX_TOKENS, OUT_DIR, load_state, save_state, select  # noqa: E402

MODELS = {
    "claude-fable-5.2": dict(model="claude-fable-5-2", effort="medium"),
}
RAW_DIR = HERE / "batch_raw"
CHUNK_BYTES = 200 * 1000 * 1000  # Message Batches: at most 256 MB per batch request


def client(**kw):
    return anthropic.Anthropic(api_key=read_env()["CLAUDE_API_KEY"], **kw)


def to_anthropic(messages):
    out = []
    for m in messages:
        content = m["content"]
        if isinstance(content, list):
            blocks = []
            for part in content:
                if part["type"] == "image_url":
                    head, data = part["image_url"]["url"].split(",", 1)  # data:<mime>;base64,<data>
                    blocks.append({"type": "image", "source": {
                        "type": "base64", "media_type": head[len("data:"):].split(";")[0], "data": data}})
                else:
                    blocks.append({"type": "text", "text": part["text"]})
            content = blocks
        out.append({"role": m["role"], "content": content})
    return out


def params(cfg, it):
    return {"model": cfg["model"], "max_tokens": MAX_TOKENS,
            "thinking": {"type": "adaptive", "display": "summarized"},
            "output_config": {"effort": cfg["effort"]},
            "messages": to_anthropic(build_messages(it, DATA))}


def record(key, cfg, it, msg, mode):
    """One output line; msg is a Message as a dict."""
    blocks = msg.get("content") or []
    text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
    thinking = "\n".join(b.get("thinking", "") for b in blocks if b.get("type") == "thinking") or None
    usage = msg.get("usage") or {}
    letter = parse_letter(text, {o["id"] for o in it["options"]})
    return {"item_id": it["item_id"], "condition": it["condition"], "model": key, "letter": letter,
            "valid": letter is not None, "raw": text,
            "api_model": msg.get("model"), "reasoning_effort": cfg["effort"], "mode": mode,
            "finish_reason": msg.get("stop_reason"), "stop_details": msg.get("stop_details"),
            "prompt_tokens": usage.get("input_tokens"), "completion_tokens": usage.get("output_tokens"),
            "reasoning_tokens": None,  # not reported separately; output_tokens includes thinking
            "reasoning": thinking}


def run_sync(key, cfg, items, out, workers):
    done = load_done(out)
    todo = [it for it in items if it["item_id"] not in done]
    print(f"[claude] {key}: {len(items)} items, {len(done)} already done, {len(todo)} to run (sync)", flush=True)
    api = client(timeout=900, max_retries=6)
    lock, t0, n, failed = threading.Lock(), time.time(), 0, []

    def one(it):
        return record(key, cfg, it, api.messages.create(**params(cfg, it)).to_dict(), "sync")

    with cf.ThreadPoolExecutor(workers) as ex:
        futs = {ex.submit(one, it): it for it in todo}
        for f in cf.as_completed(futs):
            it = futs[f]
            try:
                rec = f.result()
            except Exception as e:  # left undone so a rerun retries it
                failed.append(it["item_id"])
                print(f"[claude] FAILED {it['item_id']}: {type(e).__name__}: {str(e)[:200]}", flush=True)
                continue
            with lock:
                with open(out, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                n += 1
                if n % 20 == 0 or n == len(todo):
                    print(f"[claude] {n}/{len(todo)} done, {time.time() - t0:.0f}s", flush=True)
    print(f"[claude] finished: {n} written, {len(failed)} failed {failed[:10]}", flush=True)


def batch_submit(key, cfg, items, out):
    st = load_state(key)
    pending = {i for b in st["batches"] if not b.get("collected") for i in b["item_ids"]}
    done = load_done(out)
    todo = [it for it in items if it["item_id"] not in done and it["item_id"] not in pending]
    print(f"[batch] {key}: {len(done)} done, {len(pending)} in open batches, {len(todo)} to submit", flush=True)
    if not todo:
        return
    chunks, cur, size = [], [], 0
    for it in todo:
        req = {"custom_id": it["item_id"], "params": params(cfg, it)}
        n = len(json.dumps(req))
        if cur and size + n > CHUNK_BYTES:
            chunks.append((cur, size))
            cur, size = [], 0
        cur.append(req)
        size += n
    chunks.append((cur, size))
    api = client(timeout=1800, max_retries=3)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for reqs, size in chunks:
        b = api.messages.batches.create(requests=reqs)
        st = load_state(key)  # re-read: a batch-collect run meanwhile may have marked batches collected
        st["batches"].append({"batch_id": b.id, "item_ids": [r["custom_id"] for r in reqs],
                              "submitted": stamp, "collected": False})
        save_state(key, st)  # after every batch, so a crash never loses a submitted batch id
        print(f"[batch] submitted {b.id}: {len(reqs)} requests, {size / 1e6:.0f} MB", flush=True)


def batch_collect(key, cfg, items, out):
    st = load_state(key)
    by_id = {it["item_id"]: it for it in items}
    api = client(timeout=1800, max_retries=3)
    RAW_DIR.mkdir(exist_ok=True)
    for b in st["batches"]:
        if b.get("collected"):
            continue
        info = api.messages.batches.retrieve(b["batch_id"])
        print(f"[batch] {b['batch_id']}: {info.processing_status} {info.request_counts.to_dict()}", flush=True)
        if info.processing_status != "ended":
            continue
        done = load_done(out)
        written, errors = 0, []
        raw = RAW_DIR / f"{key}.{b['batch_id']}.results.jsonl"
        with open(raw, "w", encoding="utf-8") as fraw:
            for r in api.messages.batches.results(b["batch_id"]):
                d = r.to_dict()
                fraw.write(json.dumps(d, ensure_ascii=False) + "\n")
                iid, res = d["custom_id"], d["result"]
                if res["type"] == "succeeded" and iid not in done and iid in by_id:
                    with open(out, "a", encoding="utf-8") as fh:
                        fh.write(json.dumps(record(key, cfg, by_id[iid], res["message"], "batch"),
                                            ensure_ascii=False) + "\n")
                    written += 1
                elif res["type"] != "succeeded":
                    errors.append((iid, res["type"], str(res.get("error"))[:200]))
        b["collected"], b["written"], b["errors"], b["raw"] = True, written, errors, raw.name
        save_state(key, st)
        print(f"[batch]   wrote {written}; {len(errors)} not succeeded (left undone; rerun sync or submit)",
              flush=True)
        for e in errors[:5]:
            print(f"[batch]     {e}", flush=True)
    left = [b["batch_id"] for b in st["batches"] if not b.get("collected")]
    print(f"[batch] open batches: {len(left)}", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("model", choices=sorted(MODELS))
    ap.add_argument("action", choices=["sync", "batch-submit", "batch-collect"])
    ap.add_argument("--limit", type=int, default=0, help="only the first N items per condition")
    ap.add_argument("--ids", nargs="+", help="only these item ids (sync)")
    ap.add_argument("--workers", type=int, default=8, help="concurrent requests in sync mode")
    args = ap.parse_args()
    cfg = MODELS[args.model]
    out = OUT_DIR / f"{args.model}.jsonl"
    items = select(args)
    if args.ids:
        items = [it for it in items if it["item_id"] in set(args.ids)]
    if args.action == "sync":
        run_sync(args.model, cfg, items, out, args.workers)
    elif args.action == "batch-submit":
        batch_submit(args.model, cfg, items, out)
    else:
        batch_collect(args.model, cfg, items, out)


if __name__ == "__main__":
    main()
