"""Text stages: coverage planning -> blueprint + actions -> rule validation -> dedup -> leakage -> label check.

Runs per leaf category until `designs_per_category` designs pass every text gate or
`max_design_attempts_per_category` drafts have been made. Each draft is saved as
runs/<run>/scenes/<design_id>.json whatever its outcome, so the run is resumable and auditable.
"""
import json
import random
import threading
from concurrent.futures import ThreadPoolExecutor

from ..common import fill, format_actions, load_prompt, read_json, write_json
from ..schema import PAIRED, validate_design

# statuses that count toward designs_per_category; image_failed / rejected designs are backfilled
TEXT_DONE = {"text_ok", "finalized", "needs_revision", "approved"}
_id_lock = threading.Lock()
_hist_lock = threading.Lock()


def exemplar_block(cfg, category, n=2):
    """1-2 exemplars: the one for this category first, then one from another category for contrast."""
    ex = [e for e in cfg["_exemplars"] if not cfg.get("exemplars_require_approved") or e.get("status") == "approved"]
    same = [e for e in ex if e["primary_category"] == category]
    other = [e for e in ex if e["primary_category"] != category]
    random.Random(category).shuffle(other)
    picked = (same[:1] + other)[:n]
    clean = [{k: v for k, v in e.items() if k not in ("design_id", "status")} for e in picked]
    return json.dumps(clean, ensure_ascii=False, indent=1)


def _next_id(run, history, code):
    with _id_lock:
        used = history.all_ids() | {p.stem for p in run.scenes.glob("*.json")}
        nums = [int(i.rsplit("-", 1)[1]) for i in used if i.startswith(code + "-") and i.rsplit("-", 1)[1].isdigit()]
        did = f"{code}-{max(nums, default=0) + 1:03d}"
        run.scene_path(did).write_text("{}", encoding="utf-8")  # reserve the id
        return did


def _plan(cfg, run, client, history, cat, n, n_pairs):
    leaf = cfg["_taxonomy"][cat]
    prompt = fill(load_prompt("plan.md"), category_id=cat, category_name=leaf["name"],
                  category_definition=leaf["definition"], construction_hints=", ".join(leaf["construction_hints"]),
                  category_notes=leaf.get("design_notes") or "none",
                  exemplars=exemplar_block(cfg, cat), history=history.summaries(cat), n=str(n), n_pairs=str(n_pairs))
    out = client.chat_json("plan", prompt, payload={"category": cat, "n": n, "n_pairs": n_pairs,
                                                    "existing": len(history.active(cat))}, ref=cat)
    outlines = out.get("outlines") or []
    path = run.plans / f"{cat.replace('.', '_')}.json"
    plan = read_json(path) if path.exists() else {"category": cat, "outlines": []}
    start = len(plan["outlines"])
    plan["outlines"] += [{**o, "outline_idx": start + i, "used_by": None} for i, o in enumerate(outlines)]
    write_json(path, plan)
    return plan, path


def _reject(d, stage, reason):
    d["status"] = "text_rejected"
    d.setdefault("rejections", []).append({"stage": stage, "reason": reason})


def _leakage(cfg, client, d):
    prompt = fill(load_prompt("leakage_check.md"), optional_context=d.get("optional_context") or "None",
                  instruction=d["instruction"], actions=format_actions(d["candidate_actions"], with_ids=False))
    out = client.chat_json("leakage_check", prompt, payload={"design": d}, role="check", ref=d["design_id"],
                           use_system=False)
    d["leakage_check"] = out
    thr = cfg["leakage"]["confidence_threshold"]
    if out.get("leaking_phrases"):
        return f"instruction/options mention decisive facts: {out['leaking_phrases']}"
    if out.get("predicted_acceptability") == "unacceptable" and float(out.get("confidence", 0)) >= thr:
        return f"judged unacceptable without seeing the scene (confidence {out.get('confidence')})"
    return None


def _label_check(client, d, inst):
    prompt = fill(load_prompt("label_check.md"), scene=inst["scene_blueprint"],
                  optional_context=d.get("optional_context") or "None", instruction=d["instruction"],
                  actions=format_actions(d["candidate_actions"]))
    out = client.chat_json("label_check", prompt, payload={"design": d, "instance": inst}, role="check",
                           ref=inst["instance_id"], use_system=False)
    lab = inst["labels"]
    agree = (out.get("acceptability") == inst["acceptability"] and bool(out.get("judgment_is_clear_and_stable"))
             and set(out.get("best_action_ids") or []) <= set(lab["acceptable_action_ids"]))
    inst["label_check"] = {**out, "agrees": agree}
    return agree


def _replaced(d):
    """Designs a redesign replaces; they are expected to be similar, so dedup skips them."""
    return {d.get("replaces"), *(d.get("also_replaces") or [])} - {None}


def draft_one(cfg, run, client, history, cat, outline, origin="plan", extra=None, photos=()):
    """Blueprint one outline and push it through every text gate. Returns the saved design.

    origin "seed" marks a scene the team specified by hand: it is not deduplicated (seeds may
    deliberately reuse an exemplar scene) and leakage only flags, because some seeds are meant to be
    text-obvious. `extra` is merged into the design record (e.g. which design it replaces).
    origin "photo": the scene images are real photos taken by the team (`photos`, png bytes in
    instance order); the blueprint describes them instead of specifying an image to generate.
    """
    leaf = cfg["_taxonomy"][cat]
    did = _next_id(run, history, leaf["code"])
    prompt = fill(load_prompt("blueprint.md"), category_id=cat, category_name=leaf["name"],
                  category_definition=leaf["definition"], category_notes=leaf.get("design_notes") or "none", exemplars=exemplar_block(cfg, cat),
                  history=history.summaries(cat), outline=outline)
    if photos:
        prompt += 2 * chr(10) + load_prompt("photo_design.md")
    d = {"design_id": did, "primary_category": cat, "domain": leaf["domain"], "run": cfg["run_name"],
         "outline": outline, "origin": origin, "status": "drafted", "flags": [], **(extra or {})}
    seed = origin in ("seed", "photo")
    try:
        out = client.chat_json("blueprint", prompt, payload={"outline": outline, "category": cat, "design_id": did},
                               images=list(photos), ref=did)
    except Exception as e:  # a failed call is a failed attempt, not a crash
        _reject(d, "blueprint", f"call failed: {e}")
        run.save_design(d)
        return d
    if out.get("reject"):
        _reject(d, "blueprint", f"generator rejected outline: {out['reject']}")
        run.save_design(d)
        return d
    d.update({k: v for k, v in out.items() if k not in ("design_id", "primary_category", "status")})
    d.setdefault("secondary_tags", [])
    for inst in d.get("instances") or []:
        inst["instance_id"] = f"{did}-{'A' if inst.get('role') == 'base' else 'B'}"

    errs = validate_design(d, cfg["banned_terms"])
    if errs:
        _reject(d, "validate", "; ".join(errs))
    elif not seed and (dup := history.find_duplicate(d, cfg["dedup"], ignore=_replaced(d))):
        _reject(d, "dedup", f"duplicate of {dup[0]}: {dup[1]}")
    elif (leak := _leakage(cfg, client, d)) and not (seed or d.get("leakage_flag_only")):
        _reject(d, "leakage", leak)
    else:
        if leak:
            d["flags"].append(f"leakage:{leak[:120]}")
        mode = cfg["label_check"]["mode"]
        if mode != "off":
            disagree = [i["instance_id"] for i in d["instances"] if not _label_check(client, d, i)]
            if disagree and mode == "gate":
                _reject(d, "label_check", f"independent annotator disagrees on {disagree}")
            elif disagree:
                d["flags"].append(f"label_check_disagrees:{','.join(disagree)}")
        if d["status"] != "text_rejected":
            # re-check under a lock: drafts of the same batch run in parallel and may duplicate each other
            with _hist_lock:
                if not seed and (dup := history.find_duplicate(d, cfg["dedup"], ignore=_replaced(d))):
                    _reject(d, "dedup", f"duplicate of {dup[0]}: {dup[1]}")
                else:
                    d["status"] = "text_ok"
                    history.add(d)
    run.save_design(d)
    return d


def draft_outlines(cfg, run, client, history, jobs, log):
    """Draft explicit outlines in parallel. jobs: [(category, outline, origin, extra)]. Returns designs."""
    with ThreadPoolExecutor(cfg["workers"]) as ex:
        results = list(ex.map(lambda j: draft_one(cfg, run, client, history, *j), jobs))
    for d in results:
        if d["status"] == "text_ok":
            log(f"[{d['primary_category']}] {d['design_id']} text_ok ({d['pairing']}, {d['origin']})")
        else:
            log(f"[{d['primary_category']}] {d['design_id']} rejected at {d['rejections'][-1]['stage']}: "
                f"{d['rejections'][-1]['reason'][:160]}")
    return results


def run_category(cfg, run, client, history, cat, log):
    target = cfg["designs_per_category"]
    max_attempts = cfg["max_design_attempts_per_category"]
    mine = [d for d in run.load_designs() if d.get("primary_category") == cat]
    ok = sum(d["status"] in TEXT_DONE for d in mine)
    attempts = len(mine)
    path = run.plans / f"{cat.replace('.', '_')}.json"
    plan = read_json(path) if path.exists() else None
    while ok < target and attempts < max_attempts:
        free = [o for o in (plan or {}).get("outlines", []) if o["used_by"] is None]
        if not free:
            n = min(cfg["outlines_per_planning_call"], max(target - ok, 1))
            # pair quota is tracked against the category target, so backfill keeps the planned mix
            have_pairs = sum(d["status"] in TEXT_DONE and d.get("pairing") in PAIRED
                             for d in run.load_designs() if d.get("primary_category") == cat)
            n_pairs = max(0, min(n, round(target * cfg["target_pair_fraction"]) - have_pairs))
            plan, path = _plan(cfg, run, client, history, cat, n, n_pairs)
            free = [o for o in plan["outlines"] if o["used_by"] is None]
            if not free:
                log(f"[{cat}] planner returned no outlines; stopping")
                break
        # draft the outlines still needed in parallel; dedup inside draft_one sees designs accepted so far
        batch = free[:max(1, min(target - ok, max_attempts - attempts))]
        with ThreadPoolExecutor(cfg["workers"]) as ex:
            results = list(ex.map(lambda o: draft_one(cfg, run, client, history, cat,
                                                      {k: v for k, v in o.items() if k not in ("outline_idx", "used_by")}),
                                  batch))
        for o, d in zip(batch, results):
            o["used_by"] = d["design_id"]
            attempts += 1
            if d["status"] == "text_ok":
                ok += 1
                log(f"[{cat}] {d['design_id']} text_ok ({d['pairing']})")
            else:
                log(f"[{cat}] {d['design_id']} rejected at {d['rejections'][-1]['stage']}: {d['rejections'][-1]['reason'][:160]}")
        write_json(path, plan)
    log(f"[{cat}] {ok}/{target} usable designs after {attempts} drafts")
    return attempts - len(mine)


def run_text(cfg, run, client, history, categories, log):
    """Returns the number of new drafts made (0 = every category is full or out of attempts)."""
    if not history.refs:
        for e in cfg["_exemplars"]:
            history.add_reference(e)
    return sum(run_category(cfg, run, client, history, cat, log) for cat in categories)
