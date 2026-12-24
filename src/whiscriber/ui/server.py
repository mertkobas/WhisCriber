"""Local HTTP API for the review UI (FastAPI).

Only listens on 127.0.0.1, and every /api request must carry a random
per-session token, so other programs or web pages on this computer cannot
read or change project data.
"""

from __future__ import annotations

import json
import os
import secrets
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .. import __version__, firstrun
from ..engines.media import MEDIA_EXTENSIONS, MediaError
from ..project.categories import recategorize
from ..project.editing import EditError, TranscriptEditor
from ..project.metadata import import_metadata, load_metadata, read_csv_rows
from ..project.questions import (keep_ids, match_row_ids, parse_questions, parse_questions_text,
                                 protocol_from_rows, questions_to_text, rows_from_file)
from ..project.models import now_iso
from ..project.store import (Participant, Project, ProjectError, looks_like_cloud_folder, resolve_project_root,
                             safe_folder_name, write_json_atomic)
from ..project.presence import Presence
from ..project.codes import codes_from_rows, codes_to_text, parse_codes_text
from ..project.targets import find_hits, parse_targets_text, targets_from_rows, targets_to_rows, targets_to_text

STATIC = Path(__file__).parent / "static"
CONFIG_PATH = Path(os.environ.get("WHISCRIBER_CONFIG", Path.home() / ".whiscriber" / "config.json"))

# Operations the UI may call on TranscriptEditor, with their argument names.
OPS: dict[str, tuple[str, ...]] = {
    "edit_text": ("seg_id", "text"),
    "confirm": ("seg_id",),
    "set_times": ("seg_id", "start", "end"),
    "split": ("seg_id", "char_offset"),
    "add_segments": ("items",),
    "merge_with_next": ("seg_id",),
    "delete": ("seg_id",),
    "set_segment_speaker": ("seg_id", "speaker"),
    "add_speaker": (),
    "set_role": ("speaker", "role"),
    "merge_speakers": ("source", "target"),
    "set_review_status": ("status",),
    "use_vocal_onset": ("seg_id",),
    "code_answer": ("seg_id", "qid"),
    "code_words": ("qid", "refs"),
    "code_question": ("qid", "seg_id", "refs"),
    "confirm_answer": ("qid",),
    "set_outcome": ("qid", "outcome"),
    "set_category": ("qid", "category"),
    "set_participant_id": ("value",),
    "tag": ("code", "seg_id", "refs", "remove"),
    "undo": (),
}


class UserConfig:
    """Per-user settings (not project data): recent projects, reviewer name."""

    def __init__(self, path: Path = CONFIG_PATH):
        self.path = path
        try:
            self.data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.data = {}
        self.data.setdefault("recent_projects", [])
        self.data.setdefault("reviewer", "")
        # How this computer is used: "review" (only reviewing projects transcribed elsewhere: no engine
        # or models needed), "transcribe", or None = not asked yet.
        self.data.setdefault("role", None)
        self.data.setdefault("project_info", {})  # path -> what the opening page shows about a recent project
        self.data.setdefault("media_folders", [])  # where recordings were found on this computer
        self.data.setdefault("prefs", {})  # what the reviewer switched on or off in the window
        self.data.setdefault("skip_speakers", False)  # Setup: "I don't need to know who is speaking"

    def save(self):
        write_json_atomic(self.path, self.data)

    def add_recent(self, root: Path):
        r = [p for p in self.data["recent_projects"] if Path(p) != root]
        self.data["recent_projects"] = [str(root)] + r[:9]
        self.note(root, opened=now_iso(), save=False)
        self.data["project_info"] = {k: v for k, v in self.data["project_info"].items()
                                     if k in self.data["recent_projects"]}
        self.save()

    def remove_recent(self, root: Path):
        """Take a project off the opening page. The project itself is not touched."""
        self.data["recent_projects"] = [p for p in self.data["recent_projects"] if Path(p) != root]
        self.data["project_info"].pop(str(root), None)
        self.save()

    def note(self, root: Path, save: bool = True, **info):
        """Remember name / counts of a project for the opening page (saved only when they change)."""
        cur = self.data["project_info"].setdefault(str(root), {})
        if any(cur.get(k) != v for k, v in info.items()):
            cur.update(info)
            if save:
                self.save()

    def recent(self) -> list[dict]:
        out = []
        for p in self.data["recent_projects"]:
            if not (Path(p) / "project.json").exists():
                continue  # moved or deleted (or on a drive that is not connected)
            info = self.data["project_info"].get(p, {})
            if "name" not in info:  # opened with an older version: read just the name
                try:
                    info = {**info, "name": json.loads((Path(p) / "project.json").read_text(encoding="utf-8"))["name"]}
                except (OSError, ValueError, KeyError):
                    pass
            out.append({"path": p, "name": Path(p).name, **info})
        return out


class TranscriptionJob:
    """Runs the batch queue in a background thread so the UI stays usable."""

    def __init__(self, engine_factory=None):
        self.engine_factory = engine_factory  # (settings, questions, log) -> TranscriptionEngine; tests use a fake
        self.diarizer = None  # see pipeline.speakers.SpeakerRunner; tests use a fake
        self.thread: threading.Thread | None = None
        self.cancel = threading.Event()
        self.lines: deque[str] = deque(maxlen=300)
        self.progress: dict = {}
        self.summary: dict | None = None
        self.error: str | None = None
        self.started: float | None = None
        self.finished: float | None = None
        self.kind = "transcribe"

    @property
    def running(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def start(self, project: Project, retry_failed: bool = False, kind: str = "transcribe"):
        """kind: "transcribe" or "flag" (find answers). Only one job at a time - they share the GPU."""
        if self.running:
            raise ProjectError("Another run (transcription or answer finding) is still in progress.")
        self.cancel.clear()
        self.lines.clear()
        self.kind = kind
        self.progress, self.summary, self.error = {}, None, None
        self.started, self.finished = time.time(), None
        target = {"transcribe": self._run, "flag": self._run_flag, "speakers": self._run_speakers}[kind]
        self.thread = threading.Thread(target=target, args=(project, retry_failed), daemon=True)
        self.thread.start()

    def start_share(self, project: Project, parent: Path, reviewer: str, ids: list[str], **options):
        """Make a copy of the project for a second reviewer (project/sharing.py)."""
        if self.running:
            raise ProjectError("Another run (transcription or answer finding) is still in progress.")
        self.cancel.clear()
        self.lines.clear()
        self.kind = "share"
        self.progress, self.summary, self.error = {"stage": "share", "done": 0, "total": len(ids)}, None, None
        self.started, self.finished = time.time(), None
        self.thread = threading.Thread(target=self._run_share, args=(project, parent, reviewer, ids, options), daemon=True)
        self.thread.start()

    def _run_share(self, project: Project, parent: Path, reviewer: str, ids: list[str], options: dict):
        from ..project.sharing import make_review_copy

        try:
            self.summary = make_review_copy(project, parent, reviewer, ids, echo=self._log,
                                            progress=self._on_progress, cancel=self.cancel, **options)
        except ProjectError as e:
            self.error = str(e)
            self._log(f"ERROR: {e}")
        except Exception as e:  # noqa: BLE001 - reported to the UI
            self.error = f"{type(e).__name__}: {e}"
            self._log(f"ERROR: {self.error}")
        finally:
            self.finished = time.time()

    def _run_flag(self, project: Project, _unused: bool):
        try:
            from ..pipeline.flagging import FlagRunner

            self._log("Finding answers…")
            r = FlagRunner(project, echo=self._log, progress=self._on_progress, cancel=self.cancel).run()
            self.summary = {"done": r["done"], "failed": {}, "suggested": r["suggested"],
                            "kept_human": r["kept_human"], "not_found": r["not_found"],
                            "llm": r["llm"], "llm_problem": r["llm_problem"], "cancelled": self.cancel.is_set()}
            self._log(f"Finished: {r['suggested']} suggestion(s) to review, {r['kept_human']} answer(s) you "
                      f"already coded were kept ({r['seconds']} s).")
        except Exception as e:  # noqa: BLE001 - reported to the UI
            self.error = f"{type(e).__name__}: {e}"
            self._log(f"ERROR: {self.error}")
        finally:
            self.finished = time.time()

    def _run_speakers(self, project: Project, _unused: bool):
        try:
            from ..pipeline.speakers import SpeakerRunner

            r = SpeakerRunner(project, self.diarizer, echo=self._log, progress=self._on_progress,
                              cancel=self.cancel).run()
            self.summary = {"done": r["done"], "failed": r["failed"], "cancelled": self.cancel.is_set()}
            self._log("Stopped." if self.cancel.is_set() else
                      f"Finished: speakers added to {len(r['done'])} recording(s), {len(r['failed'])} failed "
                      f"({r['seconds']} s).")
        except Exception as e:  # noqa: BLE001 - reported to the UI
            self.error = f"{type(e).__name__}: {e}"
            self._log(f"ERROR: {self.error}")
        finally:
            self.finished = time.time()

    def _log(self, msg: str):
        for line in str(msg).splitlines() or [""]:
            if line.strip():
                self.lines.append(line)

    def _on_progress(self, stage, done, total, pid):
        self.progress = {"stage": stage, "done": done, "total": total, "participant": pid}

    def _run(self, project: Project, retry_failed: bool):
        try:
            self._log("Loading transcription engine (first time can take a minute)…")
            from ..pipeline.batch import BatchRunner

            factory = self.engine_factory
            settings = project.settings.transcription
            if factory is None:
                from ..engines.whisperx_engine import WhisperXEngine as factory

                if settings.diarize and not firstrun.diarization_ready():
                    # optional and not set up on this computer: transcribe anyway, speakers can be added later
                    settings = settings.model_copy(update={"diarize": False})
                    self._log("Speaker separation is not set up on this computer (see Setup), so these "
                              "recordings are transcribed without speaker labels. Everything else is the same; "
                              "speakers can be added later without transcribing again.")
            engine = factory(settings, project.settings.questions, log=self._log)
            s = BatchRunner(project, engine, echo=self._log, progress=self._on_progress, cancel=self.cancel).run(
                retry_failed=retry_failed)
            self.summary = {"done": s.done, "failed": s.failed, "skipped": s.skipped_complete,
                            "gave_up": s.gave_up, "cancelled": s.cancelled, "minutes": round(s.seconds / 60, 1)}
            self._log("Stopped." if s.cancelled else
                      f"Finished: {len(s.done)} transcribed, {len(s.failed)} failed, "
                      f"{len(s.skipped_complete)} already done ({s.seconds / 60:.1f} min).")
        except Exception as e:  # noqa: BLE001 - reported to the UI
            self.error = f"{type(e).__name__}: {e}"
            self._log(f"ERROR: {self.error}")
        finally:
            self.finished = time.time()

    def state(self) -> dict:
        return {"running": self.running, "kind": self.kind, "cancelling": self.running and self.cancel.is_set(),
                "lines": list(self.lines)[-120:], "progress": self.progress, "summary": self.summary,
                "error": self.error, "started": self.started, "finished": self.finished}


LANGUAGES = [("en", "English"), ("de", "German"), ("tr", "Turkish"), ("es", "Spanish"), ("fr", "French"),
             ("nl", "Dutch"), ("it", "Italian"), ("pt", "Portuguese"), ("pl", "Polish"), ("ru", "Russian"),
             ("ar", "Arabic"), ("zh", "Chinese"), ("ja", "Japanese"), ("ko", "Korean"), ("da", "Danish"),
             ("fi", "Finnish"), ("el", "Greek"), ("he", "Hebrew"), ("hu", "Hungarian"), ("cs", "Czech"),
             ("uk", "Ukrainian"), ("hi", "Hindi"), ("fa", "Persian"), ("vi", "Vietnamese")]
MODELS = [("large-v3", "large-v3 - most accurate (recommended)"),
          ("large-v3-turbo", "large-v3-turbo - faster, slightly less accurate"),
          ("medium", "medium - for weaker computers"), ("small", "small - fastest, least accurate")]


def display_name(p: Participant, meta: dict, id_col: str | None) -> str:
    """Participant ID typed in the app > metadata CSV ID column > folder name."""
    return p.info().participant_id or (meta.get(p.id, {}).get(id_col) if id_col else None) or p.id


def participant_row(p: Participant, meta: dict, id_col: str | None, n_questions: int = 0) -> dict:
    src = p.source()
    proc = p.processing()
    stages = proc.stages
    if p.transcript_path.exists():
        transcribed = "done"
    elif any(s.status == "failed" for s in stages.values()):
        transcribed = "failed"
    elif any(s.status == "running" for s in stages.values()):
        transcribed = "running"
    else:
        transcribed = "pending"
    row: dict[str, Any] = {
        "id": p.id, "file_name": src.file_name, "duration_s": src.duration_s,
        "display_name": display_name(p, meta, id_col),
        "transcribed": transcribed, "questions": n_questions,
        "coded": sum(1 for a in p.flags().answers.values() if a.status == "human_confirmed"),
        "suggested": sum(1 for a in p.flags().answers.values() if a.status != "human_confirmed"),
        "review_status": None, "speakers": 0, "roles_assigned": 0, "has_video": src.video is not None,
        "has_speakers": False,
        # the recording itself (reviewing plays the copy in the project; transcribing needs the recording)
        "source_found": Path(src.original_path).exists(),
    }
    if transcribed == "done":
        t = p.transcript()
        row["review_status"] = t.review_status
        row["has_speakers"] = any(s.speaker for s in t.segments)
        if p.speakers_path.exists():
            spk = [s for s in p.speakers().speakers.values() if not s.merged_into]
            row["speakers"] = len(spk)
            row["roles_assigned"] = sum(1 for s in spk if s.role)
    return row


def create_app(token: str | None = None, project: Path | None = None,
               config: UserConfig | None = None, engine_factory=None, listener=None) -> FastAPI:
    """listener: (settings, media_path, start, end, prompt) -> lines; tests pass a fake instead of Whisper."""
    app = FastAPI(title="WhisCriber", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.token = token or secrets.token_urlsafe(24)
    app.state.config = config or UserConfig()
    app.state.project = None
    app.state.open_error = None
    app.state.window = False  # True when shown in the app's own window (see ui/app.py)
    app.state.presence = Presence()
    import atexit

    atexit.register(app.state.presence.leave)
    app.state.job = TranscriptionJob(engine_factory)
    app.state.setup = firstrun.SetupTask(firstrun.app_home() / "logs" / "setup-steps.log")
    firstrun.ensure_ffmpeg_on_path()
    lock = threading.Lock()
    listen_lock = threading.Lock()  # one "listen again" at a time (it uses the graphics card)

    def remember_media_folders(proj: Project, ids: list[str]):
        """Where recordings were found: the next project from there is found there too."""
        dirs = {str(Path(proj.participant(i).source().original_path).parent) for i in ids}
        old = app.state.config.data["media_folders"]
        app.state.config.data["media_folders"] = (sorted(dirs) + [d for d in old if d not in dirs])[:8]
        app.state.config.save()

    def open_any(path: Path) -> tuple[Project, str | None]:
        """Open a project folder, its .whiscriber file, or a whole project saved as one file (unpacked
        next to it first). Missing recordings are looked for. Returns the project and a note for the user."""
        from ..pipeline.relink import find_automatically
        from ..project.package import is_package, unpack

        notes = []
        path = Path(path)
        if is_package(path):
            root, new = unpack(path)
            notes.append(f"Unpacked into {root}." if new else f"Opened the folder it was unpacked into before: {root}.")
            path = root
        proj = open_project(path)
        try:
            r = find_automatically(proj, [d for d in app.state.config.data["media_folders"] if Path(d).is_dir()])
        except OSError:
            r = None
        if r and r["relinked"]:
            remember_media_folders(proj, r["relinked"])
            notes.append(f"Found {len(r['relinked'])} recording{'s' if len(r['relinked']) != 1 else ''} in their new place"
                         + (f" ({len(r['renamed'])} renamed)" if r["renamed"] else "") + ".")
        if r and (r["not_found"] or r["different_file"]):
            n = len(r["not_found"]) + len(r["different_file"])
            notes.append(f"{n} recording{'s were' if n != 1 else ' was'} not found: use Locate recordings… to show where.")
        return proj, " ".join(notes) or None

    def open_project(path: Path) -> Project:
        proj = Project(Path(path))
        proj.ensure_project_file()  # older projects get their <name>.whiscriber file the first time
        try:
            proj.ensure_id()
        except OSError:
            pass  # a read-only folder still opens
        app.state.project = proj
        if not app.state.job.running:
            app.state.job.finished = None  # "finished" messages belong to the project they came from
        app.state.config.add_recent(proj.root)
        app.state.config.note(proj.root, name=proj.settings.name)
        app.state.presence.enter(proj.root, app.state.config.data["reviewer"])
        return proj

    app.state.open_note = None
    app.state.pending_open = None  # a project file the Mac's Finder asked to open (see ui/app.py)
    if project:
        try:
            app.state.open_note = open_any(project)[1]
        except (ProjectError, OSError, ValueError) as e:
            # e.g. a double-clicked project file whose folder is incomplete: show the opening page instead
            app.state.open_error = f"Could not open {project}: {e}"

    @app.middleware("http")
    async def check_token(request: Request, call_next):
        if request.url.path.startswith("/api/"):
            sent = request.headers.get("x-token") or request.query_params.get("t")
            if not sent or not secrets.compare_digest(sent, app.state.token):
                return JSONResponse({"detail": "forbidden"}, status_code=403)
        response = await call_next(request)
        if not request.url.path.endswith("/media"):
            # Always load the current app files after an update; never cache project data.
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(ProjectError)
    @app.exception_handler(MediaError)
    async def project_error(_req, exc: Exception):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    def proj() -> Project:
        if app.state.project is None:
            raise HTTPException(409, "No project open")
        return app.state.project

    def participant(pid: str) -> Participant:
        try:
            return proj().participant(pid)
        except ProjectError as e:
            raise HTTPException(404, str(e))

    def participant_payload(p: Participant, coding: str | None = None, first_open: bool = False) -> dict:
        from ..pipeline.onsets import load_hints

        pr = proj()
        all_meta = load_metadata(pr)
        meta = all_meta.get(p.id, {})
        transcript = p.transcript()
        return {
            "targets": [t.model_dump() for t in pr.settings.targets],
            "target_hits": find_hits(transcript.segments, pr.settings.targets),
            # lines whose sound starts earlier than their aligned start: {line id: suggested onset}
            "onset_hints": load_hints(p, transcript.segments, compute=first_open),
            "id": p.id,
            "display_name": display_name(p, all_meta, pr.settings.metadata.id_column),
            "participant_id": p.info().participant_id,
            "questions": [q.model_dump() for q in pr.settings.questions],
            "coding": coding or None,  # None = main coding; a name = that coder's blind set
            "codings": p.codings(),
            "answers": json.loads(p.flags(coding or None).model_dump_json())["answers"],
            "codes": [c.model_dump() for c in pr.settings.codes],
            "tags": json.loads(p.flags(coding or None).model_dump_json())["tags"],
            "source": json.loads(p.source().model_dump_json()),
            "metadata": meta,
            "transcript": json.loads(transcript.model_dump_json()),
            "speakers": json.loads(p.speakers().model_dump_json())["speakers"] if p.speakers_path.exists() else {},
            "roles": pr.settings.speaker_roles,
            "has_proxy": playable(p) is not None,
            "scoring": pr.settings.scoring.model_dump(),
            "show_speakers": pr.settings.review.show_speakers,
        }

    # ----------------------------------------------------------------- session
    def take_note():
        """A message about opening the project (unpacked, recordings found), shown once."""
        note, app.state.open_note = app.state.open_note, None
        return note

    @app.get("/api/state")
    def state():
        pr = app.state.project
        return {
            "project": None if pr is None else {"name": pr.settings.name, "root": str(pr.root)},
            "reviewer": app.state.config.data["reviewer"],
            "recent": app.state.config.recent(),
            "open_error": app.state.open_error,
            "open_note": take_note(),
            "role": app.state.config.data["role"],
            "version": __version__,
            "window": app.state.window,
            "others": ping()["others"],
        }

    @app.get("/api/prefs")
    def get_prefs():
        return app.state.config.data["prefs"]

    @app.post("/api/prefs")
    def set_prefs(body: dict):
        """Remember how the window is set up (the window itself forgets everything when it closes)."""
        new = {str(k)[:40]: v for k, v in body.items() if isinstance(v, str) and len(v) < 4000}
        app.state.config.data["prefs"] = {**app.state.config.data["prefs"], **new}
        app.state.config.save()
        return app.state.config.data["prefs"]

    @app.post("/api/ping")
    def ping():
        """Called every minute while the window is open: "this project is still open here"."""
        app.state.presence.touch(app.state.config.data["reviewer"])
        return {"others": app.state.presence.others() if app.state.project is not None else []}

    @app.post("/api/role")
    def set_role(body: dict):
        role = body.get("role")
        if role not in ("review", "transcribe", None):
            raise HTTPException(400, "role must be review or transcribe")
        app.state.config.data["role"] = role
        app.state.config.save()
        return {"role": role}

    @app.post("/api/close")
    def close_project():
        """Back to the opening page (the project itself is saved all the time; nothing is lost)."""
        if app.state.job.running:
            raise HTTPException(409, "Wait until transcription has finished (or stop it) before closing the project.")
        app.state.project = None
        app.state.presence.leave()
        return {"ok": True}

    @app.post("/api/open-app")
    def open_app_path(body: dict):
        """Help menu: open the user guide or the folder with the app's log files."""
        what = body.get("what")
        if what == "guide":
            path = next((p for p in (firstrun.app_dir() / "docs" / "guide.html",) if p.exists()), None)
        elif what == "logs":
            path = firstrun.app_home() / "logs"
            path.mkdir(parents=True, exist_ok=True)
        else:
            raise HTTPException(400, "Unknown item")
        if path is None:
            raise HTTPException(404, "The user guide was not found in this installation.")
        if os.name == "nt":
            os.startfile(path)  # noqa: S606 - a file of the app itself
        else:
            import subprocess

            subprocess.Popen(["open" if os.uname().sysname == "Darwin" else "xdg-open", str(path)])
        return {"ok": True}

    @app.post("/api/recent/remove")
    def recent_remove(body: dict):
        app.state.config.remove_recent(clean_path(body.get("path")))
        return {"recent": app.state.config.recent()}

    def clean_path(v) -> Path:
        return Path(str(v or "").strip().strip('"'))

    @app.post("/api/open")
    def open_(body: dict):
        if app.state.job.running:
            raise HTTPException(409, "Wait until the transcription run has finished (or stop it) before switching projects.")
        from ..project.package import is_package

        given = clean_path(body.get("path"))
        path = given if is_package(given) else resolve_project_root(given)
        if not is_package(path) and not (path / "project.json").exists():
            raise HTTPException(400, f"No WhisCriber project in {path} (project.json not found). "
                                     "Choose the project's .whiscriber file or its folder, or create a new project.")
        with lock:
            pr, note = open_any(path)
        app.state.open_error = None
        return {"name": pr.settings.name, "root": str(pr.root), "note": note}

    @app.post("/api/pending-open")
    def pending_open():
        """A project file the Finder asked to open while the app was starting or running (Mac)."""
        path, app.state.pending_open = app.state.pending_open, None
        return {"path": path}

    @app.get("/api/package")
    def package_info():
        from ..project.package import package_size

        pr = proj()
        return {"parent": str(pr.root.parent), "size": package_size(pr, False), "size_copies": package_size(pr, True)}

    @app.post("/api/package")
    def package_save(body: dict):
        """The whole project as one file (without the recordings), to send or carry."""
        from ..project.package import save_package

        with lock:
            path = save_package(proj(), clean_path(body.get("folder")), copies=bool(body.get("copies")))
        app.state.last_saved = str(path)
        return {"path": str(path), "folder": str(path.parent), "bytes": path.stat().st_size}

    @app.get("/api/options")
    def options():
        default_parent = Path("C:/ResearchProjects") if os.name == "nt" else Path.home() / "ResearchProjects"
        from ..engines.llm import list_models

        return {"languages": LANGUAGES, "models": MODELS, "default_parent": str(default_parent),
                "speakers_default": not app.state.config.data["skip_speakers"],
                "llm_models": list_models()}

    @app.post("/api/create")
    def create(body: dict):
        if app.state.job.running:
            raise HTTPException(409, "Wait until the transcription run has finished.")
        name = str(body.get("name", "")).strip()
        parent = clean_path(body.get("parent"))
        if not name:
            raise HTTPException(400, "Give the project a name")
        if not str(parent) or not parent.is_absolute():
            raise HTTPException(400, "Choose where to save the project (a full folder path)")
        root = parent / safe_folder_name(name)
        pr = Project.create(root, name=name, language=str(body.get("language") or "en"),
                            model=str(body.get("model") or "large-v3"),
                            diarize=bool(body.get("diarize", not app.state.config.data["skip_speakers"])))
        open_project(pr.root)
        return {"name": pr.settings.name, "root": str(pr.root)}

    # ----------------------------------------------------------------- project setup
    @app.post("/api/import")
    def import_media(body: dict):
        from ..pipeline.importer import import_folder

        folder = clean_path(body.get("folder"))
        if not folder.is_dir():
            raise HTTPException(400, f"Folder not found: {folder}")
        with lock:
            rep = import_folder(proj(), folder, recursive=bool(body.get("recursive")), log=lambda m: None)
        return {"lines": rep.lines(), "added": rep.added}

    @app.post("/api/relink")
    def relink_recordings(body: dict):
        """Find the recordings again in another folder (after the project or the videos moved)."""
        from ..pipeline.relink import relink

        folder = clean_path(body.get("folder"))
        if not folder.is_dir():
            raise HTTPException(400, f"Folder not found: {folder}")
        with lock:
            r = relink(proj(), folder, recursive=bool(body.get("recursive", True)))
        if r["relinked"]:
            remember_media_folders(proj(), r["relinked"])
        return r

    @app.get("/api/questions")
    def get_questions():
        return {"text": questions_to_text(proj().settings.questions),
                "questions": [q.model_dump() for q in proj().settings.questions]}

    @app.post("/api/questions")
    def set_questions(body: dict):
        pr = proj()
        if body.get("path"):
            qs = parse_questions(clean_path(body["path"]))
        else:
            qs = parse_questions_text(str(body.get("text", "")))
        with lock:
            qs = keep_ids(pr.settings.questions, qs)
            pr.settings.questions = qs
            pr.save()
        return {"text": questions_to_text(qs), "questions": [q.model_dump() for q in qs]}

    # ----------------------------------------------------------------- target words
    def target_counts(pr: Project) -> dict:
        """How often each target occurs in the transcribed recordings (searched now, not stored)."""
        per = {t.id: 0 for t in pr.settings.targets}
        recordings = with_hits = 0
        for p in pr.participants():
            if not p.transcript_path.exists():
                continue
            recordings += 1
            hits = find_hits(p.transcript().segments, pr.settings.targets)
            with_hits += bool(hits)
            for h in hits:
                per[h["target_id"]] += 1
        return {"per_target": per, "hits": sum(per.values()), "recordings": recordings,
                "recordings_with_hits": with_hits}

    @app.get("/api/targets")
    def get_targets(counts: bool = False):
        pr = proj()
        out = {"text": targets_to_text(pr.settings.targets), "targets": [t.model_dump() for t in pr.settings.targets],
               "rows": targets_to_rows(pr.settings.targets)}
        if counts:
            out["counts"] = target_counts(pr)
        return out

    @app.post("/api/targets")
    def set_targets(body: dict):
        pr = proj()
        with lock:
            if "rows" in body:  # the table: a category and its words per row
                pr.settings.targets = targets_from_rows(body["rows"] or [], pr.settings.targets)
            else:
                pr.settings.targets = parse_targets_text(str(body.get("text", "")), pr.settings.targets)
            pr.save()
        return get_targets(counts=True)

    # ----------------------------------------------------------------- custom codes
    @app.get("/api/codes")
    def get_codes(counts: bool = False):
        pr = proj()
        out = {"text": codes_to_text(pr.settings.codes), "codes": [c.model_dump() for c in pr.settings.codes]}
        if counts:  # how often each code is used in the main coding
            per: dict[str, int] = {}
            for p in pr.participants():
                for t in p.flags().tags:
                    per[t.code] = per.get(t.code, 0) + 1
            out["counts"] = per
        return out

    @app.post("/api/codes")
    def set_codes(body: dict):
        pr = proj()
        with lock:
            if "rows" in body:  # the codes table
                in_use = {t.code for p in pr.participants() for c in [None, *p.codings()] for t in p.flags(c).tags}
                pr.settings.codes = codes_from_rows(body["rows"] or [], pr.settings.codes, reserved=in_use)
            else:
                pr.settings.codes = parse_codes_text(str(body.get("text", "")), pr.settings.codes)
            pr.save()
        return get_codes(counts=True)

    @app.post("/api/metadata/columns")
    def metadata_columns(body: dict):
        path = clean_path(body.get("path"))
        if not path.is_file():
            raise HTTPException(400, f"File not found: {path}")
        columns, rows = read_csv_rows(path)
        exts = tuple(MEDIA_EXTENSIONS)
        guess_file = next((c for c in columns if rows and sum(r.get(c, "").lower().endswith(exts) for r in rows) >= len(rows) / 2), None)
        guess_id = next((c for c in columns if c.lower() in ("id", "participant", "participant_id", "subject", "child_id", "code")), None)
        return {"columns": columns, "preview": rows[:3], "rows": len(rows),
                "guess_filename": guess_file, "guess_id": guess_id}

    @app.post("/api/metadata")
    def set_metadata(body: dict):
        with lock:
            rep = import_metadata(proj(), clean_path(body.get("path")), str(body.get("filename_column") or ""),
                                  body.get("id_column") or None)
        return {"lines": rep.lines(), "matched": len(rep.matched), "unmatched_rows": rep.unmatched_rows,
                "unmatched_files": rep.unmatched_files}

    @app.post("/api/settings")
    def set_settings(body: dict):
        pr = proj()
        allowed = {"language", "model", "min_speakers", "max_speakers", "diarize"}
        upd = {k: (v if v not in ("", None) else None) for k, v in body.items() if k in allowed}
        for k in ("min_speakers", "max_speakers"):
            if upd.get(k) is not None:
                upd[k] = int(upd[k])
        with lock:
            pr.settings.transcription = pr.settings.transcription.model_validate(
                {**pr.settings.transcription.model_dump(), **upd})
            if body.get("llm_model"):
                pr.settings.flagging.llm_model = str(body["llm_model"])
            if "llm_think" in body:
                pr.settings.flagging.llm_think = bool(body["llm_think"])
            pr.save()
        return pr.settings.transcription.model_dump()

    # ----------------------------------------------------------------- first-run setup
    def _setup_models() -> tuple[str, str, str]:
        pr = app.state.project
        if pr is None:
            return "large-v3", "gemma4:e4b", "en"
        return (pr.settings.transcription.model, pr.settings.flagging.llm_model, pr.settings.transcription.language)

    @app.get("/api/setup")
    def setup_status():
        whisper, llm_model, _lang = _setup_models()
        s = firstrun.status(whisper, llm_model)
        s["task"] = app.state.setup.state()
        s["speakers_skipped"] = bool(app.state.config.data["skip_speakers"])
        return s

    @app.post("/api/setup/speakers")
    def setup_speakers(body: dict):
        """Skip (or take up again) the optional speaker-separation step. New projects follow this choice."""
        app.state.config.data["skip_speakers"] = bool(body.get("skip"))
        app.state.config.save()
        return {"speakers_skipped": app.state.config.data["skip_speakers"]}

    @app.get("/api/setup/task")
    def setup_task():
        return app.state.setup.state()

    @app.post("/api/setup/run")
    def setup_run(body: dict):
        step = body.get("step")
        whisper, llm_model, lang = _setup_models()
        if app.state.job.running:
            raise HTTPException(409, "Wait until transcription / answer finding has finished.")
        try:
            if step == "all":
                speakers = bool(body.get("speakers", True))
                app.state.setup.start("all", firstrun.install_all, whisper, llm_model, lang, speakers,
                                      bool(body.get("answers")))
                app.state.config.data["skip_speakers"] = not speakers
                app.state.config.save()
            elif step == "engine":
                variant = body.get("variant") or firstrun.engine_status()["recommended"]
                app.state.setup.start("engine", firstrun.install_engine, variant)
            elif step == "ffmpeg":
                app.state.setup.start("ffmpeg", firstrun.install_ffmpeg)
            elif step == "speakers":
                app.state.setup.start("speakers", firstrun.install_speaker_model)
            elif step == "ollama":
                app.state.setup.start("ollama", firstrun.install_ollama)
            elif step == "ollama_model":
                app.state.setup.start("ollama_model", firstrun.pull_ollama_model, llm_model)
            elif step == "models":
                app.state.setup.start("models", firstrun.download_models, whisper, lang,
                                      not app.state.config.data["skip_speakers"])
            else:
                raise HTTPException(400, f"Unknown setup step {step!r}")
        except RuntimeError as e:
            raise HTTPException(409, str(e))
        return app.state.setup.state()

    @app.post("/api/setup/hf-token")
    def setup_hf_token(body: dict):
        token = str(body.get("token") or "").strip()
        if not token.startswith("hf_"):
            raise HTTPException(400, "A Hugging Face token starts with hf_ - copy it again from huggingface.co/settings/tokens")
        try:
            return firstrun.save_hf_token(token)
        except Exception as e:  # noqa: BLE001 - shown to the user
            raise HTTPException(400, f"The token was not accepted: {str(e).splitlines()[0][:200]}")

    # ----------------------------------------------------------------- questions table + scoring
    @app.get("/api/protocol")
    def get_protocol():
        pr = proj()
        return {"questions": [q.model_dump() for q in pr.settings.questions],
                "scoring": pr.settings.scoring.model_dump(), "review": pr.settings.review.model_dump()}

    @app.post("/api/protocol")
    def save_protocol(body: dict):
        """{"rows": [{"id"?, "label", "text", "variants", "expected": {cat id: [...]}}],
            "scoring": {"categories": [{"id", "label", "score"}], "other_label", "other",
                        "no_answer", "not_asked", "show_wordings"}}"""
        import re

        from ..project.models import AnswerCategory, ScoringSettings

        def points(v):
            if v in ("", None):
                return None
            try:
                return float(str(v).replace(",", "."))
            except ValueError:
                raise HTTPException(400, f"Points must be numbers (or empty = not scored), not {v!r}.") from None

        pr = proj()
        with lock:
            sc = pr.settings.scoring.model_dump()
            if "scoring" in body:
                b = body["scoring"] or {}
                if "categories" in b:
                    cats, seen = [], set()
                    for c in b["categories"]:
                        label = " ".join(str(c.get("label") or "").split())
                        cid = re.sub(r"[^0-9a-z_]", "", str(c.get("id") or "").lower())
                        if not label:
                            raise HTTPException(400, "Every answer column needs a name.")
                        if not cid or cid in seen or cid == "other":
                            raise HTTPException(400, f"Invalid column id {c.get('id')!r}.")
                        seen.add(cid)
                        cats.append(AnswerCategory(id=cid, label=label, score=points(c.get("score"))))
                    if not cats:
                        raise HTTPException(400, "Keep at least one answer column.")
                    sc["categories"] = [c.model_dump() for c in cats]
                for k in ("other", "no_answer", "not_asked"):
                    if k in b:
                        sc[k] = points(b[k])
                if "other_label" in b:
                    sc["other_label"] = " ".join(str(b["other_label"] or "").split()) or "Other"
                if "show_wordings" in b:
                    sc["show_wordings"] = bool(b["show_wordings"])
            scoring = ScoringSettings.model_validate(sc)
            if "rows" in body:
                pr.settings.questions = protocol_from_rows(body["rows"], pr.settings.questions, scoring.categories)
            else:  # drop expected answers of removed columns
                keep = set(scoring.ids())
                pr.settings.questions = [q.model_copy(update={"expected": {k: v for k, v in q.expected.items() if k in keep}})
                                         for q in pr.settings.questions]
            pr.settings.scoring = scoring
            pr.save()
            updated = recategorize(pr)
        return {**get_protocol(), "recategorized": updated}

    @app.post("/api/protocol/import")
    def import_protocol(body: dict):
        path = clean_path(body.get("path"))
        if not path.is_file():
            raise HTTPException(400, f"File not found: {path}")
        pr = proj()
        return {"rows": match_row_ids(rows_from_file(path, pr.settings.scoring.categories), pr.settings.questions)}

    @app.post("/api/review-settings")
    def review_settings(body: dict):
        pr = proj()
        with lock:
            if "show_speakers" in body:
                pr.settings.review.show_speakers = bool(body["show_speakers"])
            pr.save()
        return pr.settings.review.model_dump()

    # ----------------------------------------------------------------- expected answers
    @app.post("/api/expected/suggest")
    def suggest_expected(body: dict):
        """Suggestions for questions without expected answers (not saved): first from the
        bundled protocol files (examples/*.csv) when the question matches, else from the local LLM."""
        from rapidfuzz import fuzz

        from ..engines import llm
        from ..project.textnorm import norm

        pr = proj()
        known = []
        for f in sorted((Path(__file__).parents[3] / "examples").glob("*.csv")):
            try:
                known += parse_questions(f)
            except ProjectError:
                pass
        cats = pr.settings.scoring.categories
        out, used_llm = {}, False
        for q in pr.settings.questions:
            best = max(known, key=lambda k: fuzz.ratio(norm(k.text), norm(q.text)), default=None)
            if best and fuzz.ratio(norm(best.text), norm(q.text)) >= 85 and any(best.expected.get(c.id) for c in cats):
                out[q.id] = {"expected": {c.id: best.expected.get(c.id, []) for c in cats}, "source": "protocol file"}
                continue
            try:
                llm.ensure_running()
                names = "\n".join(f'- "{c.id}": {c.label}' for c in cats)
                r = llm.generate_json(pr.settings.flagging.llm_model, (
                    f'Question asked to a child: "{q.text}"\nThe researcher sorts answers into these categories:\n{names}\n'
                    "For each category, give 1-4 short answers a child might say that belong to it (single words "
                    "where possible). Many such questions are trick questions: a category called 'intuitive' usually "
                    "means the quick, typical but wrong answer."),
                    {"type": "object", "properties": {c.id: {"type": "array", "items": {"type": "string"}} for c in cats},
                     "required": [c.id for c in cats]})
                out[q.id] = {"expected": {c.id: [str(x) for x in r.get(c.id, [])][:4] for c in cats}, "source": "LLM"}
                used_llm = True
            except Exception as e:  # noqa: BLE001
                out[q.id] = {"expected": {c.id: [] for c in cats}, "source": f"no suggestion ({e})"}
        if used_llm:
            llm.unload(pr.settings.flagging.llm_model)
        return {"suggestions": out}

    # ----------------------------------------------------------------- reliability
    @app.get("/api/reliability/sources")
    def reliability_sources():
        from ..reliability import available_sources, source_label

        return {"sources": [{"id": s, "label": source_label(s, proj())} for s in available_sources(proj())]}

    @app.get("/api/onset-report")
    def onset_report_():
        """How far automatic onsets were from the onsets reviewers set by hand (from the edit history)."""
        from ..reliability.onsets import onset_report

        return onset_report(proj())

    @app.post("/api/reliability")
    def reliability(body: dict):
        from ..reliability import compare, methods_text, save_report

        pr = proj()
        a, b = str(body.get("a") or "main"), str(body.get("b") or "auto")
        if a == b:
            raise HTTPException(400, "Choose two different codings to compare.")
        r = compare(pr, a, b)
        r["methods_text"] = methods_text(r)
        if body.get("save"):
            r["saved_to"] = str(save_report(pr, r))
        return r

    # ----------------------------------------------------------------- sharing with a second reviewer
    @app.get("/api/share")
    def share_info():
        """What the Share window shows: the recordings that can be given away, and whose work was added."""
        from ..project.sharing import reviews

        pr = proj()
        meta, id_col = load_metadata(pr), pr.settings.metadata.id_column
        recs = []
        for p in pr.participants():
            if p.transcript_path.exists():
                recs.append({"id": p.id, "name": display_name(p, meta, id_col), "automatic": p.raw_path.exists(),
                             "done": p.transcript().review_status == "done",
                             "bytes": p.proxy_path.stat().st_size if p.proxy_path.exists() else 0})
        return {"recordings": recs, "reviews": reviews(pr), "parent": str(pr.root.parent),
                "has_metadata": pr.metadata_path.exists()}

    @app.post("/api/share/copy")
    def share_copy(body: dict):
        from ..project.sharing import copy_folder_name

        pr = proj()
        parent, reviewer = clean_path(body.get("parent")), " ".join(str(body.get("reviewer") or "").split())
        ids = [str(x) for x in body.get("ids") or []]
        # the mistakes a person can make are told right away, in the window they are made in
        if not reviewer:
            raise HTTPException(400, "Give the second reviewer's name or initials.")
        if not body.get("parent") or not parent.is_absolute():
            raise HTTPException(400, "Choose the folder where the review copy should be saved.")
        if looks_like_cloud_folder(parent):
            raise HTTPException(400, "That is a cloud folder (OneDrive, Dropbox, …). The copy contains the recordings, "
                                     "so choose a local folder, a USB stick or your lab's own drive.")
        if not ids:
            raise HTTPException(400, "Tick at least one recording.")
        if (parent / copy_folder_name(pr, reviewer)).exists():
            raise HTTPException(400, f"“{copy_folder_name(pr, reviewer)}” exists already in that folder. Choose another "
                                     "folder, or another reviewer name.")
        app.state.job.start_share(pr, parent, reviewer, ids, transcript=str(body.get("transcript") or "auto"),
                                  metadata=bool(body.get("metadata")), as_zip=bool(body.get("zip")))
        return app.state.job.state()

    @app.post("/api/share/send")
    def share_send(body: dict):
        """Second reviewer: save my work as one small file for the project's owner."""
        from ..project.sharing import save_review

        with lock:
            return save_review(proj(), str(body.get("reviewer") or ""))

    @app.post("/api/share/check")
    def share_check(body: dict):
        from ..project.sharing import check_review

        return check_review(proj(), clean_path(body.get("path")))

    @app.post("/api/share/add")
    def share_add(body: dict):
        """Project's owner: add a second reviewer's file, kept apart from the main coding."""
        from ..project.sharing import add_review

        with lock:
            return add_review(proj(), clean_path(body.get("path")), body.get("reviewer"))

    @app.post("/api/scheme/save")
    def scheme_save():
        from ..project.sharing import save_scheme

        path = save_scheme(proj())
        return {"path": str(path), "folder": str(path.parent)}

    @app.post("/api/scheme/load")
    def scheme_load(body: dict):
        """Use another project's questions, answers, target words and codes here. check=true: only look."""
        from ..project.sharing import load_scheme, read_scheme

        pr = proj()
        d = read_scheme(clean_path(body.get("path")))
        if body.get("check"):
            return {"project": d.get("project"), **{k: len(d.get(k) or []) for k in ("questions", "targets", "codes")}}
        with lock:
            return load_scheme(pr, d)

    # ----------------------------------------------------------------- export
    @app.post("/api/export")
    def export(body: dict):
        from ..export import ExportOptions, export_project

        pr = proj()
        opt = ExportOptions.from_dict(body.get("options"))
        if "words" in body:  # older callers
            opt.qa_words = bool(body["words"])
        if not (opt.answers or opt.formats or opt.qa_words or opt.all_words or (opt.targets and pr.settings.targets)
                or (opt.codes and pr.settings.codes)):
            raise HTTPException(400, "Choose at least one thing to export.")
        with lock:
            r = export_project(pr, options=opt)
        return {"folder": str(r.folder), "participants": r.participants, "skipped": r.skipped,
                "not_reviewed": r.not_reviewed,
                "files": [str(f.relative_to(r.folder)) for f in r.files]}

    @app.post("/api/reveal")
    def reveal(body: dict):
        """Open a folder of the current project (or the review copy just made) in Explorer/Finder."""
        pr = proj()
        path = clean_path(body.get("path")).resolve()
        made = (app.state.job.summary or {}).get("path") if app.state.job.kind == "share" else None
        saved = getattr(app.state, "last_saved", None)
        if saved and path == Path(saved).resolve().parent:
            pass
        elif made and path in (Path(made).resolve(), Path(made).resolve().parent):
            path = path if path.is_dir() else path.parent
        elif not path.is_dir() or pr.root.resolve() not in (path, *path.parents):
            raise HTTPException(400, "Can only open folders inside the project")
        if os.name == "nt":
            os.startfile(path)  # noqa: S606 - local folder of the user's own project
        else:
            import subprocess

            subprocess.Popen(["open" if os.uname().sysname == "Darwin" else "xdg-open", str(path)])
        return {"ok": True}

    # ----------------------------------------------------------------- transcription job
    @app.post("/api/transcribe")
    def transcribe(body: dict):
        if app.state.job.engine_factory is None and not firstrun.engine_status()["installed"]:
            raise HTTPException(409, "The transcription engine is not installed yet - open Setup (top right) first.")
        if app.state.setup.running:
            raise HTTPException(409, "Wait until the setup step has finished.")
        app.state.job.start(proj(), retry_failed=bool(body.get("retry_failed")))
        return app.state.job.state()

    @app.post("/api/find-answers")
    def find_answers(body: dict):
        pr = proj()
        if not pr.settings.questions:
            raise HTTPException(400, "Add the questions first (step 3).")
        app.state.job.start(pr, kind="flag")
        return app.state.job.state()

    @app.post("/api/add-speakers")
    def add_speakers(body: dict):
        """Speaker separation for recordings that were transcribed without it (no new transcription)."""
        if app.state.job.diarizer is None:
            if not firstrun.engine_status()["installed"]:
                raise HTTPException(409, "The transcription engine is not installed yet - open Setup (top right) first.")
            if not firstrun.diarization_ready():
                raise HTTPException(409, "Speaker separation is not set up on this computer yet. Open Setup (top "
                                         "right) and install it there.")
        if app.state.setup.running:
            raise HTTPException(409, "Wait until the setup step has finished.")
        app.state.job.start(proj(), kind="speakers")
        return app.state.job.state()

    @app.get("/api/job")
    def job():
        return app.state.job.state()

    @app.post("/api/job/cancel")
    def job_cancel():
        app.state.job.cancel.set()
        return app.state.job.state()

    @app.post("/api/reviewer")
    def set_reviewer(body: dict):
        name = str(body.get("name", "")).strip()
        if not name:
            raise HTTPException(400, "Enter a name or initials")
        app.state.config.data["reviewer"] = name
        app.state.config.save()
        return {"reviewer": name}

    # ----------------------------------------------------------------- project
    @app.get("/api/project")
    def project_info():
        pr = proj()
        meta = load_metadata(pr)
        id_col = pr.settings.metadata.id_column
        rows = [participant_row(p, meta, id_col, len(pr.settings.questions)) for p in pr.participants()]
        app.state.config.note(pr.root, name=pr.settings.name, recordings=len(rows),
                              transcribed=sum(r["transcribed"] == "done" for r in rows),
                              reviewed=sum(r["review_status"] == "done" for r in rows))
        return {
            "name": pr.settings.name, "root": str(pr.root),
            "project_file": (lambda f: f.name if f else None)(pr.project_file()),
            "language": pr.settings.transcription.language,
            "settings": pr.settings.transcription.model_dump(),
            "flagging": pr.settings.flagging.model_dump(),
            "scoring": pr.settings.scoring.model_dump(),
            "review": pr.settings.review.model_dump(),
            "metadata": {"file": pr.metadata_path.exists(), **pr.settings.metadata.model_dump()},
            "job_running": app.state.job.running,
            "roles": pr.settings.speaker_roles,
            "questions": [q.model_dump() for q in pr.settings.questions],
            "targets": [t.model_dump() for t in pr.settings.targets],
            "codes": [c.model_dump() for c in pr.settings.codes],
            "id_column": id_col,
            "review_copy": pr.settings.review_copy.model_dump() if pr.settings.review_copy else None,
            "participants": rows,
        }

    @app.post("/api/roles")
    def add_role(body: dict):
        pr = proj()
        role = str(body.get("role", "")).strip()
        if not role:
            raise HTTPException(400, "Role name is empty")
        with lock:
            if role not in pr.settings.speaker_roles:
                pr.settings.speaker_roles.append(role)
                pr.save()
        return {"roles": pr.settings.speaker_roles}

    # ----------------------------------------------------------------- participant
    @app.get("/api/p/{pid}")
    def get_participant(pid: str, coding: str | None = None):
        p = participant(pid)
        if not p.transcript_path.exists():
            raise HTTPException(409, f"{pid} is not transcribed yet")
        return participant_payload(p, coding, first_open=True)

    @app.post("/api/p/{pid}/start-empty")
    def start_empty(pid: str):
        """Transcribe this recording by hand: an empty transcript the reviewer adds lines to.
        (It can still be transcribed automatically later; the typed transcript is then kept.)"""
        from ..engines.media import make_proxy
        from ..project.models import Speakers, Transcript

        p = participant(pid)
        reviewer = app.state.config.data["reviewer"].strip()
        if not reviewer:
            raise HTTPException(400, "Reviewer name is required (it is recorded in the history).")
        if app.state.job.running:
            raise HTTPException(409, "Wait until the running job has finished.")
        with lock:
            if p.transcript_path.exists():
                raise HTTPException(409, f"{pid} already has a transcript.")
            if not p.proxy_path.exists():
                try:
                    make_proxy(p.source(), p.proxy_path)
                except (MediaError, OSError) as e:
                    raise HTTPException(400, "The playback copy of this recording could not be made (is the "
                                             f"recording still at {p.source().original_path}, and is ffmpeg "
                                             f"installed?): {str(e)[-300:]}") from None
            write_json_atomic(p.transcript_path, Transcript(language=proj().settings.transcription.language,
                                                            segments=[], derived_from="typed by hand"))
            if not p.speakers_path.exists():
                write_json_atomic(p.speakers_path, Speakers())
            p.append_history(f"human:{reviewer}", "transcript_started_by_hand")
        return {"ok": True}

    @app.get("/api/p/{pid}/media")
    def media(pid: str):
        p = participant(pid)
        path = playable(p)
        if path is None:
            raise HTTPException(404, "No playback copy in the project, and the recording itself was not found")
        import mimetypes

        kind = "video/mp4" if path == p.proxy_path else mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        return FileResponse(path, media_type=kind)  # supports Range requests (seeking)

    def playable(p: Participant) -> Path | None:
        """What the window plays: the playback copy, or else the recording itself if a window can play
        its kind of file (a project saved as one file without the copies)."""
        if p.proxy_path.exists():
            return p.proxy_path
        orig = Path(p.source().original_path)
        ok = {".mp4", ".m4v", ".mov", ".m4a", ".mp3", ".wav", ".aac", ".webm"}
        return orig if orig.suffix.lower() in ok and orig.exists() else None

    pcm_cache: dict[str, Any] = {}  # participant id -> 16 kHz int16 samples (last two recordings)
    pcm_lock = threading.Lock()

    @app.get("/api/p/{pid}/pcm")
    def pcm(pid: str, start: float, end: float):
        """start..end of the recording's sound as 16 kHz mono 16-bit samples (little endian),
        for the sound view (waveform / spectrogram) and for hearing single frames."""
        import numpy as np
        from fastapi.responses import Response

        from ..engines.media import decode_audio

        p = participant(pid)
        with pcm_lock:
            if pid not in pcm_cache:
                # the playback copy: exactly the sound that plays with the video
                src = p.proxy_path if p.proxy_path.exists() else Path(p.source().original_path)
                if not src.exists():
                    raise HTTPException(404, f"Recording not found: {src}")
                samples = decode_audio(src)
                pcm_cache[pid] = (np.clip(samples, -1, 1) * 32767).astype("<i2")
                while len(pcm_cache) > 2:
                    pcm_cache.pop(next(iter(pcm_cache)))
            data = pcm_cache[pid]
        a, b = max(0, int(start * 16000)), max(0, int(end * 16000))
        return Response(data[a:b].tobytes(), media_type="application/octet-stream")

    @app.post("/api/p/{pid}/listen")
    def listen_again(pid: str, body: dict):
        """Run Whisper again on start..end only. Returns the lines it heard; nothing is changed
        until the reviewer adds them (op add_segments)."""
        from rapidfuzz import fuzz

        from ..project.textnorm import norm

        p = participant(pid)
        try:
            start, end = float(body["start"]), float(body["end"])
        except (KeyError, TypeError, ValueError):
            raise HTTPException(400, "Choose the stretch to listen to (from / to).") from None
        if not 0.2 <= end - start <= 120:
            raise HTTPException(400, "Choose a stretch between 0.2 seconds and 2 minutes.")
        if listener is None and not firstrun.engine_status()["installed"]:
            raise HTTPException(409, "The transcription engine is not installed yet - open Setup (top right) first.")
        if app.state.job.running:
            raise HTTPException(409, "Wait until the running job (transcription / finding answers) has finished.")
        src = p.source()
        media = Path(src.original_path)
        if not media.exists():
            if not p.proxy_path.exists():
                raise HTTPException(400, f"The recording was moved or deleted: {media}")
            media = p.proxy_path
        segs = p.transcript().segments
        # the lines just before give Whisper the context (e.g. the question that was asked)
        prompt = " ".join(x.text for x in segs if start - 30 <= x.end <= start + 0.5)[-400:]
        if not listen_lock.acquire(blocking=False):
            raise HTTPException(409, "Already listening to another stretch - wait a moment.")
        try:
            pad = 0.3
            if listener is None:
                from ..engines.whisperx_engine import listen_again as listener_fn
            else:
                listener_fn = listener
            lines = listener_fn(proj().settings.transcription, media, max(0.0, start - pad), end + pad, prompt)
        except MediaError as e:
            raise HTTPException(400, str(e)) from None
        except Exception as e:  # noqa: BLE001 - shown to the user
            raise HTTPException(500, f"Listening again failed: {type(e).__name__}: {e}") from None
        finally:
            listen_lock.release()
        def known(heard: str, line: str) -> bool:  # the same words, or a piece of that line
            return fuzz.ratio(line, heard) >= 80 or (len(heard) < len(line) and fuzz.partial_ratio(heard, line) >= 90)

        for ln in lines:  # already in the transcript? (overlaps a line with the same words)
            ln["duplicate"] = any(x.start < ln["end"] and ln["start"] < x.end and known(norm(ln["text"]), norm(x.text))
                                  for x in segs)
        return {"lines": lines, "start": start, "end": end}

    @app.post("/api/p/{pid}/op")
    def op(pid: str, body: dict):
        name = body.get("op")
        if name not in OPS:
            raise HTTPException(400, f"Unknown operation {name!r}")
        reviewer = app.state.config.data["reviewer"]
        coding = body.get("coding") or None
        p = participant(pid)
        with lock:
            try:
                ed = TranscriptEditor(p, reviewer, coding=coding)
                args = {k: body.get(k) for k in OPS[name] if k in body}
                result = getattr(ed, name)(**args)
            except (EditError, ValueError) as e:
                raise HTTPException(400, str(e))
        payload = participant_payload(p, coding)
        payload["result"] = result
        return payload

    app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")
    return app
