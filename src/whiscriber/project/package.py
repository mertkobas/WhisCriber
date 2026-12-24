"""A whole project as one file, to send or carry (like an ELAN file).

The file has the same .whiscriber name as the small file that points to a project folder, but
holds the project itself: its settings, questions and codes, every transcript (automatic and
corrected), the review progress, the coded answers and codes, the edit history and independent
reviewers' work. The recordings are not in it; optionally the playback copies are.

Opening the file unpacks it into a folder next to it, where WhisCriber keeps working (saving into
one big file after every change would risk the whole project when a computer crashes). Then the
recordings are looked for automatically (pipeline/relink.py).
"""

from __future__ import annotations

import json
import re
import shutil
import zipfile
from pathlib import Path

from .models import now_iso
from .store import (PROJECT_EXT, Project, ProjectError, looks_like_cloud_folder, read_json, safe_folder_name,
                    write_json_atomic)

MANIFEST = "whiscriber-package.json"
UNPACKED = "unpacked-from.json"  # in a folder that came from a package: which one
_P = r"participants/[^/]+"
ALLOWED = re.compile("^(" + "|".join([
    r"project\.json", r"metadata\.csv",
    _P + r"/(source|processing|raw_transcript|transcript|speakers|flags|info|onset_hints)\.json",
    _P + r"/history\.jsonl", _P + r"/(codings|auto_codes)/[^/]+\.json", _P + r"/proxy\.mp4",
    r"reviews/[^/]+/review\.json", r"reviews/[^/]+/[^/]+/(transcript|speakers|flags)\.json",
    r"reviews/[^/]+/[^/]+/history\.jsonl",
]) + ")$")


def is_package(path: Path) -> bool:
    path = Path(path)
    return path.is_file() and path.suffix.lower() == PROJECT_EXT and zipfile.is_zipfile(path)


def _members(project: Project, copies: bool) -> list[str]:
    root = project.root
    names = []
    for f in sorted(root.rglob("*")):
        if not f.is_file():
            continue
        rel = f.relative_to(root).as_posix()
        if ALLOWED.match(rel) and (copies or not rel.endswith("proxy.mp4")) and "/_" not in rel:
            names.append(rel)
    return names


def package_size(project: Project, copies: bool) -> int:
    return sum((project.root / n).stat().st_size for n in _members(project, copies))


def save_package(project: Project, folder: Path, copies: bool = False) -> Path:
    """Write <folder>/<name>.whiscriber. A package of the same project there is replaced."""
    folder = Path(folder)
    if not str(folder).strip() or not folder.is_absolute() or not folder.is_dir():
        raise ProjectError("Choose an existing folder to save the file in.")
    root = project.root.resolve()
    if root in (folder.resolve(), *folder.resolve().parents):
        raise ProjectError("Choose a folder outside the project folder (for example the folder it is in).")
    project.ensure_id()
    base = safe_folder_name(project.settings.name)
    target, n = folder / f"{base}{PROJECT_EXT}", 1
    while target.exists() and _package_id(target) != project.settings.id:
        n += 1
        target = folder / f"{base} ({n}){PROJECT_EXT}"
    manifest = {"whiscriber_package": 1, "id": project.settings.id, "name": project.settings.name,
                "saved": now_iso(), "copies": copies}
    tmp = target.with_name(target.name + ".unfinished")
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as z:
            z.writestr(MANIFEST, json.dumps(manifest, ensure_ascii=False, indent=2))
            for name in _members(project, copies):
                z.write(project.root / name, name,
                        compress_type=zipfile.ZIP_STORED if name.endswith(".mp4") else zipfile.ZIP_DEFLATED)
        tmp.replace(target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return target


def _manifest(z: zipfile.ZipFile) -> dict:
    m = json.loads(z.read(MANIFEST))
    if m.get("whiscriber_package") != 1 or not isinstance(m.get("name"), str):
        raise ValueError
    return m


def _package_id(path: Path) -> str | None:
    try:
        with zipfile.ZipFile(path) as z:
            return _manifest(z).get("id")
    except (OSError, KeyError, ValueError, zipfile.BadZipFile):
        return None


def unpack(path: Path) -> tuple[Path, bool]:
    """Unpack a package into a folder next to it. Returns (project folder, unpacked now). Opening the
    same file again opens that folder again, so nothing done there is lost."""
    path = Path(path)
    try:
        z = zipfile.ZipFile(path)
        m = _manifest(z)
    except (OSError, KeyError, ValueError, zipfile.BadZipFile):
        raise ProjectError(f"{path.name} is not a WhisCriber project file, or it is damaged.") from None
    with z:
        if looks_like_cloud_folder(path.parent):
            raise ProjectError(f"{path.name} is in a cloud folder (OneDrive, iCloud, Dropbox, …). Projects must stay "
                               "on this computer: move the file to a local folder first, then open it.")
        stamp = {"id": m.get("id"), "saved": m.get("saved"), "file": path.name}
        base = safe_folder_name(m["name"])
        for n in range(1, 100):
            dest = path.parent / (base if n == 1 else f"{base} ({n})")
            if not dest.exists():
                break
            try:
                if {k: v for k, v in read_json(dest / UNPACKED).items() if k in stamp} == stamp:
                    return dest, False  # opened before: keep working in the same folder
            except (OSError, ValueError, AttributeError):
                pass
        else:
            raise ProjectError(f"Too many folders named {base} next to {path.name}.")
        infos = [i for i in z.infolist() if i.filename != MANIFEST]
        bad = [i.filename for i in infos if not ALLOWED.match(i.filename) or ".." in i.filename.split("/")
               or any(part != safe_folder_name(part) for part in i.filename.split("/"))]
        if bad or not any(i.filename == "project.json" for i in infos):
            raise ProjectError(f"{path.name} contains things a WhisCriber project never has ({', '.join(bad[:3])}). "
                               "It was not opened.")
        need = sum(i.file_size for i in infos)
        if shutil.disk_usage(path.parent).free < need + 50 * 2**20:
            raise ProjectError(f"Not enough space next to {path.name}: unpacking needs {need / 2**30:.1f} GB.")
        tmp = dest.with_name(dest.name + ".unfinished")
        shutil.rmtree(tmp, ignore_errors=True)
        try:
            for i in infos:
                target = tmp.joinpath(*i.filename.split("/"))
                target.parent.mkdir(parents=True, exist_ok=True)
                with z.open(i) as src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out, 1 << 20)
                if target.suffix == ".json":
                    json.loads(target.read_text(encoding="utf-8"))  # damaged files never reach a project
            Project(tmp)  # checks project.json
            write_json_atomic(tmp / UNPACKED, {**stamp, "unpacked": now_iso()})
            tmp.rename(dest)
        except (ValueError, OSError) as e:
            shutil.rmtree(tmp, ignore_errors=True)
            if isinstance(e, ProjectError):
                raise
            raise ProjectError(f"{path.name} is damaged ({e}). It was not opened.") from None
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)
            raise
    return dest, True
