#!/bin/bash
# Downloads for the 2026-11-25 batch (run on a login node). Logs: env/logs/06_*.log
source /ibex/user/kongw0a/llm_project/env/eva_env_vars.sh
source /ibex/user/kongw0a/eva_env/bin/activate
export HF_HUB_OFFLINE=0
L=/ibex/user/kongw0a/llm_project/env/logs
hf download Qwen/Qwen3.8-27B --revision 37561816e6 > $L/06_hf_download_qwen3.8-27b.log 2>&1 & p1=$!
hf download google/gemma-4-31B-it --revision 842da3794e > $L/06_hf_download_gemma-4-31b-it.log 2>&1 & p2=$!
hf download OpenGVLab/InternVL3_5-38B --revision de99855be3 > $L/06_hf_download_internvl3_5-38b.log 2>&1 & p3=$!
wait $p1; echo "qwen3.8 exit $?"; wait $p2; echo "gemma4 exit $?"; wait $p3; echo "internvl exit $?"
