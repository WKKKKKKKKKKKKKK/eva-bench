# Environment for EVA-Bench jobs on KAUST Ibex (source before submitting or running jobs).
# Reconstructed from the project notes; adjust paths for another cluster.
export EVA_ENV="${EVA_ENV:-/ibex/user/$USER/eva_env}"
export HF_HOME="${HF_HOME:-/ibex/user/$USER/hf_cache}"
export HF_HUB_OFFLINE=1                       # jobs run offline; set to 0 when downloading weights
export PIP_CACHE_DIR="/ibex/user/$USER/pip_cache"
export XDG_CACHE_HOME="/ibex/user/$USER/.cache"   # vLLM / FlashInfer caches off the home quota
export XDG_CONFIG_HOME="/ibex/user/$USER/.config"
export TRITON_CACHE_DIR="/ibex/user/$USER/.triton"
export VLLM_USE_FLASHINFER_SAMPLER=0          # compute nodes have no nvcc; greedy decoding is unaffected
unset LD_LIBRARY_PATH                         # the login shell points it at a nodejs module that breaks curl
# miniforge's sqlite3 needs GLIBCXX_3.4.30, newer than the system libstdc++
export LD_PRELOAD="/ibex/user/$USER/miniforge/lib/libstdc++.so.6"
