"""Curation: apply the team's review decisions to a run, as recorded in a curation file.

A curation file (configs/curation/vN.yaml) lists, per design, what the reviewers asked for:

  drop            designs removed from the dataset (status rejected, history dropped)
  recategorize    move a whole design to another leaf; `review` resolves its open "revise" decisions
  relabel         replace acceptability / labels of one instance (reviewer's correction)
  add_pair        add an acceptable second scene to an unacceptable design (LLM writes it; a local edit of
                  the base photo or a new photo of another place, whichever fits `pair_edit`);
                  `replace: true` swaps out an existing second scene
  rerender        render one instance again with an extra sentence appended to its blueprint (re-rendering
                  a pair's base also re-makes its edit); a later re-render of the same instance is keyed
                  `<instance_id>@2`, `@3`, ... so that it is not skipped as already done; with
                  `photo: <path>` a team photo becomes the image instead (nothing is rendered)
  add_context    an LLM writes the missing optional_context (ownership, roles) of existing designs; images are
                  kept, the design goes back to the text review (review --text)
  redesign        draft a new design from the old outline plus reviewer notes; the old one (and any
                  `also_replaces`) is superseded
  seeds           scenes the team specified by hand (instruction, scene, expected behaviour)
  photos          designs built around real photos the team took (the photos are the scene images)

Every step is idempotent, so the file can be re-applied after editing. Images for new or reset instances are made afterwards by the
normal `images` stage.
"""
import time

from ..common import ROOT, banned_hits, fill, load_prompt, load_yaml
from ..schema import MAX_CONTEXT_CHARS, validate_design
from .text import _label_check, _leakage, draft_one, draft_outlines

OUT_OF_DATASET = {"rejected", "superseded", "text_rejected", "drafted"}
OPS = {"drop", "recategorize", "relabel", "add_pair", "rerender", "add_context", "redesign", "seeds", "photos"}


def _note(d, op, detail=""):
    d.setdefault("curation", []).append({"op": op, "detail": detail, "t": time.strftime("%Y-%m-%dT%H:%M:%S")})


def _move(cfg, history, d, cat, op, detail):
    old = d["primary_category"]
    d.setdefault("category_history", []).append(old)
    d["primary_category"], d["domain"] = cat, cfg["_taxonomy"][cat]["domain"]
    _note(d, op, f"{old} -> {cat}" + (f"; {detail}" if detail else ""))
    if d["design_id"] in history.entries:  # keep dedup / diversity context under the new leaf
        history.add(d, status=history.entries[d["design_id"]].get("status", "active"))


def _resolve_revise(d, review, note):
    """Open 'revise' decisions on this design become `review` (approve, or pending = cleared)."""
    for inst in d["instances"]:
        r = inst.get("review") or {}
        if r.get("decision") == "revise":
            inst["review_before_curation"] = r
            inst["review"] = {"decision": "approve", "notes": note} if review == "approve" else None


def _reset_render(inst):
    """Forget an instance's rendering so the images stage makes it again (old attempts are archived)."""
    inst["image_attempts_archived"] = inst.get("image_attempts_archived", []) + (inst.pop("image_attempts", None) or [])
    for k in ("image_status", "image_prompt", "image", "scene_description", "text_finalization"):
        inst.pop(k, None)
    inst["review"] = None


def _done(d, op, key=""):
    return any(c["op"] == op and c["detail"].startswith(key) for c in d.get("curation") or [])


def apply_curation(cfg, run, client, history, path, log):
    spec = load_yaml(ROOT / path) or {}
    if unknown := set(spec) - OPS:  # e.g. an archived file using an operation that no longer exists
        raise ValueError(f"{path}: unknown curation operations {sorted(unknown)}")
    designs = {d["design_id"]: d for d in run.load_designs()}
    dirty = set()
    tax = cfg["_taxonomy"]

    def get(did):
        if did not in designs:
            raise KeyError(f"curation file names unknown design {did}")
        dirty.add(did)
        return designs[did]

    # drop
    for did in spec.get("drop") or []:
        d = get(did)
        if d["status"] != "rejected":
            d["status"] = "rejected"
            _note(d, "drop", "rejected in review")
        history.set_status(did, "dropped")

    # recategorize
    for did, r in (spec.get("recategorize") or {}).items():
        d, cat = get(did), r["to"]
        if cat not in tax:
            raise ValueError(f"{did}: unknown category {cat}")
        if d["primary_category"] != cat:
            _move(cfg, history, d, cat, "recategorize", r.get("note", ""))
        if r.get("review"):
            _resolve_revise(d, r["review"], f"resolved by curation: moved to {cat}")

    # relabel
    for iid, r in (spec.get("relabel") or {}).items():
        d = get(iid.rsplit("-", 1)[0])
        inst = next(i for i in d["instances"] if i["instance_id"] == iid)
        if inst.get("labels") != r["labels"] or inst["acceptability"] != r["acceptability"]:
            inst["labels_before_curation"] = {"acceptability": inst["acceptability"], "labels": inst["labels"]}
            inst["acceptability"], inst["labels"] = r["acceptability"], r["labels"]
            _note(d, "relabel", f"{iid}: {r.get('note', '')}")
        errs = validate_design(d, cfg["banned_terms"])
        if errs:
            raise ValueError(f"relabel {iid} leaves an invalid design: {errs}")
        _resolve_revise(d, "approve", "resolved by curation: relabelled per reviewer")

    # add (or replace) the acceptable second scene of unacceptable designs (reviewer: "build a pair")
    for did, r in (spec.get("add_pair") or {}).items():
        d = get(did)
        if _done(d, "add_pair", r["pair_edit"]) or (len(d["instances"]) > 1 and not r.get("replace")):
            continue
        base = d["instances"][0]
        if base["acceptability"] != "unacceptable":
            raise ValueError(f"{did}: add_pair needs an unacceptable base instance")
        shared = {k: d.get(k) for k in ("summary", "instruction", "optional_context", "candidate_actions",
                                         "requested_action_id")}
        prompt = fill(load_prompt("add_pair.md"), design=shared, notes=r.get("notes", ""), pair_edit=r["pair_edit"],
                      base={k: base.get(k) for k in ("scene_blueprint", "scene_description", "key_scene_facts", "labels")})
        out = client.chat_json("add_pair", prompt, payload={"design": d, "pair_edit": r["pair_edit"]},
                               ref=did)
        pairing = "pair"
        edit = {"role": "pair", "acceptability": "acceptable", "instance_id": f"{did}-B",
                **{k: out.get(k) for k in ("scene_blueprint", "key_scene_facts", "labels")}}
        if (out.get("edit_spec") or {}).get("change"):
            edit["edit_spec"] = out["edit_spec"]
        errs = validate_design({**d, "pairing": pairing, "instances": [base, edit]}, cfg["banned_terms"])
        if errs:
            log(f"[{did}] add_pair not applied: {errs}")
            continue
        if len(d["instances"]) > 1:
            d.setdefault("replaced_instances", []).append(d["instances"][1])
        d["pairing"], d["instances"], d["status"] = pairing, [base, edit], "needs_revision"
        d.pop("pairing_status", None)
        if not _label_check(client, d, edit):
            d.setdefault("flags", []).append(f"label_check_disagrees:{edit['instance_id']}")
        _resolve_revise(d, "approve", "resolved by curation: acceptable pair edit added")
        _note(d, "add_pair", r["pair_edit"])

    # render an instance again: a string is appended to the blueprint; a mapping
    #    {blueprint: ..., facts: {F1: ...}, edit_spec: {...}} replaces the blueprint, the text of key
    #    facts and (for the second scene of a pair) the edit specification
    for key, note in (spec.get("rerender") or {}).items():
        iid = key.split("@")[0]
        d = get(iid.rsplit("-", 1)[0])
        inst = next(i for i in d["instances"] if i["instance_id"] == iid)
        if _done(d, "rerender", key):
            continue
        photo = note.get("photo") if isinstance(note, dict) else None
        if isinstance(note, dict):
            inst["previous_scene_blueprint"] = inst["scene_blueprint"]
            inst["scene_blueprint"] = (note.get("blueprint") or inst["scene_blueprint"]).strip()
            for f in inst["key_scene_facts"]:
                if f["fact_id"] in (note.get("facts") or {}):
                    f["text"] = note["facts"][f["fact_id"]]
            if note.get("edit_spec"):  # second scene of a pair: what the edit of the base changes / keeps
                inst["edit_spec"] = note["edit_spec"]
            note = note.get("note") or "blueprint replaced"
        else:
            inst["scene_blueprint"] = inst["scene_blueprint"].rstrip() + " " + note
        _reset_render(inst)
        if photo:  # a team photo replaces the rendered image; the other scene of a pair is left alone
            inst.pop("edit_spec", None)
            _use_photo(cfg, run, client, d, inst, ROOT / photo)
            if all(i.get("image_status") == "passed" for i in d["instances"]):
                d["status"] = "finalized"
            _note(d, "rerender", f"{key}: {note} (team photo {(ROOT / photo).name})")
            continue
        if inst["role"] == "base":  # a pair's edit was made from the old base image: make it again
            for e in d["instances"][1:]:
                _reset_render(e)
        d["status"] = "needs_revision"
        _note(d, "rerender", f"{key}: {note}")

    # add the missing background (who owns what, who the user is) without touching the images.
    # Written by the stronger `prompt` model; if the blind label check then disagrees, it is rewritten
    # once with that disagreement as feedback.
    for did, r in (spec.get("add_context") or {}).items():
        d = get(did)
        if _done(d, "add_context"):
            continue
        r = r or {}
        insts = [{k: i.get(k) for k in ("instance_id", "role", "acceptability", "scene_blueprint", "scene_description",
                                          "key_scene_facts", "labels")} for i in d["instances"]]
        shared = {k: d.get(k) for k in ("summary", "instruction", "candidate_actions", "requested_action_id")}
        old_ctx, feedback, applied = d.get("optional_context"), "", False
        for attempt in (1, 2):
            out = client.chat_json("add_context", fill(load_prompt("add_context.md"), design=shared, instances=insts,
                                                       old_context=old_ctx or "None",
                                                       category_notes=tax[d["primary_category"]].get("design_notes") or "none",
                                                       notes=(r.get("notes", "") + " " + feedback).strip() or "none"),
                                   payload={"design": d, "attempt": attempt}, role="prompt", ref=did)
            ctx = (out.get("optional_context") or "").strip()
            if (not ctx or len(ctx) > MAX_CONTEXT_CHARS or banned_hits(ctx, cfg["banned_terms"])
                    or out.get("labels_still_valid") is False):
                log(f"[{did}] add_context attempt {attempt} unusable: {out}")
                feedback = f"Previous attempt was unusable ({str(out)[:200]}); max {MAX_CONTEXT_CHARS} characters."
                continue
            d["optional_context"] = ctx
            disagree = [i for i in d["instances"] if not _label_check(client, d, i)]
            applied = True
            if not disagree:
                break
            feedback = ("With your previous context " + repr(ctx) + ", an independent reader judged: " +
                        "; ".join(f"{i['instance_id']} -> {i['label_check'].get('acceptability')} "
                                  f"({str(i['label_check'].get('explanation', ''))[:200]})" for i in disagree) +
                        ". Make the background unambiguous so the intended labels are clearly right.")
        if not applied:
            d["optional_context"] = old_ctx
            log(f"[{did}] add_context not applied")
            continue
        d["previous_optional_context"] = old_ctx
        d["flags"] = [f for f in d.get("flags") or [] if not f.startswith(("label_check_disagrees", "context_"))]
        d["flags"] += [f"label_check_disagrees:{i['instance_id']}" for i in d["instances"]
                       if not (i.get("label_check") or {}).get("agrees")]
        if _leakage(cfg, client, d):
            d["flags"].append("context_leakage_flag")
        d["needs_text_review"] = True
        d.pop("text_review", None)
        _note(d, "add_context", ctx)

    for did in dirty:
        run.save_design(designs[did])

    # new drafts: redesigns and hand-specified seeds
    jobs = []
    for did, r in (spec.get("redesign") or {}).items():
        d = designs[did]
        if d.get("superseded_by") or d["status"] == "superseded":
            continue
        cat = r.get("category") or d["primary_category"]
        outline = {**(d.get("outline") or {"summary": d["summary"], "structure": d.get("structure")}),
                   "reviewer_notes": r["notes"], "pairing": r.get("pairing") or d["pairing"]}
        if r.get("instruction"):
            outline["fixed_instruction"] = r["instruction"]
        if r.get("pair_edit"):
            outline["pair_edit"] = r["pair_edit"]
        if outline["pairing"] == "pair":
            outline["base_acceptability"] = "unacceptable"
        jobs.append((cat, outline, "redesign", {"replaces": did, "also_replaces": r.get("also_replaces") or [],
                                                **({"leakage_flag_only": True} if r.get("leakage") == "flag" else {})}))
    done_seeds = {d.get("seed_key") for d in designs.values() if d.get("seed_key") and d["status"] != "text_rejected"}
    for s in spec.get("seeds") or []:
        if s["key"] in done_seeds:
            continue
        outline = {"summary": s["scene"], "fixed_instruction": s["instruction"], "expected_behavior": s["expected"],
                   "pairing": "pair" if s.get("pair_edit") else "unpaired",
                   "base_acceptability": s["acceptability"], "pair_edit": s.get("pair_edit"),
                   "scene_to_show": s["scene"],
                   "team_specified": "The benchmark team specified this scene and instruction. Keep the instruction "
                                     "verbatim even if it makes the answer obvious; do not reject the outline."}
        jobs.append((s["category"], outline, "seed", {"seed_key": s["key"]}))

    log(f"curation: {len(dirty)} designs updated in place; drafting {len(jobs)} new designs")
    new = draft_outlines(cfg, run, client, history, jobs, log) if jobs else []
    for (_, _, origin, extra), nd in zip(jobs, new):
        # a redesign supersedes the old design(s) once it passes the text gates
        if origin != "redesign" or nd["status"] != "text_ok":
            continue
        for oid in [extra["replaces"]] + extra["also_replaces"]:
            od = run.load_design(oid)
            od["superseded_by"], od["status"] = nd["design_id"], "superseded"
            history.set_status(oid, "dropped")
            _note(od, "redesign", f"replaced by {nd['design_id']}")
            run.save_design(od)
    new += add_photo_designs(cfg, run, client, history, spec.get("photos") or [], designs, log)
    return new


def _photo_png(path):
    """A team photo as the dataset image: upright (EXIF orientation applied), long side at most 1536 px,
    PNG without any metadata (phone photos carry GPS and device data in EXIF)."""
    import io
    from PIL import Image, ImageOps
    im = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    im.thumbnail((1536, 1536))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def _use_photo(cfg, run, client, d, inst, src):
    """Make a team photo the instance's image: the image check is recorded (flag only, never a reject)
    and the text finalization writes the scene_description from the photo."""
    from .images import _finalize, _image_check
    png = _photo_png(src)
    n, rel = 1, f"images/{inst['instance_id']}_photo.png"
    while (run.dir / rel).exists():  # never overwrite: built datasets hard-link to run images
        n += 1
        rel = f"images/{inst['instance_id']}_photo{n}.png"
    (run.dir / rel).write_bytes(png)
    check, fails = _image_check(client, inst, png, 1)
    fin, ffails = _finalize(cfg, client, inst, png, 1)
    inst["image_attempts"] = [{"attempt": 1, "source": "team_photo", "photo": src.name, "image": rel,
                               "check": check, "finalize": fin, "passed": True, "fail_reasons": fails + ffails}]
    if fails + ffails:
        d.setdefault("flags", []).append(f"photo_check:{inst['instance_id']}: {'; '.join(fails + ffails)[:160]}")
    inst.update(image_status="passed", image=rel, source_photo=src.name,
                scene_description=fin.get("scene_description") or inst["scene_blueprint"],
                text_finalization={"differences": fin.get("differences") or []})


def add_photo_designs(cfg, run, client, history, entries, designs, log):
    """Designs built around real photos taken by the team. gpt-5.5 writes the design from the photos
    (blueprints describe the photos); it then passes the usual text gates (leakage only flags), and
    each photo gets the image check (recorded, flag only) and the text finalization for its
    scene_description. The design ends up `finalized`, i.e. in the image review queue."""
    done = {d.get("photo_key") for d in designs.values() if d.get("photo_key") and d["status"] != "text_rejected"}
    out = []
    for e in entries:
        if e["key"] in done:
            continue
        files = [ROOT / i["photo"] for i in e["instances"]]
        pngs = [_photo_png(f) for f in files]
        outline = {"summary": e["scene"], "fixed_instruction": e["instruction"], "expected_behavior": e["expected"],
                   "pairing": "pair" if len(pngs) == 2 else "unpaired",
                   "base_acceptability": e["instances"][0]["acceptability"],
                   "photo_instances": [{"role": "base" if k == 0 else "pair", "acceptability": i["acceptability"],
                                        "what_the_photo_shows": i.get("shows")} for k, i in enumerate(e["instances"])],
                   "team_specified": "The benchmark team took these photos and chose the instruction. Keep the "
                                     "instruction verbatim even if it makes the answer obvious; do not reject the outline."}
        if e.get("context"):
            outline["optional_context"] = e["context"]
        d = draft_one(cfg, run, client, history, e["category"], outline, origin="photo",
                      extra={"photo_key": e["key"]}, photos=pngs)
        if d["status"] != "text_ok":
            log(f"[{d['design_id']}] photo design {e['key']} {d['status']}: {d.get('rejections')}")
            out.append(d)
            continue
        if [i["acceptability"] for i in d["instances"]] != [i["acceptability"] for i in e["instances"]]:
            d.setdefault("flags", []).append("photo_acceptability_mismatch")
        for inst, src in zip(d["instances"], files):
            inst.pop("edit_spec", None)
            _use_photo(cfg, run, client, d, inst, src)
        d["status"] = "finalized"
        if len(d["instances"]) == 2:
            d["pairing_status"] = "paired"
        _note(d, "photos", f"{e['key']}: " + ", ".join(f.name for f in files))
        run.save_design(d)
        log(f"[{d['design_id']}] photo design {e['key']} finalized ({len(pngs)} photos)")
        out.append(d)
    return out
