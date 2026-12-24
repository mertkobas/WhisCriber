# M0 – Developer environment setup (Windows)

This is the manual setup for the **developer** machine. End users will get an
automatic first-run installer in M5.

## 1. Where things live

| What | Location | Why |
|---|---|---|
| Source code | this folder | – |
| Python 3.12 + virtual environment | `C:\Users\<you>\.whiscriber\python` and `...\.whiscriber\venv` | Keeps ~6 GB of libraries **out of OneDrive**, and away from the non-ASCII `Masaüstü` path, which some native libraries mishandle. |
| Whisper / alignment / pyannote models | `C:\Users\<you>\.cache\huggingface` and `...\.cache\torch` | Library defaults, not synced. |
| Ollama models | `C:\Users\<you>\.ollama\models` | Ollama default. |
| **Research projects (participant data)** | Anywhere **not** synced to a cloud service (not OneDrive, Dropbox, iCloud, Google Drive). | Participant data must never leave the machine. |

Because the environment is not in the default `.venv` folder, set two
variables in every new terminal before using `uv` (or run `scripts\dev_env.ps1`):

```powershell
$env:UV_PYTHON_INSTALL_DIR = "$env:USERPROFILE\.whiscriber\python"
$env:UV_PROJECT_ENVIRONMENT = "$env:USERPROFILE\.whiscriber\venv"
```

## 2. Install

Prerequisites (already on this machine): `uv`, `ffmpeg`, `Ollama`, NVIDIA driver.

```powershell
. .\scripts\dev_env.ps1
uv python install 3.12
uv sync            # installs exact versions from uv.lock (PyTorch from the CUDA 12.8 index)
ollama pull gemma4:e4b
```

**Why the CUDA 12.8 index:** the RTX 5070 is a "Blackwell" GPU (compute
capability 12.0 / `sm_120`). PyTorch builds for older CUDA versions don't contain
code for it and fail with *"no kernel image is available"*. `pyproject.toml`
tells `uv` to take `torch`, `torchaudio` and `torchvision` from
`https://download.pytorch.org/whl/cu128` on Windows.

**Why Python 3.12:** WhisperX 3.8.6 allows up to 3.13, but 3.12 is the version
its whole dependency stack (pyannote, CTranslate2, PyTorch 2.8) is most widely
tested on.

## 3. Hugging Face token (no longer needed)

Since the one-button setup, the Setup page downloads the speaker model without an
account (see [M5_INSTALL.md](M5_INSTALL.md)). The steps below are the fallback, if
that copy is not available.

Transcription and word alignment work without an account. **Speaker
diarization** uses a pyannote model that is "gated": it is free, but you must
log in and accept its terms once before it can be downloaded.

1. Create a free account at <https://huggingface.co/join>.
2. Open <https://huggingface.co/pyannote/speaker-diarization-community-1>,
   log in and accept the conditions (they ask for your affiliation/use).
3. Create a token at <https://huggingface.co/settings/tokens>:
   *Create new token → Read* (read-only is enough). Copy it.
4. Store it on this machine (it goes into `C:\Users\<you>\.cache\huggingface\token`):
   ```powershell
   . .\scripts\dev_env.ps1
   uv run hf auth login
   ```
   Paste the token when asked. Answer "n" to adding it as a git credential.

The token is only used to **download** the model the first time. After that
the model is cached locally and diarization runs fully offline.

## 4. Models and licences

| Stage | Model | Source | Licence | Gated? |
|---|---|---|---|---|
| Transcription | Whisper large-v3 (CTranslate2 conversion) | `Systran/faster-whisper-large-v3` (HF) | MIT | No |
| Voice activity detection | pyannote segmentation weights | bundled inside the `whisperx` package | MIT | No |
| Word alignment (English) | `WAV2VEC2_ASR_BASE_960H` | torchaudio (download.pytorch.org) | MIT (fairseq) | No |
| Word alignment (other languages) | per-language wav2vec2 models, e.g. `jonatasgrosman/wav2vec2-large-xlsr-53-*` | HF | mostly Apache-2.0 – check per language | No |
| Speaker diarization | `pyannote/speaker-diarization-community-1` | HF | **CC-BY-4.0** (credit pyannote in publications) | **Yes – accept terms + token** |
| LLM | Gemma 4 E4B, Q4_K_M (`gemma4:e4b`) | Ollama library | Apache-2.0 | No |

Library licences: WhisperX (BSD-2), faster-whisper (MIT), pyannote.audio (MIT),
PyTorch (BSD-3), Ollama (MIT).

## 5. Privacy switches

* **pyannote.audio 4 sends anonymous usage telemetry by default** (to
  `otel.pyannote.ai`: model/pipeline names, audio durations). WhisCriber sets
  `PYANNOTE_METRICS_ENABLED=false` before pyannote is imported. Every entry
  point of the app must keep doing this.
* `HF_HUB_DISABLE_TELEMETRY=1` is also set.
* Later (M5) the app will run with `HF_HUB_OFFLINE=1` once models are
  downloaded, so it never contacts Hugging Face during normal use.

## 6. Run the spike

```powershell
. .\scripts\dev_env.ps1
.\scripts\make_sample.ps1                               # synthetic 3-voice test clip
uv run scripts/m0_spike.py samples/sample_interview.mp4  # or any real file
```

Output: `spike_output/` (JSON per stage + `report.json` with timings and VRAM).

## 7. M0 results (2026-09-29, RTX 5070 Laptop 8 GB, synthetic 41.6 s clip)

| Stage | First run (incl. download) | Warm run | VRAM peak (above idle) |
|---|---|---|---|
| Transcribe, large-v3 float16 (incl. model load) | 71.4 s | 14.8 s | 4.8 GB |
| Align, wav2vec2 | 4.2 s | 1.0 s | 0.8 GB |
| Diarize, community-1 | 2.2 s | 1.7 s | 2.4 GB |
| Ollama gemma4:e4b (incl. load; 100 % GPU, 3.2 GB) | 38.1 s | 12.5 s | 4.3 GB |

Diarization found the 3 synthetic speakers correctly, except that one
Experimenter 2 question was attributed to the child. Both voices came from the
same TTS voice, so this is a hard case, and it's exactly why per-segment
speaker reassignment is part of M2.
Ollama must be running (tray app or `ollama serve`); the app should start it
automatically (M5).

VRAM returned to idle (431 MB) after every stage, so sequential load → run →
unload works. Known harmless warning: *"torchcodec is not installed
correctly"*. WhisperX passes audio to pyannote in memory, so torchcodec is
not used. It fails because torchcodec 0.7 supports FFmpeg 4–7 shared builds
only (this machine has FFmpeg 8).
