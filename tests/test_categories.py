"""The project's own answer columns (categories), their points, and onset edits on coded words."""

from fastapi.testclient import TestClient

from whiscriber.export import export_project
from whiscriber.project.categories import score, suggest_category
from whiscriber.project.editing import TranscriptEditor
from whiscriber.project.models import (Answer, AnswerCategory, ProjectFile, Question, ScoringSettings, WordRef)
from whiscriber.project.questions import rows_from_file
from whiscriber.ui.server import UserConfig, create_app

from .test_editing import part  # noqa: F401  (fixture)
from .test_export import read_csv


def test_old_projects_are_converted():
    pf = ProjectFile.model_validate({
        "name": "old",
        "scoring": {"correct": 2, "intuitive": 0, "other": 1, "no_answer": None, "not_asked": None},
        "questions": [{"id": "Q1", "text": "What do cows drink?", "correct": ["water"], "intuitive": ["milk"]}]})
    assert [(c.id, c.label, c.score) for c in pf.scoring.categories] == [("correct", "Correct", 2),
                                                                          ("intuitive", "Intuitive", 0)]
    assert pf.scoring.other == 1
    assert pf.questions[0].expected == {"correct": ["water"], "intuitive": ["milk"]}
    assert "correct" not in pf.questions[0].model_dump()


def test_custom_columns_suggest_and_score():
    sc = ScoringSettings(categories=[AnswerCategory(id="right", label="Right", score=2),
                                     AnswerCategory(id="half", label="Half right", score=1),
                                     AnswerCategory(id="wrong", label="Wrong", score=0)], other=None)
    q = Question(id="Q1", text="Where do fish live?", expected={"right": ["water"], "half": ["sea", "pond"],
                                                                "wrong": ["tree"]})
    assert suggest_category("In the water.", q) == "right"
    assert suggest_category("A pond", q) == "half"
    assert suggest_category("In a tree!", q) == "wrong"
    assert suggest_category("I don't know", q) == "other"
    assert suggest_category("water or a tree", q) is None  # two columns match: the coder decides
    assert score(Answer(category="half"), sc) == 1 and score(Answer(category="other"), sc) is None
    assert sc.label("other") == "Other" and sc.ids() == ["right", "half", "wrong", "other"]


def test_rows_from_file_matches_custom_column_names(tmp_path):
    (tmp_path / "q.csv").write_text("Name,Question,Right answer,Half right,Notes\n"
                                    "Fish,Where do fish live?,water,sea; pond,ignore me\n", encoding="utf-8")
    cats = [AnswerCategory(id="right", label="Right"), AnswerCategory(id="half", label="Half right")]
    rows = rows_from_file(tmp_path / "q.csv", cats)
    assert rows == [{"text": "Where do fish live?", "label": "Fish", "variants": [],
                     "expected": {"right": ["water"], "half": ["sea", "pond"]}}]


def test_columns_from_the_app_rename_points_export_and_removal(part, tmp_path):  # noqa: F811
    c = TestClient(create_app("secret", part.project.root, UserConfig(tmp_path / "c.json")))
    c.headers["X-Token"] = "secret"
    c.post("/api/reviewer", json={"name": "MK"})
    cats = [{"id": "correct", "label": "Correct", "score": 1}, {"id": "intuitive", "label": "Intuitive", "score": 0},
            {"id": "c1", "label": "Half correct", "score": "0.5"}]
    rows = [{"text": "What do cows drink?", "label": "Cows",
             "expected": {"correct": "water", "intuitive": "", "c1": "milk"}}]
    r = c.post("/api/protocol", json={"rows": rows, "scoring": {"categories": cats, "show_wordings": False}})
    assert r.status_code == 200
    assert r.json()["questions"][0]["expected"] == {"correct": ["water"], "c1": ["milk"]}
    a = c.post("/api/p/P01/op", json={"op": "code_answer", "seg_id": "s0002", "qid": "Q1"}).json()["answers"]["Q1"]
    assert a["category"] == "c1"  # "Milk." is in the Half correct column
    assert c.post("/api/p/P01/op", json={"op": "set_category", "qid": "Q1", "category": "nope"}).status_code == 400

    # renaming a column keeps the codes (the id stays); the export uses the current name
    cats[2]["label"] = "Partly correct"
    rows[0]["id"] = "Q1"
    c.post("/api/protocol", json={"rows": rows, "scoring": {"categories": cats}})
    proj = part.project.__class__(part.project.root)
    wide = read_csv(export_project(proj).folder / "answers_wide.csv")[0]
    assert wide["Q1_category"] == "partly_correct" and wide["Q1_score"] == "0.5" and wide["n_partly_correct"] == "1"
    assert {"n_correct", "n_intuitive", "n_other", "n_no_answer"} <= set(wide)

    # a coder's choice in a column that is then removed falls back to the automatic suggestion
    c.post("/api/p/P01/op", json={"op": "set_category", "qid": "Q1", "category": "c1"})
    c.post("/api/protocol", json={"rows": [{**rows[0], "expected": {"correct": "water", "intuitive": "milk"}}],
                                  "scoring": {"categories": cats[:2]}})
    a = c.get("/api/p/P01").json()["answers"]["Q1"]
    assert (a["category"], a["category_source"]) == ("intuitive", "rule")
    assert c.post("/api/protocol", json={"scoring": {"categories": []}}).status_code == 400


def test_moving_a_line_start_moves_its_coded_words(part):  # noqa: F811
    ed = TranscriptEditor(part, "MK")
    ed.code_words("Q1", [WordRef(seg="s0002", i0=0, i1=0).model_dump()])  # the word "Milk." (4.0-4.5)
    assert part.flags().answers["Q1"].start == 4.0
    TranscriptEditor(part, "MK").set_times("s0002", start=3.6)  # the reviewer: speech starts earlier
    a = part.flags().answers["Q1"]
    assert a.start == 3.6 and part.transcript().segments[1].words[0].start == 3.6
    TranscriptEditor(part, "MK").set_times("s0002", end=4.8)
    assert part.flags().answers["Q1"].end == 4.8
