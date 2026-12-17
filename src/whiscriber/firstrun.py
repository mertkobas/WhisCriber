"""First-run setup: check and install what WhisCriber needs, with progress.

The installer only ships WhisCriber's code, uv and a small launcher. The
launcher creates a private Python environment with the light parts (enough to
show this setup page). Everything heavy is installed from here, once:

  engine    PyTorch (CUDA 12.8 build for NVIDIA GPUs, CPU build otherwise) + WhisperX;
            on Apple-chip Macs also mlx-whisper, which runs Whisper on the Mac's GPU
  ffmpeg    reading audio/video
  ollama    local language model runtime + the answer-finding model
  hf        Hugging Face token (only to download the gated speaker-separation model)
  models    Whisper, word-alignment and speaker-separation models, so later use is offline

Only one setup task runs at a time; its progress is polled by the setup page.
"""

from __future__ import annotations

import importlib.metadata as md
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from pathlib import Path

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
DIARIZATION_REPO = "pyannote/speaker-diarization-community-1"
ALIGN_FILE = "wav2vec2_fairseq_large_lv60k_asr_ls960.pth"  # torchaudio WAV2VEC2_ASR_LARGE_LV60K_960H
ALIGN_URL = f"https://download.pytorch.org/torchaudio/models/{ALIGN_FILE}"


# ------------------------------------------------------------------ locations
def app_dir() -> Path:
    """Folder with pyproject.toml/uv.lock (the installed app, or the source checkout)."""
    env = os.environ.get("WHISCRIBER_APPDIR")
    return Path(env) if env else Path(__file__).resolve().parents[2]


def app_home() -> Path:
    """Where the installed app keeps its environment and logs (not project data)."""
    env = os.environ.get("WHISCRIBER_HOME")
    if env:
        return Path(env)
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "WhisCriber"
    return Path.home() / "Library" / "Application Support" / "WhisCriber"


def uv_exe() -> str | None:
    env = os.environ.get("WHISCRIBER_UV")
    if env and Path(env).exists():
        return env
    bundled = app_dir() / ("uv.exe" if os.name == "nt" else "uv")
    return str(bundled) if bundled.exists() else shutil.which("uv")


def _winget_links() -> Path:
    return Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Links"


def find_ffmpeg() -> str | None:
    """ffmpeg on PATH, or where winget puts it (PATH is only updated for new sessions)."""
    found = shutil.which("ffmpeg")
    if found:
        return found
    if os.name == "nt":
        cand = _winget_links() / "ffmpeg.exe"
        if cand.exists():
            return str(cand)
        pk = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages"
        for exe in pk.glob("Gyan.FFmpeg*/**/bin/ffmpeg.exe"):
            return str(exe)
    for p in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg"):
        if Path(p).exists():
            return p
    return None


def ensure_ffmpeg_on_path() -> None:
    """Make a found ffmpeg usable by this process and its children (ffprobe sits next to it)."""
    exe = find_ffmpeg()
    if exe and not shutil.which("ffmpeg"):
        os.environ["PATH"] = str(Path(exe).parent) + os.pathsep + os.environ.get("PATH", "")


# ------------------------------------------------------------------ checks
def gpu_info() -> dict:
    """NVIDIA GPU name, memory and compute capability via nvidia-smi (none -> {})."""
    smi = shutil.which("nvidia-smi")
    if not smi:
        return {}
    try:
        r = subprocess.run([smi, "--query-gpu=name,memory.total,compute_cap", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=10, creationflags=_NO_WINDOW)
        name, mem, cap = [x.strip() for x in r.stdout.splitlines()[0].split(",")]
        return {"name": name, "memory_mb": int(float(mem)), "compute_cap": float(cap)}
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return {}


def engine_possible() -> bool:
    """Is there a transcription engine for this computer? PyTorch no longer exists for Intel Macs
    (and one part needs macOS 14); those computers can still review."""
    if sys.platform != "darwin":
        return True
    import platform

    try:
        major = int(platform.mac_ver()[0].split(".")[0])
    except ValueError:
        major = 0
    return platform.machine() == "arm64" and major >= 14


def apple_chip() -> bool:
    import platform

    return sys.platform == "darwin" and platform.machine() == "arm64"


def uses_mlx() -> bool:
    """Whisper runs on the Apple-chip GPU (MLX) when the engine has mlx-whisper; else on the CPU."""
    return apple_chip() and importlib.util.find_spec("mlx_whisper") is not None


def whisper_repo(model: str) -> str:
    """The Hugging Face repo of the Whisper model the engine will load (MLX or faster-whisper)."""
    if uses_mlx():
        return "mlx-community/whisper-large-v3-turbo" if model == "large-v3-turbo" else f"mlx-community/whisper-{model}-mlx"
    return f"Systran/faster-whisper-{model}"


def find_brew() -> str | None:
    return next((p for p in ("/opt/homebrew/bin/brew", "/usr/local/bin/brew") if Path(p).exists()), None)


def recommended_variant(gpu: dict) -> str:
    if apple_chip():
        return "mlx"
    # PyTorch 2.8 CUDA 12.8 builds cover compute capability 6.1+ (Pascal and newer, incl. Blackwell)
    return "cuda" if sys.platform == "win32" and gpu.get("compute_cap", 0) >= 6.1 else "cpu"


def engine_status() -> dict:
    installed = importlib.util.find_spec("whisperx") is not None and importlib.util.find_spec("torch") is not None
    variant = None
    if installed:
        try:
            v = md.version("torch")
            variant = "cuda" if "+cu" in v else "mlx" if uses_mlx() else "cpu"
        except md.PackageNotFoundError:
            installed = False
    gpu = gpu_info()
    return {"installed": installed, "variant": variant, "recommended": recommended_variant(gpu), "gpu": gpu,
            "possible": engine_possible()}


def _ollama_get(path: str, timeout: float = 3):
    from .engines.llm import HOST

    with urllib.request.urlopen(HOST + path, timeout=timeout) as r:
        return json.loads(r.read())


def ollama_status(model: str) -> dict:
    exe = shutil.which("ollama") or (
        str(Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe")
        if os.name == "nt" else "/Applications/Ollama.app/Contents/Resources/ollama")
    installed = bool(exe and Path(exe).exists())
    running, has_model, version = False, False, None
    try:
        version = _ollama_get("/api/version").get("version")
        running = True
        names = {m["name"] for m in _ollama_get("/api/tags").get("models", [])}
        has_model = model in names or f"{model}:latest" in names
    except (urllib.error.URLError, OSError, ValueError):
        pass
    return {"installed": installed or running, "running": running, "version": version,
            "model": model, "has_model": has_model}


def hf_status() -> dict:
    from huggingface_hub import HfApi, get_token

    token = get_token()
    out = {"token": bool(token), "user": None, "access": None, "repo": DIARIZATION_REPO}
    if not token:
        return out
    try:
        api = HfApi(token=token)
        out["user"] = api.whoami().get("name")
        api.auth_check(DIARIZATION_REPO)
        out["access"] = True
    except Exception as e:  # noqa: BLE001 - shown to the user
        msg = str(e)
        out["access"] = False if ("gated" in msg.lower() or "403" in msg or "401" in msg) else None
        out["error"] = msg.splitlines()[0][:200]
    return out


def _hf_cached(repo: str) -> bool:
    try:
        from huggingface_hub import scan_cache_dir

        return any(r.repo_id == repo and r.size_on_disk > 0 for r in scan_cache_dir().repos)
    except Exception:  # noqa: BLE001 - no cache yet
        return False


def diarization_ready() -> bool:
    """Is the speaker-separation model on this computer? (It is optional: needs a Hugging Face token once.)"""
    return _hf_cached(DIARIZATION_REPO)


def _torch_hub_dir() -> Path:
    return Path(os.environ.get("TORCH_HOME", Path.home() / ".cache" / "torch")) / "hub" / "checkpoints"


def models_status(whisper_model: str, language: str = "en") -> dict:
    return {
        "whisper": {"repo": whisper_repo(whisper_model), "present": _hf_cached(whisper_repo(whisper_model))},
        "align": {"file": ALIGN_FILE, "present": (_torch_hub_dir() / ALIGN_FILE).exists(),
                  "applies": language == "en"},
        "diarization": {"repo": DIARIZATION_REPO, "present": _hf_cached(DIARIZATION_REPO)},
    }


def status(whisper_model: str = "large-v3", llm_model: str = "gemma4:e4b") -> dict:
    eng = engine_status()
    ff = find_ffmpeg()
    oll = ollama_status(llm_model)
    hf = hf_status()
    mods = models_status(whisper_model)
    needed = [eng["installed"], bool(ff), mods["whisper"]["present"]]
    return {"engine": eng, "ffmpeg": {"path": ff}, "ollama": oll, "hf": hf, "models": mods,
            "uv": uv_exe(), "platform": sys.platform, "brew": sys.platform == "darwin" and find_brew() is not None,
            # transcription works once these are there; ollama/hf only add answer finding / speakers
            "ready": all(needed)}


# ------------------------------------------------------------------ background tasks
class SetupTask:
    """One setup task at a time, with a log and a progress value for the setup page."""

    def __init__(self, log_file: Path | None = None):
        self.log_file = log_file  # every line is also kept here, to diagnose failed steps later
        self.thread: threading.Thread | None = None
        self.name = None
        self.lines: deque[str] = deque(maxlen=200)
        self.progress: float | None = None  # 0..1, None = unknown
        self.detail = ""
        self.error: str | None = None
        self.done = False

    @property
    def running(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def start(self, name: str, fn, *args):
        if self.running:
            raise RuntimeError("Another setup step is still running.")
        self.name, self.progress, self.detail, self.error, self.done = name, None, "", None, False
        self.lines.clear()
        self._write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} {name} ===")
        self.thread = threading.Thread(target=self._wrap, args=(fn, *args), daemon=True)
        self.thread.start()

    def _wrap(self, fn, *args):
        try:
            fn(self, *args)
            self.progress = 1.0
        except Exception as e:  # noqa: BLE001 - shown to the user
            self.error = f"{type(e).__name__}: {e}"
            self.log(f"ERROR: {self.error}")
        finally:
            self.done = True

    def log(self, line: str):
        line = str(line).rstrip()
        if line:
            self.lines.append(line)
            self._write(line)

    def _write(self, line: str):
        if not self.log_file:
            return
        try:
            self.log_file.parent.mkdir(parents=True, exist_ok=True)
            with open(self.log_file, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError:
            pass  # the log is a convenience; never break a setup step over it

    def state(self) -> dict:
        return {"name": self.name, "running": self.running, "done": self.done, "error": self.error,
                "progress": self.progress, "detail": self.detail, "lines": list(self.lines)[-60:]}


def _run_streaming(task: SetupTask, cmd: list[str], env: dict | None = None) -> int:
    task.log("$ " + " ".join(Path(c).name if i == 0 else c for i, c in enumerate(cmd)))
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                         errors="replace", env=env, creationflags=_NO_WINDOW)
    for line in p.stdout:
        task.log(line)
        if line.strip():
            task.detail = line.strip()[:120]
    return p.wait()


def install_engine(task: SetupTask, variant: str):
    """Add PyTorch + WhisperX to this environment with uv (adds packages, removes nothing)."""
    if variant not in ("cuda", "cpu", "mlx"):
        raise ValueError("variant must be cuda, cpu or mlx")
    if not engine_possible():
        raise RuntimeError("Transcribing needs a Mac with an Apple chip (M1 or newer) and macOS 14 or newer. "
                           "On this Mac you can review projects that were transcribed on another computer.")
    uv = uv_exe()
    if not uv:
        raise RuntimeError("uv was not found (it is shipped with the installer).")
    env = dict(os.environ)
    env.setdefault("UV_PROJECT_ENVIRONMENT", str(Path(sys.prefix)))
    label = {"cuda": "NVIDIA GPU / CUDA 12.8", "cpu": "CPU", "mlx": "Apple chip GPU / MLX"}[variant]
    task.log(f"Installing the transcription engine ({label}). "
             "This downloads about 3 GB and usually takes 5-20 minutes.")
    # mlx-whisper is part of the "cpu" extra, only for Apple-chip Macs (see pyproject.toml)
    extra = "cpu" if variant == "mlx" else variant
    code = _run_streaming(task, [uv, "sync", "--frozen", "--no-dev", "--inexact", "--no-install-project",
                                 "--extra", extra, "--project", str(app_dir())], env)
    if code != 0:
        raise RuntimeError(f"uv exited with code {code} (see the log above)")
    importlib.invalidate_caches()
    task.log("Transcription engine installed.")


def install_ffmpeg(task: SetupTask):
    if sys.platform != "win32":
        brew = find_brew()
        if not brew:
            raise RuntimeError("Install Homebrew first (https://brew.sh), then come back to this step.")
        code = _run_streaming(task, [brew, "install", "ffmpeg"])
        ensure_ffmpeg_on_path()
        if not find_ffmpeg():
            raise RuntimeError(f"ffmpeg installation did not finish (Homebrew exit code {code}).")
        task.log(f"ffmpeg ready: {find_ffmpeg()}")
        return
    winget = shutil.which("winget")
    if not winget:
        raise RuntimeError("winget is not available. Download ffmpeg from https://www.gyan.dev/ffmpeg/builds/")
    code = _run_streaming(task, [winget, "install", "--id", "Gyan.FFmpeg", "-e", "--source", "winget",
                                 "--accept-source-agreements", "--accept-package-agreements",
                                 "--disable-interactivity"])
    ensure_ffmpeg_on_path()
    if not find_ffmpeg():
        raise RuntimeError(f"ffmpeg installation did not finish (winget exit code {code}).")
    task.log(f"ffmpeg ready: {find_ffmpeg()}")


def pull_ollama_model(task: SetupTask, model: str):
    from .engines import llm

    llm.ensure_running()
    req = urllib.request.Request(llm.HOST + "/api/pull", data=json.dumps({"model": model, "stream": True}).encode(),
                                 headers={"Content-Type": "application/json"})
    task.log(f"Downloading {model} into Ollama…")
    with urllib.request.urlopen(req, timeout=3600) as r:
        for raw in r:
            ev = json.loads(raw)
            if ev.get("error"):
                raise RuntimeError(ev["error"])
            if ev.get("total"):
                task.progress = ev.get("completed", 0) / ev["total"]
                task.detail = f"{ev.get('status', '')}: {ev.get('completed', 0) / 2**30:.1f} of {ev['total'] / 2**30:.1f} GB"
            elif ev.get("status"):
                task.detail = ev["status"]
                task.log(ev["status"])


def save_hf_token(token: str) -> dict:
    from huggingface_hub import login

    login(token=token.strip(), add_to_git_credential=False, skip_if_logged_in=False)
    return hf_status()


def _dir_size(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def _download_file(url: str, dest: Path, on_bytes) -> None:
    """Plain HTTP download to dest (via a .part file), reporting bytes written."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    got = 0
    with urllib.request.urlopen(url, timeout=60) as r, open(part, "wb") as f:
        while chunk := r.read(1 << 20):
            f.write(chunk)
            got += len(chunk)
            on_bytes(got)
    part.replace(dest)


def download_models(task: SetupTask, whisper_model: str, language: str = "en", speakers: bool = True):
    """Whisper, alignment and speaker-separation models into the local caches, with a progress bar.
    Models already on this computer are skipped. speakers=False: the optional speaker step was skipped."""
    from huggingface_hub import HfApi, get_token, snapshot_download
    from huggingface_hub.constants import HF_HUB_CACHE

    have = models_status(whisper_model, language)
    jobs = []  # (label, total_bytes, run(report_bytes))

    def hf_job(label, repo, token=None):
        total = sum(s.size or 0 for s in HfApi(token=token).model_info(repo, files_metadata=True).siblings)
        blobs = Path(HF_HUB_CACHE) / f"models--{repo.replace('/', '--')}" / "blobs"
        start = _dir_size(blobs) if blobs.exists() else 0

        def run(report):
            err: list[BaseException] = []
            t = threading.Thread(target=_catch, args=(lambda: snapshot_download(repo, token=token), err), daemon=True)
            t.start()
            while t.is_alive():
                report(max(0, (_dir_size(blobs) if blobs.exists() else 0) - start))  # includes .incomplete files
                time.sleep(1.0)
            if err:
                raise err[0]

        jobs.append((label, total, run))

    if not have["whisper"]["present"]:
        hf_job(f"Whisper {whisper_model}", whisper_repo(whisper_model))
    if have["align"]["applies"] and not have["align"]["present"]:
        dest = _torch_hub_dir() / ALIGN_FILE
        size = int(urllib.request.urlopen(urllib.request.Request(ALIGN_URL, method="HEAD"), timeout=30)
                   .headers.get("Content-Length", 0))
        jobs.append(("word-timing model (wav2vec2 large)", size, lambda report: _download_file(ALIGN_URL, dest, report)))
    if not speakers:
        task.log("Speaker separation was skipped in step 3: its model is not downloaded.")
    elif not have["diarization"]["present"]:
        token = get_token()
        if token:
            hf_job("speaker-separation model", DIARIZATION_REPO, token)
        else:
            task.log("No Hugging Face token: the speaker-separation model is skipped for now (step 3).")

    if not jobs:
        task.log("All models are already on this computer.")
        return
    grand = sum(j[1] for j in jobs) or 1
    done_bytes = 0
    for label, total, run in jobs:
        task.log(f"Downloading {label} ({total / 2**30:.2f} GB)…")

        def report(got, label=label, total=total):
            got = min(got, total)
            task.progress = min(0.99, (done_bytes + got) / grand)
            task.detail = f"{label}: {got / 2**30:.2f} of {total / 2**30:.2f} GB"

        run(report)
        done_bytes += total
        task.log(f"{label}: done")
    task.log("All models are on this computer. Transcription now works offline.")


def _catch(fn, err: list):
    try:
        fn()
    except BaseException as e:  # noqa: BLE001
        err.append(e)
