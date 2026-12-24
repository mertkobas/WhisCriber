"""Data shapes stored in a project folder (pure data, no processing logic).

pydantic validates the JSON files on load, so a hand-edited or damaged file
produces a clear error instead of strange behaviour later.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field, model_validator

SCHEMA_VERSION = 1

Status = Literal["auto", "llm_suggested", "human_confirmed"]
StageStatus = Literal["pending", "running", "done", "failed"]


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


class TranscriptionSettings(BaseModel):
    language: str = "en"  # set explicitly per project; auto-detect is unreliable for children
    model: str = "large-v3"
    compute_type: str = "float16"  # GPU; "int8" for CPU
    # auto: NVIDIA GPU, else the Apple-chip GPU for Whisper (mlx; the other steps on the CPU), else the CPU
    device: Literal["auto", "cuda", "mlx", "cpu"] = "auto"
    batch_size: int = 8
    vad_onset: float = 0.5
    vad_offset: float = 0.363
    condition_on_previous_text: bool = False  # reduces hallucinated repetition
    # How the question protocol is fed to Whisper:
    #   off:            no prompting (default)
    #   initial_prompt: full question texts as context
    #   hotwords:       only distinctive words from the questions
    # Default is off: on the M1 pilot recordings, both prompt modes made Whisper
    # drop children's short answers ("One.", "Water.", even a whole question)
    # and hotwords also broke punctuation; gains were cosmetic ("5" vs "five").
    # See docs/M1_USAGE.md "Question prompt".
    prompt_mode: Literal["initial_prompt", "hotwords", "off"] = "off"
    diarize: bool = True
    # Word-timing (alignment) model. "auto": wav2vec2 large (LV-60k) for English -
    # far fewer words stretched over pauses than WhisperX's default base model on
    # the pilot files; WhisperX's default for other languages.
    align_model: str = "auto"
    # Trim words stretched over silence and start segments where vocalising starts;
    # see engines/timing.py
    refine_timing: bool = True
    min_speakers: int | None = None
    max_speakers: int | None = None


class Question(BaseModel):
    id: str  # "Q1", "Q2", ... stable across edits
    text: str
    label: str = ""  # optional short name of the row, e.g. "Race" (shown next to Q1)
    variants: list[str] = Field(default_factory=list)
    # Expected answers per answer category id (see ScoringSettings.categories), used to suggest
    # each answer's category. Each entry is one acceptable wording ("same weight", "the same");
    # all its words must occur in the answer.
    expected: dict[str, list[str]] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _old_columns(cls, data):
        """Projects before 0.5 had fixed 'correct' / 'intuitive' fields."""
        if isinstance(data, dict) and ("correct" in data or "intuitive" in data):
            data = dict(data)
            exp = dict(data.get("expected") or {})
            for k in ("correct", "intuitive"):
                vals = data.pop(k, None) or []
                if vals and k not in exp:
                    exp[k] = vals
            data["expected"] = exp
        return data


class TargetWord(BaseModel):
    """A word or phrase the researcher wants every occurrence of (see project/targets.py)."""

    id: str  # "T1", "T2", ... stable across edits
    text: str  # "because", "I don't know", "walk*" (* = any ending)
    variants: list[str] = Field(default_factory=list)  # other spellings counted as the same target
    category: str = ""  # the researcher's group for it, e.g. "Mental state words" ("" = none)


class CustomCode(BaseModel):
    """A code of the researcher's own coding scheme that can be put on lines or words,
    e.g. "Prompted", "Off-task", "Self-correction" (see project/codes.py)."""

    id: str  # "C1", "C2", ... stable when the code is renamed
    label: str
    description: str = ""


class MetadataSettings(BaseModel):
    filename_column: str | None = None  # column holding the full original filename
    id_column: str | None = None  # optional column used as display name


class AnswerCategory(BaseModel):
    """One column of the questions table, e.g. "Correct" or "Half correct"."""

    id: str  # stored with every coded answer; never changes when the column is renamed
    label: str
    score: float | None = None  # points for an answer in this category (None = not scored)


def default_categories() -> list[AnswerCategory]:
    return [AnswerCategory(id="correct", label="Correct", score=1),
            AnswerCategory(id="intuitive", label="Intuitive", score=0)]


class ScoringSettings(BaseModel):
    """The project's answer categories and points, for categories and the automatic score.

    An answer that matches none of the categories' expected answers is "other"."""

    categories: list[AnswerCategory] = Field(default_factory=default_categories)
    other_label: str = "Other"
    other: float | None = 0
    no_answer: float | None = None
    not_asked: float | None = None
    show_wordings: bool = True  # the optional "other wordings of the question" column

    @model_validator(mode="before")
    @classmethod
    def _old_fields(cls, data):
        """Projects before 0.5 stored points as fixed 'correct' / 'intuitive' fields."""
        if isinstance(data, dict) and "categories" not in data and ("correct" in data or "intuitive" in data):
            data = dict(data)
            data["categories"] = [{"id": "correct", "label": "Correct", "score": data.pop("correct", 1)},
                                  {"id": "intuitive", "label": "Intuitive", "score": data.pop("intuitive", 0)}]
        return data

    def label(self, cat_id: str | None) -> str:
        if cat_id == "other":
            return self.other_label
        return next((c.label for c in self.categories if c.id == cat_id), cat_id or "")

    def points(self, cat_id: str | None) -> float | None:
        if cat_id == "other":
            return self.other
        return next((c.score for c in self.categories if c.id == cat_id), None)

    def ids(self) -> list[str]:
        return [c.id for c in self.categories] + ["other"]


class ReviewSettings(BaseModel):
    show_speakers: bool = False  # speaker labels/roles are optional; hidden unless switched on


class FlaggingSettings(BaseModel):
    use_llm: bool = True
    llm_model: str = "gemma4:e4b"  # Ollama model tag
    llm_think: bool = False  # let "thinking" models reason before answering (slower)
    min_question_score: int = 62  # 0-100 fuzzy match needed to count a question as asked
    max_answer_window_s: float = 40.0  # look for the answer at most this long after the question


class ReviewCopy(BaseModel):
    """This project is a copy made for an independent second reviewer (project/sharing.py)."""

    of: str  # name of the project it was made from
    reviewer: str
    transcript: str = "auto"  # what the reviewer started from: "auto", "corrected" or "none"


class ProjectFile(BaseModel):
    """project.json"""

    schema_version: int = SCHEMA_VERSION
    name: str
    id: str = ""  # stays the same when the project is moved, copied or saved as one file
    created: str = Field(default_factory=now_iso)
    transcription: TranscriptionSettings = Field(default_factory=TranscriptionSettings)
    flagging: FlaggingSettings = Field(default_factory=FlaggingSettings)
    scoring: ScoringSettings = Field(default_factory=ScoringSettings)
    review: ReviewSettings = Field(default_factory=ReviewSettings)
    questions: list[Question] = Field(default_factory=list)
    targets: list[TargetWord] = Field(default_factory=list)
    codes: list[CustomCode] = Field(default_factory=list)
    speaker_roles: list[str] = Field(
        default_factory=lambda: ["Experimenter 1", "Experimenter 2", "Participant", "Other"]
    )
    metadata: MetadataSettings = Field(default_factory=MetadataSettings)
    review_copy: ReviewCopy | None = None


class VideoInfo(BaseModel):
    codec: str
    width: int
    height: int
    fps: float | None = None
    pix_fmt: str | None = None


class AudioInfo(BaseModel):
    codec: str
    sample_rate: int
    channels: int


class SourceFile(BaseModel):
    """participants/<stem>/source.json"""

    original_path: str
    file_name: str
    sha256: str
    size_bytes: int
    duration_s: float
    container: str
    video: VideoInfo | None = None
    audio: AudioInfo | None = None
    imported_at: str = Field(default_factory=now_iso)


class StageState(BaseModel):
    status: StageStatus = "pending"
    attempts: int = 0
    last_error: str | None = None
    seconds: float | None = None
    updated: str | None = None


class ProcessingFile(BaseModel):
    """participants/<stem>/processing.json - batch queue state for crash recovery."""

    stages: dict[str, StageState] = Field(default_factory=dict)

    def stage(self, name: str) -> StageState:
        return self.stages.setdefault(name, StageState())


# --- Editable transcript (transcript.json) --------------------------------


class Word(BaseModel):
    text: str
    start: float | None = None  # None when the aligner could not place it (e.g. digits)
    end: float | None = None
    score: float | None = None
    speaker: str | None = None


class Segment(BaseModel):
    id: str  # stable id, e.g. "s0007"; new ids are appended on split, never reused
    start: float
    end: float
    speaker: str | None = None  # diarizer label, e.g. SPEAKER_00
    text: str
    status: Status = "auto"
    words: list[Word] = Field(default_factory=list)
    # Where audible vocalising (hum, "mmm", breath) seems to start before the first
    # word; a suggestion the researcher can accept (key S). Not applied automatically.
    vocal_onset: float | None = None


ReviewStatus = Literal["not_started", "in_progress", "done"]


class Transcript(BaseModel):
    schema_version: int = SCHEMA_VERSION
    derived_from: str = "raw_transcript.json"
    language: str
    segments: list[Segment]
    review_status: ReviewStatus = "not_started"
    last_segment_number: int = 0  # for new ids on split; ids are never reused

    def model_post_init(self, _ctx) -> None:
        nums = [int(s.id[1:]) for s in self.segments if s.id[1:].isdigit()]
        self.last_segment_number = max([self.last_segment_number, *nums])


class SpeakerInfo(BaseModel):
    role: str | None = None  # assigned by a researcher in review (M2)
    merged_into: str | None = None
    speech_seconds: float = 0.0
    segment_count: int = 0
    sample: tuple[float, float] | None = None  # (start, end) of a representative clip


class Speakers(BaseModel):
    schema_version: int = SCHEMA_VERSION
    speakers: dict[str, SpeakerInfo] = Field(default_factory=dict)


# --- Answer coding (flags.json) ---------------------------------------------

Outcome = Literal["answered", "no_answer", "not_asked"]
Category = str  # an AnswerCategory id of the project, or "other"


class WordRef(BaseModel):
    """Words i0..i1 (inclusive) of one segment."""

    seg: str
    i0: int
    i1: int


class Answer(BaseModel):
    """The coded answer to one question (one column of the participant x question table)."""

    segment_ids: list[str] = Field(default_factory=list)
    # Optional: only these words are the answer (otherwise the whole lines are).
    words: list[WordRef] = Field(default_factory=list)
    outcome: Outcome = "answered"
    status: Status = "human_confirmed"
    confidence: float | None = None  # automatic suggestions only
    source: str | None = None  # "human", "llm:<model>", "rule" (automatic fallback)
    # Derived from segments/words (kept here so the file is readable on its own / for export):
    start: float | None = None
    end: float | None = None
    text: str = ""
    coded_by: str | None = None
    # Where the question was asked (automatic matching); used for response latency.
    question_segment_ids: list[str] = Field(default_factory=list)
    question_start: float | None = None
    question_end: float | None = None
    # "human" = a coder marked where the question is asked (one or more lines, which then decide
    # the times above and are never replaced automatically); None = found automatically.
    question_source: str | None = None
    question_coded_by: str | None = None
    question_words: list[WordRef] = Field(default_factory=list)  # lines of which only these words are the question
    note: str | None = None  # e.g. why a suggestion was made
    # Answer category (answered only). category_source: "rule" (from the expected answers,
    # updated when the answer changes) or "human" (set by a coder, never changed automatically).
    category: Category | None = None
    category_source: str | None = None


class Tag(BaseModel):
    """One custom code on a line, or on words i0..i1 of it (i0 None = the whole line)."""

    code: str  # CustomCode id
    seg: str
    i0: int | None = None
    i1: int | None = None
    coded_by: str | None = None
    # Derived from the line/words (kept here so the file is readable on its own / for export):
    start: float | None = None
    end: float | None = None
    text: str = ""


class Flags(BaseModel):
    """flags.json: question id -> coded answer, and the custom codes put on lines."""

    schema_version: int = SCHEMA_VERSION
    answers: dict[str, Answer] = Field(default_factory=dict)
    tags: list[Tag] = Field(default_factory=list)


class ParticipantInfo(BaseModel):
    """info.json: details typed in the app (take priority over the metadata CSV)."""

    schema_version: int = SCHEMA_VERSION
    participant_id: str | None = None
    notes: str = ""
