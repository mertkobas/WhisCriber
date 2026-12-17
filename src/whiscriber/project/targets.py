"""Target words: every occurrence of the words or phrases a researcher is interested in.

The list is typed one target per line, other spellings after " | ":
    because | cause | 'cause
    I don't know
    walk*            (* = any ending: walk, walks, walked, walking)

Occurrences ("hits") are never stored. They are searched in the transcript as it is now,
so correcting a word in the review window adds or removes its hit, and the times are the
word times the reviewer sees. Upper/lower case and punctuation do not matter; a phrase
may run on from one transcript line into the next.
"""

from __future__ import annotations

import re

from .models import Segment, TargetWord
from .textnorm import norm_word


def parse_targets_text(text: str, old: list[TargetWord] | None = None) -> list[TargetWord]:
    """One target per line; variants after ' | '; '#' lines are comments. A target that was
    already in the project keeps its id (by wording), new ones get new ids."""
    old = old or []
    by_text = {_key(t.text): t.id for t in old}
    nums = [int(t.id[1:]) for t in old if t.id[1:].isdigit()]
    nxt = max(nums, default=0) + 1
    out, seen_ids, seen_text = [], set(), set()
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        parts = [" ".join(p.split()) for p in line.split("|")]
        parts = [p for p in parts if _pattern(p)]
        if not parts or _key(parts[0]) in seen_text:
            continue
        seen_text.add(_key(parts[0]))
        tid = by_text.get(_key(parts[0]))
        if not tid or tid in seen_ids:
            tid = f"T{nxt}"
            nxt += 1
        seen_ids.add(tid)
        cat = next((t.category for t in old if t.id == tid), "")  # the text list has no categories: keep them
        out.append(TargetWord(id=tid, text=parts[0], variants=parts[1:], category=cat))
    return out


def split_words(cell) -> list[str]:
    """One cell of the table -> its words: separated by commas, semicolons or new lines."""
    items = cell if isinstance(cell, list) else re.split(r"[,;\n]", str(cell or ""))
    return [" ".join(str(x).split()) for x in items if str(x).strip()]


def targets_from_rows(rows: list[dict], old: list[TargetWord] | None = None) -> list[TargetWord]:
    """Rows of the target-word table -> targets. A row is a category and its words:
    {"category": "Mental state", "words": "think, know, believe*, because | cause"}.
    A word keeps its id when its category is renamed or it moves to another category."""
    old = old or []
    exact = {(t.category.lower(), _key(t.text)): t.id for t in old}
    by_key: dict[str, list[str]] = {}
    for t in old:
        by_key.setdefault(_key(t.text), []).append(t.id)
    nums = [int(t.id[1:]) for t in old if t.id[1:].isdigit()]
    nxt = max(nums, default=0) + 1
    parsed = []
    for r in rows:
        cat = " ".join(str(r.get("category") or "").split())
        for item in split_words(r.get("words")):
            parts = [p for p in (" ".join(x.split()) for x in item.split("|")) if _pattern(p)]
            if parts and (cat.lower(), _key(parts[0])) not in {(c.lower(), _key(p[0])) for c, p in parsed}:
                parsed.append((cat, parts))
    out, used = [], set()
    for cat, parts in parsed:  # first the words that stayed where they were ...
        tid = exact.get((cat.lower(), _key(parts[0])))
        if tid and tid not in used:
            used.add(tid)
        else:
            tid = None
        out.append([tid, cat, parts])
    for row in out:  # ... then the ones that moved to another (or a renamed) category, then new ones
        if row[0] is None:
            row[0] = next((i for i in by_key.get(_key(row[2][0]), []) if i not in used), None)
            if row[0] is None:
                while f"T{nxt}" in used or any(t.id == f"T{nxt}" for t in old):
                    nxt += 1
                row[0] = f"T{nxt}"
            used.add(row[0])
    return [TargetWord(id=tid, text=parts[0], variants=parts[1:], category=cat) for tid, cat, parts in out]


def targets_to_rows(targets: list[TargetWord]) -> list[dict]:
    """Targets -> table rows, one per category (in the order the categories first appear)."""
    rows: dict[str, dict] = {}
    for t in targets:
        row = rows.setdefault(t.category.lower(), {"category": t.category, "words": [], "ids": []})
        row["words"].append(" | ".join([t.text, *t.variants]))
        row["ids"].append(t.id)
    return [{**r, "words": ", ".join(r["words"])} for r in rows.values()]


def targets_to_text(targets: list[TargetWord]) -> str:
    return "\n".join(" | ".join([t.text, *t.variants]) for t in targets)


def _key(text: str) -> str:
    return " ".join(tok for tok, _ in _pattern(text)) + ("*" if any(p for _, p in _pattern(text)) else "")


def _pattern(text: str) -> list[tuple[str, bool]]:
    """"Walk* away" -> [("walk", True), ("away", False)]: normalised words, True = any ending."""
    out = []
    for raw in text.split():
        tok = norm_word(raw.replace("*", ""))
        if tok:
            out.append((tok, raw.rstrip(".,;:!?").endswith("*")))
    return out


def find_hits(segments: list[Segment], targets: list[TargetWord]) -> list[dict]:
    """All occurrences, in time order:
    {target_id, target, matched, start, end, seg (line of the first word), refs: [{seg, i0, i1}],
     speaker, timing: "word" | "estimated" (text was edited) | "line" (word has no own time)}."""
    if not targets:
        return []
    # the transcript as one stream of words: (segment, word index or None, text, normalised)
    stream = []
    for s in segments:
        if s.words:
            stream += [(s, k, w.text, norm_word(w.text)) for k, w in enumerate(s.words)]
        else:  # a line without word times: its words share the line's times
            stream += [(s, None, x, norm_word(x)) for x in s.text.split()]
    stream = [x for x in stream if x[3]]
    hits = []
    for t in targets:
        patterns = [p for p in (_pattern(v) for v in [t.text, *t.variants]) if p]
        taken: set[int] = set()  # a word counts once per target, for its longest wording
        for pat in sorted(patterns, key=len, reverse=True):
            n = len(pat)
            for i in range(len(stream) - n + 1):
                if any(j in taken for j in range(i, i + n)):
                    continue
                if all(stream[i + j][3].startswith(tok) if prefix else stream[i + j][3] == tok
                       for j, (tok, prefix) in enumerate(pat)):
                    taken.update(range(i, i + n))
                    hits.append(_hit(t, stream[i:i + n]))
    hits.sort(key=lambda h: (h["start"], h["end"], h["target_id"]))
    return hits


def _hit(t: TargetWord, items: list[tuple]) -> dict:
    timing = "word"
    starts, ends, refs = [], [], []
    for s, k, _text, _n in items:
        w = s.words[k] if k is not None else None
        if w is None or w.start is None or w.end is None:
            timing = "line"
            starts.append(s.start)
            ends.append(s.end)
        else:
            if w.score is None and timing == "word":
                timing = "estimated"
            starts.append(w.start)
            ends.append(w.end)
        if k is not None:
            if refs and refs[-1]["seg"] == s.id and refs[-1]["i1"] == k - 1:
                refs[-1]["i1"] = k
            else:
                refs.append({"seg": s.id, "i0": k, "i1": k})
    first_seg, first_k = items[0][0], items[0][1]
    speaker = (first_seg.words[first_k].speaker if first_k is not None else None) or first_seg.speaker
    return {"target_id": t.id, "target": t.text, "category": t.category, "matched": " ".join(x[2] for x in items),
            "start": round(min(starts), 3), "end": round(max(ends), 3), "seg": first_seg.id,
            "refs": refs, "speaker": speaker, "timing": timing}
