"""The interface every transcription engine implements.

An engine is a sequence of *stages* (e.g. asr -> align -> diarize). The batch
queue loads one stage's model, runs it over every file that needs it, then
unloads it before the next stage - so only one model is ever in GPU memory,
and each model is loaded once per batch instead of once per file.

A future Apple-native engine only has to implement this interface.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Callable, Protocol

from ..project.models import Question, TranscriptionSettings


class StageRunner(Protocol):
    def __call__(self, media_path: Path, previous: dict | None) -> dict:
        """Process one file. `previous` is the prior stage's output (None for the first)."""


class TranscriptionEngine(ABC):
    name: str
    stages: tuple[str, ...]

    def __init__(self, settings: TranscriptionSettings, questions: list[Question],
                 log: Callable[[str], None] = print):
        self.settings = settings
        self.questions = questions
        self.log = log

    @abstractmethod
    def load_stage(self, stage: str) -> AbstractContextManager[StageRunner]:
        """Load the model for `stage`; free it (incl. GPU memory) on exit."""

    def recover_after_error(self, exc: BaseException) -> None:
        """Called after a file fails (e.g. to release GPU memory after out-of-memory)."""

    @abstractmethod
    def finalize(self, stage_outputs: dict[str, dict]) -> dict:
        """Combine all stage outputs into the raw transcript: a dict with
        'segments' (each with start, end, text, speaker?, words[]) and
        'engine' (name, versions, settings) for provenance."""
