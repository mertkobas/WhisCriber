"""First-run setup: the parts that don't need a network or an installer."""

import sys
from pathlib import Path

from whiscriber import firstrun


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
