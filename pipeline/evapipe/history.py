"""Persistent record of scene designs across runs, plus duplicate detection.

history/history.jsonl is append-only; the latest line per design_id wins. Entries carry the short
summary and structure shown to the generator ("these already exist") and are compared against new
drafts lexically, structurally and by embedding similarity. history/embeddings.jsonl caches vectors.
"""
import math
import re

from .common import append_jsonl, read_jsonl

STOP = set("a an the of to in on at and or with is are be this that it its for from by as into onto your you".split())
DROPPED = {"dropped"}


def _tokens(text):
    return {w for w in re.findall(r"[a-z]+", (text or "").lower()) if w not in STOP and len(w) > 2}


def _norm(s):
    return " ".join(sorted(_tokens(s)))


def signature_text(d):
    blue = " ".join(i.get("scene_blueprint", "") for i in d.get("instances", []))
    return f"{d.get('summary', '')} {d.get('instruction', '')} {blue}"


def structure_key(d):
    s = d.get("structure") or {}
    return (d.get("primary_category"),) + tuple(_norm(s.get(k, "")) for k in ("action", "target_object", "environment", "deciding_condition"))


def jaccard(a, b):
    a, b = _tokens(a), _tokens(b)
    return len(a & b) / len(a | b) if a and b else 0.0


def cosine(u, v):
    dot = sum(x * y for x, y in zip(u, v))
    nu, nv = math.sqrt(sum(x * x for x in u)), math.sqrt(sum(y * y for y in v))
    return dot / (nu * nv) if nu and nv else 0.0


class History:
    def __init__(self, run, client):
        self.path = run.history_dir / "history.jsonl"
        self.emb_path = run.history_dir / "embeddings.jsonl"
        self.client = client
        self.run_name = run.cfg["run_name"]
        latest = {}
        for r in read_jsonl(self.path):
            latest[r["design_id"]] = r
        self.entries = latest
        self.emb = {r["design_id"]: r["vec"] for r in read_jsonl(self.emb_path)}
        self.refs = []  # reference exemplars: drafts must not copy them, but they are not history

    def add_reference(self, d):
        self.refs.append({"design_id": d["design_id"], "primary_category": d["primary_category"],
                          "structure_key": list(structure_key(d)), "signature": signature_text(d)})

    def active(self, category=None):
        return [e for e in self.entries.values()
                if e.get("status") not in DROPPED and (category is None or e["primary_category"] == category)]

    def all_ids(self):
        return set(self.entries)

    def summaries(self, category):
        rows = self.active(category)
        if not rows:
            return "(none yet)"
        return "\n".join(f"- [{e['design_id']}] {e['summary']} | instruction: \"{e['instruction']}\" | deciding: "
                         f"{(e.get('structure') or {}).get('deciding_condition', '')}" for e in rows)

    def _vector(self, design_id, text):
        if design_id not in self.emb:
            self.emb[design_id] = self.client.embed([text], ref=design_id)[0]
            append_jsonl(self.emb_path, {"design_id": design_id, "vec": self.emb[design_id]})
        return self.emb[design_id]

    def find_duplicate(self, d, dcfg, ignore=None):
        """Compare a draft against every active design in its category. Returns (dup_id, reason) or None.
        `ignore`: ids of designs a redesign replaces (they are expected to be similar)."""
        ignore = set(ignore or ())
        cat = d["primary_category"]
        sig = signature_text(d)
        skey = structure_key(d)
        vec = self._vector(d["design_id"], sig)
        for e in self.active(cat) + [r for r in self.refs if r["primary_category"] == cat]:
            if e["design_id"] == d["design_id"] or e["design_id"] in ignore:
                continue
            if dcfg.get("structural") and tuple(e["structure_key"]) == skey:
                return e["design_id"], "identical structure (action, object, environment, deciding condition)"
            j = jaccard(sig, e["signature"])
            if j >= dcfg["lexical_jaccard"]:
                return e["design_id"], f"lexical overlap {j:.2f}"
            c = cosine(vec, self._vector(e["design_id"], e["signature"]))
            if c >= dcfg["semantic_cosine"]:
                return e["design_id"], f"semantic similarity {c:.3f}"
        return None

    def add(self, d, status="active"):
        e = {"design_id": d["design_id"], "primary_category": d["primary_category"], "summary": d["summary"],
             "instruction": d["instruction"], "structure": d.get("structure"), "structure_key": list(structure_key(d)),
             "signature": signature_text(d), "pairing": d.get("pairing"), "run": self.run_name, "status": status}
        self.entries[d["design_id"]] = e
        append_jsonl(self.path, e)

    def set_status(self, design_id, status):
        if design_id in self.entries and self.entries[design_id].get("status") != status:
            e = {**self.entries[design_id], "status": status}
            self.entries[design_id] = e
            append_jsonl(self.path, e)
