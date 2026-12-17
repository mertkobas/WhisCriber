"""Find where each standardized question was asked, and the stretch where its answer is.

Pure text logic on transcript segments (no audio, no LLM):

* Pass 1 - fuzzy matching: every window of 1-4 consecutive lines is compared
  with each question (and its variants) after normalising text (lower case,
  no punctuation, digits written as words). Tolerates paraphrase ("I have 3
  apples" vs "If there are three apples") and questions split over lines.
  Questions are expected roughly in protocol order; a repeated question is
  treated as one (the question ends after its last repetition).
* Pass 2 - roles: if speaker roles are assigned, lines spoken by a
  "Participant" role cannot be a question.
* Answer candidates: lines after the question ends and before the next
  question starts (capped at max_window_s).
* Rule-based answer (fallback when no LLM): the first candidate line spoken
  by someone other than the questioner - which also skips the experimenter's
  echo, since the child answers first.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from rapidfuzz import fuzz

from ..project.models import Question, Segment, WordRef
from ..project.textnorm import norm, norm_word  # noqa: F401  (re-exported for callers)

REPEAT_MIN_SCORE = 85


@dataclass
class QuestionMatch:
    qid: str
    segment_ids: list[str]
    start: float
    end: float  # end of the last repetition
    score: float  # 0-100
    speakers: set[str] = field(default_factory=set)
    repeats: int = 0
    # Lines can hold more than the question ("Caterpillar. Who makes Christmas presents...?"):
    lead: tuple[str, int] | None = None  # (first line id, k): its words 0..k-1 come before the question
    trail: tuple[str, int] | None = None  # (last line id, k): its words k.. come after the question


@dataclass
class _Win:
    i: int  # first segment index
    j: int  # last segment index (inclusive)
    score: float


def _windows(q: Question, segs: list[Segment], blocked: set[int], max_len: int = 4) -> list[_Win]:
    texts = [norm(t) for t in [q.text, *q.variants] if t.strip()]
    out = []
    for i in range(len(segs)):
        if i in blocked:
            continue
        joined = ""
        for j in range(i, min(i + max_len, len(segs))):
            if j in blocked:
                break
            joined = (joined + " " + norm(segs[j].text)).strip()
            score = max(fuzz.ratio(t, joined) for t in texts)
            out.append(_Win(i, j, score))
    return out


def match_questions(questions: list[Question], segs: list[Segment], roles: dict[str, str | None] | None = None,
                    min_score: float = 62) -> dict[str, QuestionMatch]:
    """Locate each question. `roles`: speaker label -> role (None if unassigned)."""
    roles = roles or {}
    blocked = {i for i, s in enumerate(segs) if roles.get(s.speaker or "") == "Participant"}  # pass 2
    per_q: dict[str, list[_Win]] = {}
    for q in questions:
        ws = [w for w in _windows(q, segs, blocked) if w.score >= min_score]
        # keep the best window among overlapping ones (local maxima)
        ws.sort(key=lambda w: -w.score)
        chosen: list[_Win] = []
        for w in ws:
            if all(w.j < c.i or w.i > c.j for c in chosen):
                chosen.append(w)
        per_q[q.id] = sorted(chosen, key=lambda w: w.i)

    matches: dict[str, QuestionMatch] = {}
    used: set[int] = set()
    cursor = 0  # questions are expected in order: prefer occurrences after the previous one
    for q in questions:
        occ = [w for w in per_q[q.id] if not any(k in used for k in range(w.i, w.j + 1))]
        if not occ:
            continue
        after = [w for w in occ if w.i >= cursor]
        first = after[0] if after else max(occ, key=lambda w: w.score)
        # repetitions: further occurrences before the next question's first occurrence. They must
        # match closely - a child's answer often reuses the question's words ("A pound of rocks.").
        group = [first]
        for w in occ:
            if w.i > first.j and w not in group and w.score >= max(REPEAT_MIN_SCORE, first.score - 10):
                group.append(w)
        matches[q.id] = (first, group)
        cursor = first.j + 1
        for w in group:
            used.update(range(w.i, w.j + 1))

    # a repetition only counts until another question starts
    starts = sorted(first.i for first, _ in matches.values())
    qtexts = {q.id: [norm(t) for t in [q.text, *q.variants] if t.strip()] for q in questions}
    result = {}
    for qid, (first, group) in matches.items():
        nxt = next((s for s in starts if s > first.j), len(segs))
        group = [w for w in group if w.i < nxt]
        last = max(group, key=lambda w: w.j)
        ids = [segs[k].id for w in group for k in range(w.i, w.j + 1)]
        lead_k, _ = _trim(qtexts[qid], segs, first.i, first.j, "lead")
        trail_k, _ = _trim(qtexts[qid], segs, last.i, last.j, "trail", skip=lead_k if last is first else 0)
        f_seg, l_seg = segs[first.i], segs[last.j]
        start = f_seg.words[lead_k].start if lead_k and f_seg.words[lead_k].start is not None else f_seg.start
        end = l_seg.end
        if trail_k is not None:
            w_end = l_seg.words[trail_k - 1].end
            end = w_end if w_end is not None else end
        result[qid] = QuestionMatch(
            qid=qid, segment_ids=ids, start=start, end=end,
            score=round(first.score, 1), repeats=len(group) - 1,
            speakers={segs[k].speaker for w in group for k in range(w.i, w.j + 1) if segs[k].speaker},
            lead=(f_seg.id, lead_k) if lead_k else None,
            trail=(l_seg.id, trail_k) if trail_k is not None else None)
    return result


def _trim(texts: list[str], segs: list[Segment], i: int, j: int, side: str, skip: int = 0,
          min_gain: float = 3.0) -> tuple[int | None, float]:
    """Find words at the start ("lead") or end ("trail") of a question window that are not
    part of the question. Returns (k, score): lead -> first k words are extra (0 = none);
    trail -> words from index k on are extra (None = none)."""
    seg = segs[i] if side == "lead" else segs[j]
    n = len(seg.words)
    if n < 2:
        return (0 if side == "lead" else None), 0.0

    def text(drop_lead: int, keep_upto: int) -> str:
        parts = []
        for k in range(i, j + 1):
            s = segs[k]
            ws = [w.text for w in s.words] if s.words else [s.text]
            a = drop_lead if (side == "lead" and k == i) else (skip if k == i else 0)
            b = keep_upto if (side == "trail" and k == j) else len(ws)
            parts += ws[a:b]
        return norm(" ".join(parts))

    def score(t: str) -> float:
        return max(fuzz.ratio(q, t) for q in texts) if t else 0.0

    if side == "lead":
        base = score(text(0, n))
        best_k, best = 0, base
        for k in range(1, n):
            sc = score(text(k, n))
            if sc > best:
                best_k, best = k, sc
        return (best_k if best >= base + min_gain else 0), best
    base = score(text(skip, n))
    best_k, best = None, base
    for k in range(n - 1, max(skip, 0), -1):
        sc = score(text(skip, k))
        if sc > best:
            best_k, best = k, sc
    return (best_k if best_k is not None and best >= base + min_gain else None), best


def _part(seg: Segment, a: int, b: int) -> Segment:
    """A copy of words a..b-1 of a line (the rest of a line that also holds a question)."""
    ws = seg.words[a:b]
    timed = [w for w in ws if w.start is not None]
    return seg.model_copy(update={
        "words": ws, "text": " ".join(w.text for w in ws),
        "start": timed[0].start if timed else seg.start,
        "end": max((w.end for w in ws if w.end is not None), default=seg.end)})


def marked_question(qid: str, ids: list[str], start: float, end: float, partial: list[WordRef],
                    by_id: dict[str, Segment]) -> QuestionMatch:
    """A location marked by a coder, in the form of an automatic match (it is certain)."""
    first, last = ids[0], ids[-1]
    refs = {r.seg: r for r in partial}
    lead = (first, refs[first].i0) if first in refs and refs[first].i0 > 0 else None
    trail = None
    if last in refs and refs[last].i1 < len(by_id[last].words) - 1:
        trail = (last, refs[last].i1 + 1)
    return QuestionMatch(qid, list(ids), start, end, 100.0, lead=lead, trail=trail)


def answer_candidates(match: QuestionMatch, all_matches: dict[str, QuestionMatch], segs: list[Segment],
                      max_window_s: float = 40.0) -> tuple[list[Segment], dict[str, int]]:
    """Lines after the question and before the next matched question starts.

    Returns (candidates, offsets). A candidate can be only part of a line (words after this
    question, or words before the next question in the same line); offsets[line id] is then
    the index of its first word in the real line.
    """
    q_ids = {i for m in all_matches.values() for i in m.segment_ids}
    by_id = {s.id: s for s in segs}
    next_start = min((m.start for m in all_matches.values() if m.start > match.end - 0.01), default=float("inf"))
    limit = min(next_start, match.end + max_window_s)
    out = [s for s in segs if s.start >= match.end - 0.3 and s.start < limit and s.id not in q_ids]
    offsets: dict[str, int] = {}
    if match.trail and match.trail[0] in by_id:  # rest of the question's last line
        seg, k = by_id[match.trail[0]], match.trail[1]
        out.append(_part(seg, k, len(seg.words)))
        offsets[seg.id] = k
    for m in all_matches.values():  # words before the next question, in the same line
        if m.lead and m.start >= match.end - 0.01 and m.start <= limit and m.lead[0] in by_id:
            seg = by_id[m.lead[0]]
            if seg.id not in offsets:
                out.append(_part(seg, 0, m.lead[1]))
                offsets[seg.id] = 0
    out.sort(key=lambda s: s.start)
    return out, offsets


def rule_answer(match: QuestionMatch, candidates: list[Segment], roles: dict[str, str | None] | None = None) -> Segment | None:
    """First reply by someone other than the questioner (a Participant-role line if roles are known)."""
    roles = roles or {}
    if any(r == "Participant" for r in roles.values()):
        for s in candidates:
            if roles.get(s.speaker or "") == "Participant":
                return s
    for s in candidates:
        if s.speaker not in match.speakers:
            return s
    return candidates[0] if candidates else None


def locate_words(answer: str, segs: list[Segment]) -> list[tuple[str, int, int]]:
    """Find `answer` (exact or near-exact words) in the given lines.

    Returns word ranges [(segment id, i0, i1)] covering the best-matching run of
    consecutive words, or [] if nothing matches well enough.
    """
    target = [norm_word(w) for w in answer.split() if norm_word(w)]
    if not target:
        return []
    flat = [(s.id, k, norm_word(w.text)) for s in segs for k, w in enumerate(s.words)]
    if not flat:
        return []
    goal = " ".join(target)
    best, best_score = None, 0.0
    n = len(target)
    for length in {max(1, n - 1), n, n + 1}:
        for a in range(0, len(flat) - length + 1):
            cand = " ".join(x[2] for x in flat[a:a + length])
            sc = fuzz.ratio(goal, cand)
            if sc > best_score:
                best, best_score = (a, a + length - 1), sc
    if best is None or best_score < 80:
        return []
    a, b = best
    out: list[tuple[str, int, int]] = []
    for sid, k, _ in flat[a:b + 1]:
        if out and out[-1][0] == sid and out[-1][2] == k - 1:
            out[-1] = (sid, out[-1][1], k)
        else:
            out.append((sid, k, k))
    return out
