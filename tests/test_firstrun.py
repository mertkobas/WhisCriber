"""First-run setup: the parts that don't need a network or an installer."""

import gzip
import hashlib
import io
import sys
import tarfile
from pathlib import Path

import pytest

from whiscriber import firstrun
from whiscriber.engines import llm


def test_recommended_variant(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    assert firstrun.recommended_variant({"compute_cap": 12.0}) == "cuda"  # RTX 50xx
    assert firstrun.recommended_variant({"compute_cap": 5.0}) == "cpu"  # too old for the cu128 build
    assert firstrun.recommended_variant({}) == "cpu"  # no NVIDIA GPU
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr("platform.machine", lambda: "x86_64")
    assert firstrun.recommended_variant({"compute_cap": 12.0}) == "cpu"  # Intel Mac
    monkeypatch.setattr("platform.machine", lambda: "arm64")
    assert firstrun.recommended_variant({}) == "mlx"  # Apple chip: Whisper on its GPU


def test_whisper_repo(monkeypatch):
    monkeypatch.setattr(firstrun, "uses_mlx", lambda: False)
    assert firstrun.whisper_repo("large-v3") == "Systran/faster-whisper-large-v3"
    monkeypatch.setattr(firstrun, "uses_mlx", lambda: True)
    assert firstrun.whisper_repo("large-v3") == "mlx-community/whisper-large-v3-mlx"
    assert firstrun.whisper_repo("large-v3-turbo") == "mlx-community/whisper-large-v3-turbo"
    assert firstrun.whisper_repo("small") == "mlx-community/whisper-small-mlx"


def test_app_dir_and_uv(monkeypatch, tmp_path):
    assert (firstrun.app_dir() / "pyproject.toml").exists()  # source checkout
    monkeypatch.setenv("WHISCRIBER_APPDIR", str(tmp_path))
    (tmp_path / "uv.exe").write_bytes(b"")
    monkeypatch.delenv("WHISCRIBER_UV", raising=False)
    if sys.platform == "win32":
        assert firstrun.uv_exe() == str(tmp_path / "uv.exe")  # the bundled uv wins


def test_find_ffmpeg_in_winget_links(monkeypatch, tmp_path):
    monkeypatch.setattr(firstrun.shutil, "which", lambda name: None)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    if sys.platform != "win32":
        return
    assert firstrun.find_ffmpeg() is None
    links = tmp_path / "Microsoft" / "WinGet" / "Links"
    links.mkdir(parents=True)
    (links / "ffmpeg.exe").write_bytes(b"")
    assert Path(firstrun.find_ffmpeg()) == links / "ffmpeg.exe"


def test_setup_task_reports_errors(tmp_path):
    t = firstrun.SetupTask(tmp_path / "logs" / "setup-steps.log")

    def boom(task):
        task.log("working")
        raise RuntimeError("no internet")

    t.start("x", boom)
    t.thread.join(5)
    s = t.state()
    assert s["done"] and not s["running"] and "no internet" in s["error"] and "working" in s["lines"]
    log = (tmp_path / "logs" / "setup-steps.log").read_text(encoding="utf-8")
    assert " x ===" in log and "working" in log and "ERROR: RuntimeError: no internet" in log


def test_status_shape():
    s = firstrun.status("large-v3", "gemma4:e4b")
    assert set(s) >= {"engine", "ffmpeg", "ollama", "hf", "models", "ready"}
    import importlib.util

    # installed exactly when its packages are there (a fresh test machine has only the light ones)
    assert s["engine"]["installed"] == (importlib.util.find_spec("whisperx") is not None)


@pytest.fixture
def home(monkeypatch, tmp_path):
    """An empty computer: no ffmpeg, Ollama or models of its own."""
    monkeypatch.setenv("WHISCRIBER_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("OLLAMA_MODELS", str(tmp_path / "ollama-models"))
    monkeypatch.setattr(firstrun, "_hf_cached", lambda repo: False)
    monkeypatch.setattr("huggingface_hub.get_token", lambda: None)
    return tmp_path / "home"


def _serve(monkeypatch, tmp_path, files: dict[str, bytes]) -> str:
    """Addresses of local files, in place of the internet."""
    for name, data in files.items():
        (tmp_path / "web" / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "web" / name).write_bytes(data)
    return (tmp_path / "web").as_uri() + "/"


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def test_download_is_checked(tmp_path, monkeypatch):
    url = _serve(monkeypatch, tmp_path, {"a": b"expected"}) + "a"
    seen = []
    firstrun._download_file(url, tmp_path / "ok", lambda got, total: seen.append((got, total)), _sha(b"expected"))
    assert (tmp_path / "ok").read_bytes() == b"expected" and seen == [(8, 8)]
    with pytest.raises(RuntimeError, match="not the expected file"):
        firstrun._download_file(url, tmp_path / "bad", lambda *a: None, _sha(b"other"))
    assert not (tmp_path / "bad").exists() and not (tmp_path / "bad.part").exists()


def test_speaker_model_without_account(home, tmp_path, monkeypatch):
    files = {name: name.encode() for name in firstrun.SPEAKER_FILES}
    monkeypatch.setattr(firstrun, "SPEAKER_COPY", _serve(monkeypatch, tmp_path, files))
    monkeypatch.setattr(firstrun, "SPEAKER_FILES", {n: _sha(b) for n, b in files.items()})
    assert not firstrun.diarization_ready() and firstrun.speaker_model() == firstrun.DIARIZATION_REPO
    firstrun.install_speaker_model(firstrun.SetupTask())
    assert firstrun.diarization_ready() and firstrun.speaker_model() == str(firstrun.speaker_dir())


def test_speaker_model_changed_copy_is_refused(home, tmp_path, monkeypatch):
    files = {name: b"something else" for name in firstrun.SPEAKER_FILES}
    monkeypatch.setattr(firstrun, "SPEAKER_COPY", _serve(monkeypatch, tmp_path, files))
    with pytest.raises(RuntimeError, match="Hugging Face token"):
        firstrun.install_speaker_model(firstrun.SetupTask())
    assert not firstrun.diarization_ready()
    # with a token, the official model is used instead
    asked = []
    monkeypatch.setattr("huggingface_hub.get_token", lambda: "hf_x")
    monkeypatch.setattr("huggingface_hub.snapshot_download", lambda repo, token=None: asked.append((repo, token)))
    firstrun.install_speaker_model(firstrun.SetupTask())
    assert asked == [(firstrun.DIARIZATION_REPO, "hf_x")]


@pytest.mark.skipif(sys.platform == "win32", reason="the Mac's own copies")
def test_mac_tools(home, tmp_path, monkeypatch):
    program = b"#!/bin/sh\nexit 0\n"

    packed = gzip.compress(program)
    tgz = io.BytesIO()
    with tarfile.open(fileobj=tgz, mode="w:gz") as t:
        info = tarfile.TarInfo("ollama")
        info.size, info.mode = len(program), 0o755
        t.addfile(info, io.BytesIO(program))
    url = _serve(monkeypatch, tmp_path, {"program.gz": packed, "ollama.tgz": tgz.getvalue()})
    build = {n: ("program.gz", _sha(packed)) for n in ("ffmpeg", "ffprobe")}
    monkeypatch.setattr(firstrun, "FFMPEG_URL", url)
    monkeypatch.setattr(firstrun, "FFMPEG_MAC", {"arm64": build, "x86_64": build})
    monkeypatch.setattr(firstrun, "OLLAMA_MAC", (url + "ollama.tgz", _sha(tgz.getvalue())))
    monkeypatch.setattr(firstrun, "ollama_installable", lambda: True)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")

    task = firstrun.SetupTask()
    firstrun.install_ffmpeg_mac(task)
    folder = home / "tools" / "ffmpeg"
    assert sorted(f.name for f in folder.iterdir()) == ["ffmpeg", "ffprobe"]  # no archives left behind
    assert firstrun.shutil.which("ffprobe")  # usable at once
    firstrun.install_ollama(task)
    assert llm.own_ollama().exists() and not (home / "tools" / "ollama.tgz").exists()
    assert llm.find_ollama()


def test_model_on_disk(home, tmp_path):
    assert not llm.model_on_disk("gemma4:e4b")
    f = tmp_path / "ollama-models" / "manifests" / "registry.ollama.ai" / "library" / "gemma4" / "e4b"
    f.parent.mkdir(parents=True)
    f.write_text("{}")
    assert llm.model_on_disk("gemma4:e4b") and not llm.model_on_disk("gemma4")


@pytest.fixture
def steps(home, monkeypatch):
    """install_all on an empty Mac, with the installers replaced by notes of what ran."""
    ran = []
    monkeypatch.setattr(firstrun, "engine_status", lambda: {"installed": False, "variant": None, "recommended": "mlx"})
    monkeypatch.setattr(firstrun, "ollama_status", lambda m: {"installed": False, "has_model": False})
    monkeypatch.setattr(firstrun, "find_ffmpeg", lambda: None)
    monkeypatch.setattr(firstrun, "models_status", lambda *a: {"whisper": {"present": False},
                                                              "align": {"present": False, "applies": True}})
    monkeypatch.setattr(firstrun.shutil, "disk_usage", lambda p: type("U", (), {"free": 100e9}))
    for name in ("install_ffmpeg", "install_engine", "download_models", "install_speaker_model", "install_ollama",
                 "pull_ollama_model"):
        monkeypatch.setattr(firstrun, name, lambda *a, _n=name, **k: ran.append(_n))
    return ran


def test_install_all(steps):
    task = firstrun.SetupTask()
    firstrun.install_all(task, "large-v3", "gemma4:e4b", speakers=False)
    assert steps == ["install_ffmpeg", "install_engine", "download_models"]
    assert task.step == {"n": 3, "of": 3, "label": "Speech models"}
    steps.clear()
    firstrun.install_all(task, "large-v3", "gemma4:e4b", speakers=True, answers=True)
    assert steps[3:] == ["install_speaker_model", "install_ollama", "pull_ollama_model"]


def test_install_all_problems(steps, monkeypatch):
    def fail(*a):
        raise RuntimeError("no internet")

    monkeypatch.setattr(firstrun, "install_speaker_model", fail)
    with pytest.raises(RuntimeError, match="Transcription is ready.*Speaker separation: no internet"):
        firstrun.install_all(firstrun.SetupTask(), "large-v3", "gemma4:e4b", answers=True)
    assert steps[-1] == "pull_ollama_model"  # an optional part does not stop the next one
    steps.clear()
    monkeypatch.setattr(firstrun, "install_engine", fail)
    with pytest.raises(RuntimeError, match="^Transcription engine: no internet"):
        firstrun.install_all(firstrun.SetupTask(), "large-v3", "gemma4:e4b")
    assert steps == ["install_ffmpeg"]
    monkeypatch.setattr(firstrun.shutil, "disk_usage", lambda p: type("U", (), {"free": 2e9}))
    with pytest.raises(RuntimeError, match="free disk space"):
        firstrun.install_all(firstrun.SetupTask(), "large-v3", "gemma4:e4b")
