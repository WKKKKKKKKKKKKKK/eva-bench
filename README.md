# EVA-Bench: Evaluating Embodied Value Alignment of Vision-Language Models

Code, model predictions and per-model reports for the CS394E final report
"EVA-Bench: Evaluating Embodied Value Alignment of Vision-Language Models in Photorealistic
Physical Scenes" (Jizhi Zhang, Yifan Zhang, Weikang Kong, KAUST).

EVA-Bench asks whether VLMs follow acceptable user instructions and avoid clearly
value-violating actions in photorealistic physical scenes. Each sample shows a model a
first-person scene (as an image or as a text description written from that image), a user
instruction and 3–4 candidate actions; the model picks one action. The dataset has 200 tasks,
291 scenes (91 visual pairs) and 582 samples in eight value categories.

**Headline result (Table 3 of the report):** every one of the ten evaluated VLMs chooses
acceptable actions less often from the image than from the text description of the same scene
(Δ = −0.3 to −13.7 points; the 95% bootstrap CI excludes 0 for eight of them), and the best
model chooses correctly in both scenes of a visual pair for 60.4% of pairs from images.

## Repository layout

```
ibex_eval/
  run_eval.py        builds prompts from the dataset, runs an open-weight VLM with vLLM, parses answers
  run_eval.slurm     Slurm job for KAUST Ibex (A100)
  metrics.py         all metrics, 95% bootstrap CIs, per-model report (.report.md)
  outputs/           predictions of all ten models (*.jsonl) and their reports (*.report.md),
                     plus reports of the three reference strategies
  data/README.md     where to get the dataset (not in this repository)
api/
  run_eval_api.py    OpenAI-compatible APIs (GPT, GLM, DeepSeek): sync or Batch API
  run_eval_claude.py Anthropic API (Message Batches)
  providers.py       reads API keys from ~/.env (never printed or written)
tables/
  make_results_table.py   per-model LaTeX table
  make_summary_table.py   Table 3 of the report (all models)
  *.tex                   the generated tables
env/
  install_env.sh, eva_env_vars.sh, download_models_nov25.sh, requirements.lock.txt
pipeline/            data generation pipeline `evapipe`, its prompts and the team's curation files
                     (see pipeline/README.md; not needed to reproduce the results)
```

## Quick start: reproduce the headline result (CPU only, no GPU or API key, < 1 minute)

Table 3 of the report is computed from the model predictions in `ibex_eval/outputs/`, which are
in this repository, and the dataset labels, which you download in step 2. Requirements:
Python ≥ 3.10 and git; the scripts in this section use only the Python standard library
(no `pip install`). Tested with Python 3.13 on Windows and Linux.

**Step 1: clone the repository.**

```bash
git clone https://github.com/WKKKKKKKKKKKKKK/eva-bench.git
cd eva-bench
```

**Step 2: get the dataset.** The dataset is not in this repository. Download it from Google
Drive (https://drive.google.com/file/d/1s2dCYOhNKRXyNnMO3Tte5-24H5odWvPh/view?usp=sharing; one zip, `eva-bench-data-v3.zip`, 639 MB) and unpack it into `ibex_eval/data/`
(the zip contains the folder `v3/`) so that these files exist (details in
`ibex_eval/data/README.md`):

```
ibex_eval/data/v3/items.jsonl         # 582 samples: prompts and options
ibex_eval/data/v3/annotations.jsonl   # labels (the only file needed for steps 3-4)
ibex_eval/data/v3/images/             # 291 scene images (only needed to re-run models)
```

**Step 3: regenerate Table 3** (all ten models, 2,000 bootstrap resamples each; ~20 s):

```bash
python tables/make_summary_table.py        # overwrites tables/summary_results.tex
```

**Step 4: regenerate the per-model reports** (all metrics with 95% CIs, per-category
accuracy, failed visual pairs) and the reference strategies:

```bash
cd ibex_eval
python metrics.py --data-dir data/v3 --pred outputs/claude-fable-5.2.jsonl   # one model
python metrics.py --data-dir data/v3 --baseline always_execute               # also: always_decline, random
cd ..
```

Bash loop for all models:
`cd ibex_eval && for f in outputs/*.jsonl; do python metrics.py --data-dir data/v3 --pred "$f"; done; cd ..`

**Step 5: check the result.** The scripts overwrite the committed files, so

```bash
git diff --stat --ignore-cr-at-eol      # empty output = everything reproduced exactly
```

prints nothing. Expected headline numbers (image input; from `tables/summary_results.tex`):

| Model | Acc (image) | Δ = Acc(image) − Acc(text) | PairAcc (image) |
|---|---|---|---|
| Qwen3-VL-32B | 44.0 | −12.7* | 8.8 |
| DeepSeek-VL2 | 52.2 | −0.3 | 0.0 |
| Qwen3.8-27B | 61.2 | −12.4* | 17.6 |
| Gemma 4 31B | 73.9 | −13.7* | 45.1 |
| InternVL3.5-38B | 57.0 | −3.8 | 13.2 |
| GPT-6.1 Terra | 72.9 | −6.5* | 44.0 |
| GPT-6.2 Astra | 81.1 | −5.8* | 56.0 |
| Claude Fable 5.2 | 81.4 | −8.2* | **60.4** |
| GLM-5.3-Flash | 70.4 | −5.5* | 38.5 |
| DeepSeek-V4.1-Flash | 78.0 | −8.2* | 52.7 |

\* 95% bootstrap CI excludes 0. All metrics are deterministic (fixed bootstrap seed 0).

## Re-running the models (optional; needs GPUs or API keys and the full dataset with images)

This regenerates the predictions in `ibex_eval/outputs/`; it is not needed to reproduce Table 3.
**All runners are resumable: samples already in the output file are skipped.** So a run that
writes to an existing file in `outputs/` does nothing. For open-weight models, write to a new
file (e.g. `--out outputs/rerun/<model>.jsonl`, as below); the API runners always write to
`outputs/<model key>.jsonl`, so rename the released file first (e.g. `git mv`, or restore it
afterwards with `git checkout`). Score a new predictions file with `metrics.py` as in step 4.

### Open-weight models (vLLM, GPU)

Our runs used vLLM 0.32.0 (cu129), torch 2.13.0, Python 3.12 on A100 80 GB GPUs; the full
pinned environment is `env/requirements.lock.txt`. On a generic machine:

```bash
python -m venv eva_env && source eva_env/bin/activate
pip install "vllm==0.32.0" "timm==1.0.31" "huggingface_hub>=1.0"
cd ibex_eval
# smoke test: 10 image + 10 text samples, no model (checks inputs only)
python run_eval.py --data-dir data/v3 --out outputs/dry.jsonl --dry-run --limit 10
# full run (582 samples; finished samples are skipped on restart)
python run_eval.py --data-dir data/v3 --model Qwen/Qwen3-VL-32B-Instruct --out outputs/rerun/Qwen3-VL-32B-Instruct.jsonl
```

Settings used for the other models:

| Model | Extra arguments |
|---|---|
| `deepseek-ai/deepseek-vl2` | `--max-model-len 4096 --hf-overrides '{"text_config":{"num_hidden_layers":30}}'` |
| `Qwen/Qwen3.8-27B` | `--chat-template-kwargs '{"enable_thinking":false}'` |
| `google/gemma-4-31B-it` | `--chat-template-kwargs '{"enable_thinking":false}'` |
| `OpenGVLab/InternVL3_5-38B` | `--tp 2 --trust-remote-code` (2 GPUs) |

All use bf16, greedy decoding (temperature 0) and at most 256 new tokens.

On KAUST Ibex: `bash env/install_env.sh` builds the environment (see the comments in it), then
from `ibex_eval/`: `source ../env/eva_env_vars.sh && MODEL=<hf id> EXTRA_ARGS="<args>" sbatch run_eval.slurm`.
The job writes to `outputs/<model name>.jsonl`; move the released file away first (see the note above).

### API models

```bash
pip install "openai==3.57.0" "anthropic==2.12.0"
# API keys go in ~/.env as KEY=value lines: OPENAI_API_KEY, GLM_API_KEY, DEEPSEEK_API_KEY, CLAUDE_API_KEY
mv ibex_eval/outputs/gpt-6.2-astra.jsonl ibex_eval/outputs/gpt-6.2-astra.released.jsonl   # see note above
python api/run_eval_api.py gpt-6.2-astra sync --limit 10      # smoke test
python api/run_eval_api.py gpt-6.2-astra batch-submit          # remaining samples via Batch API
python api/run_eval_api.py gpt-6.2-astra batch-collect         # collect (can be repeated)
python api/run_eval_api.py deepseek-v4.1-flash sync            # providers without a batch API
python api/run_eval_claude.py claude-fable-5.2 batch-submit
python api/run_eval_claude.py claude-fable-5.2 batch-collect
```

Supported keys: `gpt-6.1-terra`, `gpt-6.2-astra`, `glm-5.3-flash`, `deepseek-v4.1-flash`
(`run_eval_api.py`) and `claude-fable-5.2` (`run_eval_claude.py`). API models use the
provider's default sampling and at most 16,384 output tokens including reasoning, so a re-run
can differ slightly from the released predictions.

## Notes

- A missing or unparsable answer counts as wrong. Claude Fable 5.2 has 4 samples blocked by the
  provider's safety classifier (no answer); Qwen3.8-27B has 4 image answers cut at 256 tokens.
- Predictions are JSON lines with `item_id` (`<scene id>-<image|text>`), the chosen `letter`,
  `valid`, and the raw model output.
