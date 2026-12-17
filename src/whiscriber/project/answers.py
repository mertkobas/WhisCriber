"""Derive an answer's text and time span from the lines or words it points to."""

from __future__ import annotations

from .models import Answer, Segment, WordRef


def derive(a: Answer, by_id: dict[str, Segment]) -> None:
    """Fill a.text / a.start / a.end (and a.segment_ids for word answers) in place.

    Word answers use exactly the selected words; line answers use whole lines.
    References to lines that no longer exist are dropped.
    """
    if a.words:
        refs, words = [], []
        for r in a.words:
            s = by_id.get(r.seg)
            if not s or not s.words:
                continue
            i0, i1 = max(0, min(r.i0, r.i1)), min(len(s.words) - 1, max(r.i0, r.i1))
            if i0 > i1:
                continue
            refs.append(WordRef(seg=r.seg, i0=i0, i1=i1))
            words += s.words[i0:i1 + 1]
        refs.sort(key=lambda r: (by_id[r.seg].start, r.i0))
        a.words = refs
        a.segment_ids = list(dict.fromkeys(r.seg for r in refs))
        timed = [w for w in words if w.start is not None and w.end is not None]
        a.text = " ".join(w.text for w in words)
        a.start = min((w.start for w in timed), default=None)
        a.end = max((w.end for w in timed), default=None)
        if a.start is None and a.segment_ids:  # untimed words: fall back to the lines
            segs = [by_id[i] for i in a.segment_ids]
            a.start, a.end = min(s.start for s in segs), max(s.end for s in segs)
        return
    ids = [i for i in dict.fromkeys(a.segment_ids) if i in by_id]
    a.segment_ids = sorted(ids, key=lambda i: by_id[i].start)
    segs = [by_id[i] for i in a.segment_ids]
    if segs:
        a.start, a.end = min(s.start for s in segs), max(s.end for s in segs)
        a.text = " ".join(s.text for s in segs)
    else:
        a.start = a.end = None
        a.text = ""


def derive_question(a: Answer, by_id: dict[str, Segment]) -> None:
    """Fill where the question was asked. Marked by a coder: exactly those lines and words.
    Found automatically: the times stay (they can end inside a line) while its lines exist."""
    a.question_words = [r for r in a.question_words if r.seg in by_id and by_id[r.seg].words]
    ids = [i for i in dict.fromkeys([*a.question_segment_ids, *(r.seg for r in a.question_words)]) if i in by_id]
    a.question_segment_ids = sorted(ids, key=lambda i: by_id[i].start)
    if not ids:
        a.question_start = a.question_end = None
        return
    if a.question_source != "human":
        return
    spans = []
    for sid in ids:
        seg = by_id[sid]
        refs = [r for r in a.question_words if r.seg == sid]
        timed = [w for r in refs for w in seg.words[max(0, r.i0):r.i1 + 1] if w.start is not None and w.end is not None]
        spans += [(w.start, w.end) for w in timed] if timed else [(seg.start, seg.end)]
    a.question_start, a.question_end = min(x for x, _ in spans), max(y for _, y in spans)


QUESTION_ONLY_NOTE = "The question is marked; the answer is not coded yet."


def to_question_only(a: Answer) -> None:
    """Keep where the question was asked, with no answer coded (yet): still to be checked."""
    a.outcome, a.status, a.source, a.confidence, a.coded_by = "no_answer", "auto", "rule", None, None
    a.note = QUESTION_ONLY_NOTE
    a.segment_ids, a.words, a.text, a.start, a.end = [], [], "", None, None
    a.category, a.category_source = None, None


def is_empty(a: Answer) -> bool:
    return a.outcome == "answered" and not a.segment_ids and not a.words
