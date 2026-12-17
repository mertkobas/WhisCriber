"""Whisper on the Apple-chip GPU (mlx-whisper): device choice, segments, falling back to the CPU.

mlx, whisperx and torch are replaced by stand-ins, so this runs on any computer.
"""

import sys
import types

import numpy as np

from whiscriber.engines import whisperx_engine as wx
from whiscriber.project.models import TranscriptionSettings


def test_whisper_device(monkeypatch):
    monkeypatch.setattr(wx, "_device", lambda setting: "cpu" if setting in ("auto", "mlx") else setting)
    monkeypatch.setattr(wx, "uses_mlx", lambda: True)
    assert wx._whisper_device("auto") == "mlx"
    assert wx._whisper_device("cpu") == "cpu"  # asked for explicitly
    monkeypatch.setattr(wx, "uses_mlx", lambda: False)
    assert wx._whisper_device("auto") == "cpu"
    monkeypatch.setattr(wx, "_device", lambda setting: "cuda")
    monkeypatch.setattr(wx, "uses_mlx", lambda: True)
    assert wx._whisper_device("auto") == "cuda"  # an NVIDIA GPU wins


def test_torch_parts_stay_on_the_cpu_with_mlx():
    assert wx._device("mlx") == "cpu"


def test_one_segment_per_speech_stretch(monkeypatch):
    """Like WhisperX's batched run: each stretch becomes one segment with the stretch's times."""
    m = object.__new__(wx.MlxWhisper)
    m.s, m.prompt = TranscriptionSettings(), "Which one is heavier?"
    monkeypatch.setattr(m, "stretches", lambda audio: [{"start": 0.5004, "end": 3.0}, {"start": 4.0, "end": 6.25},
                                                       {"start": 7.0, "end": 8.0}])
    heard = iter([[{"text": " The red one."}, {"text": " Because"}], [{"text": " Water. "}], [{"text": " "}]])
    calls = []

    def fake(part, settings, prompt, **options):
        calls.append((len(part), prompt, options))
        return next(heard)

    monkeypatch.setattr(wx, "_mlx_segments", fake)
    out = m.transcribe(np.zeros(16000 * 10, dtype=np.float32))
    assert out == {"segments": [{"text": "The red one. Because", "start": 0.5, "end": 3.0},
                                {"text": "Water.", "start": 4.0, "end": 6.25}],  # nothing heard: no segment
                   "language": "en"}
    assert [c[0] for c in calls] == [16000 * 3 - 8006, 16000 * 2.25, 16000]  # the stretches' own audio
    assert calls[0][1] == "Which one is heavier?"
    assert calls[0][2] == {"condition_on_previous_text": False}


def test_falls_back_to_the_cpu(monkeypatch):
    """If the Apple-chip GPU cannot load Whisper, the batch still runs with faster-whisper."""
    loaded = []
    monkeypatch.setitem(sys.modules, "whisperx", types.SimpleNamespace(
        load_model=lambda *a, **k: loaded.append((a, k)) or "cpu model"))
    monkeypatch.setattr(wx, "_whisper_device", lambda setting: "mlx")
    monkeypatch.setattr(wx, "_device", lambda setting: "cpu")
    monkeypatch.setattr(wx, "_free_gpu", lambda: None)  # would import the real torch where it is installed

    def broken(self, settings, prompt):
        raise RuntimeError("no Metal device")

    monkeypatch.setattr(wx.MlxWhisper, "__init__", broken)
    lines = []
    engine = wx.WhisperXEngine(TranscriptionSettings(diarize=False), [], log=lines.append)
    with engine.load_stage("asr") as run:
        assert callable(run)
    assert loaded and loaded[0][0][:2] == ("large-v3", "cpu") and loaded[0][1]["compute_type"] == "int8"
    assert any("could not load Whisper (RuntimeError: no Metal device); using the CPU" in x for x in lines)
