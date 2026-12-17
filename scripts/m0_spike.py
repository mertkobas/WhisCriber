"""M0 environment spike: prove the heavy parts run on this machine.

Stages run strictly one after another (8 GB VRAM): each model is loaded,
used, then deleted and the GPU cache emptied before the next one loads.

    1. GPU check (name, CUDA, compute capability)
    2. WhisperX transcription (faster-whisper)
    3. WhisperX word alignment (wav2vec2)
    4. WhisperX diarization (pyannote) - skipped if no Hugging Face token
    5. Ollama (Gemma) - only after all WhisperX models are released

Usage:
    uv run scripts/m0_spike.py samples/sample_interview.mp4 [--model large-v3] [--language en]
Hugging Face token: set HF_TOKEN, or run `hf auth login` once (see docs/M0_SETUP.md).
"""

from __future__ import annotations

# --- Privacy: switch off pyannote's usage telemetry BEFORE it is imported. ---
import os

os.environ.setdefault("PYANNOTE_METRICS_ENABLED", "false")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")

import argparse
import gc
import json
import threading
import time
import urllib.request
from pathlib import Path

import pynvml
import torch


# ---------------------------------------------------------------- VRAM meter
class VramMeter:
    """Polls whole-GPU memory use via NVML (covers PyTorch AND CTranslate2)."""

    def __init__(self, interval: float = 0.1):
        pynvml.nvmlInit()
        self._h = pynvml.nvmlDeviceGetHandleByIndex(0)
        self._interval = interval
        self._stop = threading.Event()
        self.baseline_mb = self.used_mb()
        self.peak_mb = self.baseline_mb
        self._t = threading.Thread(target=self._run, daemon=True)
        self._t.start()

    def used_mb(self) -> float:
        return pynvml.nvmlDeviceGetMemoryInfo(self._h).used / 2**20

    def _run(self):
        while not self._stop.is_set():
            self.peak_mb = max(self.peak_mb, self.used_mb())
            time.sleep(self._interval)

    def reset_peak(self):
        self.peak_mb = self.used_mb()

    def stop(self):
        self._stop.set()
        self._t.join()


def free_gpu():
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()
        torch.cuda.ipc_collect()


REPORT: list[dict] = []


def stage(name: str, meter: VramMeter):
    """Context manager that records wall time and VRAM peak for one stage."""

    class _Stage:
        def __enter__(self):
            free_gpu()
            meter.reset_peak()
            self.t0 = time.perf_counter()
            print(f"\n=== {name} ===", flush=True)
            return self

        def __exit__(self, exc_type, exc, tb):
            dt = time.perf_counter() - self.t0
            peak = meter.peak_mb
            free_gpu()
            time.sleep(0.5)
            after = meter.used_mb()
            row = {
                "stage": name,
                "seconds": round(dt, 1),
                "vram_peak_mb": round(peak),
                "vram_peak_above_baseline_mb": round(peak - meter.baseline_mb),
                "vram_after_release_mb": round(after),
                "ok": exc_type is None,
            }
            if exc is not None:
                row["error"] = f"{exc_type.__name__}: {exc}"
            REPORT.append(row)
            print(f"--- {name}: {row}", flush=True)
            return False  # let exceptions propagate

    return _Stage()


# ---------------------------------------------------------------- helpers
def hf_token() -> str | None:
    tok = os.environ.get("HF_TOKEN")
    if tok:
        return tok
    try:
        from huggingface_hub import get_token

        return get_token()
    except Exception:
        return None


def ollama_generate(model: str, prompt: str, host="http://127.0.0.1:11434") -> dict:
    body = json.dumps(
        {"model": model, "prompt": prompt, "stream": False, "format": "json",
         "options": {"temperature": 0}}
    ).encode()
    req = urllib.request.Request(f"{host}/api/generate", data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as r:
        return json.loads(r.read())


def ollama_unload(model: str, host="http://127.0.0.1:11434"):
    body = json.dumps({"model": model, "keep_alive": 0}).encode()
    req = urllib.request.Request(f"{host}/api/generate", data=body,
                                 headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=60).read()


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("media", type=Path)
    ap.add_argument("--model", default="large-v3")
    ap.add_argument("--language", default="en")
    ap.add_argument("--batch-size", type=int, default=8)
    ap.add_argument("--compute-type", default="float16")
    ap.add_argument("--llm", default="gemma4:e4b")
    ap.add_argument("--out", type=Path, default=Path("spike_output"))
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    # 1. GPU check --------------------------------------------------------
    print("torch", torch.__version__, "| CUDA build", torch.version.cuda)
    print("CUDA available:", torch.cuda.is_available())
    if not torch.cuda.is_available():
        raise SystemExit("CUDA not available - check the cu128 PyTorch install.")
    cap = torch.cuda.get_device_capability(0)
    print("GPU:", torch.cuda.get_device_name(0), "| compute capability", f"{cap[0]}.{cap[1]}")
    print("Arch list compiled into torch:", torch.cuda.get_arch_list())
    # A tiny kernel launch - fails with 'no kernel image' on a non-Blackwell build.
    x = torch.randn(1024, 1024, device="cuda")
    print("Matmul test OK:", float((x @ x).sum()) is not None)
    del x

    meter = VramMeter()
    print(f"VRAM baseline (other apps): {meter.baseline_mb:.0f} MB")

    import whisperx  # imported late so the GPU check runs first

    t_audio = time.perf_counter()
    audio = whisperx.load_audio(str(args.media))
    duration = len(audio) / 16000
    print(f"Audio loaded: {duration:.1f} s in {time.perf_counter() - t_audio:.1f} s")

    # 2. Transcription ----------------------------------------------------
    with stage(f"transcribe ({args.model})", meter):
        model = whisperx.load_model(
            args.model,
            "cuda",
            compute_type=args.compute_type,
            language=args.language,
            asr_options={"condition_on_previous_text": False},
            vad_options={"vad_onset": 0.5, "vad_offset": 0.363},
        )
        result = model.transcribe(audio, batch_size=args.batch_size, language=args.language)
        del model
    (args.out / "1_transcribe.json").write_text(json.dumps(result, indent=2, ensure_ascii=False), "utf-8")

    # 3. Alignment --------------------------------------------------------
    with stage("align (wav2vec2)", meter):
        model_a, meta = whisperx.load_align_model(language_code=args.language, device="cuda")
        result = whisperx.align(result["segments"], model_a, meta, audio, "cuda",
                                return_char_alignments=False)
        del model_a
    (args.out / "2_align.json").write_text(json.dumps(result, indent=2, ensure_ascii=False, default=str), "utf-8")

    # 4. Diarization ------------------------------------------------------
    token = hf_token()
    if not token:
        print("\n!!! No Hugging Face token found - SKIPPING diarization. See docs/M0_SETUP.md")
        REPORT.append({"stage": "diarize", "ok": False, "error": "no HF token"})
    else:
        from whisperx.diarize import DiarizationPipeline

        with stage("diarize (pyannote)", meter):
            dia = DiarizationPipeline(token=token, device="cuda")
            dia_segments = dia(audio)
            result = whisperx.assign_word_speakers(dia_segments, result)
            del dia
        (args.out / "3_diarize.json").write_text(json.dumps(result, indent=2, ensure_ascii=False, default=str), "utf-8")

    print("\nTranscript:")
    for s in result["segments"]:
        print(f"  [{s['start']:6.2f}-{s['end']:6.2f}] {s.get('speaker', '?'):>10}: {s['text'].strip()}")

    # 5. Ollama, after WhisperX has released VRAM -------------------------
    free_gpu()
    time.sleep(1)
    print(f"\nVRAM before LLM: {meter.used_mb():.0f} MB (baseline {meter.baseline_mb:.0f} MB)")
    try:
        urllib.request.urlopen("http://127.0.0.1:11434/api/version", timeout=3).read()
    except OSError:
        raise SystemExit("\n!!! Ollama is not running. Start the Ollama app (or `ollama serve`) and re-run.")
    with stage(f"ollama ({args.llm})", meter):
        transcript = "\n".join(f"{s.get('speaker', '?')}: {s['text'].strip()}" for s in result["segments"])
        prompt = (
            "You are helping code a research interview.\n"
            'Question: "What is your favourite animal?"\n'
            f"Transcript:\n{transcript}\n\n"
            'Return JSON: {"answer_text": string, "confidence": number between 0 and 1}'
        )
        resp = ollama_generate(args.llm, prompt)
        print("LLM raw response:", resp["response"])
        json.loads(resp["response"])  # validate JSON
        print(f"LLM eval: {resp.get('eval_count')} tokens in {resp.get('eval_duration', 0) / 1e9:.1f} s")
        ollama_unload(args.llm)

    meter.stop()
    summary = {"media": str(args.media), "duration_s": round(duration, 1), "stages": REPORT}
    (args.out / "report.json").write_text(json.dumps(summary, indent=2), "utf-8")
    print("\n=== SUMMARY ===")
    for r in REPORT:
        print(r)


if __name__ == "__main__":
    main()
