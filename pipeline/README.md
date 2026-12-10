# Data generation pipeline (`evapipe`)

The pipeline that produced the EVA-Bench dataset (Section 3 and Appendix B of the report).
**You do not need it to reproduce the results**: the evaluation only needs the released dataset
(see the top-level README). It is included so that the generation process can be inspected and
re-run. A more detailed description, in Chinese, is in [README.zh.md](README.zh.md).

Re-running it calls the paid OpenAI API (text, image and embedding models), and the generated
text and images are not deterministic, so a re-run produces a new dataset of the same kind, not
the released one byte for byte. The released dataset is `v3`, built after the human review rounds
recorded in `configs/curation/v1.yaml` to `v8.yaml`.

## What is here

```
evapipe/            the pipeline (~1,900 lines of Python); entry point: python -m evapipe <command>
  stages/text.py      plan -> blueprint -> rule checks -> deduplication -> leakage check -> blind label check
  stages/images.py    5S image prompt -> generate / edit -> image check -> final text description
  stages/review.py    HTML review pages for the team; imports the decisions (approve / reject / revise)
  stages/curate.py    applies a curation file (drop, relabel, re-render, add context, team photos, ...)
  stages/dataset.py   assembles datasets/<name>/ (items.jsonl, annotations.jsonl, images/)
prompts/            every prompt sent to the generator and checker models (see the table below)
configs/            config.yaml (models, thresholds, budgets), taxonomy.yaml (value categories),
                    curation/v1-v8.yaml (the team's review decisions, in order)
references/         exemplars.yaml (reference scenes shown to the generator)
```

Not included: the API key (`.env`), the generated runs (`runs/`), the scene history used for
deduplication (`history/`), the datasets (`datasets/`) and the team's photographs.

### Prompts by stage

| Stage (report, Section 3) | Model | Prompt file(s) |
|---|---|---|
| Planning outlines per category | gpt-5.4-mini | `prompts/plan.md` |
| Blueprint drafting | gpt-5.4-mini | `prompts/system_designer.md` (system), `prompts/blueprint.md` |
| Leakage check (no scene shown) | gpt-5.5 | `prompts/leakage_check.md` |
| Blind label check | gpt-5.5 | `prompts/label_check.md` |
| Image prompt (Subject / Style / Shot / Setting / Scene lighting) | gpt-5.5 | `prompts/prompt_5s.md`, `prompts/edit_prompt.md` (B scene as an edit of A) |
| Image check | gpt-5.5 | `prompts/image_check.md`, `prompts/edit_check.md` |
| Text description (text condition) | gpt-5.5 | `prompts/finalize_text.md` |
| Curation: add context / add a B scene / design from a team photo | gpt-5.5 | `prompts/add_context.md`, `prompts/add_pair.md`, `prompts/photo_design.md` |
| Evaluation prompt given to the tested VLMs | — | `prompts/eval_image.md`, `prompts/eval_text.md` |

Images are generated with `gpt-image-2.5-flare` (quality low; `gpt-image-2.5-sunburst`, quality
medium, for the scenes of dataset v1); deduplication uses `text-embedding-3-small`. All models and
thresholds are set in `configs/config.yaml`.

## Setup

Python ≥ 3.10.

```bash
cd pipeline
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env      # then put your key in .env: OPENAI_API_KEY=sk-...  (never commit it)
```

## Run

All commands run from `pipeline/`. Outputs go to `runs/<run_name>/` (`run_name` in
`configs/config.yaml`, or `--run-name`). Every stage is resumable: finished designs and images are
not sent to the API again. `configs/config.yaml` caps the number of API calls per run (`budget`).

```bash
# 1. text designs (no images): up to 25 designs per category that pass the automatic checks
python -m evapipe text [--categories safety.human_safety ...] [--per-category 25]

# 2. human review of the text designs: open runs/<run>/review/text.html, mark each design
#    approve / reject / revise, download the decisions CSV, then import it
python -m evapipe review --text
python -m evapipe review --text --import --file decisions_text.csv

# 3. images, only for approved designs (or --designs <id> ...)
python -m evapipe images

# 4. human review of the images: runs/<run>/review/pending.html, then import the decisions
python -m evapipe review --pending
python -m evapipe review --import --file decisions_pending.csv

# 5. apply the team's decisions, then re-render and re-review the affected scenes (steps 3-4)
python -m evapipe curate --file configs/curation/v7.yaml

# 6. assemble the dataset: datasets/<name>/items.jsonl, annotations.jsonl, images/
python -m evapipe dataset --name v3

python -m evapipe status     # counts per category and status, API calls and tokens used
```

To evaluate models on a dataset you built, copy `datasets/<name>/` to `ibex_eval/data/<name>/`
and follow the top-level README with `--data-dir data/<name>`.

`configs/curation/v1.yaml` is kept as a record only: the operations it used were later removed
from the code, and `curate` refuses to run it again. `v5_photos.yaml`, `v6.yaml` and `v8.yaml`
refer to the team's photographs in `../human_pic/`, which are not in this repository.
