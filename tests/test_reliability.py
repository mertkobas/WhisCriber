"""Reliability: answer categories, Cohen's kappa, blind coding sets, comparison report."""

import json
from pathlib import Path

import pytest

from whiscriber.project.categories import suggest_category
from whiscriber.project.editing import TranscriptEditor
from whiscriber.project.models import Question
from whiscriber.project.questions import keep_ids, parse_questions, parse_questions_text
from whiscriber.reliability import compare, methods_text, save_report
from whiscriber.reliability.stats import cohen_kappa, interpret

from .test_editing import part  # noqa: F401  (fixture)

EXAMPLES = Path(__file__).parents[1] / "examples" / "questions_ie.csv"


def test_kappa_textbook():
    # Classic 2x2 example: 50 units, a=20 yes/yes, d=15 no/no, b=5, c=10 -> po=.70, pe=.50, kappa=.40
    a = ["y"] * 20 + ["y"] * 5 + ["n"] * 10 + ["n"] * 15
    b = ["y"] * 20 + ["n"] * 5 + ["y"] * 10 + ["n"] * 15
    k = cohen_kappa(a, b)
    assert (k["po"], k["pe"], k["kappa"]) == (0.7, 0.5, 0.4)
    assert interpret(0.4) == "fair" and interpret(0.85) == "almost perfect" and interpret(None) == "not defined"
    assert cohen_kappa(["x", "x"], ["x", "x"])["kappa"] is None  # undefined: one code only
    assert cohen_kappa([], [])["n"] == 0


def test_word_answer_and_line_answer_are_the_same_place():
    from whiscriber.project.models import Answer, WordRef
    from whiscriber.reliability.compare import _loc_code, _same_place, fmt2

    word = Answer(words=[WordRef(seg="s1", i0=0, i1=0)], segment_ids=["s1"], start=384.32, end=384.6)
    line = Answer(segment_ids=["s1"], start=384.05, end=385.2)
    echo = Answer(segment_ids=["s2"], start=385.3, end=385.6)
    assert _same_place(word, line) and _loc_code(word) == _loc_code(line) == "s1"
    assert not _same_place(word, echo)
    assert fmt2(0.625) == "0.63" and fmt2(None) == "–" and fmt2(0.4) == "0.40"


def test_categories_from_ie_protocol():
    qs = {q.id: q for q in parse_questions(EXAMPLES)}
    cases = [("Q1", "First place.", "intuitive"), ("Q1", "second", "correct"), ("Q2", "Emily.", "correct"),
             ("Q2", "Tuesday.", "intuitive"), ("Q3", "Two.", "intuitive"), ("Q3", "3", "correct"),
             ("Q4", "One.", "intuitive"), ("Q5", "I'm going with water.", "correct"), ("Q5", "Milk.", "intuitive"),
             ("Q6", "Oh, they're the same.", "correct"), ("Q6", "A pound of rocks.", "intuitive"),
             ("Q6", "Pound of feathers.", "other"), ("Q7", "It's a caterpilar.", "correct"),  # spelling slip
             ("Q7", "A butterfly.", "intuitive"), ("Q8", "Santa Claus.", "intuitive"), ("Q8", "The elves", "correct"),
             ("Q9", "Mo.", "intuitive"), ("Q9", "Anna.", "correct"), ("Q9", "Jimmy.", "other")]
    for qid, text, want in cases:
        assert suggest_category(text, qs[qid]) == want, (qid, text)
    assert suggest_category("rocks or feathers, the same", qs["Q6"]) is None  # both match: coder decides
    assert suggest_category("Milk.", Question(id="Q", text="?")) is None  # no expected answers


def test_keep_ids_keeps_expected_answers():
    old = parse_questions(EXAMPLES)
    edited = parse_questions_text("\n".join(q.text for q in old).replace("What do cows drink?", "What do cows drink??"))
    new = keep_ids(old, edited)
    assert new[4].id == "Q5" and new[4].expected == {"correct": ["water"], "intuitive": ["milk"]}


def _setup(part):  # noqa: F811
    proj = part.project
    proj.settings.questions = [Question(id="Q1", text="What do cows drink?", correct=["water"], intuitive=["milk"]),
                               Question(id="Q2", text="Who is it?")]
    proj.save()
    return proj


def test_category_follows_answer_and_coder_override(part):  # noqa: F811
    _setup(part)
    TranscriptEditor(part, "MK").code_answer("s0002", "Q1")  # "Milk."
    a = part.flags().answers["Q1"]
    assert (a.category, a.category_source) == ("intuitive", "rule")
    TranscriptEditor(part, "MK").edit_text("s0002", "Water.")
    assert part.flags().answers["Q1"].category == "correct"  # rule follows the edit
    TranscriptEditor(part, "MK").set_category("Q1", "other")
    TranscriptEditor(part, "MK").edit_text("s0002", "Milk.")
    a = part.flags().answers["Q1"]
    assert (a.category, a.category_source) == ("other", "human")  # a coder's choice is kept
    TranscriptEditor(part, "MK").set_category("Q1", "")
    assert part.flags().answers["Q1"].category == "intuitive"
    with pytest.raises(Exception):
        TranscriptEditor(part, "MK").set_category("Q2", "correct")  # not coded


def test_blind_coding_set_is_separate(part):  # noqa: F811
    _setup(part)
    TranscriptEditor(part, "MK").code_answer("s0002", "Q1")
    TranscriptEditor(part, "AB", coding="AB").code_answer("s0003", "Q1")
    assert part.flags().answers["Q1"].segment_ids == ["s0002"]
    assert part.flags("AB").answers["Q1"].segment_ids == ["s0003"]
    assert part.codings() == ["AB"]
    # each coder's undo only touches their own set
    assert TranscriptEditor(part, "AB", coding="AB").undo() == "code_answer"
    assert "Q1" not in part.flags("AB").answers and part.flags().answers["Q1"].segment_ids == ["s0002"]


def test_compare_main_vs_coder_and_auto(part):  # noqa: F811
    proj = _setup(part)
    TranscriptEditor(part, "MK").code_answer("s0002", "Q1")  # Milk. (intuitive)
    TranscriptEditor(part, "MK").set_outcome("Q2", "not_asked")
    TranscriptEditor(part, "AB", coding="AB").code_answer("s0003", "Q1")  # Milk? (echo, other place)
    TranscriptEditor(part, "AB", coding="AB").set_outcome("Q2", "not_asked")
    r = compare(proj, "main", "coder:AB")
    assert r["units"] == 2
    assert r["category"]["po"] == 1.0  # both "intuitive" and both "not asked"
    assert r["location"]["both_answered"] == 1 and r["location"]["same_location"] == 0
    assert r["location"]["onset_diff_mean_abs_s"] == 1.0
    assert "Cohen's kappa" in methods_text(r)
    # automatic coding from a saved run
    (part.dir / "auto_codes").mkdir()
    (part.dir / "auto_codes" / "2026-01-01_000000.json").write_text(json.dumps({"answers": {
        "Q1": {"segment_ids": ["s0002"], "status": "llm_suggested", "text": "Milk.", "start": 4.0, "end": 4.5},
        "Q2": {"outcome": "no_answer", "status": "llm_suggested"}}}), encoding="utf-8")
    r = compare(proj, "main", "auto")
    assert r["units"] == 2 and r["location"]["same_location"] == 1
    assert r["location"]["po"] == 0.5  # Q1 same line, Q2 not asked vs no answer
    assert r["category"]["confusion"]["matrix"]["not asked"]["no answer"] == 1
    folder = save_report(proj, r)
    assert (folder / "pairs.csv").exists() and "CATEGORY" in (folder / "summary.txt").read_text(encoding="utf-8-sig")
