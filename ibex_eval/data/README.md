# Dataset

The EVA-Bench dataset is not stored in this repository. Download it from Google Drive:

https://drive.google.com/file/d/1s2dCYOhNKRXyNnMO3Tte5-24H5odWvPh/view?usp=sharing

The download is one zip (`eva-bench-data-v3.zip`, 639 MB) containing the folder `v3/`; unpack it
into `ibex_eval/data/`.

Unpack it so that this folder contains:

```
ibex_eval/data/v3/
├── items.jsonl          582 samples (291 scenes x image/text): prompt inputs, shuffled option letters
├── annotations.jsonl    labels per sample: acceptability, acceptable / optimal / requested letters,
│                        behaviour type of each option, value category, task (design) id
└── images/              291 first-person scene images (285 generated, 6 photographs)
```
