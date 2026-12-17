"""M1 tests. The batch queue is exercised with a fake engine (no GPU needed)."""

import json
import subprocess
from contextlib import contextmanager
from pathlib import Path

import pytest

from whiscriber.engines.base import TranscriptionEngine
from whiscriber.pipeline.batch import MAX_ATTEMPTS, BatchRunner
from whiscriber.pipeline.importer import import_folder
from whiscriber.project.metadata import import_metadata, load_metadata
from whiscriber.project.models import TranscriptionSettings
from whiscriber.project.questions import parse_questions, whisper_prompt
from whiscriber.project.store import Project, ProjectError


def make_media(path: Path, seconds=2, video=True):
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}"]
    if video:
        cmd += ["-f", "lavfi", "-i", f"color=c=gray:s=64x48:d={seconds}", "-c:v", "libx264", "-pix_fmt", "yuv420p"]
    cmd += ["-c:a", "aac", "-shortest", str(path)]
    subprocess.run(cmd, check=True)


@pytest.fixture
def media_dir(tmp_path):
    d = tmp_path / "media"
    d.mkdir()
    make_media(d / "P01.mp4")
    make_media(d / "P02.mp4", seconds=3)
    make_media(d / "P03.m4a", video=False)
    (d / "notes.txt").write_text("not media")
    return d


@pytest.fixture
def project(tmp_path):
    return Project.create(tmp_path / "proj", name="Test")


class FakeEngine(TranscriptionEngine):
    name = "fake"
    stages = ("asr", "align")

    def __init__(self, fail=None, crash_on=None, settings=None, questions=None, log=None):
        super().__init__(settings or TranscriptionSettings(), questions or [], log=log or (lambda m: None))
        self.fail = fail or {}  # (stage, file_name) -> number of times to fail
        self.crash_on = crash_on
        self.loads = []

    @contextmanager
    def load_stage(self, stage):
        self.loads.append(stage)

        def run(media_path, previous):
            key = (stage, media_path.name)
            if key == self.crash_on:
                raise KeyboardInterrupt  # simulates the process dying mid-file
            if self.fail.get(key, 0) > 0:
                self.fail[key] -= 1
                raise RuntimeError(f"boom {key}")
            segs = previous["segments"] if previous else [
                {"start": 0.0, "end": 1.0, "text": f" hello from {media_path.stem}"}]
            if stage == "align":
                segs = [dict(s, words=[{"word": "hello", "start": 0.1, "end": 0.4, "score": 0.9}],
                             speaker="SPEAKER_00") for s in segs]
            return {"segments": segs}

        yield run

    def finalize(self, outputs):
        return {"segments": outputs["align"]["segments"], "language": "en", "engine": {"name": "fake"}}


# --- project & import --------------------------------------------------------

def test_refuses_cloud_folder(tmp_path):
    with pytest.raises(ProjectError, match="cloud"):
        Project.create(tmp_path / "OneDrive" / "proj")


def test_import(project, media_dir):
    rep = import_folder(project, media_dir, log=lambda m: None)
    assert sorted(rep.added) == ["P01", "P02", "P03"]
    assert rep.skipped_non_media == ["notes.txt"]
    src = project.participant("P02").source()
    assert src.video.codec == "h264" and 2.9 < src.duration_s < 3.2
    assert project.participant("P03").source().video is None
    # re-import is a no-op
    rep2 = import_folder(project, media_dir, log=lambda m: None)
    assert rep2.added == [] and len(rep2.already_imported) == 3


def test_metadata_matching(project, media_dir, tmp_path):
    import_folder(project, media_dir, log=lambda m: None)
    csv = tmp_path / "meta.csv"
    # Excel-style: semicolons, BOM, one case mismatch, one missing file, one duplicate
    csv.write_text("﻿File;ID;Condition\nP01.mp4;101;A\np02.MP4;102;B\nP99.mp4;199;A\nP01.mp4;dup;A\n",
                   encoding="utf-8")
    rep = import_metadata(project, csv, "File", "ID")
    assert set(rep.matched) == {"P01", "P02"}
    assert rep.case_only_matches == ["p02.MP4"]
    assert rep.unmatched_rows == ["P99.mp4"]
    assert rep.unmatched_files == ["P03.m4a"]
    assert rep.duplicate_rows == ["P01.mp4"]
    meta = load_metadata(Project(project.root))
    assert meta["P01"]["Condition"] == "A" and meta["P02"]["ID"] == "102"
    with pytest.raises(ProjectError, match="not found"):
        import_metadata(project, csv, "Filename")


def test_questions_txt(tmp_path):
    f = tmp_path / "q.txt"
    f.write_text("# protocol\n1. What do cows drink?\n2) Who makes presents? | who makes the presents\n\n")
    qs = parse_questions(f)
    assert [q.id for q in qs] == ["Q1", "Q2"]
    assert qs[0].text == "What do cows drink?"
    assert qs[1].variants == ["who makes the presents"]
    prompt, hot = whisper_prompt(qs, "initial_prompt")
    assert prompt.startswith("What do cows drink?") and hot is None
    assert whisper_prompt(qs, "off") == (None, None)


# --- batch queue ---------------------------------------------------------------

def test_batch_happy_path(project, media_dir):
    import_folder(project, media_dir, log=lambda m: None)
    eng = FakeEngine()
    s = BatchRunner(project, eng, echo=lambda m: None).run()
    assert sorted(s.done) == ["P01", "P02", "P03"]
    assert eng.loads == ["asr", "align"]  # each model loaded once for the whole batch
    p = project.participant("P01")
    assert p.proxy_path.exists()
    t = p.transcript()
    assert t.segments[0].id == "s0001" and t.segments[0].status == "auto"
    assert t.segments[0].text == "hello from P01"
    assert "SPEAKER_00" in p.speakers().speakers
    history = [json.loads(l) for l in p.history_path.read_text(encoding="utf-8").splitlines()]
    assert [h["action"] for h in history] == ["raw_transcript_created", "transcript_initialized",
                                              "speakers_initialized"]
    # Second run: nothing to do, raw transcript untouched
    raw_before = p.raw_path.read_bytes()
    s2 = BatchRunner(project, FakeEngine(), echo=lambda m: None).run()
    assert s2.done == [] and len(s2.skipped_complete) == 3
    assert p.raw_path.read_bytes() == raw_before


def test_raw_never_overwritten(project, media_dir):
    import_folder(project, media_dir, log=lambda m: None)
    BatchRunner(project, FakeEngine(), echo=lambda m: None).run()
    with pytest.raises(ProjectError):
        project.participant("P01").write_raw_transcript({"segments": []})


def test_one_failure_does_not_stop_batch_and_is_retried(project, media_dir):
    import_folder(project, media_dir, log=lambda m: None)
    eng = FakeEngine(fail={("asr", "P02.mp4"): 1})
    s = BatchRunner(project, eng, echo=lambda m: None).run()
    assert sorted(s.done) == ["P01", "P03"] and "P02" in s.failed
    p2 = project.participant("P02")
    assert "boom" in p2.error_log_path.read_text(encoding="utf-8")
    assert p2.processing().stages["asr"].status == "failed"
    # next run retries automatically and succeeds
    s2 = BatchRunner(project, eng, echo=lambda m: None).run()
    assert s2.done == ["P02"]


def test_gives_up_after_max_attempts_until_retry_failed(project, media_dir):
    import_folder(project, media_dir, log=lambda m: None)
    eng = FakeEngine(fail={("align", "P01.mp4"): 99})
    for _ in range(MAX_ATTEMPTS):
        BatchRunner(project, eng, echo=lambda m: None).run(only=["P01"])
    s = BatchRunner(project, eng, echo=lambda m: None).run(only=["P01"])
    assert s.gave_up == ["P01"]
    eng.fail.clear()
    s = BatchRunner(project, eng, echo=lambda m: None).run(only=["P01"], retry_failed=True)
    assert s.done == ["P01"]


def test_stop_after_current_file(project, media_dir):
    import threading

    import_folder(project, media_dir, log=lambda m: None)
    cancel = threading.Event()
    seen = []

    def progress(stage, done, total, pid):
        seen.append((stage, pid))
        if stage == "asr" and done == 1:  # user presses Stop while file 2 is being transcribed
            cancel.set()

    s = BatchRunner(project, FakeEngine(), echo=lambda m: None, progress=progress, cancel=cancel).run()
    assert s.cancelled and s.done == []
    assert not (project.root / ".batch.lock").exists()
    done_asr = [p.id for p in project.participants() if p.processing().stages.get("asr", None)
                and p.processing().stages["asr"].status == "done"]
    assert len(done_asr) == 2  # file 2 was allowed to finish; file 3 never started
    assert all(p.processing().stages.get("asr") is None or p.processing().stages["asr"].status != "running"
               for p in project.participants())  # nothing left half-done
    s2 = BatchRunner(project, FakeEngine(), echo=lambda m: None).run()
    assert sorted(s2.done) == ["P01", "P02", "P03"]


def test_resumes_after_crash(project, media_dir):
    import_folder(project, media_dir, log=lambda m: None)
    with pytest.raises(KeyboardInterrupt):
        BatchRunner(project, FakeEngine(crash_on=("align", "P02.mp4")), echo=lambda m: None).run()
    # asr finished for everyone before the crash; P01 align done; P02 left "running"
    assert project.participant("P02").processing().stages["align"].status == "running"
    assert not (project.root / ".batch.lock").exists()
    eng = FakeEngine()
    s = BatchRunner(project, eng, echo=lambda m: None).run()
    assert eng.loads == ["align"]  # asr not repeated
    assert sorted(s.done) == ["P01", "P02", "P03"]
