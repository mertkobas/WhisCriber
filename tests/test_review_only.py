"""Review-only use: no engine or models, recordings moved, two people in one project,
transcribing by hand."""

import json
import os
import time

from fastapi.testclient import TestClient

from whiscriber.pipeline.relink import missing_sources, relink
from whiscriber.project.models import SourceFile
from whiscriber.project.presence import STALE_S, Presence
from whiscriber.project.store import Project, write_json_atomic
from whiscriber.ui.server import UserConfig, create_app

from .test_editing import part  # noqa: F401  (fixture)
from .test_server import client  # noqa: F401  (fixture)


def test_role_is_remembered(client, tmp_path):  # noqa: F811
    assert client.get("/api/state").json()["role"] is None  # not asked yet
    assert client.post("/api/role", json={"role": "review"}).json() == {"role": "review"}
    assert client.get("/api/state").json()["role"] == "review"
    assert UserConfig(tmp_path / "config.json").data["role"] == "review"
    assert client.post("/api/role", json={"role": "boss"}).status_code == 400


def test_reviewing_needs_no_engine(client):  # noqa: F811
    """Everything a reviewer does goes through code that never loads the transcription engine."""
    import sys

    client.post("/api/reviewer", json={"name": "RA"})
    assert client.get("/api/p/P01").status_code == 200
    assert client.post("/api/p/P01/op", json={"op": "edit_text", "seg_id": "s0002", "text": "Water."}).status_code == 200
    assert client.post("/api/p/P01/op", json={"op": "code_answer", "seg_id": "s0002", "qid": "Q1"}).status_code == 200
    assert client.post("/api/export", json={"options": {"formats": ["txt", "json", "textgrid"]}}).status_code == 200
    assert not {"torch", "whisperx", "faster_whisper"} & set(sys.modules)


def test_someone_else_has_the_project_open(part, tmp_path):  # noqa: F811
    root = part.project.root
    a, b = Presence(), Presence()
    a.enter(root, "MK")
    b.enter(root, "RA")
    b.file = b.file.with_name("LAB-PC2-999.json")  # as if from another computer
    b.touch("RA")
    others = a.others()
    assert [(o["who"], bool(o["computer"])) for o in others] == [("RA", True)]

    # the app reports it, and a file that was not refreshed (crashed app) is ignored and removed
    app = create_app("secret", root, UserConfig(tmp_path / "c2.json"))
    c = TestClient(app)
    c.headers["X-Token"] = "secret"
    assert [o["who"] for o in c.post("/api/ping", json={}).json()["others"]] == ["RA"]
    assert [o["who"] for o in c.get("/api/state").json()["others"]] == ["RA"]
    old = time.time() - STALE_S - 5
    os.utime(b.file, (old, old))
    assert c.post("/api/ping", json={}).json()["others"] == [] and not b.file.exists()
    app.state.presence.leave()
    a.leave()
    assert list((root / ".open").glob("*.json")) == []


def test_locate_recordings(client, part, tmp_path):  # noqa: F811
    proj = part.project
    assert missing_sources(proj) == ["P01"]  # the fixture's x.mp4 does not exist
    assert client.get("/api/project").json()["participants"][0]["source_found"] is False

    new = tmp_path / "moved" / "session 1"
    new.mkdir(parents=True)
    (new / "X.MP4").write_bytes(b"1")  # same name (any case) and size (1 byte) as in source.json
    (tmp_path / "moved" / "x.mp4").write_bytes(b"other")  # same name, another file
    assert relink(proj, tmp_path / "moved", recursive=False)["different_file"] == ["x.mp4"]
    r = client.post("/api/relink", json={"folder": str(tmp_path / "moved")}).json()
    assert r["relinked"] == ["P01"] and r["not_found"] == [] and r["different_file"] == []
    assert part.source().original_path == str((new / "X.MP4").resolve())
    assert client.get("/api/project").json()["participants"][0]["source_found"] is True
    assert client.post("/api/relink", json={"folder": str(tmp_path / "moved")}).json()["found_already"] == 1
    assert client.post("/api/relink", json={"folder": str(tmp_path / "nope")}).status_code == 400


def test_transcribe_by_hand(client, part):  # noqa: F811
    proj = part.project
    d = proj.new_participant_dir("P02")
    write_json_atomic(d / "source.json", SourceFile(original_path="y.mp4", file_name="y.mp4", sha256="1",
                                                    size_bytes=1, duration_s=20, container="mp4"))
    (d / "proxy.mp4").write_bytes(b"")  # playback copy made when the recording was added
    assert client.get("/api/p/P02").status_code == 409  # nothing to review yet
    assert client.post("/api/p/P02/start-empty", json={}).status_code == 400  # needs a reviewer name
    client.post("/api/reviewer", json={"name": "RA"})
    assert client.post("/api/p/P02/start-empty", json={}).status_code == 200
    assert client.post("/api/p/P02/start-empty", json={}).status_code == 409  # only once
    d2 = client.get("/api/p/P02").json()
    assert d2["transcript"]["segments"] == [] and d2["transcript"]["derived_from"] == "typed by hand"
    rows = {r["id"]: r for r in client.get("/api/project").json()["participants"]}
    assert rows["P02"]["transcribed"] == "done" and rows["P02"]["has_speakers"] is False

    # lines are typed in any order and end up in time order; words get estimated times
    for start, end, text in ((6.0, 7.5, "Second line."), (1.0, 2.0, "First line here.")):
        r = client.post("/api/p/P02/op", json={"op": "add_segments", "items": [{"start": start, "end": end, "text": text}]})
        assert r.status_code == 200
    segs = r.json()["transcript"]["segments"]
    assert [(s["text"], s["start"], s["status"]) for s in segs] == [
        ("First line here.", 1.0, "human_confirmed"), ("Second line.", 6.0, "human_confirmed")]
    assert [w["text"] for w in segs[0]["words"]] == ["First", "line", "here."] and segs[0]["words"][0]["start"] == 1.0
    assert client.post("/api/p/P02/op", json={"op": "add_segments", "items": [{"start": 3, "end": 4, "text": " "}]}).status_code == 400
    hist = [json.loads(x)["action"] for x in (d / "history.jsonl").read_text(encoding="utf-8").splitlines()]
    assert hist[0] == "transcript_started_by_hand"
    assert client.post("/api/export", json={}).status_code == 200


def test_window_choices_are_remembered(client, tmp_path):  # noqa: F811
    """The window forgets everything when it closes, so the app keeps the reviewer's choices."""
    assert client.get("/api/prefs").json() == {}
    client.post("/api/prefs", json={"snd-mode": "wave"})
    client.post("/api/prefs", json={"show-video": "0", "bad": 3})
    assert UserConfig(tmp_path / "config.json").data["prefs"] == {"snd-mode": "wave", "show-video": "0"}


def test_which_computers_can_transcribe(monkeypatch):
    import platform
    import sys

    from whiscriber import firstrun

    monkeypatch.setattr(sys, "platform", "win32")
    assert firstrun.engine_possible()
    monkeypatch.setattr(sys, "platform", "darwin")
    for machine, version, ok in (("arm64", "15.1", True), ("arm64", "13.6", False), ("x86_64", "15.1", False)):
        monkeypatch.setattr(platform, "machine", lambda m=machine: m)
        monkeypatch.setattr(platform, "mac_ver", lambda v=version: (v, ("", "", ""), machine))
        assert firstrun.engine_possible() is ok
