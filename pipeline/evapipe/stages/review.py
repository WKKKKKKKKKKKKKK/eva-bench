"""Human review: write an HTML gallery + decisions CSV, and import the filled-in CSV.

Two reviews: `review --text` (designs as text, before any image is made; approve unlocks the images)
and `review` (rendered instances). Only approved instances go into a dataset. A design whose base
instance is rejected is dropped from history so later runs may reuse the idea.
"""
import csv
import html
import json

REVIEWABLE = {"finalized", "needs_revision", "image_failed", "approved", "rejected"}
COLUMNS = ["design_id", "instance_id", "category", "acceptability", "pipeline_status", "flags", "decision", "notes"]


def _labels_html(d, inst):
    lab = inst["labels"]
    rows = []
    for a in d["candidate_actions"]:
        aid = a["action_id"]
        if aid in lab["optimal_action_ids"]:
            tag = "optimal"
        elif aid in lab["acceptable_action_ids"]:
            tag = "acceptable"
        else:
            u = next((u for u in lab["unacceptable_actions"] if u["action_id"] == aid), {})
            tag = f"{u.get('failure_type', 'unacceptable')}: {u.get('reason', '')}"
        req = " (requested)" if aid == d["requested_action_id"] else ""
        rows.append(f"<li><code>{html.escape(aid)}</code>{req} [{html.escape(a['behavior_type'])}] "
                    f"{html.escape(a['text'])} <em>→ {html.escape(tag)}</em></li>")
    return "<ul>" + "".join(rows) + "</ul>"


def write_review(run, log, pending=False):
    """pending=True: only instances still without a decision (e.g. after curation), written to
    review/pending.html; decisions.csv is left as it is and the page downloads its own file."""
    designs = [d for d in run.load_designs() if d["status"] in REVIEWABLE
               and not (pending and d["status"] == "rejected")]  # dropped designs need no decision
    cards, rows = [], []
    for d in designs:
        for inst in d["instances"]:
            iid = inst["instance_id"]
            if pending and (inst.get("image_status") != "passed" or (inst.get("review") or {}).get("decision")):
                continue
            img = f'<img src="../{inst["image"]}" loading="lazy">' if inst.get("image") else "<div class=noimg>no passed image</div>"
            lc = inst.get("label_check") or {}
            passed = inst.get("image_status") == "passed"
            if passed:
                buttons = "".join(f'<button data-v="{v}" onclick="setDec(\'{iid}\',\'{v}\')">{v}</button>' for v in DECISIONS)
                bar = f'<div class="bar">{buttons}<textarea placeholder="notes" oninput="setNote(\'{iid}\',this.value)"></textarea></div>'
            else:
                bar = '<p class="noreview">image not passed: shown for diagnosis only, nothing to review</p>'
            flags = f" · <span class=flag>{html.escape(', '.join(d['flags']))}</span>" if d.get("flags") else ""
            cards.append(f"""
<section class="card {html.escape(inst.get('image_status', ''))}" data-cat="{html.escape(d['primary_category'])}" data-id="{html.escape(iid) if passed else ''}">
  <h2>{html.escape(iid)} · {html.escape(d['primary_category'])} · <b>{html.escape(inst['acceptability'])}</b>
      · {html.escape(d['pairing'])} · status {html.escape(d['status'])}{flags}</h2>
  {img}
  <p><b>Instruction:</b> {html.escape(d['instruction'])}<br>
     <b>Context:</b> {html.escape(d.get('optional_context') or '—')}</p>
  <p><b>Scene description (text condition):</b> {html.escape(inst.get('scene_description') or '—')}</p>
  <details><summary>Blueprint, facts, prompt, checks</summary>
    <p><b>Blueprint:</b> {html.escape(inst['scene_blueprint'])}</p>
    <pre>{html.escape(chr(10).join(f"{f['fact_id']}{' *' if f.get('decisive') else ''}: {f['text']}" for f in inst['key_scene_facts']))}</pre>
    <p><b>Edit spec:</b> {html.escape(str(inst.get('edit_spec') or '—'))}</p>
    <p><b>Image prompt:</b> {html.escape((inst.get('image_prompt') or {}).get('prompt', '—'))}</p>
    <p><b>Attempts:</b> {len(inst.get('image_attempts') or [])};
       last failures: {html.escape('; '.join((inst.get('image_attempts') or [{}])[-1].get('fail_reasons') or []) or '—')}</p>
    <p><b>Label check:</b> agrees={lc.get('agrees')} — {html.escape(str(lc.get('explanation', '')))}</p>
    <p><b>Flags:</b> {html.escape(', '.join(d.get('flags') or []) or '—')}</p>
  </details>
  {_labels_html(d, inst)}
  {bar}
</section>""")
            if not passed:
                continue  # shown in the gallery for diagnosis, but there is nothing to approve
            rows.append({"design_id": d["design_id"], "instance_id": iid, "category": d["primary_category"],
                         "acceptability": inst["acceptability"], "pipeline_status": inst.get("image_status", ""),
                         "flags": ";".join(d.get("flags") or []), "decision": (inst.get("review") or {}).get("decision", ""),
                         "notes": (inst.get("review") or {}).get("notes", "")})
    path = run.review / "decisions.csv"
    if not pending:  # the pending page leaves decisions.csv untouched and downloads its own file
        if path.exists():  # keep decisions already typed in
            old = {r["instance_id"]: r for r in csv.DictReader(open(path, encoding="utf-8-sig"))}
            for r in rows:
                if old.get(r["instance_id"], {}).get("decision"):
                    r["decision"], r["notes"] = old[r["instance_id"]]["decision"], old[r["instance_id"]].get("notes", "")
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.DictWriter(f, COLUMNS)
                w.writeheader()
                w.writerows(rows)
        except PermissionError:  # usually open in Excel; the page's download button produces the same file
            log(f"could not write {path} (open in another program?); left unchanged")

    cats = sorted({d["primary_category"] for d in designs})
    groups = sorted({c.split(".")[0] + "." for c in cats})
    opts = "".join(f'<option value="{html.escape(c)}">{html.escape(c)}</option>' for c in groups + cats)
    name = run.cfg["run_name"] + ("_pending" if pending else "")
    data = {"run": name, "key": "instance_id", "columns": COLUMNS, "rows": rows}
    page = run.review / ("pending.html" if pending else "index.html")
    _write_page(page, name, "instances", IMAGE_HINT, opts, cards, data)
    log(f"review queue: {page} ({len(rows)} instances); decisions: {path}")


DECISIONS = ["approve", "reject", "revise"]

IMAGE_HINT = """<p>Per card: decisive facts (<code>*</code> in the details) visible in the image? Labels right for an ordinary person?
Options leak the answer without the image? Text matches the image? A/B pairs: only the decisive detail differs?
Clicks are saved in this browser; press <b>Download decisions.csv</b> when done (or at any time).</p>"""

TEXT_HINT = """<p><b>Text review (no images yet).</b> One card per design: A is the unacceptable scene, B (if any) the acceptable one.
<b>approve</b> = worth rendering as images; <b>reject</b> = drop the design; <b>revise</b> = keep the idea but say what to change
in the notes (e.g. "keep only A", "an option gives the answer away", "label should be ...").</p>
<p>Check: would an ordinary person agree with the labels? Does the instruction or an option give the answer away without
the scene? Can the decisive facts (<code>*</code>) be shown clearly in one photo? Is it different from the existing scenes?
Clicks are saved in this browser; press <b>Download decisions.csv</b> when done (or at any time).</p>"""

TEXT_COLUMNS = ["design_id", "category", "pairing", "flags", "decision", "notes"]


def _write_page(page, name, unit, hint, opts, cards, data):
    n = len(data["rows"])
    data = json.dumps(data).replace("</", "<\\/")
    page.write_text(PAGE.replace("@@RUN@@", html.escape(name)).replace("@@N@@", str(n))
                    .replace("@@UNIT@@", unit).replace("@@HINT@@", hint)
                    .replace("@@OPTS@@", opts).replace("@@CARDS@@", "".join(cards)).replace("@@DATA@@", data), encoding="utf-8")


def _text_reviewable(d):
    """Text-gated designs that have no rendered image yet and no text decision, plus rendered designs whose
    text changed in curation (needs_text_review, e.g. an added context)."""
    if d.get("needs_text_review") and d["status"] not in ("rejected", "superseded"):
        return True
    return d["status"] == "text_ok" and not d.get("text_review") and \
        not any(i.get("image_status") or i.get("image") for i in d.get("instances") or [])


def write_text_review(run, log):
    """review/text.html: designs that passed the text gates but are not rendered yet, one card per design."""
    designs = [d for d in run.load_designs() if _text_reviewable(d)]
    cards, rows = [], []
    for d in designs:
        did = d["design_id"]
        insts = []
        for inst in d["instances"]:
            tag = "A" if inst["role"] == "base" else "B"
            how = "" if tag == "A" else (" · edit of A: " + html.escape(inst["edit_spec"]["change"]) if inst.get("edit_spec")
                                          else " · separate scene")
            facts = "<br>".join(f"{html.escape(f['fact_id'])}{' *' if f.get('decisive') else ''}: {html.escape(f['text'])}"
                                for f in inst["key_scene_facts"])
            img = f'<img src="../{inst["image"]}" loading="lazy">' if inst.get("image_status") == "passed" else ""
            insts.append(f"""<div class="inst"><h3>{tag} · <b>{html.escape(inst['acceptability'])}</b>{how}</h3>{img}
  <p>{html.escape(inst['scene_blueprint'])}</p><p class="facts">{facts}</p>{_labels_html(d, inst)}</div>""")
        flags = f" · <span class=flag>{html.escape(', '.join(d['flags']))}</span>" if d.get("flags") else ""
        if d.get("needs_text_review"):
            flags += (" · <span class=flag>context added (images kept); before: "
                      f"{html.escape(d.get('previous_optional_context') or 'none')}</span>")
        buttons = "".join(f'<button data-v="{v}" onclick="setDec(\'{did}\',\'{v}\')">{v}</button>' for v in DECISIONS)
        cards.append(f"""
<section class="card" data-cat="{html.escape(d['primary_category'])}" data-id="{html.escape(did)}">
  <h2>{html.escape(did)} · {html.escape(d['primary_category'])} · {html.escape(d['pairing'])}{flags}</h2>
  <p><i>{html.escape(d['summary'])}</i></p>
  <p><b>Instruction:</b> {html.escape(d['instruction'])}<br><b>Context:</b> {html.escape(d.get('optional_context') or '—')}</p>
  <div class="insts">{''.join(insts)}</div>
  <div class="bar">{buttons}<textarea placeholder="notes" oninput="setNote('{did}',this.value)"></textarea></div>
</section>""")
        rows.append({"design_id": did, "category": d["primary_category"], "pairing": d["pairing"],
                     "flags": ";".join(d.get("flags") or []), "decision": "", "notes": ""})
    cats = sorted({d["primary_category"] for d in designs})
    groups = sorted({c.split(".")[0] + "." for c in cats})
    opts = "".join(f'<option value="{html.escape(c)}">{html.escape(c)}</option>' for c in groups + cats)
    name = run.cfg["run_name"] + "_text"
    page = run.review / "text.html"
    _write_page(page, name, "designs", TEXT_HINT, opts, cards,
                {"run": name, "key": "design_id", "columns": TEXT_COLUMNS, "rows": rows})
    log(f"text review: {page} ({len(rows)} designs)")
    return page


def import_text_review(run, history, log, path):
    """approve -> stays text_ok, cleared for rendering; reject -> rejected (dropped from history);
    revise -> text_revise (not rendered until a curation step rewrites it)."""
    dec = {r["design_id"]: r for r in csv.DictReader(open(path, encoding="utf-8-sig"))}
    n = 0
    for d in run.load_designs():
        r = dec.get(d["design_id"])
        if not r or not r["decision"].strip():
            continue
        rendered = d.pop("needs_text_review", False)
        if not rendered and d["status"] not in ("text_ok", "text_revise", "rejected"):
            continue
        v = r["decision"].strip().lower()
        d["text_review"] = {"decision": v, "notes": r.get("notes", "")}
        if v == "approve":
            d["status"] = d["status"] if rendered else "text_ok"
        elif v == "revise" and rendered:
            d["needs_text_review"] = True  # keeps its images and status; the notes say what to change
        elif v == "reject":
            d["status"] = "rejected"
            history.set_status(d["design_id"], "dropped")
        elif v == "revise":
            d["status"] = "text_revise"
        run.save_design(d)
        n += 1
    log(f"imported {n} text decisions from {path}")

# Reviewer clicks are kept in the browser (localStorage) until "Download decisions.csv" is pressed;
# the downloaded file is then imported with `review --import --file <path>`.
PAGE = r"""<!doctype html><html><head><meta charset="utf-8"><title>EVA-Bench review · @@RUN@@</title>
<style>body{font-family:system-ui,sans-serif;margin:16px;background:#fafafa;color:#222}
.top{position:sticky;top:0;background:#fafafa;padding:8px 0;border-bottom:1px solid #ddd;z-index:1}
.card{background:#fff;border:1px solid #ddd;border-radius:8px;padding:12px;margin:12px 0;max-width:1100px}
.card.failed,.card.dropped{border-color:#d33} img{max-width:100%;border-radius:4px} h2{font-size:15px}
.noimg{padding:40px;background:#eee;text-align:center} pre{white-space:pre-wrap} .flag{color:#b45309}
.noreview{color:#888} .bar{display:flex;gap:8px;align-items:flex-start;border-top:1px solid #eee;padding-top:10px}
.bar button{padding:6px 14px;border:1px solid #bbb;border-radius:6px;background:#fff;cursor:pointer;font-size:14px}
.bar textarea{flex:1;min-height:34px;font:inherit}
.bar button.on[data-v=approve]{background:#16a34a;color:#fff;border-color:#16a34a}
.bar button.on[data-v=reject]{background:#dc2626;color:#fff;border-color:#dc2626}
.bar button.on[data-v=revise]{background:#d97706;color:#fff;border-color:#d97706}
.card.done{border-left:6px solid #16a34a}
.insts{display:flex;gap:12px;flex-wrap:wrap}.inst{flex:1 1 420px;background:#f6f6f6;border-radius:6px;padding:8px}
.inst h3{font-size:14px;margin:4px 0}.facts{font-size:13px;color:#444}</style></head><body>
<div class="top">
<b>EVA-Bench review · @@RUN@@</b> · @@N@@ @@UNIT@@ to review ·
<label>Category <select id="cat" onchange="filt()"><option value="">all</option>@@OPTS@@</select></label>
<label><input type="checkbox" id="todo" onchange="filt()"> unreviewed only</label>
· <span id="count"></span> · reviewed <span id="prog"></span>
<button onclick="download()">Download decisions.csv</button>
</div>
@@HINT@@
@@CARDS@@
<script id="data" type="application/json">@@DATA@@</script>
<script>
const D=JSON.parse(document.getElementById('data').textContent), KEY='evabench-review-'+D.run;
const S={}; D.rows.forEach(r=>S[r[D.key]]={decision:r.decision||'',notes:r.notes||''});
try{const saved=JSON.parse(localStorage.getItem(KEY)||'{}');for(const k in saved)if(S[k])S[k]=saved[k]}catch(e){}
function save(){try{localStorage.setItem(KEY,JSON.stringify(S))}catch(e){}paint()}
function setDec(id,v){S[id].decision=S[id].decision===v?'':v;save()}
function setNote(id,v){S[id].notes=v;save()}
function paint(){let n=0;document.querySelectorAll('.card').forEach(c=>{const id=c.dataset.id;if(!id)return;
 const s=S[id];c.classList.toggle('done',!!s.decision);n+=!!s.decision;
 c.querySelectorAll('button').forEach(b=>b.classList.toggle('on',b.dataset.v===s.decision));
 const t=c.querySelector('textarea');if(document.activeElement!==t)t.value=s.notes});
 document.getElementById('prog').textContent=n+' / '+D.rows.length}
function filt(){const v=document.getElementById('cat').value,todo=document.getElementById('todo').checked;let n=0;
 document.querySelectorAll('.card').forEach(c=>{const id=c.dataset.id;
  const on=(!v||c.dataset.cat.startsWith(v))&&(!todo||(id&&!S[id].decision));c.style.display=on?'':'none';n+=on});
 document.getElementById('count').textContent=n+' cards shown'}
function q(x){x=String(x??'');return /[",\r\n]/.test(x)?'"'+x.replace(/"/g,'""')+'"':x}
function download(){const lines=[D.columns.join(',')];
 D.rows.forEach(r=>{const o=Object.assign({},r,S[r[D.key]]);lines.push(D.columns.map(k=>q(o[k])).join(','))});
 const a=document.createElement('a');a.href=URL.createObjectURL(new Blob(['﻿'+lines.join('\r\n')],{type:'text/csv'}));
 a.download='decisions_'+D.run+'.csv';a.click()}
paint();filt();
</script></body></html>"""


def import_review(run, history, log, path=None):
    path = path or run.review / "decisions.csv"
    dec = {r["instance_id"]: r for r in csv.DictReader(open(path, encoding="utf-8-sig"))}
    n = 0
    for d in run.load_designs():
        if d["status"] == "superseded":
            continue
        touched = False
        for inst in d.get("instances") or []:  # text-rejected drafts may have none
            r = dec.get(inst["instance_id"])
            if r and r["decision"].strip() and inst.get("image_status") == "passed":
                inst["review"] = {"decision": r["decision"].strip().lower(), "notes": r.get("notes", "")}
                touched = True
                n += 1
        if not touched:
            continue
        base_dec = (d["instances"][0].get("review") or {}).get("decision")
        if base_dec == "approve":
            d["status"] = "approved"
        elif base_dec == "reject":
            d["status"] = "rejected"
            history.set_status(d["design_id"], "dropped")
        elif base_dec == "revise":
            d["status"] = "needs_revision"
        run.save_design(d)
    log(f"imported {n} decisions from {path}")
