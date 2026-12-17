"""Sharing a project with an independent second reviewer, and getting their work back.

Three things can be shared:

* a review copy   - a project folder of its own for the second reviewer: the recordings to
                    watch, the questions, answers, target words and codes, and the AUTOMATIC
                    transcript. Nothing the first reviewer did is in it: no corrections, no
                    coded answers, no history, no notes.
* a review        - what the second reviewer sends back (<name>.wreview): their transcripts,
                    codes and edit history, without any video. Added to the first project it
                    is kept apart in reviews/<name>/ and can be compared under Reliability.
* a coding scheme - only the questions, answers, target words and codes (<name>.wscheme).

The automatic transcript is made again from raw_transcript.json, which is never changed.
"""

from __future__ import annotations

import json
import re
import shutil
import zipfile
from datetime import datetime
from pathlib import Path

from pydantic import ValidationError

from .metadata import load_metadata
from .models import (CustomCode, Flags, ParticipantInfo, ProcessingFile, ProjectFile, Question,
                     ReviewCopy, ScoringSettings, Speakers, StageState, TargetWord, Transcript, now_iso)
from .store import (Participant, Project, ProjectError, looks_like_cloud_folder, read_json,
                    safe_folder_name, write_json_atomic)

REVIEW_EXT = ".wreview"
SCHEME_EXT = ".wscheme"
MAX_FILE = 80 * 2**20  # no transcript or history is anywhere near this size
TRANSCRIPTS = ("auto", "corrected", "none")


class Cancelled(Exception):
    pass


# ------------------------------------------------------------------ coding scheme
def scheme(project: Project) -> dict:
    s = project.settings
    return {"whiscriber_scheme": 1, "project": s.name, "saved": now_iso(),
            "questions": [q.model_dump() for q in s.questions], "scoring": s.scoring.model_dump(),
            "targets": [t.model_dump() for t in s.targets], "codes": [c.model_dump() for c in s.codes],
            "speaker_roles": s.speaker_roles}


def save_scheme(project: Project) -> Path:
    path = project.root / "exports" / f"{safe_folder_name(project.settings.name)} - coding scheme{SCHEME_EXT}"
    write_json_atomic(path, scheme(project))
    return path


def read_scheme(path: Path) -> dict:
    """A .wscheme file, or another project's .whiscriber file / folder."""
    path = Path(path)
    root = path if path.is_dir() else path.parent
    if path.suffix.lower() in (".whiscriber", "") and (root / "project.json").exists():
        return scheme(Project(root))
    try:
        d = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(d, dict) or "whiscriber_scheme" not in d:
            raise ValueError
        ScoringSettings.model_validate(d.get("scoring") or {})
        for key, model in (("questions", Question), ("targets", TargetWord), ("codes", CustomCode)):
            for x in d.get(key) or []:
                model.model_validate(x)
    except (OSError, ValueError, ValidationError):
        raise ProjectError(f"{path.name} is not a WhisCriber coding scheme ({SCHEME_EXT}).") from None
    return d


def load_scheme(project: Project, d: dict) -> dict:
    """Use a coding scheme in this project. Refused when answers or codes were already coded with
    another scheme: their question and code numbers would then mean something else."""
    old = scheme(project)
    coded_q, coded_c = set(), set()
    for p in project.participants():
        for c in [None, *p.codings()]:
            f = p.flags(c)
            coded_q |= set(f.answers)
            coded_c |= {t.code for t in f.tags}
    for used, key, text, what in ((coded_q, "questions", "text", "question"), (coded_c, "codes", "label", "code")):
        new = {x["id"]: x[text].strip().lower() for x in d.get(key) or []}
        for x in old[key]:
            if x["id"] in used and new.get(x["id"]) != x[text].strip().lower():
                raise ProjectError(f"This project already has answers or codes for the {what} “{x[text]}”, and the "
                                   "coding scheme in the file is different there. Load it into a project that has "
                                   "not been coded yet.")
    s = project.settings
    s.questions = [Question.model_validate(x) for x in d.get("questions") or []]
    s.scoring = ScoringSettings.model_validate(d.get("scoring") or {})
    s.targets = [TargetWord.model_validate(x) for x in d.get("targets") or []]
    s.codes = [CustomCode.model_validate(x) for x in d.get("codes") or []]
    if d.get("speaker_roles"):
        s.speaker_roles = [str(r) for r in d["speaker_roles"]]
    project.save()
    from .categories import recategorize

    recategorize(project)
    return {"questions": len(s.questions), "targets": len(s.targets), "codes": len(s.codes)}


# ------------------------------------------------------------------ the automatic transcript
def automatic_transcript(p: Participant) -> Transcript:
    """The transcript as it was before anybody changed it, made again from the raw transcript."""
    from ..pipeline.convert import raw_to_transcript
    from ..pipeline.timing_fix import refine_raw_segments

    if not p.raw_path.exists():
        raise ProjectError(f"{p.id} was typed by hand: it has no automatic transcript.")
    raw = read_json(p.raw_path)
    st = p.project.settings.transcription
    if st.refine_timing:
        media = p.proxy_path if p.proxy_path.exists() else None
        try:  # onsets as they were corrected automatically; needs the sound (ffmpeg)
            segs, _summary, _changes = refine_raw_segments(p, raw, media)
            raw = {**raw, "segments": segs}
        except Exception as e:  # noqa: BLE001
            raise ProjectError(f"The sound of {p.id} could not be read ({e}). Sharing needs ffmpeg (see Setup).") from e
    return raw_to_transcript(raw, st.language)


# ------------------------------------------------------------------ review copy
def copy_folder_name(project: Project, reviewer: str) -> str:
    return safe_folder_name(f"{project.settings.name} - {reviewer}")


def make_review_copy(project: Project, parent: Path, reviewer: str, ids: list[str], transcript: str = "auto",
                     metadata: bool = False, as_zip: bool = False, echo=print, progress=None, cancel=None) -> dict:
    """Returns {"path", "recordings", "failed": {id: why}}. Nothing in `project` is changed."""
    from ..pipeline.convert import speakers_from_transcript
    from ..pipeline.onsets import load_hints

    reviewer = " ".join(reviewer.split())
    parent = Path(parent)
    if not reviewer:
        raise ProjectError("Give the second reviewer's name or initials.")
    if transcript not in TRANSCRIPTS:
        raise ProjectError("Choose which transcript the reviewer starts with.")
    if not str(parent).strip() or not parent.is_absolute():
        raise ProjectError("Choose the folder where the review copy should be saved.")
    if looks_like_cloud_folder(parent):
        raise ProjectError(f"{parent} looks like a cloud folder (OneDrive, Dropbox, …). The copy contains the "
                           "recordings, so it has to stay on your own computers: choose a local folder, a USB "
                           "stick or your lab's own drive.")
    if project.root.resolve() in (parent.resolve(), *parent.resolve().parents):
        raise ProjectError("Choose a folder outside this project.")
    parts = [p for p in project.participants() if p.id in set(ids)]
    if not parts:
        raise ProjectError("Choose at least one recording.")
    root = parent / copy_folder_name(project, reviewer)
    target = root.with_name(root.name + ".zip") if as_zip else root
    if target.exists():
        raise ProjectError(f"{target} exists already. Choose another folder, or another reviewer name.")
    parent.mkdir(parents=True, exist_ok=True)
    size = sum(p.proxy_path.stat().st_size for p in parts if p.proxy_path.exists())
    need, free = size * (2 if as_zip else 1) + 50 * 2**20, shutil.disk_usage(parent).free
    if free < need:
        raise ProjectError(f"Not enough space in {parent}: the copy needs about {need / 2**30:.1f} GB, "
                           f"{free / 2**30:.1f} GB is free.")

    building = root.with_name(root.name + ".unfinished")
    if building.exists():
        raise ProjectError(f"{building} is left over from an earlier attempt. Delete that folder first.")
    meta = load_metadata(project)
    id_col = project.settings.metadata.id_column
    failed: dict[str, str] = {}
    done = 0
    try:
        (building / "participants").mkdir(parents=True)
        (building / "logs").mkdir()
        st = ProjectFile.model_validate(project.settings.model_dump())
        st.name = f"{project.settings.name} - {reviewer}"
        st.created = now_iso()
        st.review_copy = ReviewCopy(of=project.settings.name, reviewer=reviewer, transcript=transcript)
        if metadata and project.metadata_path.exists():
            shutil.copy2(project.metadata_path, building / "metadata.csv")
        else:
            st.metadata = type(st.metadata)()
        write_json_atomic(building / "project.json", st)
        new = Project(building)
        for i, p in enumerate(parts):
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            if progress:
                progress("share", i, len(parts), p.id)
            try:
                _copy_recording(p, new, transcript, meta, id_col, speakers_from_transcript, load_hints)
                done += 1
            except (ProjectError, OSError, ValueError) as e:
                failed[p.id] = str(e)
                echo(f"  left out {p.id}: {e}")
                shutil.rmtree(new.participants_dir / p.id, ignore_errors=True)
        if not done:
            raise ProjectError("No recording could be copied: " + next(iter(failed.values())))
        new.ensure_project_file()
        if as_zip:
            echo("Packing everything into one file…")
            part_zip = target.with_name(target.name + ".unfinished")
            try:
                with zipfile.ZipFile(part_zip, "w", zipfile.ZIP_STORED) as z:
                    for f in sorted(building.rglob("*")):
                        if cancel is not None and cancel.is_set():
                            raise Cancelled()
                        if f.is_file():
                            z.write(f, Path(root.name) / f.relative_to(building))
                part_zip.rename(target)
            except BaseException:
                part_zip.unlink(missing_ok=True)
                raise
            shutil.rmtree(building)
        else:
            building.rename(root)
    except BaseException as e:
        shutil.rmtree(building, ignore_errors=True)  # only what this call made itself
        if isinstance(e, Cancelled):
            return {"path": None, "recordings": 0, "failed": {}, "cancelled": True}
        raise
    return {"path": str(target), "recordings": done, "failed": failed, "cancelled": False}


def _copy_recording(p: Participant, new: Project, transcript: str, meta: dict, id_col: str | None,
                    speakers_from_transcript, load_hints) -> None:
    if transcript == "auto":
        t = automatic_transcript(p)
    elif transcript == "corrected":
        t = p.transcript()
        t.review_status = "not_started"
        for s in t.segments:
            s.status = "auto"  # who checked which line is the first reviewer's business
    else:
        t = Transcript(language=p.project.settings.transcription.language, segments=[], derived_from="typed by hand")
    if not p.proxy_path.exists():
        raise ProjectError("it has no playback copy yet (transcribe it first)")
    q = Participant(new, new.participants_dir / p.id)
    q.dir.mkdir()
    src = p.source()
    src.original_path = src.file_name  # where the recording is on the first computer is nobody's business
    write_json_atomic(q.source_path, src)
    shutil.copy2(p.proxy_path, q.proxy_path)
    if transcript == "auto":
        shutil.copy2(p.raw_path, q.raw_path)
    write_json_atomic(q.transcript_path, t)
    spk = p.speakers() if transcript == "corrected" and p.speakers_path.exists() else speakers_from_transcript(t)
    write_json_atomic(q.speakers_path, spk)
    write_json_atomic(q.processing_path, ProcessingFile(stages={"finalize": StageState(status="done")}))
    name = p.info().participant_id or (meta.get(p.id, {}).get(id_col) if id_col else None)
    if name:
        write_json_atomic(q.info_path, ParticipantInfo(participant_id=name))
    q.append_history("system", "review_copy_made", after={"transcript": transcript})
    load_hints(q, t.segments, compute=True)  # "onsets to check", for computers without ffmpeg


# ------------------------------------------------------------------ sending the work back
def save_review(project: Project, reviewer: str) -> dict:
    """<project>/exports/<name>.wreview: this project's transcripts and codes, no videos."""
    reviewer = " ".join(reviewer.split())
    if not reviewer:
        raise ProjectError("Give your name or initials.")
    rc = project.settings.review_copy
    recs = [p for p in project.participants() if p.transcript_path.exists()]
    if not recs:
        raise ProjectError("There is nothing to send yet.")
    manifest = {"whiscriber_review": 1, "project": rc.of if rc else project.settings.name, "reviewer": reviewer,
                "saved": now_iso(), "transcript": rc.transcript if rc else "corrected",
                "questions": {q.id: q.text for q in project.settings.questions}, "recordings": []}
    name = safe_folder_name(f"{manifest['project']} - reviewed by {reviewer}")
    path = project.root / "exports" / f"{name}{REVIEW_EXT}"
    path.parent.mkdir(exist_ok=True)
    tmp = path.with_name(path.name + ".unfinished")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        for i, p in enumerate(recs):
            src, f = p.source(), p.flags()
            manifest["recordings"].append({
                "folder": str(i), "id": p.id, "sha256": src.sha256, "file_name": src.file_name,
                "review_status": p.transcript().review_status,
                "answers": sum(a.status == "human_confirmed" for a in f.answers.values()), "codes": len(f.tags)})
            for name in ("transcript.json", "speakers.json", "flags.json", "history.jsonl"):
                if (p.dir / name).exists():
                    z.write(p.dir / name, f"r/{i}/{name}")
        z.writestr("review.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    tmp.replace(path)
    r = manifest["recordings"]
    return {"path": str(path), "folder": str(path.parent), "recordings": len(r),
            "done": sum(x["review_status"] == "done" for x in r), "started": sum(x["review_status"] != "not_started" for x in r),
            "answers": sum(x["answers"] for x in r)}


# ------------------------------------------------------------------ adding a reviewer's work
def _open_review(path: Path) -> tuple[zipfile.ZipFile, dict]:
    path = Path(path)
    try:
        z = zipfile.ZipFile(path)
        m = json.loads(_read(z, "review.json"))
        if m["whiscriber_review"] != 1:
            raise ProjectError(f"{path.name} was made with a newer version of WhisCriber. Please update WhisCriber.")
        if not isinstance(m["reviewer"], str) or not isinstance(m["recordings"], list):
            raise ValueError
    except ProjectError:
        raise
    except (OSError, KeyError, ValueError, TypeError, zipfile.BadZipFile):
        raise ProjectError(f"{path.name} is not a reviewer's work file ({REVIEW_EXT}).") from None
    return z, m


def _read(z: zipfile.ZipFile, name: str) -> bytes:
    info = z.getinfo(name)
    if info.file_size > MAX_FILE:
        raise ValueError(f"{name} is too large")
    return z.read(info)


def _match(project: Project, m: dict) -> tuple[list[tuple[dict, Participant]], list[str]]:
    """The recordings of a review that are in this project (same file, whatever its name)."""
    by_sha = {p.source().sha256: p for p in project.participants()}
    found, missing = [], []
    for r in m["recordings"]:
        p = by_sha.get(str(r.get("sha256")))
        if p and re.fullmatch(r"\d+", str(r.get("folder"))):
            found.append((r, p))
        else:
            missing.append(str(r.get("file_name") or r.get("id")))
    return found, missing


def check_review(project: Project, path: Path) -> dict:
    """What a reviewer's file contains, before it is added."""
    z, m = _open_review(path)
    z.close()
    found, missing = _match(project, m)
    ours = {q.id: q.text for q in project.settings.questions}
    changed = [qid for qid, text in (m.get("questions") or {}).items()
               if qid not in ours or ours[qid].strip().lower() != str(text).strip().lower()]
    return {"reviewer": m["reviewer"], "project": m.get("project"), "saved": m.get("saved"),
            "recordings": len(found), "missing": missing, "questions_differ": sorted(changed),
            "done": sum(r.get("review_status") == "done" for r, _ in found),
            "started": sum(r.get("review_status") != "not_started" for r, _ in found),
            "answers": sum(int(r.get("answers") or 0) for r, _ in found),
            "replaces": safe_folder_name(m["reviewer"]) in {r["folder"] for r in reviews(project)}}


def add_review(project: Project, path: Path, reviewer: str | None = None) -> dict:
    """Keep a reviewer's work in reviews/<name>/. The main transcripts and codes are not touched;
    earlier work of the same reviewer is kept in reviews/_replaced/."""
    z, m = _open_review(path)
    with z:
        name = " ".join((reviewer or m["reviewer"]).split())
        if not name or safe_folder_name(name).startswith("_"):
            raise ProjectError("Give the reviewer's name or initials.")
        found, missing = _match(project, m)
        if not found:
            raise ProjectError("None of the recordings in this file are in this project. Is it another project's file?")
        base = project.root / "reviews"
        tmp = base / f"_unfinished_{datetime.now():%Y%m%d_%H%M%S}"
        tmp.mkdir(parents=True)
        try:
            for r, p in found:
                src = f"r/{r['folder']}"
                q = Participant(project, tmp / p.id)
                try:  # every file is checked: damaged or foreign data never reaches the project
                    write_json_atomic(q.transcript_path, Transcript.model_validate_json(_read(z, f"{src}/transcript.json")))
                    for fname, model, dest in (("speakers.json", Speakers, q.speakers_path), ("flags.json", Flags, q.flags_path)):
                        if f"{src}/{fname}" in z.namelist():
                            write_json_atomic(dest, model.model_validate_json(_read(z, f"{src}/{fname}")))
                    if f"{src}/history.jsonl" in z.namelist():
                        q.history_path.write_bytes(_read(z, f"{src}/history.jsonl"))
                except (KeyError, ValueError, zipfile.BadZipFile) as e:
                    raise ProjectError(f"The part for {p.id} in {Path(path).name} is damaged. Ask the reviewer to "
                                       f"send the file again.") from e
            write_json_atomic(tmp / "review.json", {"reviewer": name, "saved": m.get("saved"), "added": now_iso(),
                                                    "transcript": m.get("transcript"), "recordings": len(found)})
            dest = base / safe_folder_name(name)
            if dest.exists():
                old = base / "_replaced" / f"{dest.name}_{datetime.now():%Y-%m-%d_%H%M%S}"
                old.parent.mkdir(exist_ok=True)
                dest.rename(old)
            tmp.rename(dest)
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)
            raise
    return {"reviewer": name, "folder": dest.name, "recordings": len(found), "missing": missing}


def reviews(project: Project) -> list[dict]:
    """The reviewers whose work was added: [{folder, reviewer, recordings, saved, added}]."""
    out = []
    for f in sorted((project.root / "reviews").glob("*/review.json")):
        if f.parent.name.startswith("_"):
            continue
        try:
            d = read_json(f)
        except (OSError, ValueError):
            continue
        out.append({"folder": f.parent.name, "reviewer": d.get("reviewer") or f.parent.name,
                    "recordings": d.get("recordings"), "saved": d.get("saved"), "added": d.get("added"),
                    "transcript": d.get("transcript")})
    return out


def reviewed_recording(project: Project, folder: str, pid: str) -> Participant | None:
    """One recording as the second reviewer left it (own transcript, codes, history)."""
    q = Participant(project, project.root / "reviews" / safe_folder_name(folder) / safe_folder_name(pid))
    return q if q.transcript_path.exists() else None
