# Third-party components

WhisCriber does not bundle these; they are downloaded on first start (Python
packages via uv, models from their official sources) and keep their own licences.

| Component | Licence | Downloaded from |
|---|---|---|
| Python 3.12 (python-build-standalone) | PSF | github.com/astral-sh/python-build-standalone |
| uv (bundled in the installer) | MIT / Apache-2.0 | github.com/astral-sh/uv |
| WhisperX | BSD-2-Clause | PyPI |
| faster-whisper, CTranslate2 | MIT | PyPI |
| PyTorch, torchaudio, torchvision | BSD-3-Clause | download.pytorch.org |
| pyannote.audio (usage telemetry switched off by WhisCriber) | MIT | PyPI |
| FastAPI, Uvicorn, pydantic, pywebview, openpyxl, pympi-ling, RapidFuzz, NumPy, huggingface_hub | MIT / BSD | PyPI |
| Whisper large-v3 (`Systran/faster-whisper-large-v3`) | MIT | Hugging Face |
| wav2vec2 large LV-60k (`WAV2VEC2_ASR_LARGE_LV60K_960H`) | MIT (fairseq) | download.pytorch.org |
| `pyannote/speaker-diarization-community-1` | CC-BY-4.0 (credit pyannote in publications) | Hugging Face: unofficial copy `pyannote-community/speaker-diarization-community-1`, unchanged (checked by SHA-256); fallback: the official page (free account) |
| Gemma 4 E4B (`gemma4:e4b`, optional) | Apache-2.0 | Ollama |
| ffmpeg (Windows: `Gyan.FFmpeg`; Mac: 6.1.1 from ffmpeg-static) | GPL / LGPL | winget; github.com/eugeneware/ffmpeg-static |
| Ollama (optional; Windows: installed by the user) | MIT | ollama.com; Mac: github.com/ollama/ollama |
