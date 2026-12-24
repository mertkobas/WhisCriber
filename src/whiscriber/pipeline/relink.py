"""Find the recordings again after a project (or its videos) moved to another place or computer.

A project remembers where each recording was when it was added, its size and a checksum of its
content. Reviewing does not need the recordings when the project has its playback copies, but
transcribing, "listen again" and adding speakers do, and so does reviewing a project that was
saved as one file without them.

A recording counts as found when a file has the same name and size, or, if it was renamed, the
same size and the same content (checksum). Nothing is copied or changed in the recordings.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

from ..engines.media import MEDIA_EXTENSIONS, sha256
from ..project.store import Project, write_json_atomic

SKIP_DIRS = {"participants", "exports", "reviews", "logs", ".open", "node_modules", "$recycle.bin", "library",
             "system volume information", "appdata", "windows", "program files", "program files (x86)"}


def missing_sources(project: Project) -> list[str]:
    return [p.id for p in project.participants() if not Path(p.source().original_path).exists()]


def _media_files(folders, recursive: bool, deadline: float | None, max_files: int, max_depth: int):
    """Media files under the folders: [(path, size)]. Stops at the deadline or after max_files."""
    seen_dirs, out = set(), []
    for top in folders:
        top = Path(top)
        if not top.is_dir():
            continue
        top_depth = len(top.resolve().parts)
        for base, dirs, files in os.walk(top):
            here = Path(base).resolve()
            if here in seen_dirs:
                dirs[:] = []
                continue
            seen_dirs.add(here)
            deep = len(here.parts) - top_depth
            dirs[:] = [] if not recursive or deep >= max_depth else \
                [d for d in dirs if not d.startswith(".") and d.lower() not in SKIP_DIRS]
            for name in files:
                if Path(name).suffix.lower() in MEDIA_EXTENSIONS:
                    try:
                        out.append((here / name, (here / name).stat().st_size))
                    except OSError:
                        continue
            if len(out) >= max_files or (deadline and time.monotonic() > deadline):
                return out
    return out


def find_recordings(project: Project, folders, recursive: bool = True, seconds: float | None = None,
                    max_files: int = 50000, max_depth: int = 50) -> dict:
    """Look for missing recordings in these folders. Returns {"relinked": [ids], "renamed": [ids],
    "found_already": n, "not_found": [file names], "different_file": [same name, other size]}."""
    deadline = time.monotonic() + seconds if seconds else None
    out = {"relinked": [], "renamed": [], "found_already": 0, "not_found": [], "different_file": []}
    missing = []
    for p in project.participants():
        if Path(p.source().original_path).exists():
            out["found_already"] += 1
        else:
            missing.append(p)
    if not missing:
        return out
    files = _media_files(folders, recursive, deadline, max_files, max_depth)
    by_name: dict[str, list[tuple[Path, int]]] = {}
    by_size: dict[int, list[Path]] = {}
    for path, size in files:
        by_name.setdefault(path.name.lower(), []).append((path, size))
        by_size.setdefault(size, []).append(path)
    hashed: dict[Path, str] = {}
    taken: set[Path] = set()
    for p in missing:
        src = p.source()
        named = by_name.get(src.file_name.lower(), [])
        match = next((f for f, size in named if size == src.size_bytes and f not in taken), None)
        renamed = False
        if match is None:  # renamed? the same content has the same size and checksum
            for f in by_size.get(src.size_bytes, []):
                if f in taken or (deadline and time.monotonic() > deadline):
                    continue
                if f not in hashed:
                    try:
                        hashed[f] = sha256(f)
                    except OSError:
                        continue
                if hashed[f] == src.sha256:
                    match, renamed = f, True
                    break
        if match is None:
            out["different_file" if named else "not_found"].append(src.file_name)
            continue
        taken.add(match)
        old = src.original_path
        src.original_path = str(match.resolve())
        write_json_atomic(p.source_path, src)
        p.append_history("system", "source_relinked", before=old, after=src.original_path)
        out["relinked"].append(p.id)
        if renamed:
            out["renamed"].append(p.id)
    return out


def relink(project: Project, folder: Path, recursive: bool = True) -> dict:
    """Locate recordings… : the folder the user chose."""
    return find_recordings(project, [folder], recursive=recursive)


def find_automatically(project: Project, more_folders=(), seconds: float = 8.0) -> dict | None:
    """When a project is opened: look where its recordings usually are, without asking. The project
    folder, the folder it is in and the folders next to it (a few levels deep), and the folders the
    recordings were found in before on this computer. None if nothing was missing."""
    if not missing_sources(project):
        return None
    root = project.root.resolve()
    folders = [*map(Path, more_folders), root, root.parent]
    return find_recordings(project, folders, recursive=True, seconds=seconds, max_files=20000, max_depth=4)
