"""Local LLM (Ollama) for answer refinement. Runs on this computer only (127.0.0.1)."""

from __future__ import annotations

import atexit
import json
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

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


def own_ollama() -> Path:
    """WhisCriber's own copy (Mac, see firstrun.install_ollama)."""
    from ..firstrun import tools_dir

    return tools_dir() / "ollama" / "ollama"


def find_ollama() -> str | None:
    """The user's own Ollama if there is one, else WhisCriber's copy."""
    found = shutil.which("ollama")
    if found:
        return found
    if os.name == "nt":
        places = [Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe"]
    else:
        places = [Path("/Applications/Ollama.app/Contents/Resources/ollama"), own_ollama()]
    return next((str(p) for p in places if p.exists()), None)


def model_on_disk(model: str) -> bool:
    """Is the model downloaded? (Without asking Ollama, which may not be running.)"""
    root = Path(os.environ.get("OLLAMA_MODELS") or Path.home() / ".ollama" / "models")
    name, _, tag = model.partition(":")
    return (root / "manifests" / "registry.ollama.ai" / "library" / name / (tag or "latest")).is_file()


def ensure_running(wait_s: float = 20) -> None:
    """Start the Ollama server if it is installed but not running."""
    if is_running():
        return
    exe = find_ollama()
    if not exe:
        raise LLMError("Finding answers with the language model is not set up on this computer (see Setup).")
    server = subprocess.Popen([exe, "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              creationflags=_NO_WINDOW | getattr(subprocess, "DETACHED_PROCESS", 0))
    if exe == str(own_ollama()):
        atexit.register(server.terminate)  # nobody else uses this copy: it stops with WhisCriber
    t0 = time.time()
    while time.time() - t0 < wait_s:
        if is_running():
            return
        time.sleep(0.5)
    raise LLMError("Could not start Ollama. Restart WhisCriber (or open the Ollama app) and try again.")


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
