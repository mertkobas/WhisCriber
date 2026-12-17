"""Researcher edits to a transcript: text, split/merge, times, speakers.

Every operation:
  * changes transcript.json / speakers.json (atomic writes = autosave),
  * appends one entry to history.jsonl with the affected segments / speakers
    before and after, the reviewer's name and an operation id,
  * can be undone (undo re-applies the "before" state and is itself logged).

Raw output (raw_transcript.json) is never touched.
"""

from __future__ import annotations

import difflib
import json
import re
import uuid
from typing import Any

from .answers import QUESTION_ONLY_NOTE, derive, derive_question, is_empty, to_question_only
from .categories import refresh_category
from .models import Answer, Flags, Segment, Speakers, SpeakerInfo, Tag, Transcript, Word, WordRef
from .store import Participant, ProjectError, write_json_atomic


class EditError(ProjectError):
    pass


def _r(x: float) -> float:
    return round(float(x), 3)


def _tokens(text: str) -> list[str]:
    return text.split()


def retime_words(old: list[Word], new_text: str, start: float, end: float) -> list[Word]:
    """Keep word timings for words that survived an edit; estimate the rest.

    Unchanged words keep their aligned times. Inserted or changed words get
    times spread evenly over the gap between their neighbours; they are
    marked with score=None so the UI knows the timing is estimated.
    """
    new = _tokens(new_text)
    if not new:
        return []
    norm = lambda w: re.sub(r"[^\w']", "", w.lower())  # noqa: E731
    sm = difflib.SequenceMatcher(None, [norm(w.text) for w in old], [norm(w) for w in new], autojunk=False)
    out: list[Word | None] = [None] * len(new)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                o = old[i1 + k]
                out[j1 + k] = Word(text=new[j1 + k], start=o.start, end=o.end, score=o.score, speaker=o.speaker)
    # fill gaps by interpolation between known neighbours
    i = 0
    while i < len(new):
        if out[i] is not None and out[i].start is not None:
            i += 1
            continue
        j = i
        while j < len(new) and (out[j] is None or out[j].start is None):
            j += 1
        left = next((out[k].end for k in range(i - 1, -1, -1) if out[k] and out[k].end is not None), start)
        right = out[j].start if j < len(new) else end
        right = max(right, left)
        step = (right - left) / (j - i)
        for k in range(i, j):
            speaker = out[k].speaker if out[k] else None
            out[k] = Word(text=new[k], start=_r(left + step * (k - i)), end=_r(left + step * (k - i + 1)),
                          score=None, speaker=speaker)
        i = j
    return out  # type: ignore[return-value]


# Key under which the custom codes travel in a coding snapshot (next to the question ids).
TAGS_KEY = "#tags"


class TranscriptEditor:
    """Loads a participant's transcript + speakers, applies operations, saves."""

    def __init__(self, participant: Participant, reviewer: str, coding: str | None = None):
        """coding: None = the main coding (flags.json); a name = that coder's independent set."""
        if not reviewer.strip():
            raise EditError("Reviewer name is required for edits (it is recorded in the history).")
        self.p = participant
        self.actor = f"human:{reviewer.strip()}"
        self.coding = coding or None
        if not participant.transcript_path.exists():
            raise EditError(f"{participant.id} has no transcript yet - transcribe it first.")
        self.t = participant.transcript()
        self.s = participant.speakers() if participant.speakers_path.exists() else Speakers()
        self.f = participant.flags(self.coding)
        self.questions = {q.id: q for q in participant.project.settings.questions}
        self._f_before = self._f_snapshot()
        # structural changes in this edit, so answers can follow their lines/words:
        self._merged: dict[str, tuple[str, int]] = {}  # merged-away id -> (kept id, word offset)
        self._split: dict[str, tuple[str, int]] = {}  # split id -> (new id of 2nd half, words kept in 1st)

    # ----------------------------------------------------------- helpers
    def _f_snapshot(self) -> dict:
        d = json.loads(self.f.model_dump_json())
        return {**d["answers"], TAGS_KEY: d["tags"]} if d["tags"] else d["answers"]

    def _remap_words(self, refs: list[WordRef]) -> list[WordRef]:
        words = []
        for r in refs:
            seg, i0, i1 = r.seg, r.i0, r.i1
            if seg in self._merged:
                seg, off = self._merged[seg]
                i0, i1 = i0 + off, i1 + off
            if seg in self._split:
                new_id, n = self._split[seg]
                if i0 >= n:
                    seg, i0, i1 = new_id, i0 - n, i1 - n
                elif i1 >= n:  # selection crosses the split point
                    words.append(WordRef(seg=seg, i0=i0, i1=n - 1))
                    seg, i0, i1 = new_id, 0, i1 - n
            words.append(WordRef(seg=seg, i0=i0, i1=i1))
        return words

    def _remap_refs(self, a: Answer) -> None:
        a.words = self._remap_words(a.words)
        ids = []
        for sid in a.segment_ids:
            ids.append(self._merged[sid][0] if sid in self._merged else sid)
            if sid in self._split and not a.words:  # a whole coded line stays whole after a split
                ids.append(self._split[sid][0])
        a.segment_ids = ids
        partial = {r.seg for r in a.question_words}
        a.question_words = self._remap_words(a.question_words)
        q_ids = []
        for sid in a.question_segment_ids:
            q_ids.append(self._merged[sid][0] if sid in self._merged else sid)
            if sid in self._split and sid not in partial:  # a split question line: does the 2nd half belong?
                second = next((s for s in self.t.segments if s.id == self._split[sid][0]), None)
                if second and (a.question_source == "human"
                               or (a.question_end is not None and second.start < a.question_end)):
                    q_ids.append(second.id)
        a.question_segment_ids = list(dict.fromkeys(q_ids))

    def _refresh_flags(self) -> None:
        """Keep coded answers in step with the transcript (text edits, splits, merges, deletes)."""
        by_id = {s.id: s for s in self.t.segments}
        for qid, a in list(self.f.answers.items()):
            self._remap_refs(a)
            derive(a, by_id)
            derive_question(a, by_id)
            if is_empty(a):
                if not a.question_segment_ids:
                    del self.f.answers[qid]  # nothing left of this answer
                    continue
                to_question_only(a)  # the answer is gone; where the question was asked stays
            refresh_category(a, self.questions.get(qid))
        self._refresh_tags(by_id)

    def _refresh_tags(self, by_id: dict[str, Segment]) -> None:
        """Custom codes follow their lines and words through splits, merges, deletes and retyping."""
        kept = {k: off for k, off in self._merged.values()}  # line that absorbed the next one -> its old word count
        out: list[Tag] = []
        seen = set()
        for t in self.f.tags:
            if t.i0 is None:
                if t.seg in self._merged:  # merged into the line before: the code stays on its own words
                    k, off = self._merged[t.seg]
                    n = len(by_id[k].words) if k in by_id else 0
                    refs = [(k, off, n - 1)] if n > off else [(k, None, None)]
                elif kept.get(t.seg):
                    refs = [(t.seg, 0, kept[t.seg] - 1)]
                elif t.seg in self._split:  # a coded line stays coded in both halves
                    refs = [(t.seg, None, None), (self._split[t.seg][0], None, None)]
                else:
                    refs = [(t.seg, None, None)]
            else:
                refs = [(r.seg, r.i0, r.i1) for r in self._remap_words([WordRef(seg=t.seg, i0=t.i0, i1=t.i1)])]
            for seg_id, i0, i1 in refs:
                s = by_id.get(seg_id)
                if s is None:
                    continue  # the line was deleted
                if i0 is not None:
                    i1 = min(i1, len(s.words) - 1)
                    if i0 > i1:  # those words are gone (the line was retyped shorter): keep the code on the line
                        i0 = i1 = None
                if (t.code, seg_id, i0, i1) in seen:
                    continue
                seen.add((t.code, seg_id, i0, i1))
                ws = s.words if i0 is None else s.words[i0:i1 + 1]
                starts = [w.start for w in ws if w.start is not None]
                ends = [w.end for w in ws if w.end is not None]
                out.append(t.model_copy(update={
                    "seg": seg_id, "i0": i0, "i1": i1,
                    "start": s.start if i0 is None or not starts else min(starts),
                    "end": s.end if i0 is None or not ends else max(ends),
                    "text": s.text if i0 is None else " ".join(w.text for w in ws)}))
        self.f.tags = out

    def tag(self, code: str, seg_id: str | None = None, refs: list[dict] | None = None,
            remove: bool = False) -> str:
        """Put a custom code on a line (or on the given words of lines: refs [{seg, i0, i1}]).
        The same code on the same place again takes it off."""
        if code not in {c.id for c in self.p.project.settings.codes} and not remove:
            raise EditError(f"Unknown code {code!r}")
        places = [(str(r["seg"]), int(r["i0"]), int(r["i1"])) for r in refs or []] or [(seg_id, None, None)]
        for sid, i0, i1 in places:
            seg = self.t.segments[self._idx(sid)]
            if i0 is not None and (i0 == 0 and i1 >= len(seg.words) - 1):
                i0 = i1 = None  # all words of the line = the line
            same = [t for t in self.f.tags if (t.code, t.seg, t.i0, t.i1) == (code, sid, i0, i1)]
            if same or remove:
                self.f.tags = [t for t in self.f.tags if t not in same]
            else:
                self.f.tags.append(Tag(code=code, seg=sid, i0=i0, i1=i1, coded_by=self.actor))
        return self._commit("tag", places[0][0], [], [])

    def _idx(self, seg_id: str) -> int:
        for i, s in enumerate(self.t.segments):
            if s.id == seg_id:
                return i
        raise EditError(f"Unknown segment {seg_id}")

    def _new_id(self) -> str:
        self.t.last_segment_number += 1
        return f"s{self.t.last_segment_number:04d}"

    def _commit(self, action: str, target: str | None, seg_before: list[Segment], seg_after: list[Segment],
                spk_before: dict | None = None, spk_after: dict | None = None, **extra: Any) -> str:
        op_id = uuid.uuid4().hex[:12]
        if self.t.review_status == "not_started":
            self.t.review_status = "in_progress"
        self.t.segments.sort(key=lambda s: (s.start, s.id))
        write_json_atomic(self.p.transcript_path, self.t)
        if spk_after is not None:
            write_json_atomic(self.p.speakers_path, self.s)
        self._refresh_flags()
        f_after = self._f_snapshot()
        flags_changed = f_after != self._f_before
        if flags_changed:
            write_json_atomic(self.p.coding_path(self.coding), self.f)
        if self.coding:
            extra["coding"] = self.coding
        before: dict[str, Any] = {"segments": [s.model_dump() for s in seg_before]}
        after: dict[str, Any] = {"segments": [s.model_dump() for s in seg_after]}
        if spk_before is not None:
            before["speakers"] = spk_before
            after["speakers"] = spk_after
        if flags_changed:
            before["flags"] = self._f_before
            after["flags"] = f_after
        self._f_before = f_after
        self.p.append_history(self.actor, action, target=target, before=before, after=after, op_id=op_id, **extra)
        return op_id

    def _confirm(self, seg: Segment):
        seg.status = "human_confirmed"

    # ----------------------------------------------------------- segment ops
    def edit_text(self, seg_id: str, text: str) -> str:
        i = self._idx(seg_id)
        seg = self.t.segments[i]
        before = seg.model_copy(deep=True)
        text = " ".join(text.split())
        if not text:
            raise EditError("Text is empty - use delete instead.")
        if text != seg.text:
            seg.words = retime_words(seg.words, text, seg.start, seg.end)
            seg.text = text
        self._confirm(seg)
        return self._commit("edit_text", seg_id, [before], [seg])

    def confirm(self, seg_id: str) -> str:
        seg = self.t.segments[self._idx(seg_id)]
        before = seg.model_copy(deep=True)
        self._confirm(seg)
        return self._commit("confirm_segment", seg_id, [before], [seg])

    def set_times(self, seg_id: str, start: float | None = None, end: float | None = None) -> str:
        seg = self.t.segments[self._idx(seg_id)]
        before = seg.model_copy(deep=True)
        start = seg.start if start is None else _r(start)
        end = seg.end if end is None else _r(end)
        if start < 0 or end <= start:
            raise EditError(f"Invalid times: start {start} must be >= 0 and before end {end}")
        old_start, old_end = seg.start, seg.end
        seg.start, seg.end = start, end
        # keep words inside the new bounds (clip; words fully outside keep estimated times)
        for w in seg.words:
            if w.start is not None:
                w.start = min(max(w.start, start), end)
            if w.end is not None:
                w.end = min(max(w.end, start), end)
        # The reviewer's onset/offset is where the speech starts/ends: the first word starts
        # there (and the last word ends there), so answers coded on those words move with it.
        if seg.words and start != old_start:
            seg.words[0].start = start
        if seg.words and end != old_end:
            seg.words[-1].end = end
        for a in self.f.answers.values():  # a location found automatically follows its line's edges too
            if a.question_source != "human" and seg_id in a.question_segment_ids:
                if a.question_start is not None and abs(a.question_start - old_start) < 0.01:
                    a.question_start = start
                if a.question_end is not None and abs(a.question_end - old_end) < 0.01:
                    a.question_end = end
        self._confirm(seg)
        return self._commit("set_times", seg_id, [before], [seg])

    def split(self, seg_id: str, char_offset: int) -> str:
        """Split at a character position in the text (snapped to a word boundary)."""
        i = self._idx(seg_id)
        seg = self.t.segments[i]
        before = seg.model_copy(deep=True)
        words = seg.words if len(seg.words) == len(_tokens(seg.text)) else retime_words(seg.words, seg.text, seg.start, seg.end)
        # which word does the offset fall before?
        n_left = len(_tokens(seg.text[:char_offset]))
        if not 0 < n_left < len(words):
            raise EditError("Put the cursor between two words to split.")
        left_w, right_w = words[:n_left], words[n_left:]
        cut_left = left_w[-1].end if left_w[-1].end is not None else seg.start
        cut_right = right_w[0].start if right_w[0].start is not None else cut_left
        a = Segment(id=seg.id, start=seg.start, end=_r(max(cut_left, seg.start + 0.01)), speaker=seg.speaker,
                    text=" ".join(w.text for w in left_w), status="human_confirmed", words=left_w)
        b = Segment(id=self._new_id(), start=_r(min(cut_right, seg.end - 0.01)), end=seg.end, speaker=seg.speaker,
                    text=" ".join(w.text for w in right_w), status="human_confirmed", words=right_w)
        self.t.segments[i:i + 1] = [a, b]
        self._split[seg.id] = (b.id, n_left)
        return self._commit("split_segment", seg_id, [before], [a, b])

    def merge_with_next(self, seg_id: str) -> str:
        i = self._idx(seg_id)
        if i + 1 >= len(self.t.segments):
            raise EditError("This is the last segment - nothing to merge with.")
        a, b = self.t.segments[i], self.t.segments[i + 1]
        before = [a.model_copy(deep=True), b.model_copy(deep=True)]
        if a.speaker != b.speaker and a.speaker and b.speaker:
            speaker = a.speaker  # keep the first; reviewer can reassign
        else:
            speaker = a.speaker or b.speaker
        merged = Segment(id=a.id, start=min(a.start, b.start), end=max(a.end, b.end), speaker=speaker,
                         text=f"{a.text} {b.text}".strip(), status="human_confirmed", words=a.words + b.words,
                         vocal_onset=a.vocal_onset)
        self.t.segments[i:i + 2] = [merged]
        self._merged[b.id] = (a.id, len(before[0].words))
        return self._commit("merge_segments", seg_id, before, [merged], merged_away=b.id)

    def add_segments(self, items: list[dict]) -> str:
        """New lines for speech the transcription missed: typed by the reviewer, or found by
        listening to a stretch again. items: [{start, end, text, speaker?, words?}]."""
        new = []
        for it in items:
            text = " ".join(str(it.get("text") or "").split())
            start, end = _r(float(it["start"])), _r(float(it["end"]))
            if not text:
                raise EditError("Type what was said first.")
            if start < 0 or end <= start:
                raise EditError(f"Invalid times: start {start} must be >= 0 and before end {end}")
            words = [Word.model_validate(w) for w in it.get("words") or []]
            if [w.text for w in words] != _tokens(text):
                words = retime_words(words, text, start, end)
            heard = bool(it.get("words"))  # from Whisper: still to be checked like any automatic line
            new.append(Segment(id=self._new_id(), start=start, end=end, speaker=it.get("speaker") or None,
                               text=text, words=words, status="auto" if heard else "human_confirmed"))
        if not new:
            raise EditError("Nothing to add.")
        self.t.segments += new
        return self._commit("add_segments", new[0].id, [], new)

    def delete(self, seg_id: str) -> str:
        i = self._idx(seg_id)
        before = self.t.segments.pop(i)
        return self._commit("delete_segment", seg_id, [before], [])

    # ----------------------------------------------------------- speaker ops
    def _spk_snapshot(self) -> dict:
        return json.loads(self.s.model_dump_json())["speakers"]

    def _recount(self):
        totals: dict[str, list[float]] = {}
        for seg in self.t.segments:
            if seg.speaker:
                tot = totals.setdefault(seg.speaker, [0.0, 0])
                tot[0] += seg.end - seg.start
                tot[1] += 1
        for name, info in self.s.speakers.items():
            info.speech_seconds = round(totals.get(name, [0.0, 0])[0], 1)
            info.segment_count = int(totals.get(name, [0.0, 0])[1])

    def set_segment_speaker(self, seg_id: str, speaker: str | None) -> str:
        seg = self.t.segments[self._idx(seg_id)]
        if speaker and speaker not in self.s.speakers:
            raise EditError(f"Unknown speaker {speaker}")
        before = seg.model_copy(deep=True)
        spk_before = self._spk_snapshot()
        seg.speaker = speaker
        for w in seg.words:
            w.speaker = speaker
        self._confirm(seg)
        self._recount()
        return self._commit("set_segment_speaker", seg_id, [before], [seg], spk_before, self._spk_snapshot())

    def add_speaker(self) -> tuple[str, str]:
        """Create a new speaker label (for a voice the diarizer missed)."""
        spk_before = self._spk_snapshot()
        n = 0
        while f"SPEAKER_{n:02d}" in self.s.speakers:
            n += 1
        name = f"SPEAKER_{n:02d}"
        self.s.speakers[name] = SpeakerInfo()
        return name, self._commit("add_speaker", name, [], [], spk_before, self._spk_snapshot())

    def set_role(self, speaker: str, role: str | None) -> str:
        if speaker not in self.s.speakers:
            raise EditError(f"Unknown speaker {speaker}")
        spk_before = self._spk_snapshot()
        self.s.speakers[speaker].role = role or None
        return self._commit("set_speaker_role", speaker, [], [], spk_before, self._spk_snapshot())

    def merge_speakers(self, source: str, target: str) -> str:
        """Relabel every segment of `source` as `target` (diarizer split one person in two)."""
        if source == target or source not in self.s.speakers or target not in self.s.speakers:
            raise EditError("Choose two different existing speakers to merge.")
        spk_before = self._spk_snapshot()
        seg_before, seg_after = [], []
        for seg in self.t.segments:
            touched = seg.speaker == source or any(w.speaker == source for w in seg.words)
            if touched:
                seg_before.append(seg.model_copy(deep=True))
                if seg.speaker == source:
                    seg.speaker = target
                for w in seg.words:
                    if w.speaker == source:
                        w.speaker = target
                seg_after.append(seg)
        self.s.speakers[source].merged_into = target
        if not self.s.speakers[target].role and self.s.speakers[source].role:
            self.s.speakers[target].role = self.s.speakers[source].role
        self._recount()
        return self._commit("merge_speakers", source, seg_before, seg_after, spk_before, self._spk_snapshot(),
                            merged_into=target)

    def use_vocal_onset(self, seg_id: str) -> str:
        """Accept the suggested vocal onset (start where audible vocalising begins)."""
        seg = self.t.segments[self._idx(seg_id)]
        if seg.vocal_onset is None:
            raise EditError("No earlier vocal onset was detected for this segment.")
        return self.set_times(seg_id, start=seg.vocal_onset)

    # ----------------------------------------------------------- answer coding
    def _fresh_answer(self, qid: str) -> Answer:
        """A new human answer for qid, keeping where the question was asked (for latency)."""
        old = self.f.answers.get(qid)
        a = Answer(status="human_confirmed", source="human", coded_by=self.actor)
        if old:
            for k in ("question_segment_ids", "question_start", "question_end", "question_source",
                      "question_coded_by", "question_words"):
                setattr(a, k, getattr(old, k))
        self.f.answers[qid] = a
        return a

    def _take_line_from_others(self, seg_id: str, qid: str) -> None:
        """A whole line belongs to one question; human-coded words elsewhere are left alone."""
        for oq, other in list(self.f.answers.items()):
            if oq != qid and seg_id in other.segment_ids and not other.words:
                other.segment_ids.remove(seg_id)

    def code_answer(self, seg_id: str, qid: str) -> str:
        """Number key on a line.

        * the line holds an automatic suggestion for qid -> accept it (as suggested, words included)
        * the line is part of qid's confirmed answer -> remove it
        * otherwise -> the line becomes (part of) qid's answer; a suggestion for qid is replaced
        """
        self._idx(seg_id)
        if not qid:
            raise EditError("No question given.")
        a = self.f.answers.get(qid)
        if a and a.status != "human_confirmed" and seg_id in a.segment_ids:
            a.status, a.coded_by = "human_confirmed", self.actor
            action = "confirm_answer"
        elif a and a.status == "human_confirmed" and seg_id in a.segment_ids:
            a.words = [w for w in a.words if w.seg != seg_id]
            a.segment_ids.remove(seg_id)
            action = "uncode_answer"
        else:
            self._take_line_from_others(seg_id, qid)
            if a is None or a.status != "human_confirmed" or a.outcome != "answered":
                a = self._fresh_answer(qid)
            if a.words:  # the answer is word-based: add the whole line as words
                n = len(self.t.segments[self._idx(seg_id)].words)
                a.words.append(WordRef(seg=seg_id, i0=0, i1=max(n - 1, 0)))
            a.segment_ids.append(seg_id)
            a.coded_by = self.actor
            action = "code_answer"
        return self._commit(action, qid, [], [], segment=seg_id)

    def code_words(self, qid: str, refs: list[dict]) -> str:
        """Selected words become the answer to qid (replacing what was there)."""
        if not qid:
            raise EditError("No question given.")
        words = []
        for r in refs or []:
            s = self.t.segments[self._idx(r["seg"])]
            i0, i1 = sorted((int(r["i0"]), int(r["i1"])))
            if s.words and 0 <= i0 <= i1 < len(s.words):
                words.append(WordRef(seg=s.id, i0=i0, i1=i1))
        if not words:
            raise EditError("Select one or more words of the transcript first.")
        a = self._fresh_answer(qid)
        a.words = words
        a.segment_ids = list(dict.fromkeys(w.seg for w in words))
        return self._commit("code_words", qid, [], [], words=[w.model_dump() for w in words])

    # ----------------------------------------------------------- where the question is asked
    def _question_record(self, qid: str) -> Answer:
        """qid's answer record to hold the question's location. A question marked as asked
        cannot stay "not asked"; without a coded answer it is still to be checked."""
        a = self.f.answers.get(qid)
        if a is None or a.outcome == "not_asked":
            a = Answer()
            to_question_only(a)
            self.f.answers[qid] = a
        return a

    def _clear_question(self, qid: str, a: Answer) -> None:
        a.question_segment_ids, a.question_words, a.question_source, a.question_coded_by = [], [], None, None
        a.question_start = a.question_end = None
        if a.note == QUESTION_ONLY_NOTE:
            del self.f.answers[qid]  # it only held the question's location

    def _take_question_line(self, seg_id: str, qid: str) -> None:
        """A whole line is one question's; lines shared through marked words are left alone."""
        for oq, other in list(self.f.answers.items()):
            if oq == qid or seg_id not in other.question_segment_ids or any(w.seg == seg_id for w in other.question_words):
                continue
            other.question_segment_ids.remove(seg_id)
            if not other.question_segment_ids:
                self._clear_question(oq, other)
            elif other.question_source != "human":
                lines = [s for s in self.t.segments if s.id in other.question_segment_ids]
                other.question_start, other.question_end = min(s.start for s in lines), max(s.end for s in lines)

    def _automatic_question_words(self, a: Answer) -> list[WordRef]:
        """An automatic location can end inside a line ("... what place? First place."):
        keep that as word refs when a coder accepts it."""
        refs = []
        for sid in a.question_segment_ids:
            seg = self.t.segments[self._idx(sid)]
            inside = [k for k, w in enumerate(seg.words) if w.start is None or w.end is None
                      or a.question_start is None or a.question_end is None
                      or not (w.end <= a.question_start or w.start >= a.question_end)]
            if inside and len(inside) < len(seg.words):
                refs.append(WordRef(seg=sid, i0=inside[0], i1=inside[-1]))
        return refs

    def code_question(self, qid: str, seg_id: str | None = None, refs: list[dict] | None = None) -> str:
        """Mark where qid is asked (Shift + number), like coding an answer.

        * highlighted words -> these words of their lines are (part of) the question
        * a line of an automatic location -> accept that location as it is
        * a line of the marked location -> remove it
        * any other line -> add it; the first mark replaces an automatic location
        """
        if not qid:
            raise EditError("No question given.")
        a = self.f.answers.get(qid)
        mark = True
        if refs:
            new = []
            for r in refs:
                s = self.t.segments[self._idx(r["seg"])]
                i0, i1 = sorted((int(r["i0"]), int(r["i1"])))
                if s.words and 0 <= i0 <= i1 < len(s.words):
                    new.append(WordRef(seg=s.id, i0=i0, i1=i1))
            if not new:
                raise EditError("Select one or more words of the transcript first.")
            a = self._question_record(qid)
            if a.question_source != "human":
                a.question_segment_ids, a.question_words = [], []
            lines = {w.seg for w in new}
            a.question_words = [w for w in a.question_words if w.seg not in lines] + new
            a.question_segment_ids = list(dict.fromkeys([*a.question_segment_ids, *lines]))
            action = "code_question_words"
        else:
            self._idx(seg_id)
            if a and a.question_source == "human" and seg_id in a.question_segment_ids:
                a.question_segment_ids.remove(seg_id)
                a.question_words = [w for w in a.question_words if w.seg != seg_id]
                if not a.question_segment_ids:
                    self._clear_question(qid, a)
                mark, action = False, "uncode_question"
            elif a and seg_id in a.question_segment_ids:
                a.question_words = self._automatic_question_words(a)
                action = "confirm_question"
            else:
                self._take_question_line(seg_id, qid)
                a = self._question_record(qid)
                if a.question_source != "human":
                    a.question_segment_ids, a.question_words = [], []
                a.question_segment_ids.append(seg_id)
                action = "code_question"
        if mark:
            a.question_source, a.question_coded_by = "human", self.actor
        return self._commit(action, qid, [], [], segment=seg_id)

    def confirm_answer(self, qid: str) -> str:
        """Accept the automatic suggestion for qid as it is (answer, no answer or not asked)."""
        a = self.f.answers.get(qid)
        if a is None:
            raise EditError("There is nothing to confirm for this question.")
        a.status, a.coded_by = "human_confirmed", self.actor
        return self._commit("confirm_answer", qid, [], [])

    def set_category(self, qid: str, category: str | None) -> str:
        """A coder's category for qid's answer; empty = back to the automatic suggestion."""
        a = self.f.answers.get(qid)
        if a is None or a.outcome != "answered":
            raise EditError("Code the answer first, then its category.")
        if category:
            if category not in self.p.project.settings.scoring.ids():
                raise EditError(f"Unknown answer category {category!r}.")
            a.category, a.category_source = category, "human"
            a.coded_by = self.actor
        else:
            a.category_source = None  # the rule-based suggestion is filled in when saving
        return self._commit("set_answer_category", qid, [], [], category=category or None)

    def set_outcome(self, qid: str, outcome: str) -> str:
        """answered / no_answer (asked, child did not answer) / not_asked. Clearing = outcome ''."""
        if not outcome:
            self.f.answers.pop(qid, None)
        else:
            a = self._fresh_answer(qid)
            a.outcome = outcome  # validated below
            if outcome == "not_asked":
                a.question_segment_ids, a.question_words, a.question_source, a.question_coded_by = [], [], None, None
                a.question_start = a.question_end = None
        self.f = Flags.model_validate(self.f.model_dump())
        return self._commit("set_answer_outcome", qid, [], [], outcome=outcome or None)

    def set_participant_id(self, value: str) -> str:
        info = self.p.info()
        before = info.participant_id
        info.participant_id = (value or "").strip() or None
        write_json_atomic(self.p.info_path, info)
        op_id = uuid.uuid4().hex[:12]
        self.p.append_history(self.actor, "set_participant_id", before=before, after=info.participant_id, op_id=op_id)
        return op_id

    # ----------------------------------------------------------- review status
    def set_review_status(self, status: str) -> str:
        before = self.t.review_status
        self.t.review_status = status  # validated on save
        self.t = Transcript.model_validate(self.t.model_dump())
        write_json_atomic(self.p.transcript_path, self.t)
        op_id = uuid.uuid4().hex[:12]
        self.p.append_history(self.actor, "set_review_status", before=before, after=status, op_id=op_id)
        return op_id

    # ----------------------------------------------------------- undo
    def undo(self) -> str | None:
        """Undo this participant's most recent not-yet-undone segment/speaker operation."""
        entries = [json.loads(l) for l in self.p.history_path.read_text(encoding="utf-8").splitlines() if l.strip()]
        undone = {e.get("undoes") for e in entries if e["action"] == "undo"}
        for e in reversed(entries):
            if (e["action"] in ("undo", "set_review_status", "set_participant_id") or not e.get("op_id")
                    or e["op_id"] in undone):
                continue
            if e.get("coding") != self.coding and "flags" in (e.get("before") or {}):
                continue  # another coder's coding set: not this coder's undo
            if not e["actor"].startswith("human:") or not isinstance(e.get("before"), dict):
                return None  # never undo past machine-generated content
            before, after = e["before"], e["after"]
            after_ids = {s["id"] for s in after["segments"]}
            cur_before = [s.model_copy(deep=True) for s in self.t.segments if s.id in after_ids]
            self.t.segments = [s for s in self.t.segments if s.id not in after_ids]
            self.t.segments += [Segment.model_validate(s) for s in before["segments"]]
            spk_b = spk_a = None
            if "speakers" in before:
                spk_b = self._spk_snapshot()
                self.s = Speakers(speakers={k: SpeakerInfo.model_validate(v) for k, v in before["speakers"].items()})
                spk_a = self._spk_snapshot()
            if "flags" in before:
                fl = dict(before["flags"])
                tags = [Tag.model_validate(t) for t in fl.pop(TAGS_KEY, [])]
                self.f = Flags(answers={k: Answer.model_validate(v) for k, v in fl.items()}, tags=tags)
            restored = [Segment.model_validate(s) for s in before["segments"]]
            self._commit("undo", e.get("target"), cur_before, restored, spk_b, spk_a,
                         undoes=e["op_id"], undone_action=e["action"])
            return e["action"]
        return None
