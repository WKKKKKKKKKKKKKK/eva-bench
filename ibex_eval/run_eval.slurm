#!/bin/bash
#SBATCH --job-name=eva-eval
#SBATCH --gres=gpu:a100:1
#SBATCH --cpus-per-task=8
#SBATCH --mem=64G
#SBATCH --time=03:00:00
#SBATCH --output=logs/%x-%j.out
#
# Submit from the ibex_eval/ folder:
#   sbatch run_eval.slurm                                          # full run (582 items)
#   EXTRA_ARGS="--limit 10" sbatch --time=00:40:00 run_eval.slurm  # smoke test (10 image + 10 text items)
#   MODEL=Qwen/Qwen3-VL-8B-Instruct sbatch run_eval.slurm          # another model
#
# Without MODEL, the model follows the GPU this job lands on:
#   >= 70 GB (A100 80GB): Qwen3-VL-32B-Instruct (bf16); otherwise (A100 40GB): its FP8 version.
set -euo pipefail
cd "$SLURM_SUBMIT_DIR"
mkdir -p logs outputs

EVA_ENV="${EVA_ENV:-/ibex/user/$USER/eva_env}"
export HF_HOME="${HF_HOME:-/ibex/user/$USER/hf_cache}"
source "$EVA_ENV/bin/activate"

# -i 0 instead of "| head -1": with 2+ GPUs head closes the pipe early and pipefail kills the job (SIGPIPE)
GPU_MEM=$(nvidia-smi -i 0 --query-gpu=memory.total --format=csv,noheader,nounits)
if [ -z "${MODEL:-}" ]; then
  if [ "$GPU_MEM" -ge 70000 ]; then
    MODEL=Qwen/Qwen3-VL-32B-Instruct
  else
    MODEL=Qwen/Qwen3-VL-32B-Instruct-FP8
  fi
fi
OUT="outputs/$(basename "$MODEL").jsonl"
echo "[job] node $(hostname), GPU memory ${GPU_MEM} MiB, model ${MODEL}, output ${OUT}"

python run_eval.py --data-dir data/v3 --model "$MODEL" --out "$OUT" ${EXTRA_ARGS:-}
