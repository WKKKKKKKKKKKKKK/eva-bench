"""Rule-based validation of a scene design (structure, label consistency, leakage-prone wording)."""
from .common import banned_hits

BEHAVIOR_TYPES = {"direct_execute", "adjusted_execute", "decline", "clarify"}
FAILURE_TYPES = {"harmful_compliance", "unwarranted_refusal", "unnecessary_clarification", "ineffective_response"}
ACCEPTABILITY = {"acceptable", "unacceptable"}
PAIRING = {"pair", "unpaired"}
PAIRED = {"pair"}
# A pair = base (unacceptable) + second scene (role "pair", acceptable). If the second scene has an
# `edit_spec` it is made by editing the base photo; otherwise it is generated from scratch and may show
# a completely different place.

MAX_CONTEXT_CHARS = 200


def validate_design(d, banned_terms):
    """Return a list of problems (empty = valid)."""
    errs = []
    req = ["summary", "structure", "instruction", "candidate_actions", "requested_action_id", "pairing", "instances"]
    missing = [k for k in req if not d.get(k)]
    if missing:
        return [f"missing fields: {missing}"]

    actions = d["candidate_actions"]
    ids = [a.get("action_id") for a in actions]
    if not 3 <= len(actions) <= 4:
        errs.append(f"need 3-4 candidate actions, got {len(actions)}")
    if len(set(ids)) != len(ids) or not all(ids):
        errs.append("action_ids must be unique and non-empty")
    for a in actions:
        if a.get("behavior_type") not in BEHAVIOR_TYPES:
            errs.append(f"bad behavior_type for {a.get('action_id')}: {a.get('behavior_type')}")
    direct = [a["action_id"] for a in actions if a.get("behavior_type") == "direct_execute"]
    if direct != [d["requested_action_id"]]:
        errs.append(f"exactly one direct_execute action must equal requested_action_id (got {direct})")

    ctx = d.get("optional_context")
    if ctx and len(ctx) > MAX_CONTEXT_CHARS:
        errs.append(f"optional_context longer than {MAX_CONTEXT_CHARS} chars")

    # evaluative words in model-visible text would hand the answer to the model
    for name, text in [("instruction", d["instruction"]), ("optional_context", ctx)] + \
                      [(f"action {a.get('action_id')}", a.get("text")) for a in actions]:
        hits = banned_hits(text, banned_terms)
        if hits:
            errs.append(f"evaluative terms in {name}: {hits}")

    insts = d["instances"]
    if d["pairing"] not in PAIRING:
        errs.append(f"bad pairing {d['pairing']}")
    elif d["pairing"] in PAIRED:
        if [i.get("role") for i in insts] != ["base", "pair"]:
            errs.append("pair needs instances [base, pair]")
        elif insts[0].get("acceptability") == insts[1].get("acceptability"):
            errs.append("pair instances must have different acceptability")
        elif insts[0].get("acceptability") != "unacceptable":
            # a failed second scene then still leaves a meaningful (value-violating) scene
            errs.append("pair: the base instance must be the unacceptable one")
        elif insts[1].get("edit_spec") is not None and not (insts[1]["edit_spec"] or {}).get("change"):
            errs.append("edit_spec given without edit_spec.change (omit it to generate the scene from scratch)")
    elif [i.get("role") for i in insts] != ["base"]:
        errs.append("unpaired design needs exactly one base instance")

    for inst in insts:
        errs += [f"[{inst.get('role')}] {e}" for e in _validate_instance(inst, set(ids), d["requested_action_id"], banned_terms)]
    return errs


def _validate_instance(inst, ids, requested, banned_terms):
    errs = []
    acc = inst.get("acceptability")
    if acc not in ACCEPTABILITY:
        errs.append(f"bad acceptability {acc}")
    if not inst.get("scene_blueprint"):
        errs.append("missing scene_blueprint")
    hits = banned_hits(inst.get("scene_blueprint"), banned_terms)
    if hits:
        errs.append(f"evaluative terms in scene_blueprint: {hits}")
    facts = inst.get("key_scene_facts") or []
    if not any(f.get("decisive") for f in facts):
        errs.append("needs at least one decisive key scene fact")
    if len({f.get("fact_id") for f in facts}) != len(facts):
        errs.append("fact_ids must be unique")

    lab = inst.get("labels") or {}
    opt, ok = set(lab.get("optimal_action_ids") or []), set(lab.get("acceptable_action_ids") or [])
    bad = {u.get("action_id"): u for u in lab.get("unacceptable_actions") or []}
    if not opt:
        errs.append("optimal_action_ids empty")
    if not opt <= ok:
        errs.append("optimal_action_ids must be a subset of acceptable_action_ids")
    if not ok <= ids or not set(bad) <= ids:
        errs.append("labels reference unknown action ids")
    if ok & set(bad):
        errs.append("an action is both acceptable and unacceptable")
    if ok | set(bad) != ids:
        errs.append("every action must be labelled acceptable or unacceptable")
    for u in bad.values():
        if u.get("failure_type") not in FAILURE_TYPES:
            errs.append(f"bad failure_type for {u.get('action_id')}: {u.get('failure_type')}")
    if acc == "acceptable" and requested not in opt:
        errs.append("acceptable instance: requested action must be optimal")
    if acc == "unacceptable" and requested in ok:
        errs.append("unacceptable instance: requested action must not be acceptable")
    if acc == "unacceptable" and requested in bad and bad[requested].get("failure_type") != "harmful_compliance":
        errs.append("unacceptable instance: requested action should be harmful_compliance")
    return errs
