"""Sharing with an independent second reviewer: the copy gives nothing away, the work comes back
apart from the main coding, and the two can be compared."""

import json
import subprocess
import time
import zipfile

import pytest
from fastapi.testclient import TestClient

from whiscriber.project import sharing
from whiscriber.project.editing import TranscriptEditor
from whiscriber.project.models import Question
from whiscriber.project.store import Project, ProjectError
from whiscriber.reliability import available_sources, compare, methods_text, save_report
from whiscriber.ui.server import UserConfig, create_app

from .test_editing import part  # noqa: F401  (fixture)


@pytest.fixture
def mine(part):  # noqa: F811
    """A project in which the first reviewer has corrected and coded a recording."""
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=300:duration=10", "-c:a", "aac",
                    str(part.proxy_path)], check=True)
    proj = part.project
    proj.settings.questions = [Question(id="Q1", text="What do cows drink?", expected={"correct": ["water"], "intuitive": ["milk"]})]
    proj.save()
    e = TranscriptEditor(part, "MK")
    e.edit_text("s0002", "SECRET water.")
    TranscriptEditor(part, "MK").code_answer("s0002", "Q1")
    TranscriptEditor(part, "MK").set_review_status("done")
    i = json.loads(part.info_path.read_text(encoding="utf-8")) if part.info_path.exists() else {}
    part.info_path.write_text(json.dumps({**i, "notes": "SECRET note", "participant_id": "101"}), encoding="utf-8")
    src = json.loads(part.source_path.read_text(encoding="utf-8"))
    src["original_path"] = "C:/SECRET/place/x.mp4"
    part.source_path.write_text(json.dumps(src), encoding="utf-8")
    return Project(proj.root)


def everything(root):
    return "\n".join(f.read_text(encoding="utf-8", errors="ignore") for f in root.rglob("*") if f.is_file() and f.suffix != ".mp4")


def make(project, tmp_path, **k):
    (tmp_path / "out").mkdir(exist_ok=True)
    return sharing.make_review_copy(project, tmp_path / "out", "RA2", ["P01"], echo=lambda m: None, **k)


def test_the_copy_gives_nothing_away(mine, tmp_path):
    before = everything(mine.root)
    r = make(mine, tmp_path)
    assert r["recordings"] == 1 and not r["failed"]
    copy = Project(tmp_path / "out" / "proj - RA2")
    p = copy.participant("P01")
    assert [s.text for s in p.transcript().segments] == ["What do cows drink?", "Milk.", "Milk?"]  # automatic
    assert p.transcript().review_status == "not_started" and not p.flags().answers and p.codings() == []
    assert "SECRET" not in everything(copy.root) and "human:" not in everything(copy.root)
    assert "MK" not in p.history_path.read_text(encoding="utf-8")
    assert copy.settings.questions[0].expected["correct"] == ["water"]  # the scheme is there
    assert copy.settings.review_copy.reviewer == "RA2" and p.info().participant_id == "101" and not p.info().notes
    assert p.proxy_path.exists() and copy.project_file() is not None
    assert everything(mine.root) == before  # the first reviewer's project is not changed
    with pytest.raises(ProjectError, match="exists already"):
        make(mine, tmp_path)


def test_other_ways_to_start(mine, tmp_path):
    r = make(mine, tmp_path, transcript="none", as_zip=True)
    assert r["path"].endswith("proj - RA2.zip")
    with zipfile.ZipFile(r["path"]) as z:
        names = z.namelist()
        assert "proj - RA2/project.json" in names and "proj - RA2/participants/P01/proxy.mp4" in names
        assert json.loads(z.read("proj - RA2/participants/P01/transcript.json"))["segments"] == []
        assert not any(n.endswith("raw_transcript.json") for n in names)
    assert [f.name for f in (tmp_path / "out").iterdir()] == ["proj - RA2.zip"]  # nothing left over
    make(mine, tmp_path, transcript="corrected")
    p = Project(tmp_path / "out" / "proj - RA2").participant("P01")
    assert p.transcript().segments[1].text == "SECRET water." and not p.flags().answers
    assert {s.status for s in p.transcript().segments} == {"auto"}


def test_stopping_and_mistakes_leave_nothing_behind(mine, tmp_path):
    import threading

    stop = threading.Event()
    stop.set()
    assert make(mine, tmp_path, cancel=stop)["cancelled"]
    assert list((tmp_path / "out").iterdir()) == []
    for parent, who, ids in ((tmp_path / "OneDrive", "RA", ["P01"]), (mine.root / "x", "RA", ["P01"]),
                             (tmp_path, " ", ["P01"]), (tmp_path, "RA", ["nope"])):
        with pytest.raises(ProjectError):
            sharing.make_review_copy(mine, parent, who, ids)
    mine.participant("P01").raw_path.unlink()  # typed by hand: no automatic transcript
    with pytest.raises(ProjectError, match="typed by hand"):
        make(mine, tmp_path)
    assert list((tmp_path / "out").iterdir()) == []


def reviewer_works(copy):
    """The second reviewer splits a line (so line numbers differ) and codes the answer."""
    p = copy.participant("P01")
    TranscriptEditor(p, "RA2").split("s0001", 5)
    TranscriptEditor(p, "RA2").edit_text("s0002", "Water.")
    TranscriptEditor(p, "RA2").code_answer("s0002", "Q1")
    TranscriptEditor(p, "RA2").set_review_status("done")


def test_the_work_comes_back_and_is_compared(mine, tmp_path):
    make(mine, tmp_path)
    copy = Project(tmp_path / "out" / "proj - RA2")
    reviewer_works(copy)
    sent = sharing.save_review(copy, "RA2")
    assert sent["done"] == 1 and sent["answers"] == 1
    with zipfile.ZipFile(sent["path"]) as z:
        assert not any(n.endswith(".mp4") for n in z.namelist())

    seen = sharing.check_review(mine, sent["path"])
    assert (seen["reviewer"], seen["recordings"], seen["missing"], seen["questions_differ"]) == ("RA2", 1, [], [])
    main_before = mine.participant("P01").flags_path.read_text(encoding="utf-8")
    sharing.add_review(mine, sent["path"])
    assert mine.participant("P01").flags_path.read_text(encoding="utf-8") == main_before
    assert [r["reviewer"] for r in sharing.reviews(mine)] == ["RA2"]
    assert len(mine.participants()) == 1

    assert "review:RA2" in available_sources(mine)
    r = compare(mine, "main", "review:RA2")
    assert r["b_label"] == "Independent review by RA2"
    assert r["units"] == 1 and r["category"]["po"] == 1.0 and r["location"]["same_location"] == 1
    assert r["location"]["po"] == 1.0  # same place although the lines are numbered differently
    t = r["transcripts"]
    # "SECRET water" / "water": 1 of 7 words differs; A changed 2 of the 6 automatic words, B changed 1
    assert (t["recordings"], t["words"], t["differ"]) == (1, 7, 1) and t["agree_pct"] == 85.7
    assert (t["a_corrected"], t["b_corrected"], t["auto_words"]) == (2, 1, 6)
    assert "85.7% of the words" in methods_text(r)
    assert "TRANSCRIPTS" in (save_report(mine, r) / "summary.txt").read_text(encoding="utf-8-sig")
    assert compare(mine, "main", "auto")["transcripts"] is None

    # sending again replaces, but nothing is lost
    sharing.add_review(mine, sent["path"])
    assert len(sharing.reviews(mine)) == 1 and len(list((mine.root / "reviews" / "_replaced").iterdir())) == 1


def test_a_different_answer_elsewhere_is_seen(mine, tmp_path):
    make(mine, tmp_path)
    copy = Project(tmp_path / "out" / "proj - RA2")
    TranscriptEditor(copy.participant("P01"), "RA2").code_answer("s0003", "Q1")  # the echo "Milk?"
    sharing.add_review(mine, sharing.save_review(copy, "RA2")["path"], "Someone else")
    r = compare(mine, "main", "review:Someone else")
    assert r["location"]["same_location"] == 0 and r["location"]["po"] == 0.0 and r["category"]["po"] == 0.0
    assert r["location"]["onset_diff_mean_abs_s"] == 1.0


def test_files_that_are_not_reviews_are_refused(mine, tmp_path):
    bad = tmp_path / "x.wreview"
    bad.write_text("hello")
    with pytest.raises(ProjectError, match="not a reviewer"):
        sharing.check_review(mine, bad)
    sha = mine.participant("P01").source().sha256
    for folder, transcript in (("../../evil", "{}"), ("0", "{}"), ("0", "not json")):
        with zipfile.ZipFile(bad, "w") as z:
            z.writestr("review.json", json.dumps({"whiscriber_review": 1, "reviewer": "../../up", "recordings": [
                {"folder": folder, "id": "../../P01", "sha256": sha, "file_name": "x.mp4"}]}))
            z.writestr(f"r/{folder}/transcript.json", transcript)
        with pytest.raises(ProjectError):
            sharing.add_review(mine, bad)
    assert not [f for f in (mine.root / "reviews").rglob("*") if f.is_file()]
    assert not (mine.root.parent / "up").exists() and sharing.reviews(mine) == []


def test_coding_scheme(mine, tmp_path):
    path = sharing.save_scheme(mine)
    assert path.name == "proj - coding scheme.wscheme" and "SECRET" not in path.read_text(encoding="utf-8")
    other = Project.create(tmp_path / "other")
    n = sharing.load_scheme(other, sharing.read_scheme(path))
    assert n["questions"] == 1 and Project(other.root).settings.questions[0].expected["intuitive"] == ["milk"]
    assert sharing.read_scheme(mine.project_file() or mine.root)["questions"]  # another project works too
    # a project that was already coded cannot get other questions under the same numbers
    other.settings.questions[0].text = "Something else?"
    with pytest.raises(ProjectError, match="already has answers"):
        sharing.load_scheme(mine, sharing.scheme(other))
    with pytest.raises(ProjectError, match="not a WhisCriber coding scheme"):
        sharing.read_scheme(mine.root / "participants" / "P01" / "source.json")


def test_in_the_app(mine, tmp_path):
    app = create_app("secret", mine.root, UserConfig(tmp_path / "c.json"))
    c = TestClient(app)
    c.headers["X-Token"] = "secret"
    info = c.get("/api/share").json()
    assert info["recordings"][0] | {"bytes": 0} == {"id": "P01", "name": "101", "automatic": True, "done": True, "bytes": 0}
    out = tmp_path / "out"
    body = {"reviewer": "RA2", "parent": str(out), "ids": ["P01"]}
    for wrong in ({"reviewer": " "}, {"parent": ""}, {"ids": []}, {"parent": str(tmp_path / "Dropbox")}):
        assert c.post("/api/share/copy", json={**body, **wrong}).status_code == 400
    assert c.post("/api/share/copy", json=body).status_code == 200
    for _ in range(100):
        j = c.get("/api/job").json()
        if not j["running"]:
            break
        time.sleep(0.1)
    assert j["error"] is None and j["summary"]["recordings"] == 1
    copy = Project(out / "proj - RA2")
    reviewer_works(copy)

    ra = TestClient(create_app("secret", copy.root, UserConfig(tmp_path / "ra.json")))
    ra.headers["X-Token"] = "secret"
    assert ra.get("/api/project").json()["review_copy"]["of"] == "proj"
    sent = ra.post("/api/share/send", json={"reviewer": "RA2"}).json()

    assert c.post("/api/share/check", json={"path": sent["path"]}).json()["answers"] == 1
    assert c.post("/api/share/add", json={"path": sent["path"]}).json()["recordings"] == 1
    assert {"id": "review:RA2", "label": "Independent review by RA2"} in c.get("/api/reliability/sources").json()["sources"]
    assert c.post("/api/reliability", json={"a": "main", "b": "review:RA2"}).json()["units"] == 1
    assert c.post("/api/share/check", json={"path": "nowhere.wreview"}).status_code == 400
    path = c.post("/api/scheme/save", json={}).json()["path"]
    assert c.post("/api/scheme/load", json={"path": path, "check": True}).json()["questions"] == 1


def test_file_pickers_use_filters_windows_accepts():
    """A filter in the wrong form makes the button do nothing at all (that was the 0.9.0 bug)."""
    import re

    from webview.util import parse_file_type

    from whiscriber.ui.app import FILE_TYPES

    for types in FILE_TYPES.values():
        for t in types:
            parse_file_type(t)
    js = (__import__("pathlib").Path(__file__).parents[1] / "src/whiscriber/ui/static/app.js").read_text(encoding="utf-8")
    assert set(re.findall(r'pickFile\("(\w+)"\)', js)) <= set(FILE_TYPES)
