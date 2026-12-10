"""Run EVA-Bench items through a hosted model API and write predictions in the format of run_eval.py.

Prompts, images and answer parsing are those of ibex_eval/run_eval.py (imported, not copied), so the
predictions file works with metrics.py unchanged. Keys are read from ~/.env (api/providers.py) and are
never printed or written. Resumable: items already in the output file are skipped.

    python api/run_eval_api.py MODEL sync --limit 10      # smoke test: first 10 image + 10 text items
    python api/run_eval_api.py MODEL sync                 # everything not done yet, concurrent requests
    python api/run_eval_api.py MODEL batch-submit         # Batch API: upload + create batches for the rest
    python api/run_eval_api.py MODEL batch-collect        # poll; write finished batches into the output
MODEL is a key of MODELS below. Batch state (batch/file ids) is kept in api/state/MODEL.json.

Differences from the local vLLM runs (all reasoning models): the output budget is MAX_TOKENS instead of
256 because reasoning tokens count against it, and no temperature is sent (reasoning endpoints use their
own sampling; OpenAI rejects temperature when reasoning is on).
"""
import argparse
import concurrent.futures as cf
import json
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ibex_eval"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from run_eval import build_messages, load_done, load_items, parse_letter  # noqa: E402
from providers import client  # noqa: E402

MAX_TOKENS = 16384
MODELS = {
    # key: provider, API model name, reasoning_effort, name of the token-limit field, batch endpoint
    "gpt-6.1-terra": dict(provider="openai", model="gpt-6.1-terra", effort="medium",
                          limit_field="max_completion_tokens", batch_url="/v1/chat/completions"),
    "gpt-6.2-astra": dict(provider="openai", model="gpt-6.2-astra", effort="medium",
                          limit_field="max_completion_tokens", batch_url="/v1/chat/completions"),
    "glm-5.3-flash": dict(provider="glm", model="glm-5.3-flash", effort="high",  # API rejects "medium"
                          # Batch API exists (/v4/chat/completions) but returns 401 for this account
                          # until real-name verification is done on the platform (2026-11-28): use sync.
                          limit_field="max_tokens", batch_url=None),
    # deepseek-flash is served by DeepSeek-V4.1-Flash-1017 (API docs, 2026-10-17). Its docs map
    # "medium" to "high", so "high" is sent explicitly. No Batch API.
    "deepseek-v4.1-flash": dict(provider="deepseek", model="deepseek-flash", effort="high",
                                limit_field="max_tokens", batch_url=None),
}
DATA = ROOT / "ibex_eval/data/v3"
OUT_DIR = ROOT / "ibex_eval/outputs"
STATE_DIR = Path(__file__).resolve().parent / "state"
BATCH_DIR = Path(__file__).resolve().parent / "batch_files"
CHUNK_BYTES = 90 * 1024 * 1024  # OpenAI allows 200 MB per batch input file; stay well below


def body(cfg, it):
    return {"model": cfg["model"], "messages": build_messages(it, DATA),
            "reasoning_effort": cfg["effort"], cfg["limit_field"]: MAX_TOKENS}


def record(key, cfg, it, resp, mode):
    """One output line; resp is a chat.completion as a dict."""
    choice = resp["choices"][0]
    msg = choice.get("message") or {}
    text = msg.get("content") or ""
    usage = resp.get("usage") or {}
    details = usage.get("completion_tokens_details") or {}
    letter = parse_letter(text, {o["id"] for o in it["options"]})
    return {"item_id": it["item_id"], "condition": it["condition"], "model": key, "letter": letter,
            "valid": letter is not None, "raw": text,
            "api_model": resp.get("model"), "reasoning_effort": cfg["effort"], "mode": mode,
            "finish_reason": choice.get("finish_reason"),
            "prompt_tokens": usage.get("prompt_tokens"), "completion_tokens": usage.get("completion_tokens"),
            "reasoning_tokens": details.get("reasoning_tokens"),
            "reasoning": msg.get("reasoning_content")}


def select(args):
    items = load_items(DATA, {"image", "text"})
    if args.limit:
        kept, per = [], {}
        for it in items:
            if per.get(it["condition"], 0) < args.limit:
                kept.append(it)
                per[it["condition"]] = per.get(it["condition"], 0) + 1
        items = kept
    return items


def run_sync(key, cfg, items, out, workers):
    done = load_done(out)
    todo = [it for it in items if it["item_id"] not in done]
    print(f"[api] {key}: {len(items)} items, {len(done)} already done, {len(todo)} to run (sync)", flush=True)
    api = client(cfg["provider"], timeout=900, max_retries=6)
    lock, t0, n = threading.Lock(), time.time(), 0

    def one(it):
        resp = api.chat.completions.create(**body(cfg, it)).model_dump()
        return record(key, cfg, it, resp, "sync")

    failed = []
    with cf.ThreadPoolExecutor(workers) as ex:
        futs = {ex.submit(one, it): it for it in todo}
        for f in cf.as_completed(futs):
            it = futs[f]
            try:
                rec = f.result()
            except Exception as e:  # leave the item undone so a rerun retries it
                failed.append(it["item_id"])
                print(f"[api] FAILED {it['item_id']}: {type(e).__name__}: {str(e)[:200]}", flush=True)
                continue
            with lock:
                with open(out, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                n += 1
                if n % 20 == 0 or n == len(todo):
                    print(f"[api] {n}/{len(todo)} done, {time.time() - t0:.0f}s", flush=True)
    print(f"[api] finished: {n} written, {len(failed)} failed {failed[:10]}", flush=True)


def load_state(key):
    p = STATE_DIR / f"{key}.json"
    return json.loads(p.read_text()) if p.exists() else {"batches": []}


def save_state(key, st):
    STATE_DIR.mkdir(exist_ok=True)
    (STATE_DIR / f"{key}.json").write_text(json.dumps(st, indent=1))


def batch_submit(key, cfg, items, out):
    st = load_state(key)
    pending = {i for b in st["batches"] if not b.get("collected") for i in b["item_ids"]}
    done = load_done(out)
    todo = [it for it in items if it["item_id"] not in done and it["item_id"] not in pending]
    print(f"[batch] {key}: {len(done)} done, {len(pending)} in open batches, {len(todo)} to submit", flush=True)
    if not todo:
        return
    BATCH_DIR.mkdir(exist_ok=True)
    chunks, cur, size = [], [], 0
    for it in todo:
        line = json.dumps({"custom_id": it["item_id"], "method": "POST", "url": cfg["batch_url"],
                           "body": body(cfg, it)}, ensure_ascii=False) + "\n"
        if cur and size + len(line.encode()) > CHUNK_BYTES:
            chunks.append(cur)
            cur, size = [], 0
        cur.append((it["item_id"], line))
        size += len(line.encode())
    chunks.append(cur)
    api = client(cfg["provider"], timeout=1800, max_retries=3)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for k, chunk in enumerate(chunks):
        path = BATCH_DIR / f"{key}-{stamp}-{k:02d}.jsonl"
        path.write_text("".join(line for _, line in chunk), encoding="utf-8")
        with open(path, "rb") as fh:
            f = api.files.create(file=fh, purpose="batch")
        b = api.batches.create(input_file_id=f.id, endpoint=cfg["batch_url"], completion_window="24h")
        st = load_state(key)  # re-read: a batch-collect run meanwhile may have marked batches collected
        st["batches"].append({"batch_id": b.id, "input_file_id": f.id, "local_file": path.name,
                              "item_ids": [i for i, _ in chunk], "submitted": stamp, "collected": False})
        save_state(key, st)  # after every batch, so a crash never loses a submitted batch id
        print(f"[batch] submitted {b.id}: {len(chunk)} requests, {path.stat().st_size / 1e6:.0f} MB", flush=True)


def batch_collect(key, cfg, items, out):
    st = load_state(key)
    by_id = {it["item_id"]: it for it in items}
    api = client(cfg["provider"], timeout=1800, max_retries=3)
    for b in st["batches"]:
        if b.get("collected"):
            continue
        info = api.batches.retrieve(b["batch_id"])
        counts = getattr(info, "request_counts", None)
        print(f"[batch] {b['batch_id']}: {info.status} {counts}", flush=True)
        if info.status in ("failed", "expired", "cancelled"):
            print(f"[batch]   errors: {getattr(info, 'errors', None)}", flush=True)
        if info.status not in ("completed", "expired", "cancelled") or not (
                info.output_file_id or info.error_file_id):
            continue
        done = load_done(out)
        written, errors = 0, []
        if info.output_file_id:
            for line in api.files.content(info.output_file_id).text.splitlines():
                if not line.strip():
                    continue
                r = json.loads(line)
                resp = (r.get("response") or {})
                iid = r["custom_id"]
                if resp.get("status_code") == 200 and iid not in done and iid in by_id:
                    with open(out, "a", encoding="utf-8") as fh:
                        fh.write(json.dumps(record(key, cfg, by_id[iid], resp["body"], "batch"),
                                            ensure_ascii=False) + "\n")
                    written += 1
                elif resp.get("status_code") != 200:
                    errors.append((iid, str(r.get("error") or resp)[:200]))
        if info.error_file_id:
            for line in api.files.content(info.error_file_id).text.splitlines():
                if line.strip():
                    r = json.loads(line)
                    errors.append((r.get("custom_id"), str(r.get("error") or r.get("response"))[:200]))
        b["collected"], b["written"], b["errors"] = True, written, errors
        save_state(key, st)
        print(f"[batch]   wrote {written}; {len(errors)} errors (left undone; rerun sync or submit)", flush=True)
        for e in errors[:5]:
            print(f"[batch]     {e}", flush=True)
    left = [b["batch_id"] for b in st["batches"] if not b.get("collected")]
    print(f"[batch] open batches: {len(left)}", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("model", choices=sorted(MODELS))
    ap.add_argument("action", choices=["sync", "batch-submit", "batch-collect"])
    ap.add_argument("--limit", type=int, default=0, help="only the first N items per condition")
    ap.add_argument("--workers", type=int, default=8, help="concurrent requests in sync mode")
    args = ap.parse_args()
    cfg = MODELS[args.model]
    out = OUT_DIR / f"{args.model}.jsonl"
    items = select(args)
    if args.action == "sync":
        run_sync(args.model, cfg, items, out, args.workers)
    elif cfg["batch_url"] is None:
        sys.exit(f"{args.model}: no Batch API; use sync")
    elif args.action == "batch-submit":
        batch_submit(args.model, cfg, items, out)
    else:
        batch_collect(args.model, cfg, items, out)


if __name__ == "__main__":
    main()
