"""Command line entry point (run from data_pipeline/; the run is runs/<run_name>/ from the config).

  python -m evapipe text     [--categories ...] [--per-category N]  plan + blueprint + text gates (no images)
  python -m evapipe review   --text [--import --file F]             text review page / import its decisions
  python -m evapipe images   [--designs ID ...]                     5S prompt -> GPT Image -> checks -> scene text
  python -m evapipe review   [--pending] [--import [--file F]]      image review page / import its decisions
  python -m evapipe curate   --file configs/curation/vN.yaml        apply review outcomes (drop / relabel / redo ...)
  python -m evapipe dataset  --name v2                              datasets/v2/: renumbered, reviewed dataset
  python -m evapipe status                                          counts per category and status, API calls used
"""
import argparse
import sys
import threading
from collections import Counter

from .client import Client
from .common import Run, load_config, load_env, read_jsonl, selected_categories
from .history import History
from .schema import PAIRED
from .stages.curate import apply_curation
from .stages.dataset import build_dataset
from .stages.images import run_images
from .stages.review import import_review, import_text_review, write_review, write_text_review
from .stages.text import run_text

_print_lock = threading.Lock()


def log(msg):
    with _print_lock:
        print(msg, flush=True)


def status(cfg, run):
    designs = run.load_designs()
    by = Counter((d["primary_category"], d["status"]) for d in designs)
    cats = sorted({c for c, _ in by})
    sts = sorted({s for _, s in by})
    print(f"run {cfg['run_name']}: {len(designs)} designs")
    print("category".ljust(30) + "".join(s[:14].rjust(15) for s in sts))
    for c in cats:
        print(c.ljust(30) + "".join(str(by.get((c, s), "")).rjust(15) for s in sts))
    pairs = Counter(d.get("pairing_status") for d in designs if d.get("pairing") in PAIRED)
    print(f"pairs: {dict(pairs)}")
    led = read_jsonl(run.ledger)
    calls = Counter((r["kind"], r["task"], r["ok"]) for r in led)
    print("API calls:", {f"{k}/{t}{'' if ok else ' (failed)'}": n for (k, t, ok), n in sorted(calls.items())})
    toks = sum((r.get("usage") or {}).get("total_tokens", 0) or 0 for r in led)
    print(f"text tokens: {toks}; image calls: {sum(1 for r in led if r['kind'] == 'image')}"
          f" / cap {cfg['budget']['max_image_calls']}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="evapipe")
    ap.add_argument("command", choices=["text", "images", "review", "curate", "dataset", "status"])
    ap.add_argument("--config", default="configs/config.yaml")
    ap.add_argument("--run-name", help="override run_name from the config")
    ap.add_argument("--categories", nargs="*", help="leaf category ids (default: config)")
    ap.add_argument("--per-category", type=int, help="override designs_per_category")
    ap.add_argument("--max-attempts", type=int, help="override max_design_attempts_per_category (counts all drafts of a leaf, incl. rejected)")
    ap.add_argument("--history-dir", help="override history_dir (e.g. to keep a trial run out of the shared history)")
    ap.add_argument("--designs", nargs="*", help="images: only these design ids")
    ap.add_argument("--import", dest="do_import", action="store_true", help="review: import decisions.csv")
    ap.add_argument("--file", help="review --import: decisions file (default runs/<run>/review/decisions.csv); "
                                   "curate: curation file")
    ap.add_argument("--pending", action="store_true", help="review: page with only instances still to review")
    ap.add_argument("--text", action="store_true", help="review: text-only review of designs not rendered yet (review/text.html)")
    ap.add_argument("--name", help="dataset: version name (output datasets/<name>/)")
    a = ap.parse_args(argv)

    load_env()
    cfg = load_config(a.config)
    if a.run_name:
        cfg["run_name"] = a.run_name
    if a.history_dir:
        cfg["history_dir"] = a.history_dir
    if a.categories:
        cfg["categories"] = a.categories
    if a.per_category:
        cfg["designs_per_category"] = a.per_category
    if a.max_attempts:
        cfg["max_design_attempts_per_category"] = a.max_attempts
    run = Run(cfg)

    if a.command == "status":
        return status(cfg, run)
    if a.command == "dataset":
        if not a.name:
            ap.error("dataset needs --name")
        return build_dataset(cfg, run, a.name, log)
    client = Client(cfg, run)
    history = History(run, client)
    if a.command == "review":
        if a.text:
            if a.do_import:
                if not a.file:
                    ap.error("review --text --import needs --file")
                return import_text_review(run, history, log, a.file)
            return write_text_review(run, log)
        return import_review(run, history, log, a.file) if a.do_import else write_review(run, log, pending=a.pending)
    if a.command == "curate":
        if not a.file:
            ap.error("curate needs --file")
        apply_curation(cfg, run, client, history, a.file, log)
        return status(cfg, run)
    if a.command == "text":
        run_text(cfg, run, client, history, selected_categories(cfg), log)
    elif a.command == "images":
        run_images(cfg, run, client, log, design_ids=a.designs)
    status(cfg, run)


if __name__ == "__main__":
    sys.exit(main())
