"""A project as one file, and finding its recordings again on another computer."""

import json
import shutil
import zipfile

import pytest
from fastapi.testclient import TestClient

from whiscriber.pipeline.relink import find_automatically, relink
from whiscriber.project import package
from whiscriber.project.editing import TranscriptEditor
from whiscriber.project.models import Question
from whiscriber.project.store import Project, ProjectError
from whiscriber.ui.server import UserConfig, create_app

from .test_editing import part  # noqa: F401  (fixture)


@pytest.fixture
def worked(part, tmp_path):  # noqa: F811
    """A project with a real recording somewhere, corrected and coded."""
    media = tmp_path / "Videos" / "P01.mp4"
    media.parent.mkdir()
    media.write_bytes(b"video bytes " * 1000)
    from whiscriber.engines.media import sha256

    src = json.loads(part.source_path.read_text(encoding="utf-8"))
    src.update(original_path=str(media), file_name="P01.mp4", size_bytes=media.stat().st_size, sha256=sha256(media))
    part.source_path.write_text(json.dumps(src), encoding="utf-8")
    part.proxy_path.write_bytes(b"playback copy")
    proj = part.project
    proj.settings.questions = [Question(id="Q1", text="What do cows drink?")]
    proj.save()
    TranscriptEditor(part, "MK").edit_text("s0002", "Water.")
    TranscriptEditor(part, "MK").code_answer("s0002", "Q1")
    TranscriptEditor(part, "MK").set_review_status("done")
    return Project(proj.root)


def test_one_file_holds_the_work_and_opens_elsewhere(worked, tmp_path):
    out = tmp_path / "carry"
    out.mkdir()
    path = package.save_package(worked, out)
    assert path.name == "proj.whiscriber" and package.is_package(path)
    names = zipfile.ZipFile(path).namelist()
    assert "participants/P01/transcript.json" in names and "participants/P01/history.jsonl" in names
    assert not any(n.endswith("proxy.mp4") for n in names)  # without copies by default
    assert any(n.endswith("proxy.mp4") for n in zipfile.ZipFile(package.save_package(worked, out, copies=True)).namelist())
    assert len(list(out.iterdir())) == 1  # the same project's file is replaced, not added

    # "another computer": the file and the videos, without the project folder
    other = tmp_path / "mac"
    other.mkdir()
    shutil.copy(path, other)
    shutil.copytree(tmp_path / "Videos", other / "Videos")
    shutil.rmtree(tmp_path / "Videos")
    root, new = package.unpack(other / path.name)
    assert new and root == other / "proj"
    p = Project(root).participant("P01")
    assert p.transcript().segments[1].text == "Water." and p.transcript().review_status == "done"
    assert p.flags().answers["Q1"].text == "Water."
    assert Project(root).settings.id == worked.settings.id
    assert package.unpack(other / path.name) == (root, False)  # opening it again: the same folder

    r = find_automatically(Project(root))
    assert r["relinked"] == ["P01"] and Project(root).participant("P01").source().original_path == str((other / "Videos" / "P01.mp4").resolve())
    assert find_automatically(Project(root)) is None  # nothing missing any more


def test_renamed_recordings_are_recognised(worked, tmp_path):
    (tmp_path / "Videos" / "P01.mp4").rename(tmp_path / "Videos" / "child 01 session A.mp4")
    (tmp_path / "Videos" / "other.mp4").write_bytes(b"x" * 12000)  # same size, other content
    r = relink(worked, tmp_path / "Videos")
    assert r["relinked"] == ["P01"] and r["renamed"] == ["P01"]
    assert worked.participant("P01").source().original_path.endswith("child 01 session A.mp4")


def test_foreign_or_damaged_files_are_refused(worked, tmp_path):
    bad = tmp_path / "bad.whiscriber"
    for members in ({"whiscriber-package.json": json.dumps({"whiscriber_package": 1, "name": "x"}), "project.json": "{}",
                     "../evil.txt": "x"},
                    {"whiscriber-package.json": json.dumps({"whiscriber_package": 1, "name": "x"}), "project.json": "{}",
                     "participants/P01/run.exe": "x"},
                    {"whiscriber-package.json": json.dumps({"whiscriber_package": 1, "name": "x"}), "project.json": "not json"}):
        with zipfile.ZipFile(bad, "w") as z:
            for n, v in members.items():
                z.writestr(n, v)
        with pytest.raises(ProjectError):
            package.unpack(bad)
    assert sorted(f.name for f in tmp_path.iterdir() if f.name.startswith("x")) == []
    bad.write_text("not a zip")
    assert not package.is_package(bad)
    with pytest.raises(ProjectError):
        package.save_package(worked, worked.root)  # never into the project itself


def test_in_the_app(worked, tmp_path):
    cfg = UserConfig(tmp_path / "c.json")
    c = TestClient(create_app("secret", worked.root, cfg))
    c.headers["X-Token"] = "secret"
    assert c.get("/api/package").json()["size_copies"] > c.get("/api/package").json()["size"]
    r = c.post("/api/package", json={"folder": str(tmp_path)}).json()
    assert r["path"].endswith("proj.whiscriber")

    # on "another computer": the project folder is gone, the videos were moved next to the file
    other = tmp_path / "mac"
    other.mkdir()
    shutil.move(r["path"], other / "proj.whiscriber")
    shutil.move(str(tmp_path / "Videos"), other / "Videos")
    c2 = TestClient(create_app("secret", None, UserConfig(tmp_path / "c2.json")))
    c2.headers["X-Token"] = "secret"
    o = c2.post("/api/open", json={"path": str(other / "proj.whiscriber")}).json()
    assert o["root"] == str(other / "proj") and "Unpacked" in o["note"] and "Found 1 recording" in o["note"]
    assert UserConfig(tmp_path / "c2.json").data["media_folders"] == [str((other / "Videos").resolve())]
    # no playback copy in the file: the window plays the recording itself
    assert c2.get("/api/p/P01").json()["has_proxy"]
    assert c2.get("/api/p/P01/media").content == b"video bytes " * 1000

    # the Mac's Finder asked to open a file
    c2.app.state.pending_open = "/somewhere/x.whiscriber"
    assert c2.post("/api/pending-open", json={}).json() == {"path": "/somewhere/x.whiscriber"}
    assert c2.post("/api/pending-open", json={}).json() == {"path": None}


def test_only_real_files_are_opened_from_the_finder(tmp_path):
    """macOS passes the start command's own word "app" as a file to open."""
    from whiscriber.ui.app import _finder_files

    f = tmp_path / "Study.whiscriber"
    f.write_text("{}")
    assert _finder_files(["app", str(f), str(tmp_path / "gone.whiscriber")]) == [str(f)]
