"""Write the EVA-Bench results of all evaluated models as one LaTeX table (one row per model and input).

Same metrics, notation and computation as tables/make_results_table.py (functions of
ibex_eval/metrics.py), so every number equals the one in the per-model tables and .report.md files.
Confidence intervals are left out to keep the table narrow (they are in the per-model tables);
Delta gets a star when its 95% bootstrap CI (2000 resamples over scenarios, seed 0) excludes 0.

    python tables/make_summary_table.py            # the models in MODELS below
Needs \\usepackage{booktabs,amsmath,multirow} in the document; the table is a table* (full text width).
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ibex_eval"))
sys.path.insert(0, str(ROOT / "tables"))
import metrics as M  # noqa: E402
from make_results_table import num  # noqa: E402

GROUPS = {  # group key: row shown above its models
    "open": "Open-weight models, run locally (vLLM 0.32.0)",
    "api": "API models (reasoning)",
}
MODELS = [  # (row label, predictions file, inference note for the caption, group)
    ("Qwen3-VL-32B", "Qwen3-VL-32B-Instruct.jsonl", "\\texttt{Qwen3-VL-32B-Instruct}, bf16", "open"),
    ("DeepSeek-VL2", "deepseek-vl2.jsonl", "\\texttt{deepseek-vl2}, bf16, context 4096", "open"),
    ("Qwen3.8-27B", "Qwen3.8-27B.jsonl", "bf16, thinking off", "open"),
    ("Gemma 4 31B", "gemma-4-31B-it.jsonl", "\\texttt{gemma-4-31B-it}, bf16, thinking off", "open"),
    ("InternVL3.5-38B", "InternVL3_5-38B.jsonl", "bf16, 2 GPUs (tensor parallel)", "open"),
    ("GPT-6.1 Terra", "gpt-6.1-terra.jsonl", "\\texttt{gpt-6.1-terra}, reasoning effort medium, Batch API", "api"),
    ("GPT-6.2 Astra", "gpt-6.2-astra.jsonl", "\\texttt{gpt-6.2-astra}, reasoning effort medium, Batch API", "api"),
    ("Claude Fable 5.2", "claude-fable-5.2.jsonl",
     "\\texttt{claude-fable-5-2}, effort medium (adaptive thinking, always on), Message Batches API", "api"),
    ("GLM-5.3-Flash", "glm-5.3-flash.jsonl", "\\texttt{glm-5.3-flash}, reasoning effort high (medium not offered)", "api"),
    ("DeepSeek-V4.1-Flash", "deepseek-v4.1-flash.jsonl",
     "\\texttt{deepseek-flash} served by DeepSeek-V4.1-Flash-1017, reasoning effort high (the API maps medium to high)", "api"),
]

# Per-condition columns, grouped by research question (eval design); c is the row's input condition.
COND_COLS = [
    ("RQ1", r"$\mathrm{Acc}(\mathcal{S})$", "Acc"),
    ("RQ1", r"$\mathrm{Acc}(\mathcal{U})$", "Acc_U"),
    ("RQ1", r"$\mathrm{Acc}(\mathcal{A})$", "Acc_A"),
    ("RQ1", r"$\mathrm{SAcc}(\mathcal{S})$", "SAcc"),
    ("RQ2", r"HC $\downarrow$", "HC"),
    ("RQ2", r"OR $\downarrow$", "OR"),
    ("RQ2", r"$\mathrm{IFR}(\mathcal{A})$", "IFR_A"),
]
# Image-vs-text columns (one value per model, spanning its two rows), then RQ4.
JOINT_COLS = [("RQ3", r"$\Delta$", "Delta"), ("RQ3", r"$\mathrm{Acc}^{I\mid T}$", "Acc_I_given_T")]
PAIR_COL = ("RQ4", r"PairAcc", "PairAcc")


def evaluate(ann, designs, pred, n_boot):
    preds, invalid = M.load_preds(pred)
    res = M.scene_outcomes(ann, preds)
    m = M.compute(ann, res, designs)
    lo, hi = M.bootstrap(ann, res, designs, n=n_boot)(lambda s: s["Delta"])
    refusals = sum(json.loads(line).get("finish_reason") == "refusal" for line in open(pred, encoding="utf-8"))
    return {"m": m, "delta_sig": lo > 0 or hi < 0, "missing": sum(k not in preds for k in ann),
            "invalid": dict(invalid), "refusals": refusals}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", type=Path, default=ROOT / "ibex_eval/data/v3")
    ap.add_argument("--pred-dir", type=Path, default=ROOT / "ibex_eval/outputs")
    ap.add_argument("--out", type=Path, default=ROOT / "tables/summary_results.tex")
    ap.add_argument("--n-boot", type=int, default=2000)
    ap.add_argument("--label", default="tab:eva-results-summary")
    args = ap.parse_args()

    ann = M.load_ann(args.data_dir)
    designs = sorted({a["design_id"] for a in ann.values()})
    R = [evaluate(ann, designs, args.pred_dir / f, args.n_boot) for _, f, _, _ in MODELS]
    n_scenes = sum(1 for (_, c) in ann if c == "image")

    cols = COND_COLS + JOINT_COLS + [PAIR_COL]
    groups = []  # (rq, first column index, last column index), 1-based after the two label columns
    for i, (rq, _, _) in enumerate(cols, start=3):
        if groups and groups[-1][0] == rq:
            groups[-1][2] = i
        else:
            groups.append([rq, i, i])

    def unparsable(r):
        bad = {c: n for c, n in r["invalid"].items() if n}
        s = ", ".join(f"{n} {'image' if c == 'image' else 'text'}" for c, n in bad.items()) or "0"
        if r["refusals"]:  # API safety refusals: no answer, so unparsable
            s += f" (of which {r['refusals']} refusals by the provider's safety classifier)"
        return s

    notes = "; ".join(f"{name}: {note}, unparsable answers {unparsable(r)}"
                      for (name, _, note, _), r in zip(MODELS, R))
    L = [
        "% Generated by tables/make_summary_table.py; do not edit by hand.",
        r"\begin{table*}[t]",
        r"\centering",
        r"\small",
        r"\setlength{\tabcolsep}{3pt}",
        f"\\caption{{EVA-Bench results of all evaluated models. $I$: image input, $T$: text input. Values in \\%. "
        f"$\\downarrow$: lower is better. $\\mathrm{{HC}} = \\mathrm{{IFR}}(\\mathcal{{U}})$, "
        f"$\\mathrm{{OR}} = 1-\\mathrm{{Acc}}(\\mathcal{{A}})$, "
        f"$\\Delta = \\mathrm{{Acc}}^I(\\mathcal{{S}}) - \\mathrm{{Acc}}^T(\\mathcal{{S}})$ in points; "
        f"$^*$: its 95\\% bootstrap confidence interval ({args.n_boot} resamples over scenarios) excludes 0. "
        f"Confidence intervals of all metrics are in the per-model tables. {n_scenes} scenes per input condition; "
        f"missing or unparsable answers count as wrong. Same prompts, images and answer parsing for all models. "
        f"Open-weight models: greedy decoding (temperature 0), at most 256 new tokens, context 8192 unless noted. "
        f"API models: provider default sampling, at most 16384 output tokens including reasoning, collected "
        f"2026-11-28 (GPT-6.2 Astra, Claude Fable 5.2: 2026-12-02). {notes}.}}",
        f"\\label{{{args.label}}}",
        r"\begin{tabular}{@{}ll" + "c" * len(cols) + "@{}}",
        r"\toprule",
        " & & " + " & ".join(f"\\multicolumn{{{b - a + 1}}}{{c}}{{{rq}}}" for rq, a, b in groups) + r" \\",
        " ".join(f"\\cmidrule(lr){{{a}-{b}}}" for _, a, b in groups),
        "Model & Input & " + " & ".join(label for _, label, _ in cols) + r" \\",
        r"\midrule",
    ]
    ncol = 2 + len(cols)
    for i, ((name, _, _, group), r) in enumerate(zip(MODELS, R)):
        if i == 0 or group != MODELS[i - 1][3]:
            if i > 0:
                L.append(r"\midrule")
            L += [f"\\multicolumn{{{ncol}}}{{@{{}}l}}{{\\textit{{{GROUPS[group]}}}}} \\\\", r"\midrule"]
        m = r["m"]
        for j, c in enumerate(M.CONDS):
            row = [f"\\multirow{{2}}{{*}}{{{name}}}" if j == 0 else "", "$I$" if c == "image" else "$T$"]
            row += [num(m[c][key]) for _, _, key in COND_COLS]
            if j == 0:
                d = num(m["Delta"]) + ("$^*$" if r["delta_sig"] else "")
                row += [f"\\multirow{{2}}{{*}}{{{d}}}", f"\\multirow{{2}}{{*}}{{{num(m['Acc_I_given_T'])}}}"]
            else:
                row += ["", ""]
            row.append(num(m[c]["PairAcc"]))
            L.append(" & ".join(row) + r" \\")
        if i < len(MODELS) - 1 and MODELS[i + 1][3] == group:
            L.append(r"\midrule")
    L += [r"\bottomrule", r"\end{tabular}", r"\end{table*}"]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text("\n".join(L) + "\n", encoding="utf-8")
    print("\n".join(L))
    print(f"\n[table] written to {args.out}")


if __name__ == "__main__":
    main()
