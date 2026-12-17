"""Missing speech: lines added by hand or by listening to a stretch again."""

import pytest
from fastapi.testclient import TestClient

from whiscriber.project.editing import EditError, TranscriptEditor
from whiscriber.ui.server import UserConfig, create_app

from .test_editing import part  # noqa: F401  (fixture)


def test_add_typed_line_and_undo(part):  # noqa: F811
    ed = TranscriptEditor(part, "MK")
    ed.add_segments([{"start": 3.2, "end": 3.9, "text": "  Water  please "}])
    segs = part.transcript().segments
    new = [s for s in segs if s.text == "Water please"][0]
    assert [s.id for s in segs].index(new.id) == 1  # sorted into place by time
    assert new.status == "human_confirmed" and len(new.words) == 2
    assert new.words[0].start == 3.2 and new.words[-1].end == 3.9
    assert TranscriptEditor(part, "MK").undo() == "add_segments"
    assert all(s.text != "Water please" for s in part.transcript().segments)


def test_add_heard_lines_keep_whisper_words(part):  # noqa: F811
    TranscriptEditor(part, "MK").add_segments([
        {"start": 6.0, "end": 6.5, "text": "Second.", "words": [{"text": "Second.", "start": 6.1, "end": 6.4, "score": 0.7}]},
        {"start": 7.0, "end": 7.4, "text": "Yes", "words": [{"text": "Yes", "start": 7.0, "end": 7.4}]}])
    segs = part.transcript().segments
    a = [s for s in segs if s.text == "Second."][0]
    assert a.status == "auto" and a.words[0].start == 6.1 and a.words[0].score == 0.7
    # one undo removes the whole batch
    TranscriptEditor(part, "MK").undo()
    assert len(part.transcript().segments) == 3


@pytest.mark.parametrize("item", [{"start": 1, "end": 2, "text": " "}, {"start": 2, "end": 1, "text": "x"}])
def test_add_rejects_bad_lines(part, item):  # noqa: F811
    with pytest.raises(EditError):
        TranscriptEditor(part, "MK").add_segments([item])


def test_listen_endpoint(part, tmp_path):  # noqa: F811
    calls = []

    def fake_listener(settings, media, start, end, prompt):
        calls.append((media.name, start, end, prompt))
        return [{"start": 2.6, "end": 3.0, "text": "cows drink?", "words": []},  # end of the question line
                {"start": 4.0, "end": 4.5, "text": "Milk.", "words": []},
                {"start": 6.0, "end": 6.4, "text": "Second.", "words": []}]

    (tmp_path / "x.mp4").write_bytes(b"")  # the fixture's recording
    src = part.source().model_copy(update={"original_path": str(tmp_path / "x.mp4")})
    from whiscriber.project.store import write_json_atomic

    write_json_atomic(part.dir / "source.json", src)
    c = TestClient(create_app("secret", part.project.root, UserConfig(tmp_path / "c.json"), listener=fake_listener))
    c.headers["X-Token"] = "secret"
    c.post("/api/reviewer", json={"name": "MK"})

    r = c.post("/api/p/P01/listen", json={"start": 3.5, "end": 7.0})
    assert r.status_code == 200
    lines = r.json()["lines"]
    assert [ln["duplicate"] for ln in lines] == [True, True, False]  # already there: a piece of a line, "Milk."
    assert calls[0][1] == pytest.approx(3.2) and "What do cows drink?" in calls[0][3]
    assert c.post("/api/p/P01/listen", json={"start": 3, "end": 3.1}).status_code == 400

    r = c.post("/api/p/P01/op", json={"op": "add_segments", "items": [lines[2]]})
    assert r.status_code == 200 and any(s["text"] == "Second." for s in r.json()["transcript"]["segments"])


def test_pcm_endpoint_for_the_sound_view(part, tmp_path):  # noqa: F811
    import math
    import struct
    import wave

    from whiscriber.project.store import write_json_atomic

    wav = tmp_path / "tone.wav"  # 2 s: silence, then a tone from 1.0 s
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000)
        w.writeframes(b"".join(struct.pack("<h", 0 if i < 16000 else int(8000 * math.sin(i / 5)))
                               for i in range(32000)))
    write_json_atomic(part.dir / "source.json", part.source().model_copy(update={"original_path": str(wav)}))
    c = TestClient(create_app("secret", part.project.root, UserConfig(tmp_path / "c.json")))
    c.headers["X-Token"] = "secret"
    r = c.get("/api/p/P01/pcm?start=0.5&end=1.5")
    assert r.status_code == 200 and len(r.content) == 16000 * 2
    import numpy as np

    x = np.frombuffer(r.content, "<i2")
    assert abs(x[:7900]).max() == 0 and abs(x[8100:]).max() > 7000  # the tone starts at 1.0 s
