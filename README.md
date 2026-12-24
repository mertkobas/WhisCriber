<img src="docs/logo.svg" width="72" alt="">

# WhisCriber

**Offline transcription and answer coding for research recordings.**

[**Download for Mac**](../../releases/latest) · Windows: installer not available yet · [User guide](docs/guide.html) · [Report a problem](../../issues)

![The review window: video and waveform on the left, the transcript with coded answers on the right. The interview is invented, with computer voices.](docs/img/review.webp)

WhisCriber transcribes interview and experiment videos on your own computer.
It finds the answers to your standardized questions, and lets you check
everything in a review window next to the video. Results are exported as
tables (CSV/Excel) and ELAN files. Nothing is uploaded anywhere: recordings,
transcripts and codes never leave the computer.

It was built for developmental psychology studies (children answering a fixed
set of questions on video), but works for any recordings with a question
protocol.

---

## What it does

| Step | What happens |
|---|---|
| **Transcribe** | Whole folders of videos/audio are transcribed in one batch with [WhisperX](https://github.com/m-bain/whisperX): Whisper large-v3, word-level timing (wav2vec2 alignment), and optional speaker separation (pyannote). Onsets that the aligner stretched over silence are corrected automatically. |
| **Find answers** | For each recording, WhisCriber locates where each question was asked and suggests the child's answer, using a local language model (Gemma via [Ollama](https://ollama.com)) with a rule-based fallback. The experimenter's echo of an answer is ignored, and the first real answer counts. |
| **Target words** | Instead of (or next to) questions, fill in a table of your own categories and the words that belong to each (e.g. *Mental state words*: `think, know, believe*`; spellings that count as one word with `because \| cause`). Every occurrence is found with its start and end, a "Target words only" view shows just those places, and the export gets `target_words.csv` (one row per occurrence, with its category) and `target_counts.csv` (counts per word and per category). Occurrences follow the transcript: correct a word and the list updates. |
| **Custom codes** | Your own coding scheme (e.g. *Prompted*, *Off-task*, *Self-correction*). Select a line, or highlight some of its words, press **K** and the code's number. Codes follow their lines through edits, splits and merges, a blind second coder has a separate set, and the export gets `codes.csv` (one row per coded place with onset, offset and text) and `code_counts.csv` (how often and how many seconds per recording). |
| **Categorize & score** | You define the answer categories as columns of the questions table (by default *Correct* and *Intuitive*, the typical wrong answer; add e.g. *Half correct*), with points for each. Answers are categorized from the expected answers you write in each column, or as *Other*. |
| **Review** | Video and transcript are synced, with the current word highlighted. Number keys code answers (Q1 = 1 … Q10 = 0), and highlighting words with the mouse codes just those words. Shift + number does the same for where a question is asked, when the search missed it or it was asked twice. A sound view (waveform or spectrogram) with frame-by-frame audio helps set exact onsets, and a "Questions only" view skips everything between the questions. Every change is saved immediately and can be undone. |
| **Onsets to check** | Forced alignment tends to start a line slightly late. WhisCriber listens to each recording once and marks lines whose sound begins earlier than their start (**◂ 90 ms**). **U** jumps to the next answer whose onset should be checked, **S** accepts the suggestion, **A** sets your own. Nothing is changed automatically. *Reliability… → Onsets* reports how far the automatic onsets were from the ones set by hand, with a sentence for the methods section. Words the transcription was less sure about get a dotted underline. |
| **Missing speech** | If the transcription missed a quiet answer, Whisper can listen to just that stretch again, or you type the line yourself. |
| **Reliability** | A second reviewer gets an independent copy (**Share…**): the recordings, your questions and codes, and the automatic transcript, but none of your corrections or answers. Or a second coder codes blind on your transcript. WhisCriber computes Cohen's κ for answer category and answer location, coder vs coder or coder vs automatic, and writes a methods paragraph. |
| **Export** | You tick what you need: `answers_wide.csv` / `answers_long.csv` / `answers.xlsx` (answer, category, score, onset, latency, durations, coder), word-by-word timings (questions and answers only, or every word of every transcript), and per-recording transcripts as TXT, CSV, JSON, SRT/VTT subtitles, ELAN `.eaf` and Praat `.TextGrid`. Recordings not yet reviewed and unchecked automatic answers can be left out. |

## Reviewing on another computer (no models needed)

Research assistants who only review do not need a strong computer or any
downloads. On first start, choose **I only review**: the Setup page is skipped.

* Copy or share the **project folder** (it contains a playback copy of every
  recording, so the original videos are not needed for reviewing) and open its
  `.whiscriber` file.
* Everything except transcribing works: watching, correcting, adding lines
  (**Insert**), coding answers, target words, the sound view, reliability, export.
* Or **File → Save as one file…**: the whole project in one `.whiscriber` file
  (transcripts, corrections, review progress, codes, history; playback copies
  optional). Opening it unpacks it into a folder next to it.
* When a project is opened, WhisCriber looks for missing recordings by itself
  (the project's folder, the folders next to it, and where recordings were found
  before), also renamed ones, by their content. Otherwise **Locate recordings…**.
* If two people open the same project folder at once, WhisCriber shows who
  else has it open. Do not work on the same recording at the same time: the
  later save overwrites the earlier one.
* A recording can also be transcribed completely by hand: **type by hand** in
  the recordings table.

## Privacy

* Everything runs locally. After the one-time setup, WhisCriber works
  **offline**.
* Internet is only needed during setup, to download the program components and
  the speech models.
* The local web server listens only on `127.0.0.1` and requires a per-session
  key.
* Keep projects **out of cloud-synced folders** (OneDrive, Dropbox …). WhisCriber
  refuses to create projects there.
* Every edit is recorded with the reviewer's name in `history.jsonl`, so changes
  can be traced.

## Requirements

* **Windows 10 or 11**, 64-bit. An **NVIDIA graphics card** is strongly
  recommended (tested on an RTX 5070 Laptop GPU). Without one, the CPU version
  works, but a 10-minute recording can take 10+ minutes.
* or a **Mac**:
  * to transcribe: an **Apple chip** (M1 or newer) and **macOS 14** or newer.
    Whisper runs on the chip's GPU;
  * only to review: any Mac with **macOS 13** or newer, Intel Macs included.
* About **8 GB** of free disk space (~3 GB for the engine, ~5 GB for the speech
  models), plus ~10 GB if you use the optional answer model.
* For finding answers with the language model (optional): [Ollama](https://ollama.com).
  On a Mac, the Setup page installs it.

## Installation

### Windows

1. Run **`WhisCriber-Setup-<version>.exe`**.
   * No administrator rights are needed; it installs for your user account only.
   * Windows may show "Windows protected your PC" because the installer is not
     code-signed yet. Click *More info → Run anyway*.
2. Start **WhisCriber** from the Start menu.
   * On first start it sets up a private copy of Python (1–2 minutes), then
     opens the **Setup** page.
3. Work through the [Setup page](#the-setup-page).

### Mac

1. Open **`WhisCriber-<version>-mac.dmg`** and drag **WhisCriber** to the
   **Applications** folder next to it. The same file works on Apple-chip and
   Intel Macs.
2. Open **WhisCriber** from Applications.
   * macOS blocks it the first time, because the app is not signed with an
     Apple developer certificate yet. Open *System Settings → Privacy &
     Security*, click *Open Anyway* next to the message about WhisCriber, and
     confirm. This is needed once.
   * On first start it sets up a private copy of Python (1–2 minutes, internet
     needed), then opens the **Setup** page.
3. Work through the [Setup page](#the-setup-page).

### The Setup page

**On a Mac** with an Apple chip and macOS 14 or newer, one button does it all:

1. Tick what you want besides transcribing:
   * **Label who is speaking** (about 34 MB);
   * **Find answers with a language model** (about 10 GB).
2. Click **Install** (about 8 GB). No account and no other app is needed. Both
   extras can be added later, the first one also to finished transcripts.

If the Mac already has ffmpeg or Ollama, WhisCriber uses those. The single steps
below are under *Install or repair the parts one by one*.

**On Windows**, work through the steps:

1. **Transcription engine** (~3 GB): click *Install*. The NVIDIA GPU version is
   recommended automatically if you have a suitable card, otherwise the CPU
   version is used.
2. **ffmpeg**: one click.
3. **Speaker separation** (optional): one click. Only needed for labels of *who*
   is speaking. Without it, transcripts, timings, finding answers and target
   words work the same, and speakers can be added to finished transcripts later
   (**Add speakers…** on the project page) without transcribing again.
4. **Speech models**: downloaded once (~5 GB).
5. **Ollama + Gemma** (optional, for *Find answers*): install Ollama from
   ollama.com, then download the model from the Setup page.

The speaker model is downloaded from an unofficial copy that needs no account.
WhisCriber checks that its files are identical to the official ones. If the copy is
not available, the Setup page explains how to get the official model with a free
[Hugging Face](https://huggingface.co) account.

You can reopen the Setup page any time with **⚙ Setup** (top right).

### Updating

On Windows, run the newer installer. On a Mac, open the newer `.dmg` and drag
WhisCriber to Applications again, replacing the old one. The engine and models
stay installed.

## Quick start

1. **+ New project**: give it a name, choose a folder (not in OneDrive), and set
   the language.
2. **Add recordings…**: choose the folder with the videos. Files are not
   copied.
3. **Metadata** (optional): a CSV with participant IDs, conditions … matched by
   file name. Participant IDs can also be typed per recording.
4. **Questions & answers…**: one row per question, with its correct and
   intuitive answers.
   * Paste rows straight from Excel, or import an `.xlsx` / `.csv` file.
   * Set the points per category under *Scoring*.
   * **Each question needs its own row.**
5. **Start** transcription. You can review finished recordings while the rest
   are processed.
6. **Find answers**: the suggestions appear in yellow.
7. **Review** each recording:
   * press the question's number to accept or change an answer (it turns
     green);
   * press **N** to go to the next answer to check;
   * click **Next recording ▸** to move on.
8. **⭳ Export results…** writes a new dated folder inside the project.

### Most used keys in the review window

| Key | Action |
|---|---|
| Space | play / pause |
| ← / → | one frame back / forward (plays that frame's sound with the sound view on) |
| J / L | 3 seconds back / forward |
| ↑ / ↓ | previous / next line |
| 1 … 9, 0 | the selected line (or highlighted words) is the answer to Q1 … Q10 |
| Shift + 1 … 9, 0 | the selected line (or highlighted words) is where Q1 … Q10 is asked; several lines allowed |
| N | next answer to check |
| A / D | set the line's start / end to the video position |
| S | start the line where vocal sound begins (◂ marker) |
| Enter | edit the line's text |
| Z | merge with the next line |
| I / H | missing speech: type a line / let Whisper listen again |
| Q / W / E | slower / normal / faster |
| R | loop the selected line |
| Ctrl+Z (Mac: ⌘Z) | undo |

The full list is under **⌨ Shortcuts** in the app.

## Documentation

* [Detailed reviewing notes](docs/M2_REVIEW.md): reviewing, coding, categories, reliability,
  sound view, missing speech, exporting.
* [Installation details](docs/M5_INSTALL.md): where everything is installed,
  troubleshooting, building the installer.
* [Command line](docs/M1_USAGE.md): batch use without the window.
* [Developer setup](docs/M0_SETUP.md).

## Where things are stored

**Your project folder** (wherever you created it):

```
<project>/
  <name>.whiscriber       opens the project (double-click, or "Open project…")
  project.json            questions, expected answers, scoring, settings
  metadata.csv            your metadata (if imported)
  participants/<recording>/
    source.json           the original file: path, length, checksum
    transcript.json       the transcript you review (words with times)
    raw_transcript.json   the untouched WhisperX output
    flags.json            coded answers (main coding)
    codings/<coder>.json  independent (blind) codings for reliability
    auto_codes/*.json     every automatic "Find answers" run, unchanged
    speakers.json         speaker labels and roles
    history.jsonl         every edit: who, when, before/after
    proxy.mp4             playback copy for the review window
  reviews/<reviewer>/     an independent reviewer's transcripts and codes (Share… → Add a reviewer's work)
  exports/<date_time>/    each export in its own folder
```

**The program** and its files:

| | Windows | Mac |
|---|---|---|
| Program | `%LOCALAPPDATA%\Programs\WhisCriber` | `/Applications/WhisCriber.app` |
| Private Python and engine, speaker model; on a Mac also ffmpeg and Ollama | `%LOCALAPPDATA%\WhisCriber` | `~/Library/Application Support/WhisCriber` |
| Logs | `%LOCALAPPDATA%\WhisCriber\logs` | `~/Library/Application Support/WhisCriber/logs` |
| Speech models | `%USERPROFILE%\.cache\huggingface` and `…\.cache\torch` | `~/.cache/huggingface` and `~/.cache/torch` |
| Settings (reviewer name, recent projects) | `%USERPROFILE%\.whiscriber\config.json` | `~/.whiscriber/config.json` |

To open a `~/Library` folder on a Mac, choose *Go → Go to Folder…* in the
Finder and paste the path.

**Uninstalling** never touches your projects or the downloaded models. On
Windows, use *Settings → Apps*. On a Mac, move WhisCriber from Applications to
the Trash; to remove its private Python and engine too, also delete
`~/Library/Application Support/WhisCriber`.

## Troubleshooting

The log files named here are in the WhisCriber folder: `%LOCALAPPDATA%\WhisCriber`
on Windows, `~/Library/Application Support/WhisCriber` on a Mac.

| Problem | What to do |
|---|---|
| "The transcription engine is not installed yet" | ⚙ Setup → step 1 → *Install*. |
| macOS does not let you open WhisCriber | *System Settings → Privacy & Security → Open Anyway* (see [Mac installation](#mac)). |
| Setup says "This Mac cannot transcribe" | Transcribing needs an Apple chip and macOS 14 or newer. Reviewing works on this Mac. |
| A Setup step failed | See `logs/setup-steps.log`. |
| The first-start window shows an error | Check the internet connection and start again. Log: `setup.log`. |
| Only the first question is found | The questions were entered as one question. Open **Questions & answers…** and give each question its own row, then run *Find answers* again. |
| An answer is missing from the transcript | Pause there and press **H** (listen again) or **I** (type it). |
| The app behaves oddly | See `logs/app.log`. |

## Citing

If you use WhisCriber in a publication, please describe the automatic steps and
credit the underlying models:

* Whisper (Radford et al., 2023), *Robust Speech Recognition via Large-Scale
  Weak Supervision*.
* WhisperX (Bain et al., 2023), *WhisperX: Time-Accurate Speech Transcription of
  Long-Form Audio*.
* pyannote.audio speaker diarization (`speaker-diarization-community-1`, CC-BY-4.0:
  credit required).
* Gemma (Google), if answers were found automatically.

The reliability report (Reliability… → Save report) includes a ready-made
methods paragraph with κ values and the settings used.

## For developers

* **Requirements:** Python 3.12, managed by [uv](https://github.com/astral-sh/uv).
* **Layers:** data (`src/whiscriber/project`), engines (`engines`, `pipeline`),
  user interface (`ui`, a FastAPI server with a plain HTML/JS front end shown in
  a pywebview window). The interface talks to the data only through the local
  API.

```powershell
. .\scripts\dev_env.ps1                 # keeps Python and the environment outside OneDrive
uv sync --extra cuda                    # or --extra cpu
uv run pytest                           # tests
uv run whiscriber app <project>         # open the app (add --browser to use a web browser)
.\scripts\build_installer.ps1           # dist\WhisCriber-Setup-<version>.exe (needs Inno Setup 6)
```

The Mac app is built on a Mac with `bash scripts/build_mac.sh`, or by GitHub
(Actions → *Mac app* → *Run workflow*, see `.github/workflows/mac.yml`), which also
starts it once as a check. Transcribing needs an Apple chip and macOS 14 or newer;
reviewing works on any Mac with macOS 13. On a Mac, Whisper runs on the Apple chip's GPU with
[mlx-whisper](https://github.com/ml-explore/mlx-examples/tree/main/whisper) (part of the `cpu`
extra there), on the same speech stretches WhisperX finds; word timing and speaker separation
run on the processor.

The version number is in `pyproject.toml` and `src/whiscriber/__init__.py`.
Raise it for every installer, so installed copies update their environment.

### The website

The website is the `docs` folder (`index.html`, `guide.html`). It is plain HTML
with nothing to build, and it loads nothing from other servers. Its pictures show
an **invented** interview with computer voices. Never use a real recording:

```powershell
uv run python scripts/make_demo.py C:\ResearchProjects\Demo_media
# make a project from those three files in the app, transcribe, Find answers, then:
uv run python scripts/site_shots.py "C:\ResearchProjects\<that project>"
```

## Licence

WhisCriber's own code is under the [MIT licence](LICENSE): you may use, change
and share it, as long as you keep the copyright notice. Third-party components
and models keep their own licences; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
