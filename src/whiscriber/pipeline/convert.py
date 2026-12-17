"""Turn the engine's raw transcript into the editable transcript.json + speakers.json."""

from __future__ import annotations

from collections import defaultdict

from ..project.models import Segment, SpeakerInfo, Speakers, Transcript, Word


def _r(x):
    return None if x is None else round(float(x), 3)


def raw_to_transcript(raw: dict, language: str) -> Transcript:
    segments = []
    for i, s in enumerate(raw["segments"], start=1):
        words = [Word(text=w.get("word", "").strip(), start=_r(w.get("start")), end=_r(w.get("end")),
                      score=_r(w.get("score")), speaker=w.get("speaker"))
                 for w in s.get("words", [])]
        segments.append(Segment(id=f"s{i:04d}", start=_r(s["start"]), end=_r(s["end"]),
                                speaker=s.get("speaker"), text=s["text"].strip(), status="auto",
                                words=words, vocal_onset=_r(s.get("vocal_onset"))))
    return Transcript(language=raw.get("language", language), segments=segments)


def speakers_from_transcript(t: Transcript) -> Speakers:
    total = defaultdict(float)
    count = defaultdict(int)
    best: dict[str, tuple[float, float]] = {}
    for s in t.segments:
        if not s.speaker:
            continue
        dur = s.end - s.start
        total[s.speaker] += dur
        count[s.speaker] += 1
        # Representative sample: the longest segment, capped at 8 s, for "play sample".
        if s.speaker not in best or dur > best[s.speaker][1] - best[s.speaker][0]:
            best[s.speaker] = (s.start, min(s.end, s.start + 8.0))
    return Speakers(speakers={
        spk: SpeakerInfo(speech_seconds=round(total[spk], 1), segment_count=count[spk], sample=best.get(spk))
        for spk in sorted(total)
    })
