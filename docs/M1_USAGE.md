# M1 – Batch transcription from the command line

Open PowerShell in the WhisCriber folder and load the environment once per terminal:

```powershell
. .\scripts\dev_env.ps1
```

## 1. Create a project

```powershell
uv run whiscriber init C:\ResearchProjects\MyStudy --name "My study" --language en
```

* `--language` is required on purpose. Automatic language detection is
  unreliable for children's speech, so every file in a project is transcribed
  in one stated language.
* Projects inside OneDrive, Dropbox, Google Drive or iCloud folders are
  refused, because participant data must stay on this computer.

## 2. Add the question protocol

```powershell
uv run whiscriber questions C:\ResearchProjects\MyStudy examples\questions_ie.txt
```

One question per line. Optional alternative wordings go after ` | `. A CSV
with a `text` column (and optional `id`, `variant1`, `variant2`, …) also works.
The questions are used to find answers in M3. By default they are **not** fed
to Whisper; see "Question prompt" below.

## 3. Import media (+ optional metadata)

```powershell
uv run whiscriber import C:\ResearchProjects\MyStudy C:\ResearchData `
    --metadata C:\ResearchData\metadata.csv --filename-column filename --id-column participant_id
```

* Each file becomes `participants\<file name without extension>\`.
* Original media are **not copied**; the project stores their path and a
  fingerprint (SHA-256). Importing the same folder again only adds new files.
* The metadata CSV can come straight from Excel (comma or semicolon). One
  column must hold the full filename including extension. WhisCriber lists
  CSV rows with no matching file, and files with no CSV row.
* Metadata can be added or replaced later with `whiscriber metadata`.

## 4. Transcribe

```powershell
uv run whiscriber transcribe C:\ResearchProjects\MyStudy
```

It is safe to close the window, lose power or press Ctrl+C at any time:
**running the same command again continues where it stopped.** Finished
files are never re-done. A file that fails is retried automatically on the
next run (up to 3 times; after that use `--retry-failed`). Errors are in
`participants\<id>\errors.log` and `logs\batch.log`.

What happens:

1. **proxy**: a browser-playable copy (`proxy.mp4`) for the review screen.
   If the original is already H.264/AAC MP4 this is a lossless copy that
   takes seconds; other formats are converted to 720p H.264.
2. **asr**: Whisper transcribes (voice-activity detection on,
   "condition on previous text" off to reduce repeated/hallucinated lines).
3. **align**: exact start and end times for every word.
4. **diarize**: pyannote labels speakers `SPEAKER_00`, `SPEAKER_01`, …
   (roles are assigned by you during review, in M2).
5. **finalize**: writes `raw_transcript.json` (never changed afterwards),
   `transcript.json` (the copy you will edit), `speakers.json` and a first
   entry in `history.jsonl`.

Each model is loaded once for the whole batch, and only one model is in GPU
memory at a time.

## 5. Check progress and results

```powershell
uv run whiscriber status C:\ResearchProjects\MyStudy
uv run whiscriber show   C:\ResearchProjects\MyStudy P01_session1
```

## Settings

```powershell
uv run whiscriber set C:\ResearchProjects\MyStudy prompt_mode=off max_speakers=4
```

| Setting | Default | Meaning |
|---|---|---|
| `language` | `en` | spoken language |
| `model` | `large-v3` | Whisper model (`large-v3`, `large-v3-turbo`, `medium`, `small`, …) |
| `prompt_mode` | `off` | `off`, `initial_prompt` (question texts), `hotwords` (key words only). See below. |
| `min_speakers` / `max_speakers` | none | hint the number of speakers to the diarizer |
| `batch_size` | 8 | lower to 4 if the GPU runs out of memory |
| `diarize` | true | speaker separation on/off |

Changing settings affects files transcribed afterwards. Files already done
keep their original output. Every `raw_transcript.json` records the exact
settings and library versions used, for your methods section.

## Question prompt: tested, off by default

The M1 plan was to give Whisper the question list as a prompt so that it
would recognise the questions better. We tested this on the 3 pilot
recordings (2026-09-29), transcribing each one three ways:

| Mode | Questions recognised | Children's answers | Other effects |
|---|---|---|---|
| `off` | 9/9 in all files | all present | – |
| `initial_prompt` | 9/9 in 2 files; **Q8 missing** in 1 | **many short answers dropped** ("One.", "Water.", "Milk.", "A pound of rocks."); "First place" → "West Bay" | digits instead of words ("5 sheep") |
| `hotwords` | mostly | mostly present | sentences run together without punctuation, new errors ("four DJs") |

Whisper follows a prompt so closely that it skips short speech that doesn't
fit it, and those short utterances are exactly the answers we need. Without a
prompt the questions were already recognised almost perfectly. The questions
are therefore used only for finding answers (M3). The option stays available
for other kinds of recordings.

## Project folder

```
MyStudy\
  project.json          settings, questions, speaker role names, schema version
  metadata.csv          copy of the imported metadata
  logs\batch.log
  participants\<id>\
    source.json         original path, SHA-256, duration, codecs
    processing.json     queue state per stage (for crash recovery)
    work\               intermediate output of each stage
    proxy.mp4
    raw_transcript.json untouched engine output
    transcript.json     editable copy (segment ids, status = auto)
    speakers.json       SPEAKER_xx -> role (empty until review)
    history.jsonl       log of every change
    errors.log          only if something failed
```
