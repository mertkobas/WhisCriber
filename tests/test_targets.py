"""Target words: finding every occurrence, the API and the export tables."""

from whiscriber.export import export_project
from whiscriber.project.editing import TranscriptEditor
from whiscriber.project.models import Segment, Word
from whiscriber.project.targets import find_hits, parse_targets_text, targets_to_text

from .test_editing import part  # noqa: F401  (fixture)
from .test_export import read_csv
from .test_server import client  # noqa: F401  (fixture)


def seg(sid, start, text, speaker=None, timed=True):
    words = []
    for k, w in enumerate(text.split()):
        words.append(Word(text=w, start=start + k * 0.5, end=start + k * 0.5 + 0.4, score=0.9) if timed else Word(text=w))
    return Segment(id=sid, start=start, end=start + len(words) * 0.5, text=text, speaker=speaker, words=words)


def test_parse_keeps_ids_and_variants():
    ts = parse_targets_text("because | cause | 'cause\n# a comment\n\nI don't know\nBecause\n")
    assert [(t.id, t.text, t.variants) for t in ts] == [("T1", "because", ["cause", "'cause"]), ("T2", "I don't know", [])]
    again = parse_targets_text("walk*\nI don't know.\nbecause", ts)  # reordered, one new
    assert [(t.id, t.text) for t in again] == [("T3", "walk*"), ("T2", "I don't know."), ("T1", "because")]
    assert parse_targets_text(targets_to_text(ts), ts) == ts


def test_find_words_phrases_and_endings():
    segs = [seg("s0001", 1.0, "I walked home because, well,"), seg("s0002", 5.0, "I don't"),
            seg("s0003", 6.0, "know. 'Cause walking is BECAUSE.")]
    ts = parse_targets_text("because | 'cause\nI don't know\nwalk*")
    hits = find_hits(segs, ts)
    assert [(h["target_id"], h["matched"], h["start"]) for h in hits] == [
        ("T3", "walked", 1.5), ("T1", "because,", 2.5), ("T2", "I don't know.", 5.0),
        ("T1", "'Cause", 6.5), ("T3", "walking", 7.0), ("T1", "BECAUSE.", 8.0)]
    phrase = hits[2]  # runs on into the next line
    assert phrase["refs"] == [{"seg": "s0002", "i0": 0, "i1": 1}, {"seg": "s0003", "i0": 0, "i1": 0}]
    assert phrase["end"] == 6.4 and phrase["timing"] == "word"
    assert find_hits(segs, []) == [] and find_hits(segs, parse_targets_text("cow")) == []  # whole words only


def test_words_without_times_use_the_line():
    segs = [seg("s0001", 2.0, "five cows", timed=False), Segment(id="s0002", start=9, end=10, text="5 cows")]
    hits = find_hits(segs, parse_targets_text("5"))
    assert [(h["start"], h["end"], h["timing"], h["refs"]) for h in hits] == [
        (2.0, 3.0, "line", [{"seg": "s0001", "i0": 0, "i1": 0}]), (9.0, 10.0, "line", [])]


def test_api_and_review_payload(client):  # noqa: F811
    r = client.post("/api/targets", json={"text": "milk\ncows drink"}).json()
    assert [t["id"] for t in r["targets"]] == ["T1", "T2"]
    assert r["counts"] == {"per_target": {"T1": 2, "T2": 1}, "hits": 3, "recordings": 1, "recordings_with_hits": 1}
    assert len(client.get("/api/project").json()["targets"]) == 2
    d = client.get("/api/p/P01").json()
    assert [(h["target"], h["seg"], h["speaker"]) for h in d["target_hits"]] == [
        ("cows drink", "s0001", "SPEAKER_00"), ("milk", "s0002", "SPEAKER_01"), ("milk", "s0003", "SPEAKER_02")]
    # correcting the transcript changes the hits
    client.post("/api/reviewer", json={"name": "MK"})
    d = client.post("/api/p/P01/op", json={"op": "edit_text", "seg_id": "s0003", "text": "Water?"}).json()
    assert [h["seg"] for h in d["target_hits"] if h["target"] == "milk"] == ["s0002"]


def test_export_tables(part):  # noqa: F811
    proj = part.project
    assert not {f.name for f in export_project(proj).files} & {"target_words.csv", "target_counts.csv"}
    proj.settings.targets = parse_targets_text("milk\nwater\ncows drink")
    proj.save()
    TranscriptEditor(part, "MK").set_role("SPEAKER_01", "Participant")
    TranscriptEditor(part, "MK").confirm("s0002")
    import time

    time.sleep(1.1)  # exports are one folder per second
    r = export_project(proj)
    rows = read_csv(r.folder / "target_words.csv")
    assert [(x["target"], x["occurrence"], x["onset_s"], x["offset_s"], x["duration_s"]) for x in rows] == [
        ("cows drink", "1", "1.7", "3.0", "1.3"), ("milk", "1", "4.0", "4.5", "0.5"), ("milk", "2", "5.0", "5.4", "0.4")]
    assert rows[1]["speaker"] == "Participant" and rows[1]["line_checked"] == "yes" and rows[2]["line_checked"] == "no"
    assert rows[1]["matched_text"] == "Milk." and rows[1]["onset"] == "0:04.000" and rows[0]["target_number"] == "3"
    counts = read_csv(r.folder / "target_counts.csv")
    assert (counts[0]["n_total"], counts[0]["n_milk"], counts[0]["n_water"], counts[0]["n_cows_drink"]) == ("3", "2", "0", "1")


def test_category_table(client, part):  # noqa: F811
    """The dialog is a table: one row per category with its words."""
    from whiscriber.project.store import Project
    from whiscriber.project.targets import targets_from_rows, targets_to_rows

    rows = [{"category": "Drinks", "words": "milk, water; juice | squash"}, {"category": "", "words": "cows drink"},
            {"category": "Animals", "words": "cow*\nmilk"}, {"category": "Empty", "words": " , "}]
    r = client.post("/api/targets", json={"rows": rows}).json()
    assert [(t["id"], t["category"], t["text"], t["variants"]) for t in r["targets"]] == [
        ("T1", "Drinks", "milk", []), ("T2", "Drinks", "water", []), ("T3", "Drinks", "juice", ["squash"]),
        ("T4", "", "cows drink", []), ("T5", "Animals", "cow*", []), ("T6", "Animals", "milk", [])]
    assert r["rows"] == [{"category": "Drinks", "words": "milk, water, juice | squash", "ids": ["T1", "T2", "T3"]},
                         {"category": "", "words": "cows drink", "ids": ["T4"]},
                         {"category": "Animals", "words": "cow*, milk", "ids": ["T5", "T6"]}]
    assert r["counts"]["per_target"] == {"T1": 2, "T2": 0, "T3": 0, "T4": 1, "T5": 1, "T6": 2}
    d = client.get("/api/p/P01").json()
    assert {(h["target"], h["category"]) for h in d["target_hits"]} == {
        ("milk", "Drinks"), ("milk", "Animals"), ("cows drink", ""), ("cow*", "Animals")}

    # renaming a category, moving a word to another one and adding a word keeps the ids of the others
    old = Project(part.project.root).settings.targets
    new = targets_from_rows([{"category": "Beverages", "words": "water, milk, tea"}, {"category": "Animals", "words": "cow*, cows drink"}], old)
    assert [(t.id, t.category, t.text) for t in new] == [
        ("T2", "Beverages", "water"), ("T1", "Beverages", "milk"), ("T7", "Beverages", "tea"),
        ("T5", "Animals", "cow*"), ("T4", "Animals", "cows drink")]
    assert targets_to_rows(new)[0]["words"] == "water, milk, tea"

    # export: the category per occurrence, and counts per category
    proj = Project(part.project.root)
    r = export_project(proj)
    occ = read_csv(r.folder / "target_words.csv")
    assert sorted((x["category"], x["target"], x["onset_s"]) for x in occ) == sorted([
        ("", "cows drink", "1.7"), ("Animals", "cow*", "1.7"), ("Drinks", "milk", "4.0"), ("Animals", "milk", "4.0"),
        ("Drinks", "milk", "5.0"), ("Animals", "milk", "5.0")])
    counts = read_csv(r.folder / "target_counts.csv")[0]
    assert (counts["n_total"], counts["n_cat_drinks"], counts["n_cat_animals"]) == ("6", "2", "3")
