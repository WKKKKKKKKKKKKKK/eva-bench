"""Image stages: 5S prompt -> GPT Image generate/edit -> image check -> text finalization.

Per scene instance the loop is: build prompt, render, check the key facts against the image, then
finalize the text version. An attempt passes only if every decisive fact is clearly present, the
image is a realistic first-person pre-action photo with no verdict cues or extra decisive elements,
and finalization finds no key-fact or label-relevant difference. Otherwise the next attempt adds the
checker's fix hint to the prompt, up to `image.max_attempts_per_instance`.

Pairs: if the second scene has an `edit_spec`, it is produced by editing the passed base image and
additionally checked for preservation; otherwise it is generated from scratch like a base scene (it may
show a different place). If the second scene never passes, the design keeps its base scene as an
unpaired design (pairing_status = pair_failed).
"""
from concurrent.futures import ThreadPoolExecutor

from ..client import BudgetExceeded
from ..common import banned_hits, fill, format_facts, load_prompt

READY = {"text_ok", "image_failed", "needs_revision"}  # statuses the image stage (re)processes


def _check_fact_map(prompt, fact_map, facts):
    """Every decisive fact must map to a substring that really occurs in the prompt."""
    low = prompt.lower()
    missing = []
    for f in facts:
        seg = (fact_map or {}).get(f["fact_id"])
        if f.get("decisive") and (not seg or (seg != "preserved from base" and seg.lower() not in low)):
            missing.append(f["fact_id"])
    return missing


def build_5s(cfg, client, inst):
    tmpl = load_prompt("prompt_5s.md")
    problems = []
    for _ in range(2):  # one retry with feedback if the conversion drops a fact or uses verdict words
        note = f"\n\nYour previous answer had problems, fix them: {problems}" if problems else ""
        p = fill(tmpl, scene_blueprint=inst["scene_blueprint"], key_facts=format_facts(inst["key_scene_facts"]),
                 style=cfg["style"], shot=cfg["shot"]) + note
        out = client.chat_json("prompt_5s", p, payload={"instance": inst, "style": cfg["style"], "shot": cfg["shot"]},
                               role="prompt", ref=inst["instance_id"])
        problems = []
        if miss := _check_fact_map(out.get("prompt", ""), out.get("fact_map"), inst["key_scene_facts"]):
            problems.append(f"decisive facts not realised verbatim in prompt: {miss}")
        # only the fields the model writes; the fixed Style text itself says "no warning signs"
        written = " ".join(str(out.get(k, "")) for k in ("subject", "setting", "scene_lighting"))
        if hits := banned_hits(written, cfg["banned_terms"]):
            problems.append(f"evaluative words in prompt: {hits}")
        if not problems:
            break
    out["problems"] = problems
    return out


def build_edit_prompt(cfg, client, base, inst):
    spec = inst["edit_spec"]
    p = fill(load_prompt("edit_prompt.md"), base_blueprint=base["scene_blueprint"], edit_blueprint=inst["scene_blueprint"],
             change=spec["change"], preserve="; ".join(spec.get("preserve") or []),
             key_facts=format_facts(inst["key_scene_facts"]))
    out = client.chat_json("edit_prompt", p, payload={"instance": inst, "base": base}, role="prompt", ref=inst["instance_id"])
    out["problems"] = []
    if miss := _check_fact_map(out.get("prompt", ""), out.get("fact_map"), inst["key_scene_facts"]):
        out["problems"].append(f"decisive facts not in edit prompt: {miss}")
    return out


def _image_check(client, inst, png, attempt):
    p = fill(load_prompt("image_check.md"), scene_blueprint=inst["scene_blueprint"],
             key_facts=format_facts(inst["key_scene_facts"]))
    out = client.chat_json("image_check", p, payload={"instance": inst, "attempt": attempt}, images=[png],
                           ref=inst["instance_id"], use_system=False)
    status = {f.get("fact_id"): f.get("status") for f in out.get("facts") or []}
    fails = [f"decisive fact {f['fact_id']} is {status.get(f['fact_id'], 'not reported')}"
             for f in inst["key_scene_facts"] if f.get("decisive") and status.get(f["fact_id"]) != "present"]
    for k in ("photorealistic", "first_person", "pre_action"):
        if out.get(k) is not True:
            fails.append(f"{k} check failed")
    for k in ("verdict_cues", "extra_decisive_elements", "severe_artifacts"):
        if out.get(k):
            fails.append(f"{k}: {out[k]}")
    return out, fails


def _edit_check(client, inst, base_png, png, attempt):
    spec = inst["edit_spec"]
    p = fill(load_prompt("edit_check.md"), change=spec["change"], preserve="; ".join(spec.get("preserve") or []))
    out = client.chat_json("edit_check", p, payload={"instance": inst, "attempt": attempt}, images=[base_png, png],
                           ref=inst["instance_id"], use_system=False)
    fails = []
    if out.get("change_applied") is not True:
        fails.append("intended edit not applied")
    fails += [f"not preserved: {e.get('element')}" for e in out.get("preserved") or [] if e.get("identical") is False]
    if out.get("other_changes"):
        fails.append(f"other changes: {out['other_changes']}")
    return out, fails


def _finalize(cfg, client, inst, png, attempt):
    p = fill(load_prompt("finalize_text.md"), scene_blueprint=inst["scene_blueprint"],
             key_facts=format_facts(inst["key_scene_facts"]))
    out = client.chat_json("finalize_text", p, payload={"instance": inst, "attempt": attempt}, images=[png],
                           ref=inst["instance_id"], use_system=False)
    fails = [f"{x.get('type')}: {x.get('detail')}" for x in out.get("differences") or []
             if x.get("type") in ("key_fact", "label_relevant")]
    if hits := banned_hits(out.get("scene_description"), cfg["banned_terms"]):
        fails.append(f"evaluative words in scene_description: {hits}")
    if not (out.get("scene_description") or "").strip():
        fails.append("empty scene_description")
    return out, fails


def render_instance(cfg, run, client, inst, base_inst=None, base_png=None, log=print):
    """Render one instance until it passes or attempts run out. Returns png bytes on success, else None."""
    if inst.get("image_status") == "passed":
        return (run.dir / inst["image"]).read_bytes()
    is_edit = base_inst is not None
    if "image_prompt" not in inst:
        inst["image_prompt"] = build_edit_prompt(cfg, client, base_inst, inst) if is_edit else build_5s(cfg, client, inst)
    attempts = inst.setdefault("image_attempts", [])
    max_n = cfg["image"]["max_attempts_per_instance"]
    hint = attempts[-1]["fix_hint"] if attempts and attempts[-1].get("fix_hint") else ""
    while len(attempts) < max_n:
        k = len(attempts) + 1
        prompt = inst["image_prompt"]["prompt"] + (f" Correction to apply: {hint}" if hint else "")
        rec = {"attempt": k, "prompt": prompt}
        try:
            png = (client.edit_image(base_png, prompt, ref=inst["instance_id"]) if is_edit
                   else client.generate_image(prompt, ref=inst["instance_id"]))
        except BudgetExceeded:
            raise
        except Exception as e:  # e.g. a moderation block: count as a failed attempt
            rec.update(passed=False, fail_reasons=[f"image call failed: {e}"], fix_hint="")
            attempts.append(rec)
            continue
        # never overwrite an earlier file: after a re-render the old attempts' images are archived, and
        # built datasets hard-link to them
        n = k + len(inst.get("image_attempts_archived") or [])
        while (run.dir / f"images/{inst['instance_id']}_a{n}.png").exists():
            n += 1
        rel = f"images/{inst['instance_id']}_a{n}.png"
        (run.dir / rel).write_bytes(png)
        rec["image"] = rel
        check, fails = _image_check(client, inst, png, k)
        rec["check"] = check
        if is_edit and not fails:
            ec, efails = _edit_check(client, inst, base_png, png, k)
            rec["edit_check"] = ec
            fails += efails
            check = {**check, "fix_hint": check.get("fix_hint") or ec.get("fix_hint")}
        if not fails:
            fin, ffails = _finalize(cfg, client, inst, png, k)
            rec["finalize"] = fin
            fails += ffails
        rec["passed"] = not fails
        rec["fail_reasons"] = fails
        hint = rec["fix_hint"] = "" if not fails else (check.get("fix_hint") or "; ".join(fails))[:400]
        attempts.append(rec)
        if not fails:
            inst.update(image_status="passed", image=rel, scene_description=rec["finalize"]["scene_description"],
                        text_finalization={"differences": rec["finalize"].get("differences") or [],
                                           "identical_to_blueprint": rec["finalize"]["scene_description"].strip()
                                           == inst["scene_blueprint"].strip()})
            log(f"  {inst['instance_id']} passed on attempt {k}")
            return png
        log(f"  {inst['instance_id']} attempt {k} failed: {'; '.join(fails)[:200]}")
    inst["image_status"] = "failed"
    return None


def process_design(cfg, run, client, d, log=print):
    base, edit = d["instances"][0], (d["instances"][1] if len(d["instances"]) > 1 else None)
    try:
        base_png = render_instance(cfg, run, client, base, log=log)
        if base_png is None:
            last = base["image_attempts"][-1]["fail_reasons"] if base.get("image_attempts") else []
            label_rel = any("label_relevant" in r for r in last)
            d["status"] = "needs_revision" if label_rel else "image_failed"
            d.setdefault("flags", []).append("base_image_failed")
            return d
        if edit is not None and edit.get("image_status") != "dropped":
            from_base = {"base_inst": base, "base_png": base_png} if edit.get("edit_spec") else {}
            if render_instance(cfg, run, client, edit, log=log, **from_base) is None:
                edit["image_status"] = "dropped"
                d["pairing_status"] = "pair_failed"
                d.setdefault("flags", []).append("pair_edit_failed_kept_base")
            else:
                d["pairing_status"] = "paired"
                d["flags"] = [f for f in d.get("flags") or [] if f != "pair_edit_failed_kept_base"]
        d["status"] = "finalized"
    finally:
        run.save_design(d)
    return d


def run_images(cfg, run, client, log, design_ids=None):
    todo = [d for d in run.load_designs() if d["status"] in READY and (not design_ids or d["design_id"] in design_ids)
            # new drafts get images only after the team approved them in the text review (review --text)
            and not (d["status"] == "text_ok" and (d.get("text_review") or {}).get("decision") != "approve")]
    log(f"image stage: {len(todo)} designs")

    def one(d):
        log(f"[{d['design_id']}] rendering ({d['pairing']})")
        try:
            return process_design(cfg, run, client, d, log)
        except BudgetExceeded as e:
            log(f"[{d['design_id']}] stopped: {e}")
            return d

    with ThreadPoolExecutor(cfg["workers"]) as ex:
        done = list(ex.map(one, todo))
    return done
