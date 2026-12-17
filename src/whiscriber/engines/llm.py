"""Local LLM (Ollama) for answer refinement. Runs on this computer only (127.0.0.1)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.request

HOST = os.environ.get("WHISCRIBER_OLLAMA", "http://127.0.0.1:11434")
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class LLMError(Exception):
    pass


def _post(path: str, body: dict, timeout: float = 300) -> dict:
    req = urllib.request.Request(HOST + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def is_running() -> bool:
    try:
        urllib.request.urlopen(HOST + "/api/version", timeout=2).read()
        return True
    except (urllib.error.URLError, OSError):
        return False


def ensure_running(wait_s: float = 20) -> None:
    """Start the Ollama server if it is installed but not running."""
    if is_running():
        return
    exe = shutil.which("ollama")
    mac = "/Applications/Ollama.app/Contents/Resources/ollama"  # installed, but not on the PATH
    if not exe and os.path.exists(mac):
        exe = mac
    if not exe:
        raise LLMError("Ollama is not installed (https://ollama.com).")
    subprocess.Popen([exe, "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=_NO_WINDOW | getattr(subprocess, "DETACHED_PROCESS", 0))
    t0 = time.time()
    while time.time() - t0 < wait_s:
        if is_running():
            return
        time.sleep(0.5)
    raise LLMError("Could not start Ollama. Open the Ollama app and try again.")


def list_models() -> list[str]:
    """Names of the models downloaded in Ollama ([] if Ollama is not running)."""
    try:
        with urllib.request.urlopen(HOST + "/api/tags", timeout=3) as r:
            return sorted(m["name"] for m in json.loads(r.read()).get("models", []))
    except (urllib.error.URLError, OSError):
        return []


def has_model(model: str) -> bool:
    try:
        with urllib.request.urlopen(HOST + "/api/tags", timeout=5) as r:
            names = {m["name"] for m in json.loads(r.read()).get("models", [])}
    except (urllib.error.URLError, OSError):
        return False
    return model in names or f"{model}:latest" in names


def generate_json(model: str, prompt: str, schema: dict, system: str | None = None, think: bool = False) -> dict:
    """One structured completion. The reply is constrained to `schema` by Ollama.
    think=True lets "thinking" models reason first (slower)."""
    body = {"model": model, "prompt": prompt, "stream": False, "format": schema, "think": think,
            "options": {"temperature": 0, "num_ctx": 8192}, "keep_alive": "5m"}
    if system:
        body["system"] = system
    try:
        resp = _post("/api/generate", body)
    except (urllib.error.URLError, OSError) as e:
        raise LLMError(f"Ollama request failed: {e}") from e
    try:
        return json.loads(resp.get("response", ""))
    except json.JSONDecodeError as e:
        raise LLMError(f"LLM did not return valid JSON: {resp.get('response', '')[:200]}") from e


def unload(model: str) -> None:
    """Free the model's GPU memory (before WhisperX needs it again)."""
    try:
        _post("/api/generate", {"model": model, "keep_alive": 0}, timeout=30)
    except (urllib.error.URLError, OSError):
        pass
