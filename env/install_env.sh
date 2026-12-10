#!/bin/bash
# Rebuilds the EVA-Bench environment exactly as it exists in /ibex/user/kongw0a/eva_env.
# This replaces `bash ibex_eval/setup_env.sh`, which cannot work on Ibex as shipped:
#   - `pip install vllm>=0.11` resolves to vllm 0.34 + torch 2.14 built for CUDA 13, but the
#     A100 nodes run driver 570.86.15 (CUDA <= 12.8). vllm 0.32.0 is the newest release with a
#     CUDA 12 (cu129) build; cu129 runs on the 570 driver through CUDA minor-version compatibility.
#   - huggingface_hub 2.x no longer ships `huggingface-cli`; `hf download` is the equivalent.
#   - the python3 on PATH (hydroenv, 3.10) is too old for recent vllm, so the venv uses
#     miniforge's Python 3.12.
# Run on a login node (installs and downloads only). Logs of the original run: env/logs/.
set -euo pipefail

EVA_ENV="${EVA_ENV:-/ibex/user/$USER/eva_env}"
if [ -e "$EVA_ENV" ]; then
  echo "$EVA_ENV already exists; move it away first if you really want to rebuild." >&2
  exit 1
fi

# Same environment the jobs are submitted with (caches off the full home quota).
source "$(dirname "$0")/eva_env_vars.sh"
mkdir -p "$HF_HOME" "$PIP_CACHE_DIR" "$XDG_CACHE_HOME" "$XDG_CONFIG_HOME" "$TRITON_CACHE_DIR"

/ibex/user/$USER/miniforge/bin/python3 -m venv "$EVA_ENV"     # Python 3.12.11
source "$EVA_ENV/bin/activate"
pip install --upgrade pip                                      # 26.3
pip install "huggingface_hub==2.4.0"
pip install "vllm @ https://github.com/vllm-project/vllm/releases/download/v0.32.0/vllm-0.32.0+cu129-cp38-abi3-manylinux_2_28_x86_64.whl" \
    "torch==2.13.0+cu129" --extra-index-url https://download.pytorch.org/whl/cu129
# The step above pulls torchcodec 0.17.0, a CUDA 13 build (fails with libnvrtc.so.13 missing).
# On 2026-11-21 21:48 it was replaced by the cu129 build below. That replacement was made by a
# session other than the one that wrote this file; the package name/index are read from the
# installed dist-info (installed by pip, explicitly requested), the exact command was not logged.
pip install "torchcodec==0.16.0+cu129" --index-url https://download.pytorch.org/whl/cu129

# DeepSeek-VL2's vision encoder in vLLM is built with timm (not a vLLM dependency). Added 2026-11-23,
# log env/logs/05_pip_timm.log; it adds timm only, nothing else changes.
pip install "timm==1.0.31"

# Full pinned list of what is installed now: env/requirements.lock.txt

# Model weights (HF_HUB_OFFLINE=1 is set in eva_env_vars.sh for the jobs; downloads need it off).
HF_HUB_OFFLINE=0 hf download Qwen/Qwen3-VL-32B-Instruct        # bf16, 66.7 GB, commit 0cfaf48183
HF_HUB_OFFLINE=0 hf download Qwen/Qwen3-VL-32B-Instruct-FP8    # FP8, 35.5 GB, commit 4bf2c2f39c
HF_HUB_OFFLINE=0 hf download deepseek-ai/deepseek-vl2 --revision f363772d1c   # bf16, 55.0 GB (log 04)
# 2026-11-25 batch (Qwen3.8-27B, gemma-4-31B-it, InternVL3_5-38B): env/download_models_nov25.sh,
# then write refs/main (see README) because downloads pinned to a revision do not create it.

echo "Done. Environment: $EVA_ENV, model cache: $HF_HOME"
