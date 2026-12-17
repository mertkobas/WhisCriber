"""Import the standardized question protocol from a text or CSV file.

Text file: one question per line. Optional wording variants after " | ":
    If you're running a race and you pass the person in second place, what place are you in? | what place are you in now
Leading numbering such as "1.", "1)" or "Q1:" is removed.

CSV file: columns "text" (required), optional "id" and any number of
columns starting with "variant"; optional "correct" / "intuitive" columns hold
expected answers for those categories.

The questions table in the app works with rows: {"id", "label", "text",
"variants", "expected": {category id: [wordings]}}.
"""

from __future__ import annotations

import re
from pathlib import Path

from .metadata import read_csv_rows
from .models import AnswerCategory, Question, default_categories
from .store import ProjectError

_NUMBERING = re.compile(r"^\s*(?:Q\s*)?\d+\s*[.):]\s*", re.IGNORECASE)


def parse_questions(path: Path) -> list[Question]:
    path = Path(path)
    if path.suffix.lower() == ".csv":
        columns, rows = read_csv_rows(path)
        lower = {c.lower(): c for c in columns}
        if "text" not in lower:
            raise ProjectError(f"Question CSV needs a 'text' column. Columns are: {', '.join(columns)}")
        variant_cols = [c for c in columns if c.lower().startswith("variant")]
        split = split_cell
        items, expected = [], []
        for r in rows:
            text = r[lower["text"]]
            if not text:
                continue
            qid = r.get(lower.get("id", ""), "") or None
            items.append((qid, text, [r[c] for c in variant_cols if r[c]]))
            expected.append({k: split(r.get(lower.get(k, ""), "")) for k in ("correct", "intuitive")})
        qs = _build(items, str(path))
        return [q.model_copy(update={"expected": {k: v for k, v in e.items() if v}}) for q, e in zip(qs, expected)]
    else:
        return parse_questions_text(path.read_text(encoding="utf-8-sig"), source=str(path))


def parse_questions_text(text: str, source: str = "the question list") -> list[Question]:
    """One question per line; variants after ' | '; '#' lines are comments."""
    items = []
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|")]
        items.append((None, _NUMBERING.sub("", parts[0]).strip(), [p for p in parts[1:] if p]))
    return _build(items, source)


def split_cell(value, commas: bool = True) -> list[str]:
    """One table cell -> list of alternatives. Answers: separated by ; , or new lines.
    Question wordings: ; or new lines only (questions contain commas)."""
    if isinstance(value, list):
        items = value
    else:
        pattern = r"[;\n,]" if commas else r"[;\n]"
        items = re.split(pattern, str(value or ""))
    return [x.strip() for x in items if str(x).strip()]


def protocol_from_rows(rows: list[dict], old: list[Question], categories: list[AnswerCategory] | None = None
                       ) -> list[Question]:
    """Rows from the questions table -> questions. A row keeps its id (so coded answers stay
    attached when questions are reworded, reordered or inserted); new rows get new ids.
    Expected answers are kept for the given categories only."""
    cat_ids = [c.id for c in (categories if categories is not None else default_categories())]
    nums = [int(q.id[1:]) for q in old if q.id[1:].isdigit()]
    nxt = max(nums, default=0) + 1
    seen, out = set(), []
    for r in rows:
        text = " ".join(str(r.get("text") or "").split())
        if not text:
            continue
        qid = str(r.get("id") or "").strip()
        if not qid or qid in seen:
            while f"Q{nxt}" in seen or any(q.id == f"Q{nxt}" for q in old):
                nxt += 1
            qid = f"Q{nxt}"
            nxt += 1
        seen.add(qid)
        exp = r.get("expected") or {k: r[k] for k in cat_ids if k in r}  # {"correct": ...} rows also work
        expected = {k: split_cell(exp.get(k)) for k in cat_ids}
        out.append(Question(id=qid, text=_NUMBERING.sub("", text).strip(), label=" ".join(str(r.get("label") or "").split()),
                            variants=split_cell(r.get("variants"), commas=False),
                            expected={k: v for k, v in expected.items() if v}))
    if not out:
        raise ProjectError("The table has no questions.")
    return out


# Other words that name the default categories in column headers (e.g. a German table).
CATEGORY_ALIASES = {"correct": ["richtig"], "intuitive": ["intuitiv"]}


def rows_from_file(path: Path, categories: list[AnswerCategory] | None = None) -> list[dict]:
    """Read a question table (.xlsx, .csv, .txt) into rows for the questions table.

    Spreadsheets: a header row is recognised by words like "question", "wording"/"variant",
    "name", and the names of the project's answer categories ("Correct answer",
    "Intuitive incorrect answer"); other columns are ignored. Without a header, the columns
    are taken as the question, then one column per category in order.
    """
    path = Path(path)
    cats = categories if categories is not None else default_categories()
    if path.suffix.lower() in (".xlsx", ".xlsm"):
        from openpyxl import load_workbook

        ws = load_workbook(path, read_only=True, data_only=True).active
        grid = [["" if c is None else str(c) for c in row] for row in ws.iter_rows(values_only=True)]
    elif path.suffix.lower() == ".csv":
        columns, data = read_csv_rows(path)
        grid = [columns] + [[r.get(c, "") for c in columns] for r in data]
    else:
        return [{"text": q.text, "label": "", "variants": q.variants, "expected": {}}
                for q in parse_questions_text(path.read_text(encoding="utf-8-sig"), str(path))]
    grid = [r for r in grid if any(str(c).strip() for c in r)]
    if not grid:
        raise ProjectError(f"{path.name} is empty")
    head = [str(c).strip().lower() for c in grid[0]]

    used: set[int] = set()

    def col(*words, prefer="answer"):
        # whole words only: "correct" must not match "Intuitive incorrect answer"
        pats = [re.compile(rf"\b{re.escape(w.lower())}\b") for w in words if w.strip()]
        hits = [i for i, h in enumerate(head) if i not in used and any(p.search(h) for p in pats)]
        best = [i for i in hits if prefer in head[i]]
        i = (best or hits or [None])[0]
        if i is not None:
            used.add(i)
        return i

    q_i = col("question", "text", "frage", prefer="question")
    v_i = col("wording", "wordings", "variant", "variants", "alternative", prefer="wording")
    l_i = col("name", "label", "short name", prefer="name")
    cat_i = {c.id: col(c.label, *CATEGORY_ALIASES.get(c.id, [])) for c in cats}
    has_header = q_i is not None or any(i is not None for i in cat_i.values())
    if not has_header:
        q_i, v_i, l_i = 0, None, None
        cat_i = {c.id: k + 1 if k + 1 < len(head) else None for k, c in enumerate(cats)}
    rows = []
    for r in grid[1:] if has_header else grid:
        get = lambda i: (r[i] if i is not None and i < len(r) else "")  # noqa: E731
        if str(get(q_i)).strip():
            rows.append({"text": get(q_i), "label": str(get(l_i)).strip(),
                         "expected": {k: split_cell(get(i)) for k, i in cat_i.items()},
                         "variants": split_cell(get(v_i), commas=False)})
    return rows


def match_row_ids(rows: list[dict], old: list[Question]) -> list[dict]:
    """Imported rows -> the same rows with the id of the existing question they match (by wording),
    so answers already coded stay attached after an import. Unmatched rows get no id (new question)."""
    temp = [Question(id=f"new{i}", text=str(r.get("text") or "")) for i, r in enumerate(rows)]
    matched = keep_ids(old, temp)
    old_ids = {q.id for q in old}
    return [{**r, "id": q.id if q.id in old_ids else None} for r, q in zip(rows, matched)]


def keep_ids(old: list[Question], new: list[Question], min_similarity: float = 0.6) -> list[Question]:
    """Give edited questions the ids they had before, so coded answers stay attached.

    A new question keeps the id of the most similar old question (fixing a typo
    or rewording keeps it); genuinely new questions get fresh ids (Q10, Q11...).
    The order of the new list is kept - it defines the column numbers/keys.
    """
    import difflib

    if not old:
        return new
    norm = lambda s: " ".join(s.lower().split())  # noqa: E731
    new = list(new)
    free = {q.id: norm(q.text) for q in old}
    ids: list[str | None] = []
    for q in new:
        best, score = None, min_similarity
        for oid, otext in free.items():
            r = difflib.SequenceMatcher(None, norm(q.text), otext).ratio()
            if r > score:
                best, score = oid, r
        ids.append(best)
        if best:
            free.pop(best)
    nums = [int(q.id[1:]) for q in old if q.id[1:].isdigit()]
    nxt = max(nums, default=0) + 1
    old_by_id = {q.id: q for q in old}
    out = []
    for q, qid in zip(new, ids):
        upd: dict = {}
        if qid is None:
            qid = f"Q{nxt}"
            nxt += 1
        elif not q.expected:  # the text editor has no expected answers: keep them
            upd = {"expected": old_by_id[qid].expected, "label": old_by_id[qid].label}
        out.append(q.model_copy(update={"id": qid, **upd}))
    return out


def questions_to_text(questions: list[Question]) -> str:
    return "\n".join(" | ".join([q.text, *q.variants]) for q in questions)


def _build(items, source) -> list[Question]:
    questions, used = [], set()
    for i, (qid, text, variants) in enumerate(items, start=1):
        qid = qid or f"Q{i}"
        if qid in used:
            raise ProjectError(f"Duplicate question id {qid!r}")
        used.add(qid)
        questions.append(Question(id=qid, text=text, variants=variants))
    if not questions:
        raise ProjectError(f"No questions found in {source}")
    return questions


def whisper_prompt(questions: list[Question], mode: str, max_chars: int = 800) -> tuple[str | None, str | None]:
    """Return (initial_prompt, hotwords) for Whisper.

    Whisper only reads the last ~224 tokens of a prompt (~800 characters of
    English), so long protocols are cut at a question boundary.
    """
    if mode == "off" or not questions:
        return None, None
    if mode == "initial_prompt":
        out = ""
        for q in questions:
            nxt = (out + " " + q.text).strip()
            if len(nxt) > max_chars:
                break
            out = nxt
        return out or None, None
    # hotwords: distinctive words (capitalised names, long words), de-duplicated
    words: list[str] = []
    for q in questions:
        for w in re.findall(r"[A-Za-zÀ-ÿ']+", q.text):
            if (w[0].isupper() or len(w) >= 7) and w.lower() not in (x.lower() for x in words):
                words.append(w)
    return None, " ".join(words)[:max_chars] or None
