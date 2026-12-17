"""Inter-rater reliability between two coding sources of a project.

Sources ("raters"):
  main         the main coding (flags.json), confirmed answers only
  coder:<name> an independent (blind) coder's set (codings/<name>.json)
  auto         the automatic coding (the latest saved run in auto_codes/)
  review:<f>   a second reviewer who worked in a review copy, with a transcript of their own
               (reviews/<f>/, see project/sharing.py)

Unit = one participant x one question that BOTH sources coded.

* Category agreement: each unit's code is the answer category (the project's
  answer columns, or other) or, if not answered, "no answer" / "not asked".
  Cohen's kappa over all units coded by both.
* Location agreement: units both sources coded as answered. Same location =
  the two answer spans overlap in time (so "One." as a word and the whole line
  "One." agree; the child's answer and the experimenter's echo do not). How
  precisely they agree is the onset difference in seconds.
  Location kappa uses the line (segment) holding each answer's start, or the
  outcome if not answered, as the code.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from ..project.categories import refresh_category
from ..project.metadata import load_metadata
from ..project.models import Answer, Question
from ..project.sharing import reviewed_recording, reviews
from ..project.store import Participant, Project
from ..project.textnorm import norm
from .stats import cohen_kappa, confusion, interpret

OUTCOME_CODE = {"no_answer": "no answer", "not_asked": "not asked"}


def fmt2(x: float | None) -> str:
    """Two decimals, halves rounded up (0.625 -> 0.63), the same everywhere in the app."""
    from decimal import ROUND_HALF_UP, Decimal

    return "–" if x is None else str(Decimal(str(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def source_label(src: str, project: Project | None = None) -> str:
    if src == "main":
        return "Manual coding (main)"
    if src == "auto":
        return "Automatic coding"
    if src.startswith("review:"):
        folder = src.removeprefix("review:")
        name = next((r["reviewer"] for r in reviews(project) if r["folder"] == folder), folder) if project else folder
        return f"Independent review by {name}"
    return f"Manual coding by {src.removeprefix('coder:')} (independent)"


def available_sources(project: Project) -> list[str]:
    out = ["main", "auto"]
    names = sorted({c for p in project.participants() for c in p.codings()})
    return out + [f"review:{r['folder']}" for r in reviews(project)] + [f"coder:{n}" for n in names]


def _load(p: Participant, src: str, questions: dict[str, Question]) -> dict[str, Answer]:
    if src == "main":
        return {k: a for k, a in p.flags().answers.items() if a.status == "human_confirmed"}
    if src.startswith("coder:"):
        return dict(p.flags(src.removeprefix("coder:")).answers)
    if src.startswith("review:"):
        q = reviewed_recording(p.project, src.removeprefix("review:"), p.id)
        out = {}
        for k, a in (q.flags().answers if q else {}).items():
            if a.status == "human_confirmed":
                refresh_category(a, questions.get(k))  # with this project's expected answers
                out[k] = a
        return out
    if src == "auto":
        runs = sorted((p.dir / "auto_codes").glob("*.json"))
        if not runs:
            return {}
        rec = json.loads(runs[-1].read_text(encoding="utf-8"))
        out = {}
        for k, v in rec.get("answers", {}).items():
            a = Answer.model_validate(v)
            a.category_source = None  # recompute with the current expected answers
            refresh_category(a, questions.get(k))
            out[k] = a
        return out
    raise ValueError(f"Unknown source {src!r}")


def _cat(a: Answer) -> str | None:
    if a.outcome != "answered":
        return OUTCOME_CODE[a.outcome]
    return a.category  # None = not categorised


def _iou(a: Answer, b: Answer) -> float | None:
    if None in (a.start, a.end, b.start, b.end):
        return None
    inter = max(0.0, min(a.end, b.end) - max(a.start, b.start))
    union = max(a.end, b.end) - min(a.start, b.start)
    if union <= 0:
        return 1.0 if a.start == b.start else 0.0
    return inter / union


def _loc_code(a: Answer) -> str:
    """The line holding the answer's start (words or whole lines alike)."""
    if a.outcome != "answered":
        return OUTCOME_CODE[a.outcome]
    if a.words:
        return a.words[0].seg
    return a.segment_ids[0] if a.segment_ids else "?"


def _same_place(a: Answer, b: Answer) -> bool | None:
    if None in (a.start, a.end, b.start, b.end):
        return None
    return min(a.end, b.end) > max(a.start, b.start) or _loc_code(a) == _loc_code(b)


def _to_main_line(a: Answer, p: Participant) -> Answer:
    """For an answer coded in a transcript of the reviewer's own (other lines, other numbers):
    the same answer, located on the line of this project's transcript it falls on."""
    if a.outcome != "answered" or a.start is None or a.end is None:
        return a
    def far(s):  # seconds between the line and the answer (negative = they overlap)
        return max(s.start - a.end, a.start - s.end)
    line = min(p.transcript().segments, key=far, default=None)
    return a.model_copy(update={"segment_ids": [line.id] if line and far(line) < 0 else ["(no line here)"], "words": []})


def _words(p: Participant) -> list[str]:
    return norm(" ".join(s.text for s in sorted(p.transcript().segments, key=lambda s: s.start))).split()


def transcript_agreement(project: Project, src_a: str, src_b: str) -> dict | None:
    """How far two reviewers' transcripts agree, word by word, and how much each corrected the
    automatic one. Only recordings both have started to review; None if neither source is a
    review copy that started from the automatic transcript."""
    from rapidfuzz.distance import Levenshtein

    info = {r["folder"]: r for r in reviews(project)}
    srcs = [src_a, src_b]
    if not any(s.startswith("review:") for s in srcs) or any(s == "auto" for s in srcs):
        return None
    if any(info.get(s.removeprefix("review:"), {}).get("transcript") == "corrected" for s in srcs if s.startswith("review:")):
        return None  # started from the other person's corrections: agreement would mean nothing
    total = {"recordings": 0, "words": 0, "differ": 0, "a_corrected": 0, "b_corrected": 0, "auto_words": 0}
    for p in project.participants():
        two = [reviewed_recording(project, s.removeprefix("review:"), p.id) if s.startswith("review:") else p for s in srcs]
        if any(q is None or not q.transcript_path.exists() or q.transcript().review_status == "not_started" for q in two):
            continue
        wa, wb = _words(two[0]), _words(two[1])
        if not wa and not wb:
            continue
        total["recordings"] += 1
        total["words"] += max(len(wa), len(wb))
        total["differ"] += Levenshtein.distance(wa, wb)
        if p.raw_path.exists():
            raw = norm(" ".join(s["text"] for s in json.loads(p.raw_path.read_text(encoding="utf-8"))["segments"])).split()
            total["auto_words"] += len(raw)
            total["a_corrected"] += Levenshtein.distance(raw, wa)
            total["b_corrected"] += Levenshtein.distance(raw, wb)
    if not total["recordings"]:
        return {**total, "agree_pct": None, "a_corrected_pct": None, "b_corrected_pct": None}
    pct = lambda x, n: round(100 * x / n, 1) if n else None  # noqa: E731
    return {**total, "agree_pct": pct(max(0, total["words"] - total["differ"]), total["words"]),
            "a_corrected_pct": pct(total["a_corrected"], total["auto_words"]),
            "b_corrected_pct": pct(total["b_corrected"], total["auto_words"])}


@dataclass
class Unit:
    participant: str
    question_number: int
    question_id: str
    a: Answer
    b: Answer


def compare(project: Project, src_a: str, src_b: str) -> dict:
    qs = project.settings.questions
    qmap = {q.id: q for q in qs}
    meta = load_metadata(project)
    id_col = project.settings.metadata.id_column
    units: list[Unit] = []
    only_a = only_b = 0
    for p in project.participants():
        if not p.transcript_path.exists():
            continue
        A, B = _load(p, src_a, qmap), _load(p, src_b, qmap)
        if src_a.startswith("review:"):
            A = {k: _to_main_line(a, p) for k, a in A.items()}
        if src_b.startswith("review:"):
            B = {k: _to_main_line(b, p) for k, b in B.items()}
        pid = p.info().participant_id or (meta.get(p.id, {}).get(id_col) if id_col else None) or p.id
        for i, q in enumerate(qs, start=1):
            a, b = A.get(q.id), B.get(q.id)
            if a and b:
                units.append(Unit(pid, i, q.id, a, b))
            elif a:
                only_a += 1
            elif b:
                only_b += 1

    # --- category
    cat_units = [u for u in units if _cat(u.a) is not None and _cat(u.b) is not None]
    ca, cb = [_cat(u.a) for u in cat_units], [_cat(u.b) for u in cat_units]
    cat = cohen_kappa(ca, cb)
    cat["interpretation"] = interpret(cat["kappa"])
    cat["confusion"] = confusion(ca, cb)
    cat["uncategorised"] = len(units) - len(cat_units)

    # --- location
    both_answered = [u for u in units if u.a.outcome == "answered" and u.b.outcome == "answered"]
    same = [u for u in both_answered if _same_place(u.a, u.b)]
    diffs = [u.a.start - u.b.start for u in both_answered if u.a.start is not None and u.b.start is not None]
    absd = sorted(abs(d) for d in diffs)
    loc = cohen_kappa([_loc_code(u.a) for u in units], [_loc_code(u.b) for u in units])
    loc["interpretation"] = interpret(loc["kappa"])
    loc.update({
        "both_answered": len(both_answered),
        "same_location": len(same),
        "pct_same_location": round(100 * len(same) / len(both_answered), 1) if both_answered else None,
        "onset_diff_mean_abs_s": round(sum(absd) / len(absd), 3) if absd else None,
        "onset_diff_median_abs_s": round(absd[len(absd) // 2], 3) if absd else None,
        "onset_diff_max_abs_s": round(absd[-1], 3) if absd else None,
    })

    # --- per question (category)
    per_q = []
    for i, q in enumerate(qs, start=1):
        us = [u for u in cat_units if u.question_id == q.id]
        k = cohen_kappa([_cat(u.a) for u in us], [_cat(u.b) for u in us])
        per_q.append({"number": i, "question": q.text, "n": k["n"],
                      "pct_agree": round(100 * k["po"], 1) if k["po"] is not None else None, "kappa": k["kappa"]})

    rows = []
    for u in units:
        iou = _iou(u.a, u.b) if u.a.outcome == u.b.outcome == "answered" else None
        rows.append({
            "participant": u.participant, "question_number": u.question_number, "question_id": u.question_id,
            "a_outcome": u.a.outcome, "b_outcome": u.b.outcome,
            "a_answer": u.a.text if u.a.outcome == "answered" else "",
            "b_answer": u.b.text if u.b.outcome == "answered" else "",
            "a_category": _cat(u.a) or "", "b_category": _cat(u.b) or "",
            "same_category": (_cat(u.a) == _cat(u.b)) if _cat(u.a) and _cat(u.b) else "",
            "a_start_s": u.a.start, "b_start_s": u.b.start,
            "onset_diff_s": round(u.a.start - u.b.start, 3) if iou is not None and u.a.start is not None and u.b.start is not None else "",
            "overlap_iou": round(iou, 3) if iou is not None else "",
            "same_location": (bool(_same_place(u.a, u.b)) if iou is not None else (u.a.outcome == u.b.outcome)),
        })
    for k in (cat, loc):
        k["kappa_2dp"] = fmt2(k["kappa"])
    return {"a": src_a, "b": src_b, "a_label": source_label(src_a, project), "b_label": source_label(src_b, project),
            "transcripts": transcript_agreement(project, src_a, src_b),
            "units": len(units), "only_a": only_a, "only_b": only_b,
            "category": cat, "location": loc, "per_question": per_q, "rows": rows,
            "category_labels": [project.settings.scoring.label(c) for c in project.settings.scoring.ids()]}


def save_report(project: Project, r: dict):
    """Write the report to <project>/exports/reliability_<timestamp>/ (CSV per unit + summary)."""
    import csv
    from datetime import datetime

    folder = project.root / "exports" / f"reliability_{datetime.now():%Y-%m-%d_%H%M%S}"
    folder.mkdir(parents=True)
    with open(folder / "pairs.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(r["rows"][0].keys()) if r["rows"] else ["participant"])
        w.writeheader()
        w.writerows(r["rows"])
    c, l = r["category"], r["location"]
    lines = [f"Reliability: {r['a_label']}  vs  {r['b_label']}", "",
             methods_text(r), "",
             f"Pairs coded by both: {r['units']}   (only in A: {r['only_a']}, only in B: {r['only_b']})", "",
             "CATEGORY", f"  n = {c['n']}, agreement = {c['po']}, chance = {c['pe']}, kappa = {fmt2(c['kappa'])} ({c['interpretation']})",
             f"  not categorised (left out): {c['uncategorised']}", "  confusion (rows = A, columns = B):"]
    labels = c["confusion"]["labels"]
    lines.append("    " + " | ".join(f"{x:>11}" for x in [""] + labels))
    for x in labels:
        lines.append("    " + " | ".join([f"{x:>11}"] + [f"{c['confusion']['matrix'][x][y]:>11}" for y in labels]))
    lines += ["", "LOCATION", f"  both answered: {l['both_answered']}, same place: {l['same_location']} ({l['pct_same_location']}%)",
              f"  onset difference |A-B|: mean {l['onset_diff_mean_abs_s']} s, median {l['onset_diff_median_abs_s']} s, max {l['onset_diff_max_abs_s']} s",
              f"  kappa (line holding the answer) = {fmt2(l['kappa'])} ({l['interpretation']})", "", "PER QUESTION (category)"]
    lines += [f"  Q{q['number']}: n={q['n']} agreement={q['pct_agree']}% kappa={fmt2(q['kappa'])}  {q['question'][:70]}"
              for q in r["per_question"]]
    if r.get("transcripts"):
        t = r["transcripts"]
        lines += ["", "TRANSCRIPTS (word by word)", f"  recordings both reviewed: {t['recordings']}, words: {t['words']}, "
                  f"same words: {t['agree_pct']}%", f"  words of the automatic transcript changed: A {t['a_corrected_pct']}%, "
                  f"B {t['b_corrected_pct']}%"]
    lines += ["", "Kappa labels: Landis & Koch (1977). Same place = the two answers overlap in time "
              "(or start in the same transcript line)."]
    (folder / "summary.txt").write_text("\n".join(lines) + "\n", encoding="utf-8-sig")
    return folder


def methods_text(r: dict) -> str:
    c, l = r["category"], r["location"]
    t = r.get("transcripts")
    about_text = (f"The two reviewers corrected the automatic transcripts of {t['recordings']} "
                  f"recording{'s' if t['recordings'] != 1 else ''} independently; {t['agree_pct']:.1f}% of the words "
                  f"({t['words']} words) were the same in both corrected transcripts.") if t and t["recordings"] else ""
    if not r["units"]:
        return " ".join(["No participant x question pairs were coded by both sources.", about_text]).strip()
    parts = [f"Agreement between {r['a_label']} and {r['b_label']} was assessed on {r['units']} "
             f"participant x question pairs coded by both."]
    if c["kappa"] is not None:
        names = " / ".join([*(x.lower() for x in r.get("category_labels") or ["correct", "intuitive", "other"]),
                            "no answer", "not asked"])
        parts.append(f"Agreement on the answer category ({names}) "
                     f"was {100 * c['po']:.1f}% (Cohen's kappa = {fmt2(c['kappa'])}, {c['interpretation']}; "
                     f"n = {c['n']}).")
    if l["both_answered"]:
        parts.append(f"For the {l['both_answered']} pairs answered in both codings, both marked the same answer "
                     f"(overlapping in time) in {l['pct_same_location']:.1f}%; answer onsets differed by "
                     f"{l['onset_diff_mean_abs_s']:.2f} s on average (median {l['onset_diff_median_abs_s']:.2f} s).")
    if l["kappa"] is not None:
        parts.append(f"Cohen's kappa for answer location (the transcript line holding the answer) was "
                     f"{fmt2(l['kappa'])} ({l['interpretation']}).")
    if about_text:
        parts.append(about_text)
    return " ".join(parts)
