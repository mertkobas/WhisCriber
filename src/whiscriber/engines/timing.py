"""Make segment onsets match when the speaker actually starts making sound.

Two problems seen on the pilot recordings:

1. Stretched words. When speech follows a pause, wav2vec2 alignment often
   stretches the *first* word of a segment backwards over the silence (and
   sometimes the last word forwards): one segment started 12 s early.
   -> `tighten`: for an unusually long first/last word that contains silence,
   keep only the part with sound ("island").

2. Vocal lead-in. Children often hum or say "mmm/umm" before answering. Whisper
   does not transcribe these, so the first *word* starts later than the
   child's response. Researchers mark the response onset where vocalising
   starts (pilot: child's "First place." corrected to 419.2-419.5 s; the word
   "First" is at 421.7 s, quiet vocalising from 419.7 s).
   -> `extend_onset`: from the first word, walk backwards over connected sound
   that stands out from the room noise, never past the previous segment.

"Sound" is always judged relative to the local noise floor (10th percentile
of the energy), not the loudest nearby sound, so quiet child speech right
after a loud adult still counts.

Speakers of changed segments are re-derived from the diarization turns that
overlap the corrected window. Pure functions on plain data (numpy energy
envelope + segment dicts), so they work on raw engine output and on edited
transcripts alike.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field

import numpy as np

FRAME = 0.01  # s per energy frame (10 ms)
MIN_WORD_S = 0.6  # only words longer than this are examined
MIN_CONTRAST_DB = 20  # word window must contain real silence (peak vs 10th percentile)
ISLAND_ABOVE_FLOOR_DB = 15  # "sound" = this far above the local noise floor
FLOOR_WINDOW_S = 8.0  # noise floor measured over this much audio before the word
MAX_LEAD_IN_S = 4.0  # longest vocal lead-in added before the first word
LEAD_IN_GAP_S = 0.3  # lead-in sound may have pauses up to this long
PREV_GUARD_S = 0.1  # keep this distance from the previous segment's end
SOFT_ABOVE_FLOOR_DB = 6  # soft onset/offset extension threshold
MAX_SOFT_EXTEND_S = 0.2
MERGE_GAP_S = 0.25  # sound separated by shorter gaps belongs to the same island
PAD_S = 0.03
MIN_CHANGE_S = 0.15  # ignore tiny adjustments


def energy_db(audio: np.ndarray, sr: int = 16000) -> np.ndarray:
    hop = int(sr * FRAME)
    n = len(audio) // hop
    frames = audio[: n * hop].reshape(n, hop).astype(np.float64)
    return 20 * np.log10(np.sqrt((frames ** 2).mean(axis=1)) + 1e-8)


def _islands(active: np.ndarray, merge_gap: int) -> list[tuple[int, int]]:
    runs, start = [], None
    for i, on in enumerate(active):
        if on and start is None:
            start = i
        elif not on and start is not None:
            runs.append([start, i - 1])
            start = None
    if start is not None:
        runs.append([start, len(active) - 1])
    merged: list[list[int]] = []
    for r in runs:
        if merged and r[0] - merged[-1][1] - 1 < merge_gap:
            merged[-1][1] = r[1]
        else:
            merged.append(r)
    return [tuple(r) for r in merged]


def tighten(db: np.ndarray, start: float, end: float, keep: str) -> tuple[float, float] | None:
    """New (start, end) for one word, or None if it should stay as is.

    keep: "last" (first word of a segment: sound nearest the following words),
          "first" (last word of a segment), or "loudest" (one-word segment).
    """
    if end - start < MIN_WORD_S:
        return None
    a, b = int(round(start / FRAME)), min(int(round(end / FRAME)), len(db))
    seg = db[a:b]
    if len(seg) < 3:
        return None
    peak, floor = float(seg.max()), float(np.percentile(seg, 10))
    if peak - floor < MIN_CONTRAST_DB:
        return None  # no clear silence inside the word: leave it alone
    thr = floor + ISLAND_ABOVE_FLOOR_DB
    isl = _islands(seg > thr, int(MERGE_GAP_S / FRAME))
    if not isl:
        return None
    if keep == "last":
        i0, i1 = isl[-1]
    elif keep == "first":
        i0, i1 = isl[0]
    else:
        power = 10 ** (seg / 10)
        i0, i1 = max(isl, key=lambda r: power[r[0]:r[1] + 1].sum())
    # extend over soft onset/offset (quiet consonants, breathy child speech)
    soft, ext = floor + SOFT_ABOVE_FLOOR_DB, int(MAX_SOFT_EXTEND_S / FRAME)
    lo, hi = i0, i1
    while lo > 0 and i0 - lo < ext and seg[lo - 1] > soft:
        lo -= 1
    while hi < len(seg) - 1 and hi - i1 < ext and seg[hi + 1] > soft:
        hi += 1
    new_start = max(start, (a + lo) * FRAME - PAD_S)
    new_end = min(end, (a + hi + 1) * FRAME + PAD_S)
    if new_start - start < MIN_CHANGE_S and end - new_end < MIN_CHANGE_S:
        return None
    return round(new_start, 3), round(new_end, 3)


def extend_onset(db: np.ndarray, word_start: float, limit: float) -> float | None:
    """Earlier onset if connected vocal sound leads into the first word, else None.

    Walks back from `word_start` over frames that stand out from the noise
    floor (pauses up to LEAD_IN_GAP_S allowed), not before `limit` (the
    previous segment's end + guard) and at most MAX_LEAD_IN_S.
    """
    w = int(round(word_start / FRAME))
    lo_limit = max(0, int(round(max(limit, word_start - MAX_LEAD_IN_S) / FRAME)))
    if w - lo_limit < 3 or w > len(db):
        return None
    floor_from = max(0, w - int(FLOOR_WINDOW_S / FRAME))
    floor = float(np.percentile(db[floor_from:w + 1], 10))
    thr = floor + ISLAND_ABOVE_FLOOR_DB
    gap_max = int(LEAD_IN_GAP_S / FRAME)
    earliest, gap = w, 0
    for i in range(w - 1, lo_limit - 1, -1):
        if db[i] > thr:
            earliest, gap = i, 0
        else:
            gap += 1
            if gap > gap_max:
                break
    new = max(limit, earliest * FRAME - PAD_S)
    if word_start - new < MIN_CHANGE_S:
        return None
    return round(new, 3)


def speaker_for(start: float, end: float, turns: list[dict], near: float = 0.3) -> str | None:
    """Speaker whose diarization turns overlap [start, end] most (or the nearest turn within `near` s)."""
    overlap: dict[str, float] = {}
    for t in turns:
        o = min(end, t["end"]) - max(start, t["start"])
        if o > 0:
            overlap[t["speaker"]] = overlap.get(t["speaker"], 0) + o
    if overlap:
        return max(overlap, key=overlap.get)
    best, dist = None, near
    for t in turns:
        d = max(t["start"] - end, start - t["end"], 0)
        if d <= dist:
            best, dist = t["speaker"], d
    return best


@dataclass
class TimingReport:
    changed: list[dict] = field(default_factory=list)  # {id?, index, before:{start,end,speaker}, after:{...}}
    speaker_filled: int = 0
    suggested: int = 0  # segments with a vocal-onset suggestion

    def summary(self) -> dict:
        shifts = [abs(c["after"]["start"] - c["before"]["start"]) for c in self.changed]
        return {"segments_changed": len(self.changed),
                "max_onset_shift_s": round(max(shifts), 2) if shifts else 0,
                "speakers_changed": sum(1 for c in self.changed if c["before"]["speaker"] != c["after"]["speaker"]),
                "vocal_onset_suggestions": self.suggested}


def refine_segments(segments: list[dict], db: np.ndarray, turns: list[dict],
                    only: set[int] | None = None, lead_in: str = "suggest") -> tuple[list[dict], TimingReport]:
    """Return a refined deep copy of `segments` and a report of what changed.

    Segments are dicts with start, end, speaker and words (each with start,
    end, speaker). `only` limits changes to these segment indices (e.g. skip
    segments a researcher already checked). lead_in: "suggest" stores the
    vocal-onset estimate in segment["vocal_onset"]; "apply" moves the start.
    """
    out = copy.deepcopy(segments)
    rep = TimingReport()
    order = sorted(range(len(out)), key=lambda i: out[i]["start"])
    prev_end_of = {}
    last_end = 0.0
    for i in order:
        prev_end_of[i] = last_end
        last_end = max(last_end, out[i]["end"])
    def suggest(s, timed, idx):
        lead = extend_onset(db, timed[0]["start"], prev_end_of[idx] + PREV_GUARD_S)
        sug = lead if lead is not None and lead < s["start"] - MIN_CHANGE_S else None
        if sug is not None or "vocal_onset" in s:
            s["vocal_onset"] = sug
        if sug is not None:
            rep.suggested += 1

    for idx, s in enumerate(out):
        timed = [w for w in s.get("words", []) if w.get("start") is not None and w.get("end") is not None]
        if not timed:
            continue
        if only is not None and idx not in only:
            # checked by a person: never change it, but a suggestion is still useful
            if lead_in != "apply":
                suggest(s, timed, idx)
            continue
        before = {"start": s["start"], "end": s["end"], "speaker": s.get("speaker")}
        touched = False
        if len(timed) == 1:
            r = tighten(db, timed[0]["start"], timed[0]["end"], "loudest")
            if r:
                timed[0]["start"], timed[0]["end"] = r
                touched = True
        else:
            r = tighten(db, timed[0]["start"], timed[0]["end"], "last")
            if r:
                timed[0]["start"], timed[0]["end"] = r
                touched = True
            r = tighten(db, timed[-1]["start"], timed[-1]["end"], "first")
            if r:
                timed[-1]["start"], timed[-1]["end"] = r
                touched = True
        if touched:
            s["start"], s["end"] = timed[0]["start"], timed[-1]["end"]
        # vocal lead-in before the first word (hum, "mmm"...). By default only stored as a
        # suggestion: on the pilot files it was right for children's pre-answer vocalising but
        # also caught stimulus sound effects before the video narrator's lines.
        if lead_in == "apply":
            lead = extend_onset(db, timed[0]["start"], prev_end_of[idx] + PREV_GUARD_S)
            if lead is not None and abs(lead - s["start"]) >= 0.01:
                s["start"] = lead
                touched = True
        else:
            suggest(s, timed, idx)
        if turns and (touched or not s.get("speaker")):
            for w in timed:
                w["speaker"] = speaker_for(w["start"], w["end"], turns) or w.get("speaker")
            # segment speaker = speaker with most word time
            dur: dict[str, float] = {}
            for w in timed:
                if w.get("speaker"):
                    dur[w["speaker"]] = dur.get(w["speaker"], 0) + (w["end"] - w["start"])
            new_spk = max(dur, key=dur.get) if dur else s.get("speaker")
            if not s.get("speaker") and new_spk:
                rep.speaker_filled += 1
                touched = True
            s["speaker"] = new_spk
        if touched:
            rep.changed.append({"index": idx, "id": s.get("id"), "before": before,
                                "after": {"start": s["start"], "end": s["end"], "speaker": s.get("speaker")}})
    return out, rep


# --- Fine onset ---------------------------------------------------------------
# The aligner tends to put the start of a line a little late (after the first quiet sound of
# the word). On 406 line starts a reviewer corrected by hand in a 493-recording project, the
# aligned start was within 50 ms of the hand-set onset in 16%; the onset below in 70% (and it
# flagged 87% of the lines the reviewer moved). It is a suggestion to check, never applied
# automatically: on lines the reviewer left alone it would have moved about a quarter.
ONSET_ABOVE_FLOOR_DB = 15  # "sound" = this far above the room noise before the line
ONSET_GAP_S = 0.02  # connected sound: gaps up to this long
ONSET_MAX_BACK_S = 0.3  # look back at most this far (longer lead-ins are the "vocal onset" above)
ONSET_MIN_CHANGE_S = 0.05  # smaller differences are not worth a reviewer's attention


def sound_onset(db: np.ndarray, start: float, limit: float = 0.0) -> float | None:
    """Where connected sound leading into `start` begins, if at least ONSET_MIN_CHANGE_S earlier
    (never before `limit`, the end of the previous line). None = the aligned start looks right."""
    w = min(int(round(start / FRAME)), len(db) - 1)
    if w < 3:
        return None
    floor = float(np.percentile(db[max(0, w - int(FLOOR_WINDOW_S / FRAME)):w + 1], 10))
    lo = max(0, int(round(max(limit, start - ONSET_MAX_BACK_S) / FRAME)))
    earliest, gap, gap_max = w, 0, int(round(ONSET_GAP_S / FRAME))
    for i in range(w - 1, lo - 1, -1):
        if db[i] > floor + ONSET_ABOVE_FLOOR_DB:
            earliest, gap = i, 0
        else:
            gap += 1
            if gap > gap_max:
                break
    new = max(limit, earliest * FRAME)
    return round(new, 3) if start - new >= ONSET_MIN_CHANGE_S else None
