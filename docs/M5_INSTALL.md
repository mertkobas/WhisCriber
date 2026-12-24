# M5 – Installing WhisCriber on another computer (Windows and Mac)

## For users: Windows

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
     3. **Speaker separation** (optional): one click. No account is needed; a
        Hugging Face token is only a fallback if the download fails.
     4. **Speech models:** ~5 GB, with a progress bar.
     5. **Ollama + Gemma** (optional, for finding answers): install Ollama
        from ollama.com, then download the model from this page.
3. After setup, WhisCriber works **offline**. Reopen the Setup page any time
   with **⚙ Setup** (top right).

## For users: Mac

Transcribing needs an Apple chip (M1 or newer) and macOS 14 or newer. Any Mac
with macOS 13 or newer, Intel Macs included, can review projects that were
transcribed on another computer.

1. Open **`WhisCriber-<version>-mac.dmg`** and drag **WhisCriber** to the
   **Applications** folder next to it.
2. Open **WhisCriber** from Applications. macOS blocks it the first time,
   because the app is not signed with an Apple developer certificate yet: open
   *System Settings → Privacy & Security*, click *Open Anyway* and confirm.
   **First start** (internet needed): a message says that WhisCriber is being
   set up (~1–2 min), then the app opens on the **Setup** page. Tick the
   extras you want (speaker labels, finding answers) and click **Install**: it
   downloads everything that is missing, without an account or another app. On
   an Apple chip, Whisper runs on the chip's GPU.
3. To update, drag the newer version to Applications, replacing the old one.

## Where things are

### Windows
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

### Mac
| What | Where |
|---|---|
| Program (code, launcher, uv) | `/Applications/WhisCriber.app` |
| Copy of the code, private Python + transcription engine | `~/Library/Application Support/WhisCriber` (app, venv, python, cache, logs) |
| ffmpeg and Ollama, if the Mac had none | `~/Library/Application Support/WhisCriber/tools` |
| Speaker model | `~/Library/Application Support/WhisCriber/models` |
| Speech models | `~/.cache/huggingface`, `~/.cache/torch` |
| Ollama models | `~/.ollama` |
| Settings (reviewer name, recent projects) | `~/.whiscriber/config.json` |
| **Your research projects** | wherever you create them (suggested: `~/ResearchProjects`) |

**Uninstall:** move WhisCriber from Applications to the Trash, and delete
`~/Library/Application Support/WhisCriber` to remove its private Python and
engine too. Research projects, downloaded models and Ollama are left alone.

## If something goes wrong
The logs are in `%LOCALAPPDATA%\WhisCriber` (Windows) or
`~/Library/Application Support/WhisCriber` (Mac).

* The first start shows an error: check the internet connection and start
  again. Log: `setup.log`.
* A Setup step failed: `logs/setup-steps.log`.
* App problems: `logs/app.log`.
* Windows computers without an NVIDIA GPU use the CPU version: it works, but a
  10-minute recording can take 10+ minutes. Choosing the model
  `large-v3-turbo` in Settings is faster.

## For the developer: what Setup downloads

`src/whiscriber/firstrun.py` pins ffmpeg, Ollama (both Mac only) and the speaker
model to one version with SHA-256 checksums; a file that differs is refused. To
move to a newer version, change the address and the checksums together. The
checksums of the speaker model's weights are those shown on its
[official page](https://huggingface.co/pyannote/speaker-diarization-community-1/tree/main).
WhisCriber's own Ollama stops when WhisCriber is closed.

## For the developer: building the Windows installer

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

**Tested on Windows (2026-10-31):** fresh home folder and empty download cache →
launcher first start (Python + light components in 8 s on a fast connection)
→ Setup page detected the RTX 5070 → engine install (CUDA build) → project
created, 43 s recording transcribed on the GPU → model download step with
progress (missing models only).

## For the developer: building the Mac app

On a Mac with the Xcode command line tools and `uv`:

```bash
bash scripts/build_mac.sh
```

1. Assembles `build/mac/WhisCriber.app`: code, `uv.lock`, one `uv` for both
   Apple-chip and Intel Macs, and the launcher `packaging/mac/launcher.sh`.
2. Signs it and packs it as `dist/WhisCriber-<version>-mac.dmg`.

GitHub builds it too (`.github/workflows/mac.yml`), on an Apple-chip and an
Intel Mac: by hand (Actions → *Mac app* → *Run workflow*) or when a version tag
(`v*`) is pushed. It runs the tests, builds the app, starts it once as on a new
Mac, and keeps the `.dmg` as an artifact of the run. It does not add it to a
GitHub release.

**Engine:** Macs use the extra `cpu`. On Apple-chip Macs it includes
`mlx-whisper`, which runs Whisper on the chip's GPU; word timing and speaker
separation run on the processor.

**Signing** (optional, later): without a certificate the app only gets a local
("ad hoc") signature, so macOS blocks the first start. `build_mac.sh` signs with
the certificate named in `MAC_SIGN_IDENTITY`. Avoiding the block also needs an
Apple Developer account and notarization, which the script does not do yet.
