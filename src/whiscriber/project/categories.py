"""Suggest an answer's category from the question's expected answers.

The project defines its categories (by default "correct" and "intuitive"; any
others the researcher adds, e.g. "half correct"). Each question lists expected
answers per category. Each expected answer is a short wording ("same weight",
"the same", "3"). It matches when all its words occur in the answer (digits and
number words are treated alike, small spelling slips are tolerated). The
suggestion is:

* that category - the wordings of exactly one category match,
* other         - no category matches,
* None          - several categories match ("rocks or feathers"), or the question
                  has no expected answers: left to the coder.
"""

from __future__ import annotations

from rapidfuzz import fuzz

from .models import Answer, Question
from .textnorm import norm


def _matches(expected: str, answer_tokens: list[str]) -> bool:
    want = norm(expected).split()
    if not want:
        return False
    for w in want:
        if not any(t == w or (len(w) >= 5 and fuzz.ratio(t, w) >= 85) for t in answer_tokens):
            return False
    return True


def suggest_category(answer_text: str, q: Question) -> str | None:
    expected = {cat: words for cat, words in q.expected.items() if words}
    if not expected:
        return None
    tokens = norm(answer_text).split()
    if not tokens:
        return None
    hits = [cat for cat, words in expected.items() if any(_matches(e, tokens) for e in words)]
    if len(hits) > 1:
        return None
    return hits[0] if hits else "other"


def score(a: Answer | None, scoring) -> float | None:
    """Points for one coded answer under the project's scoring (None = no score)."""
    if a is None:
        return None
    if a.outcome == "no_answer":
        return scoring.no_answer
    if a.outcome == "not_asked":
        return scoring.not_asked
    return scoring.points(a.category) if a.category else None


def slug(label: str) -> str:
    """"Half correct" -> "half_correct" (category names in exported tables)."""
    import re

    return re.sub(r"[^0-9a-z]+", "_", label.lower()).strip("_") or "category"


def recategorize(project) -> int:
    """After the expected answers changed: update every rule-based category in every
    recording's main coding and independent coding sets. Returns how many changed."""
    from .store import write_json_atomic

    qmap = {q.id: q for q in project.settings.questions}
    valid = set(project.settings.scoring.ids())
    changed = 0
    for p in project.participants():
        for coding in [None, *p.codings()]:
            path = p.coding_path(coding)
            if not path.exists():
                continue
            f = p.flags(coding)
            n = 0
            for qid, a in f.answers.items():
                before = (a.category, a.category_source)
                if a.category and a.category not in valid:  # its column was removed
                    a.category_source = None
                refresh_category(a, qmap.get(qid))
                n += (a.category, a.category_source) != before
            if n:
                write_json_atomic(path, f)
                changed += n
    return changed


def refresh_category(a: Answer, q: Question | None) -> None:
    """Update a rule-based category after the answer changed (never a coder's choice)."""
    if a.category_source == "human":
        return
    if a.outcome != "answered" or q is None:
        a.category, a.category_source = None, None
        return
    a.category = suggest_category(a.text, q)
    a.category_source = "rule" if a.category else None
