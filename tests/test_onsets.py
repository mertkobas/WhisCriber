"""Onsets to check: a suggestion from the sound, and the report on hand-set onsets."""

import numpy as np

from whiscriber.engines.timing import FRAME, sound_onset
from whiscriber.pipeline.onsets import compute_hints, hints_path, load_hints
from whiscriber.project.editing import TranscriptEditor
from whiscriber.reliability.onsets import onset_report

from .test_editing import part  # noqa: F401  (fixture)
from .test_server import client  # noqa: F401  (fixture)


def db_with_sound(spans, seconds=10.0, floor=-60.0, level=-20.0):
    db = np.full(int(seconds / FRAME), floor)
    for a, b in spans:
        db[int(round(a / FRAME)):int(round(b / FRAME))] = level
    return db


def test_sound_onset():
    db = db_with_sound([(4.88, 5.6)])
    assert sound_onset(db, 5.0) == 4.88  # sound starts 120 ms before the aligned start
    assert sound_onset(db, 4.9) is None  # only 20 ms earlier: not worth a look
    assert sound_onset(db, 4.88) is None
    assert sound_onset(db_with_sound([(4.0, 4.5), (4.88, 5.6)]), 5.0) == 4.88  # an earlier, separate sound is not part of it
    assert sound_onset(db_with_sound([(4.2, 5.6)]), 5.0) == 4.7  # looks back 0.3 s at most
    assert sound_onset(db_with_sound([(4.2, 5.6)]), 5.0, limit=4.9) == 4.9  # never before the previous line's end
    assert sound_onset(db_with_sound([]), 5.0) is None and sound_onset(db, 0.01) is None


def fake_decode(spans):
    def decode(_path):  # 16 kHz samples: noise floor with louder stretches
        rng = np.random.default_rng(0)
        x = rng.normal(0, 0.0005, 16000 * 10)
        for a, b in spans:
            x[int(a * 16000):int(b * 16000)] = rng.normal(0, 0.1, int(b * 16000) - int(a * 16000))
        return x.astype(np.float32)
    return decode


def test_hints_follow_the_reviewer(part):  # noqa: F811
    # lines start at 1.0, 4.0 and 5.0; the sound of the 2nd starts 100 ms early, of the 3rd on time
    decode = fake_decode([(1.0, 3.0), (3.9, 4.5), (5.0, 5.4)])
    assert load_hints(part, part.transcript().segments) == {} and not hints_path(part).exists()
    compute_hints(part, decode)
    assert load_hints(part, part.transcript().segments) == {"s0002": 3.9}
    # a text correction keeps the hint; setting the start by hand settles it
    TranscriptEditor(part, "MK").edit_text("s0002", "Water.")
    assert load_hints(part, part.transcript().segments) == {"s0002": 3.9}
    TranscriptEditor(part, "MK").set_times("s0002", start=3.92)
    assert load_hints(part, part.transcript().segments) == {}
    # computed again later: lines a reviewer timed by hand get no hint
    assert compute_hints(part, decode)["hints"] == {}
    TranscriptEditor(part, "MK").undo()
    assert "s0002" not in compute_hints(part, decode)["hints"]  # it was touched by hand once: left alone


def test_onset_report_and_api(client, part):  # noqa: F811
    assert client.get("/api/onset-report").json()["n"] == 0
    d = client.get("/api/p/P01").json()
    assert d["onset_hints"] == {}  # the fixture has no playable recording: reviewing works without hints
    client.post("/api/reviewer", json={"name": "MK"})
    client.post("/api/p/P01/op", json={"op": "set_times", "seg_id": "s0002", "start": 3.95})
    client.post("/api/p/P01/op", json={"op": "set_times", "seg_id": "s0002", "start": 3.91})  # settles on -90 ms
    client.post("/api/p/P01/op", json={"op": "set_times", "seg_id": "s0003", "start": 5.2})   # +200 ms
    client.post("/api/p/P01/op", json={"op": "set_times", "seg_id": "s0001", "end": 3.2})     # an end, not an onset
    r = client.get("/api/onset-report").json()
    assert (r["n"], r["recordings"], r["earlier_pct"], r["reviewers"]) == (2, 1, 50.0, {"MK": 3})
    assert r["within_50_pct"] == 0.0 and r["within_100_pct"] == 50.0 and r["within_250_pct"] == 100.0
    assert "2 transcript lines" in r["text"] and onset_report(part.project)["n"] == 2
