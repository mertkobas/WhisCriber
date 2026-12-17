"""Custom codes: the project's own coding scheme on lines and words."""

import json
import time

from whiscriber.export import ExportOptions, export_project
from whiscriber.project.codes import codes_to_text, parse_codes_text
from whiscriber.project.editing import TranscriptEditor

from .test_editing import part  # noqa: F401  (fixture)
from .test_export import read_csv
from .test_server import client  # noqa: F401  (fixture)


def ed(p, coding=None):
    return TranscriptEditor(p, "MK", coding=coding)


def with_codes(part, text="Prompted | question repeated\nOff-task"):  # noqa: F811
    part.project.settings.codes = parse_codes_text(text)
    part.project.save()


def tags(p, coding=None):
    return [(t.code, t.seg, t.i0, t.i1, t.text) for t in p.flags(coding).tags]


def test_list_keeps_ids_when_renamed():
    cs = parse_codes_text("Prompted | question repeated\n# comment\nOff-task\nprompted\n")
    assert [(c.id, c.label, c.description) for c in cs] == [("C1", "Prompted", "question repeated"), ("C2", "Off-task", "")]
    assert parse_codes_text(codes_to_text(cs), cs) == cs
    renamed = parse_codes_text("Prompted by adult\nOff-task\nGesture", cs)  # line 1 renamed, one added
    assert [(c.id, c.label) for c in renamed] == [("C1", "Prompted by adult"), ("C2", "Off-task"), ("C3", "Gesture")]
    reordered = parse_codes_text("Off-task\nPrompted", cs)
    assert [(c.id, c.label) for c in reordered] == [("C2", "Off-task"), ("C1", "Prompted")]


def test_code_lines_and_words_and_undo(part):  # noqa: F811
    with_codes(part)
    ed(part).tag("C1", "s0001")
    ed(part).tag("C2", refs=[{"seg": "s0001", "i0": 2, "i1": 3}])
    ed(part).tag("C2", refs=[{"seg": "s0002", "i0": 0, "i1": 0}])  # all words of the line = the line
    assert tags(part) == [("C1", "s0001", None, None, "What do cows drink?"), ("C2", "s0001", 2, 3, "cows drink?"),
                          ("C2", "s0002", None, None, "Milk.")]
    t = part.flags().tags[1]
    assert (t.start, t.end, t.coded_by) == (1.7, 3.0, "human:MK")
    ed(part).tag("C1", "s0001")  # the same code again takes it off
    assert [x[0:2] for x in tags(part)] == [("C2", "s0001"), ("C2", "s0002")]
    assert ed(part).undo() == "tag" and len(tags(part)) == 3
    assert ed(part).undo() == "tag" and len(tags(part)) == 2
    import pytest

    from whiscriber.project.editing import EditError

    with pytest.raises(EditError):
        ed(part).tag("C9", "s0001")


def test_codes_follow_edits(part):  # noqa: F811
    with_codes(part)
    ed(part).code_answer("s0002", "Q1")
    ed(part).tag("C1", "s0001")
    ed(part).tag("C2", refs=[{"seg": "s0001", "i0": 2, "i1": 3}])
    ed(part).tag("C2", "s0003")
    # splitting a coded line: both halves stay coded; coded words move to the half they are in
    ed(part).split("s0001", len("What do"))
    assert sorted(tags(part)) == sorted([("C1", "s0001", None, None, "What do"), ("C1", "s0004", None, None, "cows drink?"),
                                         ("C2", "s0004", 0, 1, "cows drink?"), ("C2", "s0003", None, None, "Milk?")])
    # merging: each code stays on its own words; times follow
    ed(part).merge_with_next("s0002")  # "Milk." + "Milk?"
    got = {(c, s, i0, i1, txt) for c, s, i0, i1, txt in tags(part)}
    assert ("C2", "s0002", 1, 1, "Milk?") in got and not any(s == "s0003" for _c, s, *_ in got)
    assert part.flags().answers["Q1"].text  # the answer coding was not disturbed
    # retyping text keeps the code; deleting the line removes it; undo brings both back
    ed(part).edit_text("s0002", "Milk. Water?")
    assert ("C2", "s0002", 1, 1, "Water?") in {tuple(x) for x in tags(part)}
    n = len(tags(part))
    ed(part).delete("s0002")
    assert len(tags(part)) == n - 1
    assert ed(part).undo() == "delete_segment" and len(tags(part)) == n


def test_blind_coder_has_own_codes(part):  # noqa: F811
    with_codes(part)
    ed(part).tag("C1", "s0001")
    ed(part, coding="RA").tag("C2", "s0001")
    assert [x[0] for x in tags(part)] == ["C1"] and [x[0] for x in tags(part, "RA")] == ["C2"]
    assert ed(part).undo() == "tag" and tags(part) == [] and len(tags(part, "RA")) == 1


def test_api_and_export(client, part):  # noqa: F811
    r = client.post("/api/codes", json={"text": "Prompted | question repeated\nOff-task"}).json()
    assert [c["id"] for c in r["codes"]] == ["C1", "C2"] and r["counts"] == {}
    client.post("/api/reviewer", json={"name": "MK"})
    client.post("/api/p/P01/op", json={"op": "set_role", "speaker": "SPEAKER_01", "role": "Participant"})
    d = client.post("/api/p/P01/op", json={"op": "tag", "code": "C1", "seg_id": "s0002"}).json()
    d = client.post("/api/p/P01/op", json={"op": "tag", "code": "C2", "refs": [{"seg": "s0001", "i0": 2, "i1": 2}]}).json()
    assert [(t["code"], t["seg"], t["text"]) for t in d["tags"]] == [("C1", "s0002", "Milk."), ("C2", "s0001", "cows")]
    assert len(d["codes"]) == 2 and client.get("/api/codes?counts=true").json()["counts"] == {"C1": 1, "C2": 1}
    assert len(client.get("/api/project").json()["codes"]) == 2
    d = client.post("/api/p/P01/op", json={"op": "tag", "code": "C2", "refs": [{"seg": "s0001", "i0": 2, "i1": 2}], "remove": True}).json()
    assert [t["code"] for t in d["tags"]] == ["C1"]
    client.post("/api/p/P01/op", json={"op": "undo"})

    from whiscriber.project.store import Project

    proj = Project(part.project.root)  # as saved by the app (the fixture's copy is from before the codes)
    time.sleep(1.1)
    r = export_project(proj, options=ExportOptions(formats=("json", "textgrid")))
    rows = read_csv(r.folder / "codes.csv")
    assert [(x["code"], x["text"], x["onset_s"], x["offset_s"], x["whole_line"], x["speaker"], x["coded_by"]) for x in rows] == [
        ("Off-task", "cows", "1.7", "2.2", "no", "SPEAKER_00", "MK"), ("Prompted", "Milk.", "4.0", "4.5", "yes", "Participant", "MK")]
    counts = read_csv(r.folder / "code_counts.csv")[0]
    assert (counts["n_total"], counts["n_prompted"], counts["n_off_task"], counts["seconds_prompted"], counts["seconds_off_task"]) == (
        "2", "1", "1", "0.5", "0.5")
    data = json.loads((r.folder / "transcripts" / "P01.json").read_text(encoding="utf-8"))
    assert [(c["code"], c["text"]) for c in data["codes"]] == [("Off-task", "cows"), ("Prompted", "Milk.")]
    tg = (r.folder / "transcripts" / "P01.TextGrid").read_text(encoding="utf-8")
    assert 'name = "code: Prompted"' in tg and 'name = "code: Off-task"' in tg
    time.sleep(1.1)
    assert "codes.csv" not in {f.name for f in export_project(proj, options=ExportOptions(codes=False)).files}


def test_codes_table_rows(client, part):  # noqa: F811
    """The codes dialog is a table: rows keep their id, so renaming and reordering are safe."""
    r = client.post("/api/codes", json={"rows": [{"label": " Prompted ", "description": "question  repeated"},
                                                 {"label": ""}, {"label": "Off-task"}]}).json()
    assert [(c["id"], c["label"], c["description"]) for c in r["codes"]] == [
        ("C1", "Prompted", "question repeated"), ("C2", "Off-task", "")]
    client.post("/api/reviewer", json={"name": "MK"})
    client.post("/api/p/P01/op", json={"op": "tag", "code": "C1", "seg_id": "s0002"})
    # renamed, moved below a new code, another removed: the coded line keeps its code
    r = client.post("/api/codes", json={"rows": [{"label": "Gesture"}, {"id": "C1", "label": "Prompted by adult"}]}).json()
    assert [(c["id"], c["label"]) for c in r["codes"]] == [("C3", "Gesture"), ("C1", "Prompted by adult")]
    assert r["counts"] == {"C1": 1}
    assert client.get("/api/p/P01").json()["tags"][0]["code"] == "C1"
    # two codes with the same name are refused, and nothing is changed
    bad = client.post("/api/codes", json={"rows": [{"label": "Gesture"}, {"label": "gesture"}]})
    assert bad.status_code == 400 and "own name" in bad.json()["detail"]
    assert len(client.get("/api/codes").json()["codes"]) == 2
    # a made-up or repeated id never takes over another code
    r = client.post("/api/codes", json={"rows": [{"id": "C1", "label": "A"}, {"id": "C1", "label": "B"}, {"id": "C99", "label": "C"}]}).json()
    assert [(c["id"], c["label"]) for c in r["codes"]] == [("C1", "A"), ("C4", "B"), ("C5", "C")]
    # a removed code that is still on a line never hands its id to a new code
    client.post("/api/codes", json={"rows": [{"label": "Only this"}]})
    r = client.post("/api/codes", json={"rows": [{"id": r["codes"][0]["id"], "label": "x"}, {"label": "Brand new"}]}).json()
    assert "C1" not in [c["id"] for c in r["codes"]] and client.get("/api/p/P01").json()["tags"][0]["code"] == "C1"
