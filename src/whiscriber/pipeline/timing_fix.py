"""Apply onset/offset refinement (engines/timing.py) to a participant's transcript."""

from __future__ import annotations

from ..engines.media import decode_audio
from ..engines.timing import energy_db, refine_segments
from ..project.models import Speakers, Transcript
from ..project.store import Participant, read_json, write_json_atomic
from .convert import speakers_from_transcript


def refine_raw_segments(p: Participant, raw: dict, media=None) -> tuple[list[dict], dict, list[dict]]:
    """For a new transcript: refine raw engine segments. Returns (segments, summary, changes).
    media: listen to this file instead of the original recording (e.g. the playback copy)."""
    db = energy_db(decode_audio(media or p.source().original_path))
    segs, rep = refine_segments(raw["segments"], db, raw.get("diarization_turns", []))
    for c in rep.changed:
        c["id"] = f"s{c['index'] + 1:04d}"  # ids assigned in raw_to_transcript
    return segs, rep.summary(), rep.changed


def refine_existing(p: Participant) -> dict:
    """Refine transcript.json in place. Only segments still marked 'auto' are changed
    (anything a researcher edited or confirmed is left exactly as it is)."""
    t = p.transcript()
    raw = read_json(p.raw_path)
    spk = p.speakers()
    auto = {i for i, s in enumerate(t.segments) if s.status == "auto"}
    segs = [s.model_dump() for s in t.segments]
    db = energy_db(decode_audio(p.source().original_path))
    new, rep = refine_segments(segs, db, raw.get("diarization_turns", []), only=auto)

    # A re-derived speaker label may have been merged into another one by a researcher.
    def resolve(name):
        seen = set()
        while name and name in spk.speakers and spk.speakers[name].merged_into and name not in seen:
            seen.add(name)
            name = spk.speakers[name].merged_into
        return name

    for s in new:
        s["speaker"] = resolve(s.get("speaker"))
        for w in s.get("words", []):
            w["speaker"] = resolve(w.get("speaker"))
    for c in rep.changed:
        c["after"]["speaker"] = resolve(c["after"]["speaker"])

    if not rep.changed and new == segs:
        return rep.summary()
    t2 = Transcript.model_validate({**t.model_dump(), "segments": new})
    t2.segments.sort(key=lambda s: (s.start, s.id))
    write_json_atomic(p.transcript_path, t2)
    # refresh speaker statistics, keep roles and merges
    stats = speakers_from_transcript(t2).speakers
    for name, info in spk.speakers.items():
        st = stats.get(name)
        info.speech_seconds = st.speech_seconds if st else 0.0
        info.segment_count = st.segment_count if st else 0
        if st and st.sample:
            info.sample = st.sample
    for name, st in stats.items():  # a voice that only now has segments
        spk.speakers.setdefault(name, st)
    write_json_atomic(p.speakers_path, Speakers(speakers=spk.speakers))
    p.append_history("system", "timing_refined", after=rep.summary(), changes=rep.changed)
    return rep.summary()
