"""Locate recordings again after a project (or its videos) moved to another place or computer.

A project remembers where each recording was when it was added. Reviewing does not need the
recordings (it plays the copy inside the project), but transcribing, "listen again" and adding
speakers do. This looks in a folder for files with the same name and size and points the
project at them. Nothing is copied or changed in the recordings.
"""

from __future__ import annotations

import os
from pathlib import Path

from ..engines.media import MEDIA_EXTENSIONS
from ..project.store import Project, write_json_atomic


def missing_sources(project: Project) -> list[str]:
    return [p.id for p in project.participants() if not Path(p.source().original_path).exists()]


def relink(project: Project, folder: Path, recursive: bool = True) -> dict:
    """Returns {"relinked": [ids], "found_already": n, "not_found": [file names],
    "different_file": [file names with the same name but another size]}."""
    index: dict[str, list[Path]] = {}
    walk = os.walk(folder) if recursive else [(str(folder), [], os.listdir(folder))]
    for base, _dirs, files in walk:
        for name in files:
            if Path(name).suffix.lower() in MEDIA_EXTENSIONS:
                index.setdefault(name.lower(), []).append(Path(base) / name)
    out = {"relinked": [], "found_already": 0, "not_found": [], "different_file": []}
    for p in project.participants():
        src = p.source()
        if Path(src.original_path).exists():
            out["found_already"] += 1
            continue
        cands = index.get(src.file_name.lower(), [])
        match = next((c for c in cands if c.stat().st_size == src.size_bytes), None)
        if match is None:
            out["different_file" if cands else "not_found"].append(src.file_name)
            continue
        old = src.original_path
        src.original_path = str(match.resolve())
        write_json_atomic(p.source_path, src)
        p.append_history("system", "source_relinked", before=old, after=src.original_path)
        out["relinked"].append(p.id)
    return out
