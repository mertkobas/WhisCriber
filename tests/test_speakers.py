"""Speaker separation is optional: skip it in Setup, add speakers to finished transcripts later."""

import copy
import json
import time
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient

from whiscriber.pipeline.convert import raw_to_transcript, speakers_from_transcript
from whiscriber.pipeline.speakers import SpeakerRunner, apply_turns, has_speakers
from whiscriber.project.editing import TranscriptEditor
from whiscriber.project.models import SourceFile
from whiscriber.project.store import Project, write_json_atomic
from whiscriber.ui.server import UserConfig, create_app

from .test_editing import RAW

TURNS = [{"start": 0.8, "end": 3.1, "speaker": "SPEAKER_00"}, {"start": 3.9, "end": 4.6, "speaker": "SPEAKER_01"},
         {"start": 4.9, "end": 5.5, "speaker": "SPEAKER_00"}]


@pytest.fixture
def bare(tmp_path):
    """A recording transcribed without speaker separation."""
    raw = copy.deepcopy(RAW)
    for s in raw["segments"]:
        s.pop("speaker")
        for w in s["words"]:
            w.pop("speaker")
    proj = Project.create(tmp_path / "proj", diarize=False)
    d = proj.new_participant_dir("P01")
    write_json_atomic(d / "source.json", SourceFile(original_path="x.mp4", file_name="x.mp4", sha256="0",
                                                    size_bytes=1, duration_s=10, container="mp4"))
    p = proj.participant("P01")
    p.write_raw_transcript(raw)
    t = raw_to_transcript(raw, "en")
    write_json_atomic(p.transcript_path, t)
    write_json_atomic(p.speakers_path, speakers_from_transcript(t))
    return p


@contextmanager
def fake_diarizer(project, log):
    yield lambda media: TURNS


def test_add_speakers_keeps_text_times_and_codes(bare):
    TranscriptEditor(bare, "MK").edit_text("s0002", "Water.")
    TranscriptEditor(bare, "MK").code_answer("s0002", "Q1")
    before = bare.transcript()
    assert not has_speakers(before) and bare.speakers().speakers == {}

    r = SpeakerRunner(bare.project, fake_diarizer, echo=lambda m: None).run()
    assert r["done"] == ["P01"] and r["failed"] == {}
    after = bare.transcript()
    assert [s.speaker for s in after.segments] == ["SPEAKER_00", "SPEAKER_01", "SPEAKER_00"]
    assert all(w.speaker == s.speaker for s in after.segments for w in s.words)
    assert [(s.id, s.text, s.start, s.end, s.status) for s in after.segments] == [
        (s.id, s.text, s.start, s.end, s.status) for s in before.segments]
    assert bare.flags().answers["Q1"].text == "Water."
    assert sorted(bare.speakers().speakers) == ["SPEAKER_00", "SPEAKER_01"]
    assert json.loads((bare.dir / "speaker_turns.json").read_text(encoding="utf-8"))["turns"] == TURNS
    # roles work afterwards, and a second run has nothing left to do
    TranscriptEditor(bare, "MK").set_role("SPEAKER_01", "Participant")
    assert SpeakerRunner(bare.project, fake_diarizer, echo=lambda m: None).run()["done"] == []
    assert bare.speakers().speakers["SPEAKER_01"].role == "Participant"


def test_existing_labels_are_never_replaced(bare):
    TranscriptEditor(bare, "MK").add_speaker()
    label = next(iter(bare.speakers().speakers))
    TranscriptEditor(bare, "MK").set_segment_speaker("s0003", label)
    TranscriptEditor(bare, "MK").set_role(label, "Other")
    apply_turns(bare, TURNS)
    t = bare.transcript()
    assert [s.speaker for s in t.segments] == ["SPEAKER_00", "SPEAKER_01", label]
    assert bare.speakers().speakers[label].role == "Other"


def test_skip_in_setup_and_add_later(bare, tmp_path):
    app = create_app("secret", bare.project.root, UserConfig(tmp_path / "config.json"))
    c = TestClient(app)
    c.headers["X-Token"] = "secret"
    assert c.get("/api/options").json()["speakers_default"] is True
    assert c.post("/api/setup/speakers", json={"skip": True}).json() == {"speakers_skipped": True}
    assert c.get("/api/options").json()["speakers_default"] is False
    assert UserConfig(tmp_path / "config.json").data["skip_speakers"] is True  # remembered

    row = c.get("/api/project").json()["participants"][0]
    assert row["transcribed"] == "done" and row["has_speakers"] is False
    assert c.post("/api/settings", json={"diarize": True}).json()["diarize"] is True

    app.state.job.diarizer = fake_diarizer
    assert c.post("/api/add-speakers", json={}).status_code == 200
    for _ in range(100):
        j = c.get("/api/job").json()
        if not j["running"]:
            break
        time.sleep(0.05)
    assert j["kind"] == "speakers" and j["error"] is None and j["summary"]["done"] == ["P01"]
    assert c.get("/api/project").json()["participants"][0]["has_speakers"] is True

    # a new project follows the Setup choice unless the box is ticked
    r = c.post("/api/create", json={"name": "No speakers", "parent": str(tmp_path / "new")})
    assert r.status_code == 200 and c.get("/api/project").json()["settings"]["diarize"] is False
