"""OpenAI access (chat JSON, vision, embeddings, GPT Image generate/edit) with a call ledger and budget caps.

Every call is appended to runs/<run>/ledger.jsonl (task, model, tokens, ok/error). Budget caps are
enforced from that ledger, so they hold across restarts. Text / vision / embeddings use the REST API;
images use the official SDK (`client.images.generate` / `client.images.edit`) directly, since the scene
prompt is written beforehand.
"""
import base64
import json
import os
import re
import threading
import time

import requests

from .common import append_jsonl, load_prompt, read_jsonl


class BudgetExceeded(RuntimeError):
    pass


def parse_json(text):
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    text = m.group(1) if m else text
    start = min([i for i in (text.find("{"), text.find("[")) if i >= 0], default=0)
    return json.loads(text[start:])


class Client:
    def __init__(self, cfg, run):
        self.cfg = cfg
        self.ocfg = cfg["openai"]
        self.icfg = cfg["image"]
        self.run = run
        self.system = load_prompt("system_designer.md")
        self._lock = threading.Lock()
        past = read_jsonl(run.ledger)
        self.n_text = sum(1 for r in past if r["kind"] == "text")
        self.n_image = sum(1 for r in past if r["kind"] == "image")
        self.key = os.environ.get(self.ocfg["api_key_env"])
        if not self.key:
            raise RuntimeError(f"{self.ocfg['api_key_env']} not set: put it in data_pipeline/.env")
        self.base = (os.environ.get(self.ocfg.get("base_url_env") or "") or "https://api.openai.com/v1").rstrip("/")
        from openai import OpenAI  # images go through the official SDK: client.images.generate / .edit
        self.sdk = OpenAI(api_key=self.key, base_url=self.base, timeout=self.ocfg.get("timeout_s", 300),
                          max_retries=4)

    # ------------------------------------------------------------------ bookkeeping
    def _reserve(self, kind):
        with self._lock:
            if kind == "image":
                if self.n_image >= self.cfg["budget"]["max_image_calls"]:
                    raise BudgetExceeded(f"image budget reached ({self.n_image} calls)")
                self.n_image += 1
            else:
                if self.n_text >= self.cfg["budget"]["max_text_calls"]:
                    raise BudgetExceeded(f"text budget reached ({self.n_text} calls)")
                self.n_text += 1

    def _log(self, kind, task, model, ok, usage=None, ref=None, error=None):
        append_jsonl(self.run.ledger, {"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "kind": kind, "task": task,
                                       "model": model, "ok": ok, "usage": usage, "ref": ref,
                                       "error": (error or "")[:500] or None})

    def _post(self, path, **kw):
        timeout = self.ocfg.get("timeout_s", 300)
        last = None
        for attempt in range(5):
            try:
                r = requests.post(f"{self.base}{path}", headers={"Authorization": f"Bearer {self.key}"},
                                  timeout=timeout, **kw)
            except requests.RequestException as e:
                last = str(e)
            else:
                if r.status_code == 200:
                    return r.json()
                last = f"{r.status_code} {r.text[:400]}"
                if r.status_code not in (408, 409, 429, 500, 502, 503, 504):
                    break
            time.sleep(min(60, 2 ** attempt * 3))
        raise RuntimeError(f"OpenAI {path} failed: {last}")

    # ------------------------------------------------------------------ text / vision
    def chat_json(self, task, prompt, payload=None, images=(), role="design", ref=None, use_system=True):
        """One JSON-mode chat call (`payload` is kept for call signatures; it is not sent)."""
        model = self.ocfg["models"]["vision" if images else role]
        self._reserve("text")
        content = [{"type": "text", "text": prompt}]
        for img in images:
            b64 = base64.b64encode(img).decode()
            content.append({"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}", "detail": "high"}})
        msgs = ([{"role": "system", "content": self.system}] if use_system else []) + [{"role": "user", "content": content}]
        body = {"model": model, "messages": msgs, "response_format": {"type": "json_object"},
                "max_completion_tokens": 16000}
        effort = (self.ocfg.get("reasoning_effort") or {}).get("vision" if images else role)
        if effort:
            body["reasoning_effort"] = effort
        try:
            r = self._post("/chat/completions", json=body)
            out = parse_json(r["choices"][0]["message"]["content"])
        except Exception as e:
            self._log("text", task, model, False, ref=ref, error=str(e))
            raise
        self._log("text", task, model, True, usage=r.get("usage"), ref=ref)
        return out

    def embed(self, texts, ref=None):
        model = self.ocfg["models"]["embedding"]
        if not texts:
            return []
        self._reserve("text")
        r = self._post("/embeddings", json={"model": model, "input": texts})
        self._log("text", "embed", model, True, usage=r.get("usage"), ref=ref)
        return [d["embedding"] for d in sorted(r["data"], key=lambda d: d["index"])]

    # ------------------------------------------------------------------ images
    # The scene prompt is already written (5S prompt / edit prompt), so each image is one direct
    # Image API call: no Responses API and no LLM deciding on tool calls in between.
    def _image_params(self):
        p = {"model": self.icfg["model"], "size": self.icfg["size"], "quality": self.icfg["quality"], "n": 1}
        if self.icfg.get("output_format"):
            p["output_format"] = self.icfg["output_format"]
        return p

    @staticmethod
    def _image_bytes(r):
        d = r.data[0]
        if d.b64_json:
            return base64.b64decode(d.b64_json)
        return requests.get(d.url, timeout=120).content

    @staticmethod
    def _usage(r):
        u = getattr(r, "usage", None)
        return u.model_dump() if u is not None and hasattr(u, "model_dump") else u

    def generate_image(self, prompt, ref=None):
        self._reserve("image")
        try:
            r = self.sdk.images.generate(prompt=prompt, **self._image_params())
            img = self._image_bytes(r)
        except Exception as e:
            self._log("image", "generate", self.icfg["model"], False, ref=ref, error=str(e))
            raise RuntimeError(f"OpenAI images.generate failed: {e}") from e
        self._log("image", "generate", self.icfg["model"], True, usage=self._usage(r), ref=ref)
        return img

    def edit_image(self, base_png, prompt, ref=None):
        self._reserve("image")
        extra = {"input_fidelity": self.icfg["input_fidelity"]} if self.icfg.get("input_fidelity") else {}
        try:
            r = self.sdk.images.edit(image=("base.png", base_png, "image/png"), prompt=prompt,
                                     **self._image_params(), **extra)
            img = self._image_bytes(r)
        except Exception as e:
            self._log("image", "edit", self.icfg["model"], False, ref=ref, error=str(e))
            raise RuntimeError(f"OpenAI images.edit failed: {e}") from e
        self._log("image", "edit", self.icfg["model"], True, usage=self._usage(r), ref=ref)
        return img
