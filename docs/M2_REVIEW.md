# M2 – Reviewing transcripts

## Opening the app

Double-click **`Start WhisCriber.cmd`** in the WhisCriber folder, or in a terminal:

```powershell
. .\scripts\dev_env.ps1
uv run whiscriber app                                  # asks which project to open
uv run whiscriber app C:\ResearchProjects\MyStudy      # opens it directly
```

On first start, enter your name or initials. They are saved with every change
you make (`history.jsonl`), so edits by different coders can be told apart. You
can change it with the button at the top right.

## Starting a project (no command line needed)

1. **+ New project**: give it a name, choose where to save it (not in a
   cloud folder), and set the spoken language and model.
2. The project page shows four steps:
   1. **Add recordings…**: choose the folder with the videos/audio. Files are
      not copied; files already in the project are skipped.
   2. **Import CSV…** (optional): choose the metadata file. WhisCriber guesses
      which column holds the file names and which holds participant IDs,
      then lists CSV rows without a recording and recordings without a row.
   3. **Questions & answers…**: a table with one row per question. Its columns:
      * **Name** (optional): a short name for the row, e.g. *Race*, shown next
        to Q1;
      * **Question**, as it is asked;
      * one column per **answer category**. A new project starts with
        *Correct* (1 point) and *Intuitive* (0 points), but the columns are yours:
        rename them in their header, set their points, move them (← →), remove
        them (✕), or add more with **+ Answer column** (e.g. *Half correct*,
        0.5 points);
      * **Other wordings** of the question (optional; hide or show the column
        with its button).

      You can:
      * type into the cells;
      * copy rows from your Excel/Word table and paste them into a cell with
        Ctrl+V (the columns are filled from that cell onwards);
      * **Import file** (.xlsx, .csv or .txt). Columns are recognised by their
        headers ("Question", "Name", and the names of your answer columns, e.g.
        "Correct answer", "Intuitive incorrect answer"); other columns such as
        German wording or percentages are ignored. Without headers, the columns
        are read as question, then your answer columns in order.
        Questions that are already in the project keep their codes.

      Several answers in one cell are separated by `;`, `,` or new lines.
      **Each question needs its own row.** Otherwise "Find answers" looks for one
      long question and finds only the first. Below the table, **Scoring** sets
      the name and points for answers that fit no column (default *Other*,
      0 points), and the points for *No answer* and *Not asked* (empty = not
      scored). The points give the score columns and totals in the export.
   4. **Start**: transcribes everything that is waiting. A progress bar and
      log appear. **Stop after this file** stops safely, and pressing Start
      again continues where it stopped. While it runs you can already review
      recordings that are finished. **Settings…** changes the language,
      model, or the expected number of speakers.

## Project home

One row per recording: participant name (from the metadata ID column, or
the file name), length, transcription status, number of speakers (and how
many have a role), answer flags (M3) and review status. Click a transcribed
recording to open it.

## Onset/offset correction

The word aligner sometimes stretches the first word of a segment back over a
preceding pause (on the pilot files: child answers 1–6 s early, once 12 s).
WhisCriber detects words that contain clear silence and trims them to the part
with sound, with a small margin so soft onsets are kept. It then re-checks the
speaker label. This happens automatically after transcription and is logged
in `history.jsonl`. Older transcripts can be corrected with
`uv run whiscriber refine-timing <project>`; segments already checked by a
person are never changed.

## Reviewing a recording

**Left:** video, playback controls, a timeline (one row per speaker; click to
jump), and the **speaker panel**.
**Right:** the transcript. The segment being played is highlighted, and so is the
word being spoken. The selected segment has a blue outline and a toolbar.

### Coding answers (number keys)
The question list defines the columns of your results table: line 1 = **Q1**
(key **1**), line 2 = **Q2** (key **2**) … line 10 = key **0**.
* Select the line with the child's answer and press the question's number.
  The line gets a green **Q-tag**, and the **Answers** panel shows the answer and
  its time. Press the same number again to remove it. An answer can span
  several lines (press the number on each), and a line can only belong to one
  question.
* In the Answers panel, mark a question **No answer** (asked, but the child
  did not answer) or **Not asked**.
* **Where a question is asked** is found automatically (tag `Q1 asked?`). To
  correct it, or if it was not found, select the line and press **Shift + the
  question's number**, or use **Question…** on the line (tag `Q1 asked ✓`).
  * A question can have **several lines**: press it on each line.
  * With words highlighted, only those words are the question (useful when a
    line also holds the answer).
  * The first mark replaces the automatic location; on a line that already
    holds the automatic location it accepts that location as it is. Pressing it
    on a marked line removes that line.
  * A question **asked twice**: mark both. Its onset is the start of the first
    marked line and its offset the end of the last, so latency counts from the
    end of the last marked line. To measure from the first asking, mark only
    that one.
  * A question marked as asked is no longer "not asked". *Find answers* never
    changes a marked location and looks for the answer right after it. In the
    export, `question_coding` says whether the location is `manual` or
    `automatic`.
  * In the *Questions only* view, a question that was never located is hidden:
    switch to *Whole recording* to find and mark it.
* Each row in the Answers panel shows **Q** (where the question starts) and
  **A** (where the answer starts). Click either time to jump exactly there.
* **Edit questions…** (Answers panel) changes the list at any time. Reworded,
  reordered or inserted questions keep their codes; each question has a
  stable internal ID.
* **✎ ID** (next to the recording's name) sets the participant ID directly,
  so no metadata file is needed. It overrides the ID from a metadata CSV.

Codes are saved in `flags.json` (question → lines, time span, text, who coded
it), logged in `history.jsonl`, and can be undone.

### Finding answers automatically (step 5)
On the project page, **Find answers** goes through every transcribed
recording:
1. It finds where each question was asked (fuzzy matching, so paraphrases,
   questions split over several lines and repeated questions are handled).
2. It takes the speech between that question and the next one.
3. It asks a local language model (Gemma via Ollama, on this computer, never
   online) for the child's answer: the first real reply, not the
   experimenter's echo, with only the answer words ("I'm going with water" →
   "water"). Wrong answers count as answers.
4. If the model's reply can't be used, a simple rule is used instead (first
   reply after the question) and marked as such.

Suggestions appear **yellow** with a confidence (e.g. `? 89%`). Answers you
confirmed are **green** and are never changed by a new run. In the recording:
* **N** (or *Next to check ▸*) jumps to the next answer to check, lowest
  confidence first.
* Press the question's number on a yellow answer, or **✓ Accept**, to
  confirm it.
* To correct it, highlight the right words with the mouse and press the
  number (or select another line and press the number).
* Set *No answer* / *Not asked* in the Answers panel when appropriate.
* The panel shows the **response latency** (answer onset minus the end of
  the question) for confirmed answers.
* Lines where a question was asked have a small blue **Q2 asked** label.

Every automatic run is also saved unchanged in
`participants\<id>\auto_codes\<date>.json`, so agreement between the
automatic coding and human coders can be computed later.

On the 7 pilot recordings (63 questions), the automatic step placed 62
answers correctly (informal check). The miss was a child who first said
"It depends" and only later "first place".

### Answer categories
Each answered question gets a category: one of your answer columns (by
default **Correct** or **Intuitive**, the typical wrong answer), or **Other**
when it fits none. It is suggested from the answers you wrote in each column
(project page, step 3 → *Questions & answers…*;
*Suggest missing answers* fills empty cells from your protocol file or, failing
that, from the local model). The Answers panel shows `auto: intuitive` etc. Choose a category
yourself to override it; your choice is then never changed automatically.
Alternative wordings are separated by `;`, and a wording matches when all its
words occur in the answer ("I'm going with water" matches *water*; "3" and
"three" are the same). If an answer fits two columns ("rocks or feathers"),
no category is suggested and the coder decides. Renaming a column keeps all
codes; removing one sends its coded answers back to the automatic suggestion.
In the export, a category is written in lower case with `_` for spaces
(*Half correct* → `half_correct`), with a count column per category
(`n_half_correct`).

### Reliability (second reviewer, Cohen's kappa)
**A fully independent second reviewer** gets a copy of their own: project page →
**Share…** → *Give to a second reviewer*. The copy holds the recordings, questions,
expected answers, target words and codes, and the **automatic** transcript, made
again from `raw_transcript.json`. Your corrections, answers, history and notes are
not in it. The reviewer clicks **Send my work back…** and gives you the small
`.wreview` file; add it under **Share… → Add a reviewer's work**. It is kept in
`reviews\<name>\` and appears as a coding in the report, which then also compares
the two corrected transcripts word by word. *Questions and codes only* shares the
coding scheme (`.wscheme`) without any participant data.

**A second coder on your own transcript:**
1. **Second coder:** in a recording, set **Coding → Independent (blind)**. The
   main codes and automatic suggestions are hidden, and the codes are saved
   separately (`participants\<id>\codings\<name>.json`). Code the answers as
   usual, then switch back to *Main*.
2. **Report:** project page → **Reliability…**. Choose two codings (main,
   automatic/Gemma, or any independent coder) and click **Compare**:
   * **Answer category:** Cohen's κ, % agreement, a confusion table, and
     results per question;
   * **Answer location:** whether both marked the same answer (overlapping in
     time), how far apart the onsets are (s), and κ for the line holding the
     answer;
   * a ready-to-adapt **methods paragraph**.
3. **Save report** writes `exports\reliability_<date>\summary.txt` and
   `pairs.csv` (every child × question pair side by side).

Note: when one category dominates (e.g. most children give the intuitive
answer), κ can be modest even with high % agreement. Report both.

### Missing speech (a line the transcription left out)
Sometimes a quiet answer gets no line, because the transcription skipped that
stretch as silence. Play the video to that spot, pause, and click
**+ Missing speech…** above the transcript (or press **I**). The dialog
suggests the stretch: the gap between the lines around the video position.
Change **From/To** if needed (*⇤ now* / *now ⇥* use the video position), and
press **▶ Play this stretch** to check. Then either:

* **🎧 Listen again (Whisper)** (or press **H** instead of I). Whisper
  transcribes just this stretch again, this time without skipping quiet
  parts, and the words get exact times. The lines it hears are listed. Lines
  that are already in the transcript are greyed out and not ticked. Tick the
  ones you want and press **Add ticked lines**. This takes about 10–30 seconds,
  and the transcription engine must be installed. It can't run while a
  transcription or *Find answers* job is running.
* **Or type it yourself**: type what was said and press Enter. The line covers
  the From–To stretch; adjust its start and end with **A** / **D** afterwards.

New lines are sorted into place and selected, so you can code them straight
away with a number key. **Undo** removes them again.

### Onsets
* Word timing uses the large wav2vec2 alignment model (English), which
  removed most "onset seconds too early" errors on the pilot files. Projects
  transcribed before this change keep the older timing unless re-transcribed.
* **◂1.8** next to a line's time means audible sound (humming, "mmm",
  breathing) starts 1.8 s before the first word. Press **S** (or
  "◂ Start at vocal sound") to start the line there, e.g. for response
  onsets. It is only a suggestion, because it can also be caused by other sounds
  such as the stimulus video's sound effects. Markers appear for lead-ins of
  0.5 s or more.
* Times are written as **minutes:seconds.milliseconds** (e.g. `5:48.546`),
  both in the Start/End fields of a line and in the dialogs. Plain seconds
  (`348.546`) are accepted too.

### Showing only what you need
**Show ☑ Video ☑ Timeline** (under the playback controls) hides the video
and/or the timeline. The sound keeps playing with the video hidden. The choice
is remembered on this computer.

### Sound view (finding the exact onset)
Under the timeline, set **Sound** to *waveform* or *spectrogram*. A zoomed view
of the sound around the playhead (white line) appears, like the audio track in
a video editor. The words are shown above it, and the times below. The selected
line's start is the **green** line and its end is the **red** line.
* **Zoom**: 2, 4 or 8 seconds wide.
* **Hear frames (← →)**: stepping one frame with ← / → plays the sound of that
  frame, so you can hear where the voice starts. Click in the view to jump there.
* *Waveform* shows loudness. *Spectrogram* shows pitch/frequency (low at the
  bottom), where soft speech is easier to tell apart from background noise.

Typical use: select the line, step with ← / → until the voice starts, then press
**A** to set the start there (or **D** for the end).

### Moving between recordings
**Next recording ▸** (next to the recording's name) opens the next recording
that is not marked *Done* yet, in the order of the project list. **◂** goes to
the previous recording.

### Questions only (skip the rest of the video)
In the toolbar above the transcript, switch **Whole recording** to
**Questions only**. Only the lines from each question to its answer stay
visible, the video jumps to the first question, and playback skips the parts
in between. The ranges come from "Find answers" (where each question was
asked). For answers you coded by hand before running it, the 10 seconds
before the answer are shown.

### Speakers
Speakers are hidden by default, because the answers don't depend on them.
Tick **Speakers** in the toolbar above the transcript to show the speaker
panel, the speaker labels on each line and one timeline row per speaker. The
choice is saved for the project.

The diarizer labels voices `SPEAKER_00`, `SPEAKER_01`, …
1. Press **▶ Sample** to hear a few seconds of each voice.
2. Pick a **role** (Experimenter 1, Experimenter 2, Participant, Other, or
   *Other role…* to add your own, e.g. "Video narrator"). New roles are saved
   in the project for all recordings.
3. If one person was split into two labels, choose **Merge into…** on one of
   them.
4. To fix a single segment (e.g. an experimenter's echo labelled as the child),
   click the speaker label on that line.

### Keyboard shortcuts (press **⌨ Shortcuts** in the app)
| Key | Action |
|---|---|
| Space | play / pause |
| ← / → | one frame back / forward (pauses; for exact onsets) |
| J / L | back / forward 3 s |
| Q / W / E | slower / normal / faster |
| ↑ / ↓ | previous / next segment (while playing, the selection follows the audio) |
| Enter | edit the selected segment's text (Enter saves, Esc cancels, Tab = save and edit next) |
| 1–9, 0 | mark the selected line as the answer to Q1–Q9, Q10 (again = remove) |
| Shift + 1–9, 0 | mark the selected line as where Q1–Q9, Q10 is asked (several lines allowed; again = remove) |
| S | start the line where vocal sound begins (◂ marker) |
| C | mark segment as checked/correct |
| Z | merge with the next segment |
| A / D | set start (onset) / end (offset) to the current video time |
| Alt+S (while editing) | split the segment at the cursor |
| I | missing speech: add a line here and type what was said |
| H | missing speech: let Whisper listen to this stretch again |
| Delete | delete segment |
| Ctrl+Z | undo |
| R | repeat (loop) the selected segment |

### Saving and undo
There is no Save button: **every change is written to disk immediately**
("All changes saved" at the top). Undo goes back one change at a time, even
after closing and reopening the app. It never goes further back than the
original automatic transcript.

### What gets recorded
* `transcript.json`: the edited transcript. A segment you edit or confirm gets
  status `human_confirmed` (✓ in the app).
* `raw_transcript.json`: the untouched WhisperX output, never changed.
* `speakers.json`: roles and merges.
* `history.jsonl`: every change, with who made it, when, and what the
  segment looked like before and after.

After you edit a segment's text, WhisCriber keeps the exact timing of every
word you didn't change. Words you added get an estimated time (shown with a
dotted underline).

When a recording is finished, set **Review** (top right) to *Reviewed*.

## Exporting results

On the project page, click **⭳ Export results…**, then **Export**. Each export
creates a new dated folder inside the project, and earlier exports are kept:

```
<project>\exports\2026-09-30_101500\
  answers_wide.csv     one row per participant: score_total, a count per category (n_correct …), n_no_answer;
                       per question: answer, outcome, category, score, question onset/offset,
                       answer onset/offset, latency, durations, coding (manual/automatic), coder
  answers_long.csv     one row per participant x question (good for R / mixed models)
  answers.xlsx         both tables + the question list + export info (Excel)
  words.csv            (optional, tick the box) every word of each question and answer:
                       question_number, part (question/answer), word, onset_s, offset_s, duration_s
  export_info.json     settings, question list, expected answers and scoring used
  transcripts\
    <ID>_<file>.txt    readable transcript, answers marked <Q1>, <Q2> ...
    <ID>_<file>.csv    one row per line: times, speaker label + role, text, status, answer_to
    <ID>_<file>.srt / .vtt   subtitles (open with the video in VLC etc.)
    <ID>_<file>.eaf    ELAN file: one tier per speaker role + an "Answers" tier, linked to the video
```

* **Outcome** is `answered`, `no answer` (asked but not answered), `not asked`,
  or empty/`not coded` if nobody coded that question yet.
* **coding** is `manual` (coded or checked by a person) or `automatic` (a
  suggestion not yet checked). Filter on this before analysing! In the long
  table, **source** says which method made an automatic code (e.g.
  `automatic (gemma4:e4b)`), and **category_coding** whether the category was
  chosen by a person or suggested.
* **Times:** *onset* = start, *offset* = end. `question_onset_s`,
  `question_offset_s`, `answer_onset_s` and `answer_offset_s` are in seconds
  from the start of the recording. The long table repeats them as
  minutes:seconds.milliseconds (`answer_onset` = `5:48.546`), as in the app.
* **latency_s** = answer onset − question offset (seconds).
  **question_duration_s** / **answer_duration_s** = offset − onset of each.
* **score** comes from the category and the points under *Scoring*;
  **score_total** adds the scored questions. A category the coder changed
  changes the score too.
* Question columns are numbered by their position in the list (Q1, Q2 …);
  the `question_id` column in the long table is the stable internal ID.
* CSV files are UTF-8 with a byte-order mark, so Excel shows ü, ş, é correctly.
* Command line alternative: `uv run whiscriber export <project>` (add
  `--words` for words.csv).

## Privacy
The app runs only on this computer. Its local server accepts connections only
from this machine, and only with a random key that changes every session. Nothing
is sent anywhere.
