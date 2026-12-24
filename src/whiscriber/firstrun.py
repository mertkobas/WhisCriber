"""First-run setup: check and install what WhisCriber needs, with progress.

The installer only ships WhisCriber's code, uv and a small launcher. The
launcher creates a private Python environment with the light parts (enough to
show this setup page). Everything heavy is installed from here, once:

  engine    PyTorch (CUDA 12.8 build for NVIDIA GPUs, CPU build otherwise) + WhisperX;
            on Apple-chip Macs also mlx-whisper, which runs Whisper on the Mac's GPU
  ffmpeg    reading audio/video
  models    Whisper and word-alignment models, so later use is offline
  speakers  the speaker-separation model (optional)
  ollama    local language model runtime + the answer-finding model (optional)

On Macs that can transcribe, install_all() does all of it after one click. ffmpeg and Ollama are
then private copies in <app home>/tools, used only if the Mac has none of its own.

Everything downloaded by its address (not through uv, Homebrew, winget or Ollama) is pinned to
one version and checked against its SHA-256 before it is used.

Only one setup task runs at a time; its progress is polled by the setup page.
"""

from __future__ import annotations

import importlib.metadata as md
import gzip
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tarfile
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

# The official speaker model can only be downloaded with a Hugging Face account. It is licensed
# CC-BY-4.0, which allows passing it on with credit; this is an unofficial copy that needs no
# account. The checksums are those of the official files, so a changed copy is refused.
SPEAKER_COPY = ("https://huggingface.co/pyannote-community/speaker-diarization-community-1/resolve/"
                "8a527374977391da736e0daaef26855d949d9685/")
SPEAKER_FILES = {
    "config.yaml": "5ce2bfa9a938dc132cec1172592d65173cbb8f444ea1e4133f10f9391de155be",
    "segmentation/pytorch_model.bin": "7ad24338d844fb95985486eb1a464e32d229f6d7a03c9abe60f978bacf3f816e",
    "embedding/pytorch_model.bin": "6f10ff60898a1d185fa22e1d11e0bfa8a92efec811f11bca48cb8cafebefd929",
    "plda/plda.npz": "9b77bcd840692710dd3496f62ecfeed8d8e5f002fd991b785079b244eab7d255",
    "plda/xvec_transform.npz": "325f1ce8e48f7e55e9c8aa47e05d2766b7c48c4b25b8de8dd751e7a4cc5fbe8f",
}
SPEAKER_BYTES = 32_821_000

# ffmpeg 6.1.1 for Macs, by processor, from the ffmpeg-static project on GitHub
FFMPEG_URL = "https://github.com/eugeneware/ffmpeg-static/releases/download/b6.1.1/"
FFMPEG_MAC = {
    "arm64": {"ffmpeg": ("ffmpeg-darwin-arm64.gz", "8923876afa8db5585022d7860ec7e589af192f441c56793971276d450ed3bbfa"),
              "ffprobe": ("ffprobe-darwin-arm64.gz", "d986a8ec7b030899fe66a8a288ed809a3543338705a3ce178cfb85869c5d80be")},
    "x86_64": {"ffmpeg": ("ffmpeg-darwin-x64.gz", "929b375c1182d956c51f7ac25e0b2b0411fb01f6f407aa15c9758efeb4242106"),
               "ffprobe": ("ffprobe-darwin-x64.gz", "d4da574d6e2e197bd259b47d69cf262df9e312af24ad960444f6d806d3d4c186")},
}
OLLAMA_MAC = ("https://github.com/ollama/ollama/releases/download/v0.40.25/ollama-darwin.tgz",
              "156f23311c9c6fe4c103f9f8dcbb9333856993d670991ab77205cfe23eadd988")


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


def tools_dir() -> Path:
    """WhisCriber's own copies of ffmpeg and Ollama (Mac)."""
    return app_home() / "tools"


def speaker_dir() -> Path:
    return app_home() / "models" / "speaker-diarization-community-1"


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
    for p in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg", str(tools_dir() / "ffmpeg" / "ffmpeg")):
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
    from .engines import llm

    installed = llm.find_ollama() is not None
    running, has_model, version = False, False, None
    try:
        version = _ollama_get("/api/version").get("version")
        running = True
        names = {m["name"] for m in _ollama_get("/api/tags").get("models", [])}
        has_model = model in names or f"{model}:latest" in names
    except (urllib.error.URLError, OSError, ValueError):
        has_model = installed and llm.model_on_disk(model)  # WhisCriber starts Ollama when it needs it
    return {"installed": installed or running, "running": running, "version": version,
            "model": model, "has_model": has_model, "can_install": ollama_installable()}


def ollama_installable() -> bool:
    """Can WhisCriber get its own copy of Ollama here? (Its Mac version needs macOS 14, as the engine does.)"""
    return sys.platform == "darwin" and engine_possible()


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
    """Is the speaker-separation model on this computer? (It is optional.)"""
    return speaker_copy_ready() or _hf_cached(DIARIZATION_REPO)


def speaker_copy_ready() -> bool:
    return all((speaker_dir() / f).is_file() for f in SPEAKER_FILES)  # a file only gets its name once checked


def speaker_model() -> str:
    """What the engine loads: the folder with the downloaded model, or the official one from the
    Hugging Face cache (set up with a token)."""
    return str(speaker_dir()) if speaker_copy_ready() else DIARIZATION_REPO


def _torch_hub_dir() -> Path:
    return Path(os.environ.get("TORCH_HOME", Path.home() / ".cache" / "torch")) / "hub" / "checkpoints"


def models_status(whisper_model: str, language: str = "en") -> dict:
    return {
        "whisper": {"repo": whisper_repo(whisper_model), "present": _hf_cached(whisper_repo(whisper_model))},
        "align": {"file": ALIGN_FILE, "present": (_torch_hub_dir() / ALIGN_FILE).exists(),
                  "applies": language == "en"},
        "diarization": {"repo": DIARIZATION_REPO, "present": diarization_ready()},
    }


def status(whisper_model: str = "large-v3", llm_model: str = "gemma4:e4b") -> dict:
    eng = engine_status()
    ff = find_ffmpeg()
    oll = ollama_status(llm_model)
    hf = hf_status()
    mods = models_status(whisper_model)
    needed = [eng["installed"], bool(ff), mods["whisper"]["present"]]
    return {"engine": eng, "ffmpeg": {"path": ff}, "ollama": oll, "hf": hf, "models": mods,
            "uv": uv_exe(), "platform": sys.platform,
            "one_click": sys.platform == "darwin" and eng["possible"],  # see install_all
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
        self.step: dict | None = None  # {"n", "of", "label"} while several things are installed in a row
        self.error: str | None = None
        self.done = False

    @property
    def running(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def start(self, name: str, fn, *args):
        if self.running:
            raise RuntimeError("Another setup step is still running.")
        self.name, self.progress, self.detail, self.error, self.done = name, None, "", None, False
        self.step = None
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
                "progress": self.progress, "detail": self.detail, "step": self.step, "lines": list(self.lines)[-60:]}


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
        install_ffmpeg_mac(task)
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


def install_ffmpeg_mac(task: SetupTask):
    """ffmpeg and ffprobe into <app home>/tools/ffmpeg (nothing is installed in the system)."""
    import platform

    files = FFMPEG_MAC["arm64" if platform.machine() == "arm64" else "x86_64"]
    folder = tools_dir() / "ffmpeg"
    folder.mkdir(parents=True, exist_ok=True)
    for i, (name, (file, sha)) in enumerate(files.items()):
        task.log(f"Downloading {name}…")
        archive = folder / file

        def report(got, total, i=i, name=name):
            task.progress = (i + (got / total if total else 0)) / len(files)
            task.detail = f"{name}: {got / 2**20:.0f} of {total / 2**20:.0f} MB"

        _download_file(FFMPEG_URL + file, archive, report, sha)
        new = folder / f"{name}.new"
        with gzip.open(archive) as src, open(new, "wb") as dst:
            shutil.copyfileobj(src, dst)
        archive.unlink()
        new.chmod(0o755)
        _run_checked([str(new), "-version"], name)
    for name in files:  # both work: only now use them
        (folder / f"{name}.new").replace(folder / name)
    ensure_ffmpeg_on_path()
    task.log(f"ffmpeg ready: {find_ffmpeg()}")


def _run_checked(cmd: list[str], what: str) -> None:
    """Does a downloaded program start on this computer?"""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=60)
    except (OSError, subprocess.SubprocessError) as e:
        raise RuntimeError(f"{what} was downloaded but does not start: {e}") from e
    if r.returncode != 0:
        raise RuntimeError(f"{what} was downloaded but does not start: {(r.stderr or r.stdout).strip()[-300:]}")


def install_ollama(task: SetupTask):
    """Ollama's own Mac program into <app home>/tools/ollama. WhisCriber starts it when it is needed."""
    if not ollama_installable():
        raise RuntimeError("Install Ollama from https://ollama.com/download, then come back to this step.")
    url, sha = OLLAMA_MAC
    archive = tools_dir() / "ollama.tgz"
    new, folder = tools_dir() / "ollama.new", tools_dir() / "ollama"
    task.log("Downloading Ollama…")

    def report(got, total):
        task.progress = got / total if total else None
        task.detail = f"Ollama: {got / 2**20:.0f} of {total / 2**20:.0f} MB"

    _download_file(url, archive, report, sha)
    shutil.rmtree(new, ignore_errors=True)
    with tarfile.open(archive) as t:
        t.extractall(new, filter="data")
    _run_checked([str(new / "ollama"), "--version"], "Ollama")
    shutil.rmtree(folder, ignore_errors=True)
    new.replace(folder)
    archive.unlink()
    task.log(f"Ollama ready: {folder / 'ollama'}")


def install_speaker_model(task: SetupTask):
    """The speaker-separation model: the copy that needs no account, else (with a Hugging Face
    token) the official one."""
    from huggingface_hub import get_token, snapshot_download

    if diarization_ready():
        return
    done = 0
    task.log("Downloading the speaker-separation model (pyannote community-1, CC-BY-4.0)…")

    def report(got, _total):
        task.progress = min(0.99, (done + got) / SPEAKER_BYTES)
        task.detail = f"speaker-separation model: {(done + got) / 2**20:.0f} of {SPEAKER_BYTES / 2**20:.0f} MB"

    try:
        for name, sha in SPEAKER_FILES.items():
            dest = speaker_dir() / name
            if not dest.is_file():
                _download_file(SPEAKER_COPY + name, dest, report, sha)
            done += dest.stat().st_size
    except (OSError, RuntimeError) as e:
        token = get_token()
        if not token:
            raise RuntimeError(f"The speaker-separation model could not be downloaded ({e}). Try again later, or use "
                               "a Hugging Face token (Setup, Speaker separation).") from e
        task.log(f"The copy could not be downloaded ({e}). Trying the official model with your token…")
        task.progress = None
        snapshot_download(DIARIZATION_REPO, token=token)
    task.log("speaker-separation model: done")


def install_all(task: SetupTask, whisper_model: str, llm_model: str, language: str = "en",
                speakers: bool = True, answers: bool = False):
    """Everything that is still missing, one after the other. The two optional parts come last,
    and a problem with one of them does not stop the other."""
    eng = engine_status()
    oll = ollama_status(llm_model)
    mods = models_status(whisper_model, language)
    engine = not eng["installed"] or (eng["recommended"] == "mlx" and eng["variant"] != "mlx")
    models = engine or not mods["whisper"]["present"] or (mods["align"]["applies"] and not mods["align"]["present"])
    pull = answers and not oll["has_model"]
    steps = [  # (needed, optional, GB on disk, label, function)
        (not find_ffmpeg(), False, 0.2, "ffmpeg", lambda: install_ffmpeg(task)),
        (engine, False, 3, "Transcription engine", lambda: install_engine(task, eng["recommended"])),
        (models, False, 5, "Speech models", lambda: download_models(task, whisper_model, language, speakers=False)),
        (speakers and not diarization_ready(), True, 0.1, "Speaker separation", lambda: install_speaker_model(task)),
        (pull and not oll["installed"], True, 1, "Ollama", lambda: install_ollama(task)),
        (pull, True, 10, "Answer-finding model", lambda: pull_ollama_model(task, llm_model)),
    ]
    steps = [s for s in steps if s[0]]
    need = sum(s[2] for s in steps)
    app_home().mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(app_home()).free / 1e9
    if free < need + 1:
        raise RuntimeError(f"This needs about {need + 1:.0f} GB of free disk space, but only {free:.0f} GB is free.")
    problems = []
    for i, (_, optional, _gb, label, run) in enumerate(steps, 1):
        task.step, task.progress, task.detail = {"n": i, "of": len(steps), "label": label}, None, ""
        task.log(f"--- {i} of {len(steps)}: {label}")
        try:
            run()
        except Exception as e:  # noqa: BLE001 - reported below, or by the task
            if not optional:
                raise RuntimeError(f"{label}: {e}") from e
            task.log(f"ERROR: {label}: {e}")
            problems.append(f"{label}: {e}")
    if problems:
        raise RuntimeError("Transcription is ready, but an optional part is missing. " + " ".join(problems))
    task.log("Everything is installed.")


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


def _download_file(url: str, dest: Path, on_bytes, sha256: str | None = None) -> None:
    """Plain HTTP download to dest (via a .part file), reporting (bytes written, bytes in all).
    With sha256, dest is only created if the file is exactly the expected one."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    got, digest = 0, hashlib.sha256()
    with urllib.request.urlopen(url, timeout=60) as r, open(part, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        while chunk := r.read(1 << 20):
            f.write(chunk)
            digest.update(chunk)
            got += len(chunk)
            on_bytes(got, total)
    if sha256 and digest.hexdigest() != sha256:
        part.unlink()
        raise RuntimeError(f"{dest.name} is not the expected file (damaged or changed download).")
    part.replace(dest)


def download_models(task: SetupTask, whisper_model: str, language: str = "en", speakers: bool = True):
    """Whisper and alignment models into the local caches, with a progress bar, and the speaker model
    unless speakers=False. Models already on this computer are skipped."""
    from huggingface_hub import HfApi, snapshot_download
    from huggingface_hub.constants import HF_HUB_CACHE

    have = models_status(whisper_model, language)
    jobs = []  # (label, total_bytes, run(report_bytes))

    def hf_job(label, repo):
        total = sum(s.size or 0 for s in HfApi().model_info(repo, files_metadata=True).siblings)
        blobs = Path(HF_HUB_CACHE) / f"models--{repo.replace('/', '--')}" / "blobs"
        start = _dir_size(blobs) if blobs.exists() else 0

        def run(report):
            err: list[BaseException] = []
            t = threading.Thread(target=_catch, args=(lambda: snapshot_download(repo), err), daemon=True)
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
        jobs.append(("word-timing model (wav2vec2 large)", size, lambda report: _download_file(ALIGN_URL, dest, lambda got, _all: report(got))))
    speakers = speakers and not have["diarization"]["present"]
    if not jobs and not speakers:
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
    if speakers:
        install_speaker_model(task)
    task.log("All models are on this computer. Transcription now works offline.")


def _catch(fn, err: list):
    try:
        fn()
    except BaseException as e:  # noqa: BLE001
        err.append(e)
