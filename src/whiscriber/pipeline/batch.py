"""Crash-safe batch queue.

Order of work:
    proxy (ffmpeg, per file) -> for each engine stage: load model once,
    run it on every file that needs it, unload -> finalize per file.

Progress is saved to participants/<id>/processing.json after every file, and
every stage's output to participants/<id>/work/<stage>.json. If the computer
crashes or the window is closed, the next run simply picks up where it left
off. Failed files are retried on the next run (up to MAX_ATTEMPTS), errors are
written to participants/<id>/errors.log and logs/batch.log, and one bad file
never stops the rest of the batch.
"""

from __future__ import annotations

import logging
import os
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path

from ..engines.base import TranscriptionEngine
from ..engines.media import make_proxy
from ..project.models import ProcessingFile, now_iso
from ..project.store import Participant, Project, ProjectError, read_json, write_json_atomic
from .convert import raw_to_transcript, speakers_from_transcript
from .timing_fix import refine_raw_segments

MAX_ATTEMPTS = 3
PROXY = "proxy"
FINAL = "finalize"


@dataclass
class BatchSummary:
    done: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)
    skipped_complete: list[str] = field(default_factory=list)
    gave_up: list[str] = field(default_factory=list)
    seconds: float = 0.0
    cancelled: bool = False


class BatchCancelled(Exception):
    pass


class ProjectLock:
    """Prevents two batch runs on the same project at once."""

    def __init__(self, project: Project):
        self.path = project.root / ".batch.lock"

    def __enter__(self):
        if self.path.exists():
            try:
                pid = int(self.path.read_text().strip())
                if _pid_alive(pid):
                    raise ProjectError(f"Another transcription run (process {pid}) is using this project.")
            except ValueError:
                pass
        self.path.write_text(str(os.getpid()))
        return self

    def __exit__(self, *exc):
        self.path.unlink(missing_ok=True)


def _pid_alive(pid: int) -> bool:
    if pid == os.getpid():
        return False
    try:
        import psutil  # optional

        return psutil.pid_exists(pid)
    except ImportError:
        pass
    if os.name == "nt":
        import ctypes

        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if h:
            code = ctypes.c_ulong()
            ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
            ctypes.windll.kernel32.CloseHandle(h)
            return code.value == 259  # STILL_ACTIVE
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _logger(project: Project) -> logging.Logger:
    log = logging.getLogger(f"whiscriber.batch.{project.root}")
    if not log.handlers:
        log.setLevel(logging.INFO)
        fh = logging.FileHandler(project.logs_dir / "batch.log", encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(fh)
    return log


class BatchRunner:
    def __init__(self, project: Project, engine: TranscriptionEngine, echo=print,
                 progress=None, cancel=None):
        """progress(stage, done, total, participant) is called before each file;
        cancel is a threading.Event - when set, the run stops after the current file."""
        self.project = project
        self.engine = engine
        self.echo = echo
        self.progress = progress or (lambda *a: None)
        self.cancel = cancel
        self.flog = _logger(project)

    def _check_cancel(self):
        if self.cancel is not None and self.cancel.is_set():
            raise BatchCancelled()

    def say(self, msg: str, level=logging.INFO):
        self.echo(msg)
        self.flog.log(level, msg)

    # --- queue state ---------------------------------------------------------
    def _needs(self, p: Participant, proc: ProcessingFile, stage: str, prev: str | None) -> bool:
        st = proc.stage(stage)
        if st.status == "done":
            return False
        if st.status == "failed" and st.attempts >= MAX_ATTEMPTS:
            return False
        return prev is None or proc.stage(prev).status == "done"

    def _mark(self, p: Participant, stage: str, status: str, seconds: float | None = None,
              error: str | None = None):
        proc = p.processing()
        st = proc.stage(stage)
        if status == "running":
            st.attempts += 1
        st.status = status
        st.updated = now_iso()
        if seconds is not None:
            st.seconds = round(seconds, 1)
        st.last_error = error if status == "failed" else None
        p.save_processing(proc)

    def _fail(self, p: Participant, stage: str, t0: float, exc: BaseException, summary: BatchSummary):
        tb = traceback.format_exc()
        msg = f"{type(exc).__name__}: {exc}"
        self._mark(p, stage, "failed", time.perf_counter() - t0, msg)
        p.log_error(f"[{stage}] {msg}\n{tb}")
        self.say(f"    FAILED {p.id} [{stage}]: {msg}", logging.ERROR)
        summary.failed[p.id] = f"{stage}: {msg}"
        self.engine.recover_after_error(exc)

    # --- main ------------------------------------------------------------------
    def run(self, only: list[str] | None = None, retry_failed: bool = False) -> BatchSummary:
        with ProjectLock(self.project):
            summary = BatchSummary()
            try:
                return self._run(only, retry_failed, summary)
            except BatchCancelled:
                summary.cancelled = True
                self.say("Stopped by user. Run again to continue where it stopped.")
                return summary

    def _run(self, only, retry_failed, summary: BatchSummary) -> BatchSummary:
        t_start = time.perf_counter()
        parts = [p for p in self.project.participants() if not only or p.id in only]
        if only and len(parts) != len(set(only)):
            missing = set(only) - {p.id for p in parts}
            raise ProjectError(f"Unknown participant(s): {', '.join(sorted(missing))}")

        # Reset: failed -> pending when asked; interrupted "running" -> pending always.
        for p in parts:
            proc = p.processing()
            changed = False
            for st in proc.stages.values():
                if st.status == "running" or (retry_failed and st.status == "failed"):
                    st.status = "pending"
                    if retry_failed:
                        st.attempts = 0
                    changed = True
            if changed:
                p.save_processing(proc)

        pending = [p for p in parts if not p.raw_path.exists()]
        summary.skipped_complete = [p.id for p in parts if p.raw_path.exists()]
        if summary.skipped_complete:
            self.say(f"Already transcribed (skipped): {', '.join(summary.skipped_complete)}")
        if not pending:
            self.say("Nothing to do.")
            return summary
        self.say(f"Transcribing {len(pending)} file(s) with {self.engine.name}: stages "
                 f"{' -> '.join((PROXY,) + self.engine.stages)}")

        # 1. playback proxies (CPU only)
        self._proxies(parts)  # every participant needs a proxy, even if already transcribed

        # 2. engine stages, stage-major
        prev = None
        for stage in self.engine.stages:
            todo = [p for p in pending if self._needs(p, p.processing(), stage, prev)]
            if todo:
                self._run_stage(stage, prev, todo, summary)
            prev = stage

        # 3. finalize
        for i, p in enumerate(pending):
            self._check_cancel()
            self.progress(FINAL, i, len(pending), p.id)
            proc = p.processing()
            if all(proc.stage(s).status == "done" for s in self.engine.stages):
                t0 = time.perf_counter()
                try:
                    self._finalize(p)
                    summary.done.append(p.id)
                    summary.failed.pop(p.id, None)
                except Exception as e:
                    self._fail(p, FINAL, t0, e, summary)
            elif any(st.status == "failed" and st.attempts >= MAX_ATTEMPTS for st in proc.stages.values()):
                summary.gave_up.append(p.id)

        summary.seconds = time.perf_counter() - t_start
        return summary

    def _proxies(self, parts: list[Participant]):
        for i, p in enumerate(parts):
            if p.proxy_path.exists():
                continue
            self._check_cancel()
            self.progress(PROXY, i, len(parts), p.id)
            t0 = time.perf_counter()
            self._mark(p, PROXY, "running")
            try:
                mode = make_proxy(p.source(), p.proxy_path)
                self._mark(p, PROXY, "done", time.perf_counter() - t0)
                self.say(f"  [proxy] {p.id}: {mode} in {time.perf_counter() - t0:.1f}s")
            except Exception as e:
                # A missing proxy doesn't block transcription; it is retried next run.
                self._fail(p, PROXY, t0, e, BatchSummary())

    def _run_stage(self, stage: str, prev: str | None, todo: list[Participant], summary: BatchSummary):
        self._check_cancel()
        self.progress(stage, 0, len(todo), None)
        self.say(f"\n== {stage}: {len(todo)} file(s)")
        t_load = time.perf_counter()
        try:
            cm = self.engine.load_stage(stage)
            runner = cm.__enter__()
        except Exception as e:
            # Model failed to load: every file fails this stage (counts as one attempt).
            for p in todo:
                self._mark(p, stage, "running")
                self._fail(p, stage, t_load, e, summary)
            return
        self.say(f"  model ready in {time.perf_counter() - t_load:.1f}s")
        try:
            for i, p in enumerate(todo, start=1):
                self._check_cancel()
                self.progress(stage, i - 1, len(todo), p.id)
                src = p.source()
                t0 = time.perf_counter()
                self._mark(p, stage, "running")
                try:
                    previous = read_json(p.work_file(prev)) if prev else None
                    out = runner(Path(src.original_path), previous)
                    write_json_atomic(p.work_file(stage), out)
                    dt = time.perf_counter() - t0
                    self._mark(p, stage, "done", dt)
                    self.say(f"  [{stage}] {i}/{len(todo)} {p.id}: {src.duration_s / 60:.1f} min audio "
                             f"in {dt:.1f}s ({src.duration_s / max(dt, 0.01):.0f}x real time)")
                except Exception as e:
                    self._fail(p, stage, t0, e, summary)
        finally:
            cm.__exit__(None, None, None)

    def _finalize(self, p: Participant):
        outputs = {s: read_json(p.work_file(s)) for s in self.engine.stages}
        raw = self.engine.finalize(outputs)
        raw["created"] = now_iso()
        raw["source_sha256"] = p.source().sha256
        p.write_raw_transcript(raw)
        p.append_history(self.engine.name, "raw_transcript_created", after={
            "segments": len(raw["segments"]), "engine": raw.get("engine")})

        if not p.transcript_path.exists():
            base = raw
            timing = None
            if self.project.settings.transcription.refine_timing:
                segs, summary, changes = refine_raw_segments(p, raw)
                base = {**raw, "segments": segs}
                timing = (summary, changes)
            t = raw_to_transcript(base, self.project.settings.transcription.language)
            write_json_atomic(p.transcript_path, t)
            p.append_history("system", "transcript_initialized", after={"segments": len(t.segments)})
            if timing and (timing[1] or timing[0]["vocal_onset_suggestions"]):
                p.append_history("system", "timing_refined", after=timing[0], changes=timing[1])
                self.say(f"  [timing] {p.id}: tightened {timing[0]['segments_changed']} segment(s) stretched "
                         f"over silence; {timing[0]['vocal_onset_suggestions']} vocal-onset suggestion(s)")
            if not p.speakers_path.exists():
                spk = speakers_from_transcript(t)
                write_json_atomic(p.speakers_path, spk)
                p.append_history("system", "speakers_initialized", after=sorted(spk.speakers))
        self._mark(p, FINAL, "done")
        self.say(f"  [done] {p.id}: {len(raw['segments'])} segments")
