# M5 – Installing WhisCriber on another computer (Windows)

## For users

1. Run **`WhisCriber-Setup-<version>.exe`**. No administrator rights are
   needed; it installs for the current user only. Windows may show a blue
   "Windows protected your PC" (SmartScreen) message because the installer is
   not code-signed yet: click *More info → Run anyway*.
2. Start **WhisCriber** from the Start menu. **First start** (internet needed):
   * a small window sets up a private copy of Python and the app (~1–2 min);
   * the app opens on the **Setup** page. Work through it:
     1. **Transcription engine:** the right version is recommended for the
        computer (NVIDIA GPU or CPU), ~3 GB.
     2. **ffmpeg:** one click (uses Windows' own package manager).
     3. **Hugging Face token:** free account + accept the speaker model's
        conditions + paste a read token (only for downloading).
     4. **Speech models:** ~5 GB, with a progress bar.
     5. **Ollama + Gemma** (optional, for finding answers): install Ollama
        from ollama.com, then download the model from this page.
3. After setup, WhisCriber works **offline**. Reopen the Setup page any time
   with **⚙ Setup** (top right).

### Where things are
| What | Where |
|---|---|
| Program (code, launcher, uv) | `%LOCALAPPDATA%\Programs\WhisCriber` |
| Private Python + transcription engine | `%LOCALAPPDATA%\WhisCriber` (venv, python, cache, logs) |
| Speech models | `%USERPROFILE%\.cache\huggingface`, `%USERPROFILE%\.cache\torch` |
| Ollama models | `%USERPROFILE%\.ollama` |
| Settings (reviewer name, recent projects) | `%USERPROFILE%\.whiscriber\config.json` |
| **Your research projects** | wherever you create them (never inside the program folders) |

**Uninstall** (Windows Settings → Apps) removes the program and its private
Python environment. Research projects, downloaded models and Ollama are left
alone.

### If something goes wrong
* First-start window shows an error: check the internet connection and start
  again. Log: `%LOCALAPPDATA%\WhisCriber\setup.log`.
* App problems: `%LOCALAPPDATA%\WhisCriber\logs\app.log`.
* Computers without an NVIDIA GPU use the CPU version: it works, but a
  10-minute recording can take 10+ minutes. Choosing the model
  `large-v3-turbo` in Settings is faster.

## For the developer: building the installer

```powershell
.\scripts\build_installer.ps1
```

1. Stages the app in `build\app\`: code, `uv.lock`, the bundled `uv.exe`, and
   the launcher `WhisCriber.exe`, compiled from
   `packaging\launcher\WhisCriberLauncher.cs` with the C# compiler built into
   Windows.
2. If **Inno Setup 6** is installed (`winget install JRSoftware.InnoSetup`), it
   builds `dist\WhisCriber-Setup-<version>.exe` from `packaging\WhisCriber.iss`.

The installer is small (~15 MB, mostly `uv.exe`) because nothing
heavy is bundled. Everything is installed from `uv.lock`, so every computer
gets exactly the same package versions.

**Dependencies** (`pyproject.toml`): the light dependencies open the app; the
transcription engine is the extra `cuda` (PyTorch from the CUDA 12.8 index,
needed for RTX 50xx) or `cpu`. Dev setup: `uv sync --extra cuda`.

**Code signing** (optional, later): sign `WhisCriber.exe` and the installer
with a code-signing certificate (`signtool sign /fd sha256 /tr <timestamp-url> …`)
to avoid the SmartScreen warning.

**macOS** (later): build on a GitHub Actions macOS runner, sign with an Apple
Developer ID, notarize, and ship a `.dmg`. This needs a GitHub repository and an
Apple Developer account. On Macs the transcription engine runs on the CPU
(WhisperX's backend does not use the Apple GPU).

**Tested (2026-10-31):** fresh home folder and empty download cache →
launcher first start (Python + light components in 8 s on a fast connection)
→ Setup page detected the RTX 5070 → engine install (CUDA build) → project
created, 43 s recording transcribed on the GPU → model download step with
progress (missing models only).
