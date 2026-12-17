"""Onsets to check: where the sound suggests a line starts earlier than the aligned start.

Computed once per recording from its sound (the playback copy, so no original video is
needed) and kept in participants/<id>/onset_hints.json. A hint belongs to a line *at the
start it had then*: as soon as a reviewer sets the line's start, the hint no longer applies.
Lines whose start a reviewer already set get no hint. Nothing in the transcript is changed.
"""

from __future__ import annotations

import json
from pathlib import Path

from ..engines.timing import energy_db, sound_onset
from ..project.models import Segment
from ..project.store import Participant, read_json, write_json_atomic

VERSION = 1
LOW_SCORE = 0.5  # words below this alignment confidence are shown as "unsure" (a hint, see user guide)


def hints_path(p: Participant) -> Path:
    return p.dir / "onset_hints.json"


def hand_timed(p: Participant) -> set[str]:
    """Lines whose start or end a reviewer has set."""
    out: set[str] = set()
    if not p.history_path.exists():
        return out
    for line in p.history_path.read_text(encoding="utf-8").splitlines():
        if '"set_times"' in line or '"use_vocal_onset"' in line:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if e.get("action") in ("set_times", "use_vocal_onset") and e.get("target"):
                out.add(e["target"])
    return out


def compute_hints(p: Participant, decode=None) -> dict:
    """Listen to the recording once and store the hints. decode: path -> 16 kHz samples (tests)."""
    if decode is None:
        from ..engines.media import decode_audio as decode
    media = p.proxy_path if p.proxy_path.exists() else Path(p.source().original_path)
    db = energy_db(decode(media))
    segs = sorted(p.transcript().segments, key=lambda s: s.start)
    skip = hand_timed(p)
    hints, prev_end = {}, 0.0
    for s in segs:
        if s.id not in skip:
            onset = sound_onset(db, s.start, limit=min(prev_end, s.start))
            if onset is not None:
                hints[s.id] = {"at": s.start, "onset": onset}
        prev_end = max(prev_end, s.end)
    data = {"version": VERSION, "hints": hints}
    write_json_atomic(hints_path(p), data)
    return data


def load_hints(p: Participant, segments: list[Segment], compute: bool = False) -> dict[str, float]:
    """{line id: suggested onset} for lines that still start where they did when the hint was made.
    compute=True: make the hints first if this recording has none yet (silently skipped if the
    sound cannot be read, e.g. no ffmpeg on a review-only computer)."""
    path = hints_path(p)
    if not path.exists():
        if not compute:
            return {}
        try:
            data = compute_hints(p)
        except Exception:  # noqa: BLE001 - hints are a convenience; reviewing works without them
            return {}
    else:
        try:
            data = read_json(path)
        except (OSError, ValueError):
            return {}
    by_id = {s.id: s for s in segments}
    return {sid: h["onset"] for sid, h in data.get("hints", {}).items()
            if sid in by_id and abs(by_id[sid].start - h["at"]) < 0.001 and h["onset"] < by_id[sid].start}
