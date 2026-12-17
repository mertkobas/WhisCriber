"""Marking by hand where a question is asked: several lines, words, re-runs of Find answers."""

import pytest

from whiscriber.export import export_project
from whiscriber.pipeline.flagging import FlagRunner
from whiscriber.project.editing import EditError, TranscriptEditor
from whiscriber.project.models import Answer, Flags, Question
from whiscriber.project.store import write_json_atomic

from .test_editing import part  # noqa: F401  (fixture)
from .test_export import read_csv


def ed(p):
    return TranscriptEditor(p, "MK")


@pytest.fixture
def two(part):  # noqa: F811
    part.project.settings.questions = [Question(id="Q1", text="What do cows drink?"), Question(id="Q2", text="How old?")]
    part.project.save()
    return part


def test_several_lines_then_remove(two):
    ed(two).code_question("Q1", seg_id="s0001")
    a = two.flags().answers["Q1"]
    assert a.question_source == "human" and a.question_coded_by == "human:MK"
    assert (a.question_start, a.question_end) == (1.0, 3.0)
    assert a.outcome == "no_answer" and a.status == "auto"  # the answer is still to be coded

    ed(two).code_question("Q1", seg_id="s0002")  # the question goes on over a second line
    a = two.flags().answers["Q1"]
    assert a.question_segment_ids == ["s0001", "s0002"] and (a.question_start, a.question_end) == (1.0, 4.5)

    ed(two).code_question("Q1", seg_id="s0001")  # again on a line: removed
    assert two.flags().answers["Q1"].question_start == 4.0
    ed(two).code_question("Q1", seg_id="s0002")
    assert "Q1" not in two.flags().answers  # it held nothing else
    with pytest.raises(EditError):
        ed(two).code_question("Q1", refs=[{"seg": "s0001", "i0": 50, "i1": 60}])


def test_marked_location_stays_through_answer_coding_and_undo(two):
    ed(two).code_question("Q1", seg_id="s0001")
    ed(two).code_answer("s0002", "Q1")
    a = two.flags().answers["Q1"]
    assert a.outcome == "answered" and a.question_source == "human" and a.question_end == 3.0
    ed(two).code_answer("s0002", "Q1")  # the answer is removed; the question's location stays
    a = two.flags().answers["Q1"]
    assert a.question_segment_ids == ["s0001"] and a.outcome == "no_answer" and a.status == "auto"
    assert ed(two).undo() == "uncode_answer"
    assert two.flags().answers["Q1"].text == "Milk."


def test_words_only_and_edges_follow_edits(two):
    ed(two).code_question("Q1", refs=[{"seg": "s0001", "i0": 2, "i1": 3}])  # "cows drink?"
    a = two.flags().answers["Q1"]
    assert (a.question_start, a.question_end) == (1.7, 3.0) and a.question_words[0].i0 == 2
    ed(two).set_times("s0001", end=3.4)  # the reviewer moves the line's end: the location follows
    assert two.flags().answers["Q1"].question_end == 3.4
    ed(two).code_question("Q1", seg_id="s0002")
    assert two.flags().answers["Q1"].question_segment_ids == ["s0001", "s0002"]
    ed(two).delete("s0002")
    assert two.flags().answers["Q1"].question_segment_ids == ["s0001"]


def _automatic(p, qid, ids, start, end):
    f = p.flags()
    f.answers[qid] = Answer(outcome="no_answer", status="auto", source="rule", question_segment_ids=ids,
                            question_start=start, question_end=end)
    write_json_atomic(p.flags_path, Flags.model_validate(f.model_dump()))


def test_automatic_location_accept_replace_and_take(two):
    _automatic(two, "Q1", ["s0001", "s0002"], 1.0, 4.5)
    ed(two).code_question("Q1", seg_id="s0001")  # on an automatic line: accept it as it is
    a = two.flags().answers["Q1"]
    assert a.question_source == "human" and a.question_segment_ids == ["s0001", "s0002"]

    _automatic(two, "Q1", ["s0001"], 1.0, 3.0)
    ed(two).code_question("Q1", seg_id="s0003")  # elsewhere: replaces the automatic location
    a = two.flags().answers["Q1"]
    assert a.question_segment_ids == ["s0003"] and a.question_start == 5.0

    _automatic(two, "Q2", ["s0002"], 4.0, 4.5)
    ed(two).code_question("Q1", seg_id="s0002")  # a whole line belongs to one question
    assert two.flags().answers["Q2"].question_segment_ids == []


def test_not_asked_becomes_asked_and_back(two):
    ed(two).set_outcome("Q1", "not_asked")
    ed(two).code_question("Q1", seg_id="s0001")
    assert two.flags().answers["Q1"].outcome == "no_answer"
    ed(two).set_outcome("Q1", "not_asked")
    a = two.flags().answers["Q1"]
    assert a.outcome == "not_asked" and a.question_segment_ids == [] and a.question_start is None


def test_find_answers_keeps_marks_and_looks_after_them(two):
    # the search cannot find this wording; the coder marked it, and the reply comes right after
    two.project.settings.questions = [Question(id="Q1", text="Tell me about the planets in the solar system."),
                                      Question(id="Q2", text="How old?")]
    two.project.settings.flagging.use_llm = False
    two.project.save()
    ed(two).code_question("Q1", seg_id="s0001")
    FlagRunner(two.project).flag_participant(two)
    a = two.flags().answers["Q1"]
    assert a.question_source == "human" and a.question_segment_ids == ["s0001"]
    assert a.outcome == "answered" and a.status == "auto" and a.text == "Milk."


def test_export_says_how_the_question_was_located(two):
    ed(two).code_question("Q1", refs=[{"seg": "s0001", "i0": 2, "i1": 3}])
    _automatic(two, "Q2", ["s0003"], 5.0, 5.4)
    r = export_project(two.project, words=True)
    wide = read_csv(r.folder / "answers_wide.csv")[0]
    assert wide["Q1_question_coding"] == "manual" and wide["Q2_question_coding"] == "automatic"
    assert (wide["Q1_question_onset_s"], wide["Q1_question_offset_s"]) == ("1.7", "3.0")
    assert [w["word"] for w in read_csv(r.folder / "words.csv") if w["question_id"] == "Q1"] == ["cows", "drink?"]
    assert read_csv(r.folder / "answers_long.csv")[0]["question_coding"] == "manual"
