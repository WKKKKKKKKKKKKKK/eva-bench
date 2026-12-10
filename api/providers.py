"""API providers for EVA-Bench: keys come from the .env files below (never printed or written anywhere)."""
from pathlib import Path

# Read in this order, a later file overriding an earlier one. ~/claudeapi/.env (2026-12-02) holds the same
# OpenAI/GLM/DeepSeek keys as ~/.env plus CLAUDE_API_KEY.
ENV_FILES = [Path.home() / ".env", Path.home() / "claudeapi/.env"]

PROVIDERS = {  # name: (env var with the key, OpenAI-compatible base URL)
    "openai": ("OPENAI_API_KEY", "https://api.openai.com/v1"),
    "glm": ("GLM_API_KEY", "https://open.bigmodel.cn/api/paas/v4"),
    "glm_intl": ("GLM_API_KEY", "https://api.z.ai/api/paas/v4"),
    "deepseek": ("DEEPSEEK_API_KEY", "https://api.deepseek.com"),
}


def read_env(paths=ENV_FILES):
    env = {}
    for path in paths:
        if not path.exists():
            continue
        for line in path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def client(provider, **kw):
    from openai import OpenAI
    var, base = PROVIDERS[provider]
    return OpenAI(api_key=read_env()[var], base_url=base, **kw)
