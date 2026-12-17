"""Optional participant metadata from a CSV file.

One column holds the full original filename (with extension); every other
column (ID, condition, session, ...) is kept as-is. Nothing fails silently:
rows without a matching file and files without a row are both reported.
"""

from __future__ import annotations

import csv
import io
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from .store import Project, ProjectError


@dataclass
class MetadataReport:
    columns: list[str]
    matched: dict[str, str] = field(default_factory=dict)  # participant id -> filename
    unmatched_rows: list[str] = field(default_factory=list)  # filenames in CSV with no media
    unmatched_files: list[str] = field(default_factory=list)  # imported media with no CSV row
    duplicate_rows: list[str] = field(default_factory=list)
    case_only_matches: list[str] = field(default_factory=list)

    def lines(self) -> list[str]:
        out = [f"Metadata: {len(self.matched)} file(s) matched, columns: {', '.join(self.columns)}"]
        if self.case_only_matches:
            out.append(f"  matched ignoring upper/lower case: {', '.join(self.case_only_matches)}")
        if self.unmatched_rows:
            out.append(f"  ! {len(self.unmatched_rows)} CSV row(s) have no matching media file:")
            out += [f"      {r}" for r in self.unmatched_rows]
        if self.unmatched_files:
            out.append(f"  ! {len(self.unmatched_files)} media file(s) have no CSV row:")
            out += [f"      {f}" for f in self.unmatched_files]
        if self.duplicate_rows:
            out.append(f"  ! filename listed more than once (first row used): {', '.join(self.duplicate_rows)}")
        return out


def read_csv_rows(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    """Read a CSV saved by Excel or anything else: handles BOM, ; or , or tab."""
    raw = Path(path).read_bytes()
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    columns = [c.strip() for c in (reader.fieldnames or [])]
    rows = [{(k or "").strip(): (v or "").strip() for k, v in r.items()} for r in reader]
    rows = [r for r in rows if any(r.values())]
    return columns, rows


def load_metadata(project: Project) -> dict[str, dict[str, str]]:
    """participant id -> metadata row (empty if no metadata imported)."""
    col = project.settings.metadata.filename_column
    if not col or not project.metadata_path.exists():
        return {}
    _, rows = read_csv_rows(project.metadata_path)
    by_name = {}
    for r in rows:
        by_name.setdefault(r.get(col, "").lower(), r)
    out = {}
    for p in project.participants():
        row = by_name.get(p.source().file_name.lower())
        if row:
            out[p.id] = row
    return out


def import_metadata(project: Project, csv_path: Path, filename_column: str,
                    id_column: str | None = None) -> MetadataReport:
    columns, rows = read_csv_rows(csv_path)
    if filename_column not in columns:
        raise ProjectError(f"Column {filename_column!r} not found. Columns are: {', '.join(columns)}")
    if id_column and id_column not in columns:
        raise ProjectError(f"Column {id_column!r} not found. Columns are: {', '.join(columns)}")

    files = {p.source().file_name: p.id for p in project.participants()}
    files_lower = {k.lower(): (k, v) for k, v in files.items()}
    report = MetadataReport(columns=columns)
    seen: set[str] = set()
    for r in rows:
        name = r[filename_column]
        if name.lower() in seen:
            report.duplicate_rows.append(name)
            continue
        seen.add(name.lower())
        if name in files:
            report.matched[files[name]] = name
        elif name.lower() in files_lower:
            real, pid = files_lower[name.lower()]
            report.matched[pid] = real
            report.case_only_matches.append(name)
        else:
            report.unmatched_rows.append(name)
    report.unmatched_files = sorted(f for f, pid in files.items() if pid not in report.matched)

    shutil.copyfile(csv_path, project.metadata_path)
    project.settings.metadata.filename_column = filename_column
    project.settings.metadata.id_column = id_column
    project.save()
    return report
