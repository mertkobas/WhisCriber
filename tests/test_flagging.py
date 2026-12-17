"""M3: question matching, answer candidates, LLM validation (LLM faked), word-level coding."""

import json

import pytest

from whiscriber.engines import flagging as F
from whiscriber.project.editing import TranscriptEditor
from whiscriber.project.models import Question, Segment, Word
from whiscriber.project.questions import parse_questions_text

from .test_editing import part  # noqa: F401  (fixture)


def seg(i, start, text, speaker="A", dur=None):
    words = text.split()
    dur = dur or 0.3 * len(words)
    step = dur / len(words)
    return Segment(id=f"s{i:04d}", start=start, end=start + dur, speaker=speaker, text=text,
                   words=[Word(text=w, start=round(start + k * step, 3), end=round(start + (k + 1) * step, 3))
                          for k, w in enumerate(words)])


QS = parse_questions_text("If there are 3 apples and you take away 2, how many do you have?\n"
                          "What do cows drink?\n"
                          "What weighs more, a pound of rocks or a pound of feathers?\n"
                          "What hatches from a butterfly egg?\n"
                          "Who makes Christmas presents at the North Pole?")


def interview():
    return [
        seg(1, 0.0, "Okay, here is the next question."),
        seg(2, 3.0, "I have three apples and you take away two from me."),  # paraphrase, split
        seg(3, 6.0, "How many do you have?"),
        seg(4, 8.0, "One.", "B"),
        seg(5, 9.0, "One."),  # echo
        seg(6, 11.0, "What do cows drink?"),
        seg(7, 13.0, "Milk.", "A"),  # diarization gave the child the questioner's label
        seg(8, 15.0, "What weighs more, a pound of rocks or a pound of feathers?"),
        seg(9, 20.0, "A pound of rocks.", "B"),  # reuses the question's words - must not be a "repeat"
        seg(10, 22.0, "A pound of rocks?"),
        seg(11, 24.0, "What hatches from a butterfly egg?"),
        seg(12, 27.0, "Caterpillar. Who makes Christmas presents at the North Pole?", "B"),  # run-on line
        seg(13, 31.0, "Santa.", "B"),
    ]


def test_match_questions_paraphrase_split_and_runon():
    segs = interview()
    m = F.match_questions(QS, segs)
    assert m["Q1"].segment_ids == ["s0002", "s0003"] and m["Q1"].score > 80
    assert m["Q3"].segment_ids == ["s0008"]  # "A pound of rocks." is an answer, not a repetition
    assert m["Q5"].segment_ids == ["s0012"] and m["Q5"].lead == ("s0012", 1)  # "Caterpillar." precedes it
    assert m["Q5"].start == segs[11].words[1].start


def test_candidates_include_partial_lines():
    segs = interview()
    m = F.match_questions(QS, segs)
    cands, offsets = F.answer_candidates(m["Q4"], m, segs)
    assert [c.text for c in cands] == ["Caterpillar."] and offsets == {"s0012": 0}
    cands, _ = F.answer_candidates(m["Q1"], m, segs)
    assert [c.text for c in cands] == ["One.", "One."]
    ans = F.rule_answer(m["Q1"], cands)
    assert ans.id == "s0004"  # first reply by someone other than the questioner


def test_locate_words():
    s = seg(1, 0, "I do this all the time, Emily.")
    assert F.locate_words("Emily", [s]) == [("s0001", 6, 6)]
    assert F.locate_words("all the time", [s]) == [("s0001", 3, 5)]
    assert F.locate_words("Wednesday", [s]) == []
    assert F.norm("I have 3 apples!") == "i have three apples"


def test_flag_runner_with_fake_llm(part, monkeypatch):  # noqa: F811
    from whiscriber.engines import llm
    from whiscriber.pipeline.flagging import FlagRunner

    proj = part.project
    proj.settings.questions = [Question(id="Q1", text="What do cows drink?"), Question(id="Q2", text="Who is it?")]
    proj.save()
    # transcript of the fixture: s0001 "What do cows drink?", s0002 "Milk.", s0003 "Milk?"
    monkeypatch.setattr(llm, "ensure_running", lambda *a, **k: None)
    monkeypatch.setattr(llm, "has_model", lambda m: True)
    monkeypatch.setattr(llm, "unload", lambda m: None)
    replies = [{"answered": True, "lines": ["L1"], "answer_words": "milk", "confidence": 0.9}]
    monkeypatch.setattr(llm, "generate_json", lambda *a, **k: replies.pop(0))

    r = FlagRunner(proj, echo=lambda m: None).run()
    assert r["suggested"] == 2 and r["not_found"] == 1
    f = part.flags().answers
    a = f["Q1"]
    assert a.status == "llm_suggested" and a.text == "Milk." and a.words[0].seg == "s0002"
    assert a.question_segment_ids == ["s0001"] and a.question_end == 3.0 and a.start == 4.0
    assert f["Q2"].outcome == "not_asked" and f["Q2"].status == "auto"
    assert len(list((part.dir / "auto_codes").glob("*.json"))) == 1

    # human confirms Q1; a second run keeps it, and still records its own suggestion for reliability
    TranscriptEditor(part, "MK").code_answer("s0002", "Q1")  # number key on the suggested line = accept
    assert part.flags().answers["Q1"].status == "human_confirmed"
    replies.append({"answered": False, "lines": [], "answer_words": "", "confidence": 0.8})
    r = FlagRunner(proj, echo=lambda m: None).run()
    assert r["kept_human"] == 1 and part.flags().answers["Q1"].text == "Milk."
    runs = sorted((part.dir / "auto_codes").glob("*.json"))
    assert json.loads(runs[-1].read_text(encoding="utf-8"))["answers"]["Q1"]["outcome"] == "no_answer"


def test_bad_llm_reply_falls_back_to_rule(part, monkeypatch):  # noqa: F811
    from whiscriber.engines import llm
    from whiscriber.pipeline.flagging import FlagRunner

    proj = part.project
    proj.settings.questions = [Question(id="Q1", text="What do cows drink?")]
    proj.save()
    monkeypatch.setattr(llm, "ensure_running", lambda *a, **k: None)
    monkeypatch.setattr(llm, "has_model", lambda m: True)
    monkeypatch.setattr(llm, "unload", lambda m: None)
    monkeypatch.setattr(llm, "generate_json", lambda *a, **k: {"answered": True, "lines": ["L99"],
                                                               "answer_words": "x", "confidence": 1})
    FlagRunner(proj, echo=lambda m: None).run()
    a = part.flags().answers["Q1"]
    assert a.source == "rule" and a.segment_ids == ["s0002"]


def test_code_words_and_split_merge_keep_words(part):  # noqa: F811
    ed = TranscriptEditor(part, "MK")
    ed.code_words("Q1", [{"seg": "s0001", "i0": 2, "i1": 3}])  # "cows drink?"
    a = part.flags().answers["Q1"]
    assert a.text == "cows drink?" and (a.start, a.end) == (1.7, 3.0)
    TranscriptEditor(part, "MK").split("s0001", len("What do "))  # split before "cows"
    a = part.flags().answers["Q1"]
    assert a.text == "cows drink?" and a.words[0].seg == "s0004" and (a.words[0].i0, a.words[0].i1) == (0, 1)
    TranscriptEditor(part, "MK").merge_with_next("s0001")  # merge back
    a = part.flags().answers["Q1"]
    assert a.text == "cows drink?" and a.words[0].seg == "s0001" and (a.words[0].i0, a.words[0].i1) == (2, 3)
    with pytest.raises(Exception):
        TranscriptEditor(part, "MK").code_words("Q1", [])


def test_suggestion_replaced_by_human_line(part):  # noqa: F811
    from whiscriber.project.models import Answer, Flags, WordRef
    from whiscriber.project.store import write_json_atomic

    write_json_atomic(part.flags_path, Flags(answers={"Q1": Answer(
        words=[WordRef(seg="s0002", i0=0, i1=0)], segment_ids=["s0002"], status="llm_suggested",
        confidence=0.7, question_end=3.0, question_segment_ids=["s0001"])}))
    TranscriptEditor(part, "MK").code_answer("s0003", "Q1")  # a different line: replaces the suggestion
    a = part.flags().answers["Q1"]
    assert a.segment_ids == ["s0003"] and a.status == "human_confirmed" and a.question_end == 3.0
    TranscriptEditor(part, "MK").confirm_answer("Q1")
