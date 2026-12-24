"""Reading and writing a project folder.

    project/
      project.json, metadata.csv, logs/
      participants/<file_stem>/
        source.json, processing.json, proxy.mp4, work/,
        raw_transcript.json, transcript.json, speakers.json, history.jsonl

All JSON writes are atomic (write a temporary file, then rename), so a crash
or power cut can never leave a half-written file behind.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel

from .models import (Flags, ParticipantInfo, ProcessingFile, ProjectFile, SourceFile, Speakers, Transcript,
                     now_iso)

M = TypeVar("M", bound=BaseModel)

CLOUD_FOLDER_HINTS = ("onedrive", "dropbox", "google drive", "googledrive", "icloud", "box sync",
                      "library/cloudstorage", "library/mobile documents")  # the last two: macOS


class ProjectError(Exception):
    pass


def write_json_atomic(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, BaseModel):
        text = data.model_dump_json(indent=2)
    else:
        text = json.dumps(data, indent=2, ensure_ascii=False, default=_json_default)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _json_default(o: Any):
    # numpy scalars / arrays and similar
    if hasattr(o, "item"):
        return o.item()
    if hasattr(o, "tolist"):
        return o.tolist()
    return str(o)


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def read_model(path: Path, model: type[M]) -> M:
    return model.model_validate_json(path.read_text(encoding="utf-8"))


def looks_like_cloud_folder(path: Path) -> bool:
    p = str(path.resolve()).lower()
    if any(h in p for h in CLOUD_FOLDER_HINTS):
        return True
    for var in ("OneDrive", "OneDriveCommercial", "OneDriveConsumer"):
        root = os.environ.get(var)
        if root and p.startswith(str(Path(root).resolve()).lower()):
            return True
    return False


def safe_folder_name(stem: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", stem).strip(" .")
    return name or "unnamed"


class Participant:
    """One recording's folder."""

    def __init__(self, project: "Project", folder: Path):
        self.project = project
        self.dir = folder
        self.id = folder.name

    # paths
    source_path = property(lambda self: self.dir / "source.json")
    processing_path = property(lambda self: self.dir / "processing.json")
    proxy_path = property(lambda self: self.dir / "proxy.mp4")
    work_dir = property(lambda self: self.dir / "work")
    raw_path = property(lambda self: self.dir / "raw_transcript.json")
    transcript_path = property(lambda self: self.dir / "transcript.json")
    speakers_path = property(lambda self: self.dir / "speakers.json")
    flags_path = property(lambda self: self.dir / "flags.json")
    history_path = property(lambda self: self.dir / "history.jsonl")
    error_log_path = property(lambda self: self.dir / "errors.log")
    info_path = property(lambda self: self.dir / "info.json")

    def coding_path(self, coding: str | None = None) -> Path:
        """Main coding: flags.json. An independent (blind) coder's set: codings/<name>.json."""
        return self.flags_path if not coding else self.dir / "codings" / f"{safe_folder_name(coding)}.json"

    def codings(self) -> list[str]:
        d = self.dir / "codings"
        return sorted(f.stem for f in d.glob("*.json")) if d.exists() else []

    def flags(self, coding: str | None = None) -> Flags:
        path = self.coding_path(coding)
        return read_model(path, Flags) if path.exists() else Flags()

    def info(self) -> ParticipantInfo:
        return read_model(self.info_path, ParticipantInfo) if self.info_path.exists() else ParticipantInfo()

    def source(self) -> SourceFile:
        return read_model(self.source_path, SourceFile)

    def processing(self) -> ProcessingFile:
        if self.processing_path.exists():
            return read_model(self.processing_path, ProcessingFile)
        return ProcessingFile()

    def save_processing(self, p: ProcessingFile) -> None:
        write_json_atomic(self.processing_path, p)

    def work_file(self, stage: str) -> Path:
        return self.work_dir / f"{stage}.json"

    def transcript(self) -> Transcript:
        return read_model(self.transcript_path, Transcript)

    def speakers(self) -> Speakers:
        return read_model(self.speakers_path, Speakers)

    def write_raw_transcript(self, data: dict) -> None:
        """raw_transcript.json is written exactly once and never modified."""
        if self.raw_path.exists():
            raise ProjectError(f"{self.raw_path} already exists and must never be overwritten")
        write_json_atomic(self.raw_path, data)

    def append_history(self, actor: str, action: str, target: str | None = None,
                       before: Any = None, after: Any = None, **extra: Any) -> None:
        """actor: 'whisperx', 'llm', 'human:<name>', 'system'."""
        entry = {"ts": now_iso(), "actor": actor, "action": action, "target": target,
                 "before": before, "after": after, **extra}
        with open(self.history_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False, default=_json_default) + "\n")
            f.flush()
            os.fsync(f.fileno())

    def log_error(self, text: str) -> None:
        with open(self.error_log_path, "a", encoding="utf-8") as f:
            f.write(f"--- {now_iso()}\n{text.rstrip()}\n")


PROJECT_EXT = ".whiscriber"


def resolve_project_root(path: Path) -> Path:
    """A project can be named by its folder, or by a file in it: the <name>.whiscriber file
    (what a double-click in Explorer passes) or project.json."""
    path = Path(path)
    if path.is_file() and (path.suffix.lower() == PROJECT_EXT or path.name.lower() == "project.json"):
        return path.parent
    return path


class Project:
    def __init__(self, root: Path):
        self.root = resolve_project_root(root)
        self.file_path = self.root / "project.json"
        if not self.file_path.exists():
            raise ProjectError(f"No project.json in {self.root}")
        self.settings = read_model(self.file_path, ProjectFile)

    def ensure_id(self) -> str:
        """Every project gets a lasting id (older ones the first time it is needed)."""
        if not self.settings.id:
            import uuid

            self.settings.id = uuid.uuid4().hex
            self.save()
        return self.settings.id

    def project_file(self) -> Path | None:
        """The <name>.whiscriber file of this folder, if it has one (not a whole project saved as one file)."""
        import zipfile

        return next((f for f in sorted(self.root.glob(f"*{PROJECT_EXT}")) if not zipfile.is_zipfile(f)), None)

    def ensure_project_file(self) -> Path | None:
        """Give the folder a <name>.whiscriber file to open the project with (double-click, or
        "Open project" in the app). It only points at the folder: the data stays in project.json
        and participants/, so the file can be deleted or renamed without losing anything."""
        existing = self.project_file()
        if existing:
            return existing
        path = self.root / f"{safe_folder_name(self.settings.name)}{PROJECT_EXT}"
        try:
            write_json_atomic(path, {
                "whiscriber_project": 1, "name": self.settings.name,
                "note": "Open this file with WhisCriber. The project is this whole folder (project.json and "
                        "participants); keep them together."})
        except OSError:
            return None  # read-only folder: the project still opens by its folder
        return path

    @classmethod
    def create(cls, root: Path, name: str | None = None, allow_cloud_folder: bool = False,
               **transcription: Any) -> "Project":
        root = Path(root)
        if looks_like_cloud_folder(root) and not allow_cloud_folder:
            raise ProjectError(
                f"{root} looks like a cloud-synced folder (OneDrive/Dropbox/...). "
                "Participant data must stay on this machine - choose a local folder."
            )
        if (root / "project.json").exists():
            raise ProjectError(f"A project already exists in {root}")
        root.mkdir(parents=True, exist_ok=True)
        (root / "participants").mkdir(exist_ok=True)
        (root / "logs").mkdir(exist_ok=True)
        pf = ProjectFile(name=name or root.name)
        pf.transcription = pf.transcription.model_copy(update=transcription)
        write_json_atomic(root / "project.json", pf)
        pr = cls(root)
        pr.ensure_project_file()
        return pr

    def save(self) -> None:
        write_json_atomic(self.file_path, self.settings)

    @property
    def participants_dir(self) -> Path:
        return self.root / "participants"

    @property
    def logs_dir(self) -> Path:
        d = self.root / "logs"
        d.mkdir(exist_ok=True)
        return d

    @property
    def metadata_path(self) -> Path:
        return self.root / "metadata.csv"

    def participants(self) -> list[Participant]:
        if not self.participants_dir.exists():
            return []
        return [Participant(self, d) for d in sorted(self.participants_dir.iterdir())
                if (d / "source.json").exists()]

    def participant(self, pid: str) -> Participant:
        d = self.participants_dir / pid
        if not (d / "source.json").exists():
            raise ProjectError(f"Unknown participant {pid!r}")
        return Participant(self, d)

    def new_participant_dir(self, stem: str) -> Path:
        d = self.participants_dir / safe_folder_name(stem)
        d.mkdir(parents=True, exist_ok=False)
        return d
