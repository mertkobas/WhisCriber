"""M2 API tests (FastAPI TestClient, no browser)."""

import pytest
from fastapi.testclient import TestClient

from whiscriber.ui.server import UserConfig, create_app

from .test_editing import part  # noqa: F401  (fixture)
from .test_m1 import media_dir  # noqa: F401  (fixture)


@pytest.fixture
def client(part, tmp_path):  # noqa: F811
    cfg = UserConfig(tmp_path / "config.json")
    app = create_app("secret", part.project.root, cfg)
    c = TestClient(app)
    c.headers["X-Token"] = "secret"
    return c


def test_token_required(client):
    r = TestClient(client.app).get("/api/state")
    assert r.status_code == 403
    assert TestClient(client.app).get("/api/state?t=wrong").status_code == 403
    assert client.get("/api/state").status_code == 200


def test_project_and_participant(client):
    p = client.get("/api/project").json()
    assert p["participants"][0]["id"] == "P01"
    assert p["participants"][0]["transcribed"] == "done"
    d = client.get("/api/p/P01").json()
    assert len(d["transcript"]["segments"]) == 3 and "SPEAKER_00" in d["speakers"]
    assert client.get("/api/p/NOPE").status_code == 404


def test_edit_requires_reviewer_then_works(client):
    r = client.post("/api/p/P01/op", json={"op": "confirm", "seg_id": "s0001"})
    assert r.status_code == 400 and "Reviewer" in r.json()["detail"]
    client.post("/api/reviewer", json={"name": "MK"})
    r = client.post("/api/p/P01/op", json={"op": "edit_text", "seg_id": "s0002", "text": "Water."})
    assert r.status_code == 200
    assert r.json()["transcript"]["segments"][1]["text"] == "Water."
    r = client.post("/api/p/P01/op", json={"op": "undo"})
    assert r.json()["result"] == "edit_text"
    assert client.post("/api/p/P01/op", json={"op": "rm -rf"}).status_code == 400


def test_new_project_import_questions_metadata_transcribe(tmp_path, media_dir):  # noqa: F811
    import time

    from .test_m1 import FakeEngine

    cfg = UserConfig(tmp_path / "config.json")
    app = create_app("secret", None, cfg,
                     engine_factory=lambda settings, questions, log: FakeEngine(settings=settings, log=log))
    c = TestClient(app)
    c.headers["X-Token"] = "secret"
    assert c.post("/api/create", json={"name": "S1", "parent": str(tmp_path / "OneDrive")}).status_code == 400
    r = c.post("/api/create", json={"name": "Study: 1", "parent": str(tmp_path), "language": "de"})
    assert r.status_code == 200 and r.json()["root"].endswith("Study_ 1")
    assert c.get("/api/project").json()["settings"]["language"] == "de"

    r = c.post("/api/import", json={"folder": str(media_dir)})
    assert sorted(r.json()["added"]) == ["P01", "P02", "P03"]

    r = c.post("/api/questions", json={"text": "1. What do cows drink? | what does a cow drink\n\nWho is fourth?"})
    assert [q["id"] for q in r.json()["questions"]] == ["Q1", "Q2"]
    assert c.get("/api/questions").json()["text"].startswith("What do cows drink? | what does a cow drink")

    csv = tmp_path / "meta.csv"
    csv.write_text("file;id\nP01.mp4;101\nP02.mp4;102\nX.mp4;999\n", encoding="utf-8")
    cols = c.post("/api/metadata/columns", json={"path": str(csv)}).json()
    assert cols["guess_filename"] == "file" and cols["guess_id"] == "id"
    r = c.post("/api/metadata", json={"path": str(csv), "filename_column": "file", "id_column": "id"}).json()
    assert r["matched"] == 2 and r["unmatched_rows"] == ["X.mp4"] and r["unmatched_files"] == ["P03.m4a"]

    assert c.post("/api/settings", json={"max_speakers": "4", "min_speakers": ""}).json()["max_speakers"] == 4
    c.post("/api/settings", json={"llm_model": "nemotron-3-nano:4b"})
    assert c.get("/api/project").json()["flagging"]["llm_model"] == "nemotron-3-nano:4b"
    c.post("/api/settings", json={"llm_think": True})
    assert c.get("/api/project").json()["flagging"]["llm_think"] is True
    assert "llm_models" in c.get("/api/options").json()

    c.post("/api/transcribe", json={})
    for _ in range(100):
        j = c.get("/api/job").json()
        if not j["running"]:
            break
        time.sleep(0.1)
    assert j["error"] is None and sorted(j["summary"]["done"]) == ["P01", "P02", "P03"]
    rows = c.get("/api/project").json()["participants"]
    assert {r["display_name"] for r in rows} == {"101", "102", "P03"}
    assert all(r["transcribed"] == "done" for r in rows)


def test_expected_answers_blind_coding_and_reliability(client, part):  # noqa: F811
    from whiscriber.project.models import Question

    proj = part.project
    proj.settings.questions = [Question(id="Q1", text="What do cows drink?")]
    proj.save()
    client.post("/api/open", json={"path": str(proj.root)})  # reload the changed project.json
    client.post("/api/reviewer", json={"name": "MK"})
    # suggestion from the bundled protocol file (examples/questions_ie.csv) - no LLM needed
    s = client.post("/api/expected/suggest", json={}).json()["suggestions"]["Q1"]
    assert s["source"] == "protocol file" and s["expected"] == {"correct": ["water"], "intuitive": ["milk"]}
    # an answer coded before the expected answers exist gets its category when they are saved
    client.post("/api/p/P01/op", json={"op": "code_answer", "seg_id": "s0002", "qid": "Q1"})
    assert client.get("/api/p/P01").json()["answers"]["Q1"]["category"] is None
    r = client.post("/api/protocol", json={"rows": [{"id": "Q1", "text": "What do cows drink?",
                                                     "expected": {"correct": "water", "intuitive": "milk; milk?"}}]}).json()
    assert r["recategorized"] == 1 and client.get("/api/p/P01").json()["answers"]["Q1"]["category"] == "intuitive"
    assert client.get("/api/project").json()["questions"][0]["expected"]["intuitive"] == ["milk", "milk?"]
    client.post("/api/p/P01/op", json={"op": "undo"})

    # main coder and a blind second coder
    r = client.post("/api/p/P01/op", json={"op": "code_answer", "seg_id": "s0002", "qid": "Q1"}).json()
    assert r["answers"]["Q1"]["category"] == "intuitive" and r["coding"] is None
    blind = client.get("/api/p/P01?coding=AB").json()
    assert blind["answers"] == {} and blind["coding"] == "AB"  # main codes hidden
    r = client.post("/api/p/P01/op", json={"op": "code_answer", "seg_id": "s0002", "qid": "Q1", "coding": "AB"}).json()
    assert r["codings"] == ["AB"] and r["answers"]["Q1"]["segment_ids"] == ["s0002"]
    r = client.post("/api/p/P01/op", json={"op": "set_category", "qid": "Q1", "category": "other", "coding": "AB"}).json()
    assert r["answers"]["Q1"]["category"] == "other"

    src = [s["id"] for s in client.get("/api/reliability/sources").json()["sources"]]
    assert src == ["main", "auto", "coder:AB"]
    rep = client.post("/api/reliability", json={"a": "main", "b": "coder:AB", "save": True}).json()
    assert rep["units"] == 1 and rep["location"]["same_location"] == 1 and rep["category"]["po"] == 0.0
    assert rep["saved_to"] and "Cohen's kappa" in rep["methods_text"]
    assert client.post("/api/reliability", json={"a": "main", "b": "main"}).status_code == 400


def test_custom_role(client):
    r = client.post("/api/roles", json={"role": "Parent"})
    assert "Parent" in r.json()["roles"]
    assert "Parent" in client.get("/api/project").json()["roles"]


def test_project_file_and_opening_page(client, part, tmp_path):  # noqa: F811
    import json

    from whiscriber.project.store import Project

    root = part.project.root
    pf = root / "proj.whiscriber"  # every project folder has a file to open it with
    assert pf.exists() and json.loads(pf.read_text(encoding="utf-8"))["whiscriber_project"] == 1
    assert Project(pf).root == root and Project(root / "project.json").root == root

    # the opening page knows the project's name and progress once it has been shown
    assert client.get("/api/project").json()["project_file"] == "proj.whiscriber"
    rec = client.get("/api/state").json()["recent"]
    assert [(r["path"], r["name"], r["recordings"], r["transcribed"], r["reviewed"]) for r in rec] == [
        (str(root), "proj", 1, 1, 0)] and rec[0]["opened"]

    # an older project (no .whiscriber file) gets one when it is opened; it opens by file or by folder
    old = Project.create(tmp_path / "old", name="Old: study?")
    old.project_file().unlink()
    assert client.post("/api/open", json={"path": str(old.root / "project.json")}).json()["name"] == "Old: study?"
    made = old.project_file()
    assert made.name == "Old_ study_.whiscriber"
    assert client.post("/api/open", json={"path": str(pf)}).json()["root"] == str(root)
    assert client.post("/api/open", json={"path": str(made)}).status_code == 200
    assert [r["name"] for r in client.get("/api/state").json()["recent"]] == ["Old: study?", "proj"]
    assert client.post("/api/open", json={"path": str(tmp_path / "nothing.whiscriber")}).status_code == 400

    # taking a project off the list does not touch the project
    r = client.post("/api/recent/remove", json={"path": str(old.root)}).json()
    assert [x["name"] for x in r["recent"]] == ["proj"] and (old.root / "project.json").exists()


def test_broken_project_at_start_shows_the_opening_page(tmp_path):
    app = create_app("secret", tmp_path / "missing" / "x.whiscriber", UserConfig(tmp_path / "config.json"))
    c = TestClient(app)
    c.headers["X-Token"] = "secret"
    s = c.get("/api/state").json()
    assert s["project"] is None and "Could not open" in s["open_error"]


def test_close_project_and_about(client, part):  # noqa: F811
    from whiscriber import __version__

    s = client.get("/api/state").json()
    assert s["version"] == __version__ and s["project"]["name"] == "proj"
    assert list((part.project.root / ".open").glob("*.json"))  # "open here" marker
    assert client.post("/api/close", json={}).json() == {"ok": True}
    s = client.get("/api/state").json()
    assert s["project"] is None and s["others"] == [] and [r["name"] for r in s["recent"]] == ["proj"]
    assert not list((part.project.root / ".open").glob("*.json"))
    assert client.get("/api/project").status_code == 409
    assert client.post("/api/open-app", json={"what": "format-disk"}).status_code == 400
