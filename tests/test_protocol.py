"""Question table (grid), automatic scoring, word timing export, review settings."""

import pytest
from fastapi.testclient import TestClient

from whiscriber.export import export_project
from whiscriber.project.categories import score
from whiscriber.project.editing import TranscriptEditor
from whiscriber.project.models import Answer, Question, ScoringSettings
from whiscriber.project.questions import protocol_from_rows, rows_from_file, split_cell
from whiscriber.project.store import ProjectError, write_json_atomic
from whiscriber.ui.server import UserConfig, create_app

from .test_editing import part  # noqa: F401  (fixture)
from .test_export import read_csv


def test_split_cell():
    assert split_cell("milk; water, juice\ntea") == ["milk", "water", "juice", "tea"]
    assert split_cell("Who is it, then?; who is that", commas=False) == ["Who is it, then?", "who is that"]
    assert split_cell(["a", " ", "b"]) == ["a", "b"] and split_cell(None) == []


def test_protocol_from_rows_keeps_and_assigns_ids():
    old = [Question(id="Q1", text="old one"), Question(id="Q2", text="old two")]
    rows = [{"id": "Q2", "text": "2. Second, reworded", "correct": "5; five"},
            {"text": "Brand new", "intuitive": "10"},
            {"text": "   "},  # empty rows are dropped
            {"id": "Q2", "text": "duplicate id gets a new one"}]
    qs = protocol_from_rows(rows, old)
    assert [q.id for q in qs] == ["Q2", "Q3", "Q4"]
    assert qs[0].text == "Second, reworded" and qs[0].expected == {"correct": ["5", "five"]}
    assert qs[1].expected == {"intuitive": ["10"]}
    with pytest.raises(ProjectError):
        protocol_from_rows([{"text": ""}], old)


def test_rows_from_xlsx_with_header_like_the_study_table(tmp_path):
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["Question", "German", "Correct answer", "% correct", "Intuitive incorrect answer", "% intuitive"])
    ws.append(["A bat and a ball cost 1.10 in total...", "Ein Schläger...", "5 cents; 5", 0.3, "10 cents", 0.6])
    ws.append([None, None, None, None, None, None])
    ws.append(["How many animals of each kind did Moses take on the ark?", "", "none, 0", None, "2", None])
    wb.save(tmp_path / "q.xlsx")
    rows = rows_from_file(tmp_path / "q.xlsx")
    assert len(rows) == 2
    assert rows[0]["expected"] == {"correct": ["5 cents", "5"], "intuitive": ["10 cents"]}
    assert rows[1]["expected"] == {"correct": ["none", "0"], "intuitive": ["2"]}


def test_rows_from_csv_without_header(tmp_path):
    (tmp_path / "q.csv").write_text("What do cows drink?,water,milk\nHow old are you?,,\n", encoding="utf-8")
    rows = rows_from_file(tmp_path / "q.csv")
    assert rows[0] == {"text": "What do cows drink?", "label": "", "expected": {"correct": ["water"], "intuitive": ["milk"]},
                       "variants": []}
    assert rows[1]["text"] == "How old are you?"


def test_score():
    sc = ScoringSettings()  # correct 1, intuitive 0, other 0, no answer / not asked: not scored
    assert score(Answer(category="correct"), sc) == 1
    assert score(Answer(category="intuitive"), sc) == 0
    assert score(Answer(outcome="no_answer"), sc) is None
    assert score(Answer(category=None), sc) is None and score(None, sc) is None
    assert score(Answer(outcome="no_answer"), ScoringSettings(no_answer=0)) == 0


def test_export_scores_durations_and_words(part):  # noqa: F811
    proj = part.project
    proj.settings.questions = [Question(id="Q1", text="What do cows drink?", correct=["water"], intuitive=["milk"]),
                               Question(id="Q2", text="How old are you?")]
    proj.settings.scoring = ScoringSettings(no_answer=0)  # default columns: correct 1, intuitive 0
    proj.save()
    TranscriptEditor(part, "MK").code_answer("s0002", "Q1")
    TranscriptEditor(part, "MK").set_outcome("Q2", "no_answer")
    f = part.flags()  # where the question was asked (normally found automatically)
    f.answers["Q1"].question_segment_ids = ["s0001"]
    f.answers["Q1"].question_start, f.answers["Q1"].question_end = 1.0, 3.0
    write_json_atomic(part.flags_path, f)

    r = export_project(proj, words=True)
    wide = read_csv(r.folder / "answers_wide.csv")[0]
    assert wide["Q1_category"] == "intuitive" and wide["Q1_score"] == "0" and wide["Q2_score"] == "0"
    assert wide["score_total"] == "0" and wide["n_intuitive"] == "1" and wide["n_no_answer"] == "1"
    assert wide["Q1_question_duration_s"] == "2.0" and wide["Q1_answer_duration_s"] == "0.5"
    assert wide["Q1_latency_s"] == "1.0"
    assert (wide["Q1_question_onset_s"], wide["Q1_question_offset_s"]) == ("1.0", "3.0")
    assert (wide["Q1_answer_onset_s"], wide["Q1_answer_offset_s"]) == ("4.0", "4.5")
    assert wide["Q2_answer_onset_s"] == ""  # no answer: no answer times

    words = read_csv(r.folder / "words.csv")
    assert [(w["part"], w["word"]) for w in words] == [("question", "What"), ("question", "do"),
                                                      ("question", "cows"), ("question", "drink?"),
                                                      ("answer", "Milk.")]
    assert words[2]["duration_s"] == "0.5" and words[4]["onset_s"] == "4.0"

    assert not (export_project(proj, out_root=r.folder.parent / "plain").folder / "words.csv").exists()


@pytest.fixture
def client(part, tmp_path):  # noqa: F811
    c = TestClient(create_app("secret", part.project.root, UserConfig(tmp_path / "config.json")))
    c.headers["X-Token"] = "secret"
    return c


def test_protocol_endpoints(client, part, tmp_path):  # noqa: F811
    r = client.post("/api/protocol", json={
        "rows": [{"text": "What do cows drink?", "expected": {"correct": "water", "intuitive": "milk"}},
                 {"text": "How old are you?"}],
        "scoring": {"categories": [{"id": "correct", "label": "Correct", "score": "2"},
                                   {"id": "intuitive", "label": "Intuitive", "score": ""}], "other": "0,5"}})
    assert r.status_code == 200
    d = client.get("/api/protocol").json()
    assert [q["text"] for q in d["questions"]] == ["What do cows drink?", "How old are you?"]
    assert [c["score"] for c in d["scoring"]["categories"]] == [2, None] and d["scoring"]["other"] == 0.5
    bad = {"categories": [{"id": "correct", "label": "Correct", "score": "lots"}]}
    assert client.post("/api/protocol", json={"scoring": bad}).status_code == 400
    assert client.post("/api/protocol", json={"rows": []}).status_code == 400

    (tmp_path / "q.csv").write_text("question,correct answer\nWho?,me\n", encoding="utf-8")
    rows = client.post("/api/protocol/import", json={"path": str(tmp_path / "q.csv")}).json()["rows"]
    assert rows[0]["text"] == "Who?" and rows[0]["expected"]["correct"] == ["me"]


def test_review_settings_speakers_toggle(client):
    assert client.get("/api/protocol").json()["review"]["show_speakers"] is False
    client.post("/api/review-settings", json={"show_speakers": True})
    assert client.get("/api/p/P01").json()["show_speakers"] is True


def test_import_keeps_ids_of_matching_questions():
    from whiscriber.project.questions import match_row_ids

    old = [Question(id="Q1", text="What do cows drink?"), Question(id="Q7", text="How old are you?")]
    rows = [{"text": "How old are you now?"}, {"text": "Who is the fourth player?"}, {"text": "What do cows drink"}]
    assert [r["id"] for r in match_row_ids(rows, old)] == ["Q7", None, "Q1"]
