"""Add speaker labels to recordings that were transcribed without speaker separation.

Transcribing without speaker separation is not a one-way decision: this listens to each
recording once more (speaker separation only, no new transcription) and labels the existing
words and lines. Text, times, coded answers and corrections stay exactly as they are; only
lines and words that have no speaker yet get one. The speaker turns are kept in
participants/<id>/speaker_turns.json.
"""

from __future__ import annotations

import time
from contextlib import contextmanager
from pathlib import Path

from ..engines.timing import speaker_for
from ..project.models import Transcript
from ..project.store import Participant, Project, write_json_atomic
from .convert import speakers_from_transcript


def has_speakers(t: Transcript) -> bool:
    return any(s.speaker for s in t.segments)


def apply_turns(p: Participant, turns: list[dict]) -> int:
    """Label the words and lines without a speaker from the turns. Returns the number of lines labelled."""
    t = p.transcript()
    filled = 0
    for s in t.segments:
        dur: dict[str, float] = {}
        for w in s.words:
            if w.start is None or w.end is None:
                continue
            if not w.speaker:
                w.speaker = speaker_for(w.start, w.end, turns)
            if w.speaker:
                dur[w.speaker] = dur.get(w.speaker, 0) + (w.end - w.start)
        if not s.speaker:
            # the line's speaker = who says most of its words
            s.speaker = max(dur, key=dur.get) if dur else speaker_for(s.start, s.end, turns)
            filled += bool(s.speaker)
        for w in s.words:  # words without a time of their own follow their line
            if not w.speaker:
                w.speaker = s.speaker
    write_json_atomic(p.transcript_path, t)
    write_json_atomic(p.dir / "speaker_turns.json", {"turns": turns})
    # speaker statistics; roles and merges a researcher already made are kept
    old = p.speakers().speakers if p.speakers_path.exists() else {}
    spk = speakers_from_transcript(t)
    for name, info in old.items():
        if name in spk.speakers:
            spk.speakers[name].role, spk.speakers[name].merged_into = info.role, info.merged_into
        else:
            spk.speakers[name] = info
    write_json_atomic(p.speakers_path, spk)
    p.append_history("system", "speakers_added", after={"lines_labelled": filled,
                                                         "speakers": sorted({x["speaker"] for x in turns})})
    return filled


@contextmanager
def whisperx_diarizer(project: Project, log=print):
    """Loads the speaker-separation model once; yields media path -> turns [{start, end, speaker}]."""
    from ..engines.whisperx_engine import WhisperXEngine

    settings = project.settings.transcription.model_copy(update={"diarize": True})
    engine = WhisperXEngine(settings, [], log=log)
    with engine.load_stage("diarize") as run:
        yield lambda media: run(media, {"segments": []})["diarization_turns"]


class SpeakerRunner:
    def __init__(self, project: Project, diarizer=None, echo=print, progress=None, cancel=None):
        """diarizer: context manager factory (project, log) -> media path -> turns; tests pass a fake."""
        self.project = project
        self.diarizer = diarizer or whisperx_diarizer
        self.echo = echo
        self.progress = progress or (lambda *a: None)
        self.cancel = cancel

    def todo(self) -> list[Participant]:
        return [p for p in self.project.participants()
                if p.transcript_path.exists() and not has_speakers(p.transcript())]

    def run(self) -> dict:
        t0 = time.perf_counter()
        todo = self.todo()
        done, failed = [], {}
        if not todo:
            self.echo("Every transcribed recording already has speakers.")
            return {"done": done, "failed": failed, "seconds": 0.0}
        self.echo(f"Adding speakers to {len(todo)} recording(s). The transcripts themselves are not changed.")
        self.progress("diarize", 0, len(todo), None)
        with self.diarizer(self.project, self.echo) as diarize:
            for i, p in enumerate(todo):
                if self.cancel is not None and self.cancel.is_set():
                    break
                self.progress("diarize", i, len(todo), p.id)
                try:
                    media = Path(p.source().original_path)
                    if not media.exists():
                        media = p.proxy_path  # the recording was moved: the playback copy has the same sound
                    n = apply_turns(p, diarize(media))
                    done.append(p.id)
                    self.echo(f"  [speakers] {i + 1}/{len(todo)} {p.id}: {n} line(s) labelled")
                except Exception as e:  # noqa: BLE001 - one bad file never stops the rest
                    failed[p.id] = f"{type(e).__name__}: {e}"
                    p.log_error(f"[add speakers] {failed[p.id]}")
                    self.echo(f"    FAILED {p.id}: {failed[p.id]}")
        return {"done": done, "failed": failed, "seconds": round(time.perf_counter() - t0, 1)}
