"""M2 editing operations (data layer only - no UI)."""

import json

import pytest

from whiscriber.pipeline.convert import raw_to_transcript, speakers_from_transcript
from whiscriber.project.editing import EditError, TranscriptEditor, retime_words
from whiscriber.project.models import SourceFile, Word
from whiscriber.project.store import Project, write_json_atomic

RAW = {"language": "en", "segments": [
    {"start": 1.0, "end": 3.0, "text": " What do cows drink?", "speaker": "SPEAKER_00", "words": [
        {"word": "What", "start": 1.0, "end": 1.3, "score": 0.9, "speaker": "SPEAKER_00"},
        {"word": "do", "start": 1.4, "end": 1.6, "score": 0.9, "speaker": "SPEAKER_00"},
        {"word": "cows", "start": 1.7, "end": 2.2, "score": 0.9, "speaker": "SPEAKER_00"},
        {"word": "drink?", "start": 2.3, "end": 3.0, "score": 0.9, "speaker": "SPEAKER_00"}]},
    {"start": 4.0, "end": 4.5, "text": " Milk.", "speaker": "SPEAKER_01", "words": [
        {"word": "Milk.", "start": 4.0, "end": 4.5, "score": 0.8, "speaker": "SPEAKER_01"}]},
    {"start": 5.0, "end": 5.4, "text": " Milk?", "speaker": "SPEAKER_02", "words": [
        {"word": "Milk?", "start": 5.0, "end": 5.4, "score": 0.8, "speaker": "SPEAKER_02"}]},
]}


@pytest.fixture
def part(tmp_path):
    proj = Project.create(tmp_path / "proj")
    d = proj.new_participant_dir("P01")
    write_json_atomic(d / "source.json", SourceFile(original_path="x.mp4", file_name="x.mp4", sha256="0",
                                                    size_bytes=1, duration_s=10, container="mp4"))
    p = proj.participant("P01")
    p.write_raw_transcript(RAW)
    t = raw_to_transcript(RAW, "en")
    write_json_atomic(p.transcript_path, t)
    write_json_atomic(p.speakers_path, speakers_from_transcript(t))
    p.append_history("whisperx", "raw_transcript_created")
    return p


def ed(p):
    return TranscriptEditor(p, "MK")


def test_requires_reviewer(part):
    with pytest.raises(EditError):
        TranscriptEditor(part, " ")


def test_retime_keeps_unchanged_words():
    old = [Word(text="What", start=1.0, end=1.3), Word(text="do", start=1.4, end=1.6),
           Word(text="cows", start=1.7, end=2.2), Word(text="drink?", start=2.3, end=3.0)]
    new = retime_words(old, "What do the cows drink?", 1.0, 3.0)
    assert [w.text for w in new] == ["What", "do", "the", "cows", "drink?"]
    assert (new[3].start, new[3].end) == (1.7, 2.2)
    assert 1.6 <= new[2].start <= new[2].end <= 1.7 and new[2].score is None


def test_edit_text_and_history(part):
    ed(part).edit_text("s0002", "  Milk,  maybe. ")
    t = part.transcript()
    s = t.segments[1]
    assert s.text == "Milk, maybe." and s.status == "human_confirmed"
    assert t.review_status == "in_progress"
    last = json.loads(part.history_path.read_text(encoding="utf-8").splitlines()[-1])
    assert last["actor"] == "human:MK" and last["action"] == "edit_text"
    assert last["before"]["segments"][0]["text"] == "Milk." and last["after"]["segments"][0]["text"] == "Milk, maybe."
    # raw untouched
    assert json.loads(part.raw_path.read_text(encoding="utf-8"))["segments"][1]["text"] == " Milk."


def test_split_and_undo(part):
    e = ed(part)
    e.split("s0001", len("What do "))
    t = part.transcript()
    assert [s.text for s in t.segments[:2]] == ["What do", "cows drink?"]
    assert t.segments[1].id == "s0004"  # new id, never reused
    assert t.segments[0].end == 1.6 and t.segments[1].start == 1.7
    assert ed(part).undo() == "split_segment"
    assert [s.id for s in part.transcript().segments] == ["s0001", "s0002", "s0003"]
    assert part.transcript().segments[0].text == "What do cows drink?"


def test_split_needs_word_boundary(part):
    with pytest.raises(EditError):
        ed(part).split("s0002", 2)


def test_merge_and_times(part):
    ed(part).merge_with_next("s0002")
    t = part.transcript()
    assert [s.text for s in t.segments] == ["What do cows drink?", "Milk. Milk?"]
    assert t.segments[1].end == 5.4
    ed(part).set_times("s0002", start=3.9)
    assert part.transcript().segments[1].start == 3.9
    with pytest.raises(EditError):
        ed(part).set_times("s0002", start=6.0)


def test_speakers_role_merge_reassign_undo(part):
    e = ed(part)
    e.set_role("SPEAKER_01", "Participant")
    e.merge_speakers("SPEAKER_02", "SPEAKER_00")
    spk = part.speakers().speakers
    assert spk["SPEAKER_01"].role == "Participant"
    assert spk["SPEAKER_02"].merged_into == "SPEAKER_00" and spk["SPEAKER_02"].segment_count == 0
    assert part.transcript().segments[2].speaker == "SPEAKER_00"
    ed(part).set_segment_speaker("s0001", "SPEAKER_01")
    assert part.speakers().speakers["SPEAKER_01"].segment_count == 2
    # undo three times, in reverse order
    assert ed(part).undo() == "set_segment_speaker"
    assert ed(part).undo() == "merge_speakers"
    assert part.transcript().segments[2].speaker == "SPEAKER_02"
    assert part.speakers().speakers["SPEAKER_02"].merged_into is None
    assert ed(part).undo() == "set_speaker_role"
    assert ed(part).undo() is None  # stops at machine output


def test_delete_and_add_speaker(part):
    e = ed(part)
    e.delete("s0003")
    assert len(part.transcript().segments) == 2
    name, _ = ed(part).add_speaker()
    assert name == "SPEAKER_03" and "SPEAKER_03" in part.speakers().speakers
    ed(part).undo()
    ed(part).undo()
    assert len(part.transcript().segments) == 3


def test_code_answers(part):
    ed(part).code_answer("s0002", "Q5")
    a = part.flags().answers["Q5"]
    assert a.segment_ids == ["s0002"] and a.text == "Milk." and a.start == 4.0 and a.coded_by == "human:MK"
    ed(part).code_answer("s0003", "Q5")  # answer spanning two lines
    a = part.flags().answers["Q5"]
    assert a.text == "Milk. Milk?" and (a.start, a.end) == (4.0, 5.4)
    ed(part).code_answer("s0003", "Q6")  # moving a line to another question
    f = part.flags().answers
    assert f["Q5"].segment_ids == ["s0002"] and f["Q6"].segment_ids == ["s0003"]
    ed(part).code_answer("s0003", "Q6")  # pressing again removes it
    assert "Q6" not in part.flags().answers
    # codes follow edits
    ed(part).edit_text("s0002", "Water.")
    assert part.flags().answers["Q5"].text == "Water."
    ed(part).merge_with_next("s0002")
    assert part.flags().answers["Q5"].segment_ids == ["s0002"]
    ed(part).delete("s0002")
    assert "Q5" not in part.flags().answers
    # undo brings back segment and code
    ed(part).undo()
    assert part.flags().answers["Q5"].segment_ids == ["s0002"]


def test_outcomes_and_undo(part):
    ed(part).set_outcome("Q3", "not_asked")
    assert part.flags().answers["Q3"].outcome == "not_asked"
    ed(part).code_answer("s0002", "Q3")
    assert part.flags().answers["Q3"].outcome == "answered"
    assert ed(part).undo() == "code_answer"
    assert part.flags().answers["Q3"].outcome == "not_asked"
    ed(part).set_outcome("Q3", "")
    assert "Q3" not in part.flags().answers
    with pytest.raises(Exception):
        ed(part).set_outcome("Q3", "bogus")


def test_participant_id(part):
    ed(part).set_participant_id(" CB101 ")
    assert part.info().participant_id == "CB101"
    ed(part).set_participant_id("")
    assert part.info().participant_id is None


def test_vocal_onset(part):
    t = part.transcript()
    t.segments[1].vocal_onset = 3.5
    write_json_atomic(part.transcript_path, t)
    ed(part).use_vocal_onset("s0002")
    assert part.transcript().segments[1].start == 3.5
    with pytest.raises(EditError):
        ed(part).use_vocal_onset("s0001")


def test_keep_question_ids():
    from whiscriber.project.models import Question
    from whiscriber.project.questions import keep_ids, parse_questions_text

    old = parse_questions_text("What do cows drink?\nWho makes presents at the North Pole?\nWhat hatches from a butterfly egg?")
    new = parse_questions_text("What do cows drink?\nWhat weighs more, rocks or feathers?\n"
                               "Who makes Christmas presents at the North Pole?\nWhat hatches from a butterfly egg")
    ids = [q.id for q in keep_ids(old, new)]
    assert ids == ["Q1", "Q4", "Q2", "Q3"]  # inserted question gets a new id, edited ones keep theirs
    assert keep_ids([], new) == new
    assert isinstance(keep_ids(old, new)[0], Question)


def test_review_status(part):
    ed(part).set_review_status("done")
    assert part.transcript().review_status == "done"
    with pytest.raises(Exception):
        ed(part).set_review_status("bogus")
