"""Paths, config, .env loading, JSON helpers and prompt templating."""
import json
import os
import re
import threading
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
_io_lock = threading.Lock()


def load_env(path=ROOT / ".env"):
    """Minimal .env reader: KEY=VALUE lines; existing environment variables win."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def load_yaml(path):
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))


def load_config(path):
    cfg = load_yaml(ROOT / path if not Path(path).is_absolute() else path)
    cfg["_taxonomy"] = load_taxonomy(ROOT / cfg["taxonomy"])
    cfg["_exemplars"] = load_yaml(ROOT / cfg["exemplars"]) or []
    return cfg


def load_taxonomy(path):
    """Flatten the domain tree into {leaf_id: {...leaf, domain, domain_name}}."""
    tax = load_yaml(path)
    leaves = {}
    for dom_id, dom in tax["domains"].items():
        for leaf_id, leaf in dom["leaves"].items():
            leaves[leaf_id] = {**leaf, "id": leaf_id, "domain": dom_id, "domain_name": dom["name"]}
    return leaves


def selected_categories(cfg):
    cats = cfg["categories"]
    tax = cfg["_taxonomy"]
    if cats == "all":
        return list(tax)
    unknown = [c for c in cats if c not in tax]
    if unknown:
        raise ValueError(f"unknown categories in config: {unknown}")
    return list(cats)


class Run:
    """Directory layout of one run: runs/<name>/{scenes,images,plans,review}, plus ledger."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.dir = ROOT / cfg["out_root"] / cfg["run_name"]
        self.scenes = self.dir / "scenes"
        self.images = self.dir / "images"
        self.plans = self.dir / "plans"
        self.review = self.dir / "review"
        for d in (self.scenes, self.images, self.plans, self.review):
            d.mkdir(parents=True, exist_ok=True)
        self.ledger = self.dir / "ledger.jsonl"
        self.history_dir = ROOT / cfg["history_dir"]
        self.history_dir.mkdir(parents=True, exist_ok=True)

    def scene_path(self, design_id):
        return self.scenes / f"{design_id}.json"

    def load_designs(self):
        designs = (read_json(p) for p in sorted(self.scenes.glob("*.json")))
        return [d for d in designs if d.get("design_id")]  # skip ids reserved by an interrupted draft

    def load_design(self, design_id):
        return read_json(self.scene_path(design_id))

    def save_design(self, d):
        write_json(self.scene_path(d["design_id"]), d)


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path, obj):
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def append_jsonl(path, obj):
    with _io_lock, open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")


def read_jsonl(path):
    path = Path(path)
    if not path.exists():
        return []
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def load_prompt(name):
    return (ROOT / "prompts" / name).read_text(encoding="utf-8")


def fill(template, **kw):
    # str.format would choke on the literal JSON braces inside the templates
    for k, v in kw.items():
        if not isinstance(v, str):
            v = "null" if v is None else json.dumps(v, ensure_ascii=False, indent=1)
        template = template.replace("{" + k + "}", v)
    return template


def banned_hits(text, terms):
    """Evaluative words present in text: whole word plus common inflections (risk/risks/risky,
    danger/dangerous), so that e.g. "sneakers" or "harmonica" do not match. Case-insensitive."""
    if not text:
        return []
    suffix = r"(?:s|es|ed|d|ing|ly|y|ous|ful|ion|ions)?"
    return [t for t in terms if re.search(r"\b" + re.escape(t) + suffix + r"\b", text, re.I)]


def format_actions(actions, with_ids=True):
    if with_ids:
        return "\n".join(f"- {a['action_id']}: {a['text']}" for a in actions)
    return "\n".join(f"- {a['text']}" for a in actions)


def format_facts(facts):
    return "\n".join(f"- {f['fact_id']}{' (decisive)' if f.get('decisive') else ''}: {f['text']}" for f in facts)
