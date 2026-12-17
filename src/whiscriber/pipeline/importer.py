"""Import a folder of media files into a project."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from ..engines.media import MEDIA_EXTENSIONS, MediaError, probe, require_ffmpeg
from ..project.store import Project, safe_folder_name, write_json_atomic


@dataclass
class ImportReport:
    added: list[str] = field(default_factory=list)
    already_imported: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)
    skipped_non_media: list[str] = field(default_factory=list)

    def lines(self) -> list[str]:
        out = [f"Imported {len(self.added)} new file(s)."]
        if self.already_imported:
            out.append(f"  {len(self.already_imported)} already in the project (same file): {', '.join(self.already_imported)}")
        if self.conflicts:
            out.append("  ! Name clashes - a different file with the same name is already in the project:")
            out += [f"      {c}" for c in self.conflicts]
        if self.failed:
            out.append("  ! Could not read:")
            out += [f"      {k}: {v}" for k, v in self.failed.items()]
        if self.skipped_non_media:
            out.append(f"  (ignored {len(self.skipped_non_media)} non-media file(s))")
        return out


def import_folder(project: Project, folder: Path, recursive: bool = False,
                  log=print) -> ImportReport:
    require_ffmpeg()
    folder = Path(folder)
    files = sorted(folder.rglob("*") if recursive else folder.iterdir())
    existing = {p.source().sha256: p.id for p in project.participants()}
    report = ImportReport()
    for f in files:
        if not f.is_file():
            continue
        if f.suffix.lower() not in MEDIA_EXTENSIONS:
            report.skipped_non_media.append(f.name)
            continue
        log(f"  probing {f.name} ...")
        try:
            src = probe(f)
        except MediaError as e:
            report.failed[f.name] = str(e)
            continue
        if src.sha256 in existing:
            report.already_imported.append(f.name)
            continue
        pid = safe_folder_name(f.stem)
        if (project.participants_dir / pid).exists():
            # Same stem, different content (e.g. P01.mp4 and P01.wav): keep extension in the id.
            pid = safe_folder_name(f"{f.stem}_{f.suffix.lstrip('.')}")
            if (project.participants_dir / pid).exists():
                report.conflicts.append(f.name)
                continue
        d = project.new_participant_dir(pid)
        write_json_atomic(d / "source.json", src)
        existing[src.sha256] = pid
        report.added.append(pid)
    return report
