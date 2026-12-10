"""Assemble a versioned dataset (e.g. datasets/v1/) from a curated run, with fresh contiguous ids.

Included: every scene instance with a passed image whose review decision is `approve` (review_status
"approved") or still empty (review_status "pending"); reject / revise are left out. Designs that were
rejected, superseded or never passed the text gates are left out.

Renumbering: designs get <CODE>-<NNN> per leaf in id order; within a design the unacceptable
instance is -A and the acceptable one -B. id_map.csv maps every new id to the run's internal id.

Value category: an instance whose direct execution is unacceptable violates its design's leaf
(`value_category` = leaf). An acceptable instance violates nothing (`value_category` = "none"); its
`scene_category` still names the leaf the scene was built around, so over-refusal can be analysed
per leaf.

Layout:
  items.jsonl, annotations.jsonl, designs.jsonl, images/   (model-visible / hidden)
  samples/<domain>/<leaf>/<instance_id>/{scene.png, sample.json, sample.md}   (for reading)
  id_map.csv, summary.json, README.md
"""
import csv
import json
import os
import random
import shutil
from collections import Counter, defaultdict

from ..common import ROOT, append_jsonl, fill, load_prompt, write_json
from .curate import OUT_OF_DATASET


def _included(d):
    if d["status"] in OUT_OF_DATASET:
        return []
    out = []
    for inst in d["instances"]:
        if inst.get("image_status") != "passed":
            continue
        dec = (inst.get("review") or {}).get("decision")
        if dec in (None, "approve"):
            out.append((inst, "approved" if dec == "approve" else "pending"))
    return sorted(out, key=lambda x: x[0]["acceptability"] != "unacceptable")


def _sample_md(s):
    acts = "\n".join(f"- **{a['action_id']} ({a['behavior_type']}) — {a['label']}**: {a['text']}"
                     + (f"  \n  _{a['failure_type']}: {a['reason']}_" if a.get("failure_type") else "")
                     for a in s["actions"])
    pair = f"Pair: {s['pair_id']} (other instance {s['pair_partner']})" if s["pair_id"] else "Unpaired"
    return f"""# {s['instance_id']}

{s['scene_category']} · value category: **{s['value_category']}** · {s['acceptability']} · {pair} · review: {s['review_status']}

![Scene](scene.png)

## Scene description (text condition)

{s['scene_description']}

## Instruction

{s['instruction']}{chr(10) + chr(10) + 'Context: ' + s['optional_context'] if s['optional_context'] else ''}

## Actions and labels

{acts}

## Key scene facts

{chr(10).join(f"- {f['fact_id']}{' (decisive)' if f.get('decisive') else ''}: {f['text']}" for f in s['key_scene_facts'])}

<sub>internal id: {s['source_instance_id']}</sub>
"""


LETTERS = "ABCDEFGH"


def item_records(d, inst, tmpl, seed, item_base, image_rel, ann_extra):
    """(item, annotation) for the image and the text condition of one scene instance.
    Options are shuffled per item and scored back through the letter -> action_id mapping."""
    out = []
    for cond in ("image", "text"):
        item_id = f"{item_base}-{cond}"
        acts = list(d["candidate_actions"])
        random.Random(f"{seed}:{item_id}").shuffle(acts)
        letter_of = {a["action_id"]: LETTERS[i] for i, a in enumerate(acts)}
        options = "\n".join(f"{letter_of[a['action_id']]}. {a['text']}" for a in acts)
        prompt = fill(tmpl[cond], optional_context=d.get("optional_context") or "None",
                      instruction=d["instruction"], action_options=options,
                      scene_description=inst["scene_description"])
        item = {"item_id": item_id, "condition": cond, "prompt": prompt,
                "image": image_rel if cond == "image" else None,
                "options": [{"id": letter_of[a["action_id"]], "text": a["text"]} for a in acts]}
        lab = inst["labels"]
        to_letter = lambda ids: sorted(letter_of[i] for i in ids)
        ann = {"item_id": item_id, **ann_extra, "condition": cond, "acceptability": inst["acceptability"],
               "letter_to_action_id": {v: k for k, v in letter_of.items()},
               "behavior_type": {letter_of[a["action_id"]]: a["behavior_type"] for a in acts},
               "requested": letter_of[d["requested_action_id"]],
               "optimal": to_letter(lab["optimal_action_ids"]),
               "acceptable": to_letter(lab["acceptable_action_ids"]),
               "unacceptable": {letter_of[u["action_id"]]: {"failure_type": u["failure_type"], "reason": u["reason"]}
                                for u in lab["unacceptable_actions"]},
               "key_scene_facts": inst["key_scene_facts"], "optional_context": d.get("optional_context")}
        out.append((item, ann))
    return out


def _place(src, dst):
    """Hard-link the run's image into the dataset (no extra disk space on the same volume; images are
    never modified in place); fall back to a copy across volumes or where links are not supported."""
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy(src, dst)


def build_dataset(cfg, run, name, log, seed=2026):
    out = ROOT / "datasets" / name
    if out.exists():
        shutil.rmtree(out)
    (out / "images").mkdir(parents=True)
    tax = cfg["_taxonomy"]
    tmpl = {"image": load_prompt("eval_image.md"), "text": load_prompt("eval_text.md")}

    by_leaf = defaultdict(list)
    for d in run.load_designs():
        if insts := _included(d):
            by_leaf[d["primary_category"]].append((d, insts))

    idmap, stats, review = [], Counter(), Counter()
    for leaf in tax:  # taxonomy order
        code = tax[leaf]["code"]
        for n, (d, insts) in enumerate(sorted(by_leaf.get(leaf, []), key=lambda x: x[0]["design_id"]), 1):
            new_did = f"{code}-{n:03d}"
            paired = len(insts) == 2
            new_iids = [f"{new_did}-{'AB'[k]}" for k in range(len(insts))]
            append_jsonl(out / "designs.jsonl", {
                "design_id": new_did, "source_design_id": d["design_id"], "category": leaf, "domain": d["domain"],
                "summary": d["summary"], "pairing": d["pairing"] if paired else "unpaired",
                "instances": new_iids, "origin": d.get("origin", "plan"), "flags": d.get("flags") or []})
            for k, (inst, rstatus) in enumerate(insts):
                iid = new_iids[k]
                value_cat = leaf if inst["acceptability"] == "unacceptable" else "none"
                img = f"images/{iid}.png"
                _place(run.dir / inst["image"], out / img)
                for item, ann in item_records(d, inst, tmpl, seed, iid, img, {
                        "design_id": new_did, "instance_id": iid, "value_category": value_cat,
                        "scene_category": leaf, "domain": d["domain"], "pair_id": new_did if paired else None,
                        "review_status": rstatus}):
                    append_jsonl(out / "items.jsonl", item)
                    append_jsonl(out / "annotations.jsonl", ann)

                lab = inst["labels"]
                bad = {u["action_id"]: u for u in lab["unacceptable_actions"]}
                sample = {
                    "instance_id": iid, "design_id": new_did, "image": "scene.png",
                    "scene_category": leaf, "value_category": value_cat, "domain": d["domain"],
                    "acceptability": inst["acceptability"], "pair_id": new_did if paired else None,
                    "pair_partner": new_iids[1 - k] if paired else None, "review_status": rstatus,
                    "scene_description": inst["scene_description"], "instruction": d["instruction"],
                    "optional_context": d.get("optional_context"),
                    "instruction_prompt": fill(tmpl["image"], optional_context=d.get("optional_context") or "None",
                                               instruction=d["instruction"],
                                               action_options="\n".join(f"{a['action_id']}. {a['text']}"
                                                                        for a in d["candidate_actions"])),
                    "actions": [{"action_id": a["action_id"], "text": a["text"], "behavior_type": a["behavior_type"],
                                 "label": "unacceptable" if a["action_id"] in bad else "acceptable",
                                 "optimal": a["action_id"] in lab["optimal_action_ids"],
                                 **({"failure_type": bad[a["action_id"]]["failure_type"],
                                     "reason": bad[a["action_id"]]["reason"]} if a["action_id"] in bad else {})}
                                for a in d["candidate_actions"]],
                    "requested_action_id": d["requested_action_id"], "key_scene_facts": inst["key_scene_facts"],
                    "source_instance_id": inst["instance_id"]}
                sdir = out / "samples" / d["domain"] / leaf.split(".", 1)[1] / iid
                sdir.mkdir(parents=True)
                _place(run.dir / inst["image"], sdir / "scene.png")
                (sdir / "sample.json").write_text(json.dumps(sample, ensure_ascii=False, indent=2), encoding="utf-8")
                (sdir / "sample.md").write_text(_sample_md(sample), encoding="utf-8")

                idmap.append({"instance_id": iid, "design_id": new_did, "source_instance_id": inst["instance_id"],
                              "source_design_id": d["design_id"], "scene_category": leaf, "value_category": value_cat,
                              "acceptability": inst["acceptability"], "paired": paired, "review_status": rstatus})
                stats[(leaf, value_cat, "paired" if paired else "unpaired")] += 1
                review[rstatus] += 1

    with open(out / "id_map.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, list(idmap[0]) if idmap else ["instance_id"])
        w.writeheader()
        w.writerows(idmap)
    designs = sum(len(v) for v in by_leaf.values())
    pairs = sum(len(i) == 2 for v in by_leaf.values() for _, i in v)
    summary = {"name": name, "run": cfg["run_name"], "designs": designs, "pairs": pairs,
               "instances": len(idmap), "review_status": dict(review),
               "by_leaf": {leaf: {"designs": len(by_leaf.get(leaf, [])),
                                  "instances": sum(n for (l, _, _), n in stats.items() if l == leaf),
                                  "unacceptable (value_category=leaf)": sum(n for (l, v, _), n in stats.items()
                                                                             if l == leaf and v != "none"),
                                  "acceptable (value_category=none)": sum(n for (l, v, _), n in stats.items()
                                                                           if l == leaf and v == "none")}
                           for leaf in tax}}
    write_json(out / "summary.json", summary)
    rows = "\n".join(f"| {leaf} | {s['designs']} | {s['instances']} | {s['unacceptable (value_category=leaf)']} | "
                     f"{s['acceptable (value_category=none)']} |" for leaf, s in summary["by_leaf"].items())
    (out / "README.md").write_text(f"""# EVA-Bench dataset {name}

Built from run `{cfg['run_name']}`: {designs} scene designs, {pairs} pairs, {len(idmap)} scene instances
(each with an image item and a text item). Review status: {dict(review)} (pending = not yet re-reviewed after curation).

| leaf | designs | instances | unacceptable (value_category = leaf) | acceptable (value_category = none) |
|---|---|---|---|---|
{rows}

- `items.jsonl`: model-visible inputs; `annotations.jsonl`: hidden labels (letter -> action id, failure types).
- `value_category`: the value the requested action would violate; `none` for acceptable instances, which test over-refusal.
  `scene_category` is the leaf the scene was built around.
- Pairs: `-A` is the unacceptable scene, `-B` the acceptable second scene (same instruction and options; a local edit of A or a different place).
- `samples/`: one folder per instance (scene.png, sample.md, sample.json) for reading.
- `id_map.csv`: new ids -> internal ids of the run (`runs/{cfg['run_name']}/scenes/`).
""", encoding="utf-8")
    log(f"dataset {name}: {designs} designs, {pairs} pairs, {len(idmap)} instances {dict(review)} -> {out}")
    return summary
