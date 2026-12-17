"""Command-line interface (M1). The desktop UI (M2) will call the same functions.

    whiscriber init       C:\\Projects\\Study1 --language en
    whiscriber questions  C:\\Projects\\Study1 questions.txt
    whiscriber import     C:\\Projects\\Study1 C:\\ResearchData [--metadata meta.csv --filename-column File]
    whiscriber metadata   C:\\Projects\\Study1 meta.csv --filename-column File [--id-column ID]
    whiscriber transcribe C:\\Projects\\Study1 [--retry-failed] [--only P01 P02]
    whiscriber status     C:\\Projects\\Study1
    whiscriber show       C:\\Projects\\Study1 P01
    whiscriber app        [C:\\Projects\\Study1]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import runtime_env  # noqa: F401  (privacy settings before anything else)
from .project.metadata import import_metadata, load_metadata
from .project.questions import parse_questions, whisper_prompt
from .project.store import Project, ProjectError


def _fmt_time(s: float) -> str:
    m, s = divmod(s, 60)
    return f"{int(m):02d}:{s:05.2f}"


def cmd_init(a):
    settings = {k: v for k, v in {"language": a.language, "model": a.model}.items() if v}
    p = Project.create(Path(a.project), name=a.name, allow_cloud_folder=a.allow_cloud_folder, **settings)
    t = p.settings.transcription
    print(f"Created project '{p.settings.name}' in {p.root}")
    print(f"  language={t.language}  model={t.model}  diarization={'on' if t.diarize else 'off'}")


def cmd_questions(a):
    p = Project(Path(a.project))
    from .project.questions import keep_ids

    from .project.categories import recategorize

    qs = keep_ids(p.settings.questions, parse_questions(Path(a.file)))
    p.settings.questions = qs
    p.save()
    recategorize(p)
    print(f"Saved {len(qs)} question(s):")
    for q in qs:
        extra = f"  (+{len(q.variants)} variant(s))" if q.variants else ""
        print(f"  {q.id}: {q.text}{extra}")
    prompt, hot = whisper_prompt(qs, p.settings.transcription.prompt_mode)
    used = prompt or hot or ""
    print(f"\nWhisper prompt mode '{p.settings.transcription.prompt_mode}' ({len(used)} chars used)")


def cmd_import(a):
    from .pipeline.importer import import_folder

    p = Project(Path(a.project))
    rep = import_folder(p, Path(a.folder), recursive=a.recursive)
    print("\n".join(rep.lines()))
    if a.metadata:
        if not a.filename_column:
            raise ProjectError("--filename-column is required with --metadata")
        print("\n".join(import_metadata(p, Path(a.metadata), a.filename_column, a.id_column).lines()))


def cmd_metadata(a):
    p = Project(Path(a.project))
    print("\n".join(import_metadata(p, Path(a.file), a.filename_column, a.id_column).lines()))


def cmd_set(a):
    p = Project(Path(a.project))
    t = p.settings.transcription
    fields = type(t).model_fields
    for kv in a.pairs:
        key, _, val = kv.partition("=")
        if key not in fields:
            raise ProjectError(f"Unknown setting {key!r}. Settings: {', '.join(fields)}")
        cur = getattr(t, key)
        if val.lower() in ("none", "null", ""):
            new = None
        elif isinstance(cur, bool):
            new = val.lower() in ("1", "true", "yes", "on")
        else:
            new = val
        t = t.model_validate({**t.model_dump(), key: new})
    p.settings.transcription = t
    p.save()
    print(t.model_dump_json(indent=2))


def cmd_transcribe(a):
    from .engines.whisperx_engine import WhisperXEngine
    from .pipeline.batch import BatchRunner

    p = Project(Path(a.project))
    if not p.settings.questions:
        print("Note: no question protocol set - Whisper runs without a question prompt.")
    engine = WhisperXEngine(p.settings.transcription, p.settings.questions)
    s = BatchRunner(p, engine).run(only=a.only, retry_failed=a.retry_failed)
    print(f"\nFinished in {s.seconds / 60:.1f} min: {len(s.done)} transcribed, "
          f"{len(s.failed)} failed, {len(s.skipped_complete)} already done.")
    for pid, err in s.failed.items():
        print(f"  FAILED {pid}: {err}")
    if s.gave_up:
        print(f"  Gave up after repeated failures (use --retry-failed): {', '.join(s.gave_up)}")
    if s.failed:
        print("Details: participants/<id>/errors.log and logs/batch.log. Run again to retry.")
        sys.exit(2)


def cmd_status(a):
    p = Project(Path(a.project))
    meta = load_metadata(p)
    id_col = p.settings.metadata.id_column
    parts = p.participants()
    print(f"Project '{p.settings.name}' - {len(parts)} participant(s), "
          f"{len(p.settings.questions)} question(s), language {p.settings.transcription.language}")
    stages = ["proxy", "asr", "align", "diarize", "finalize"]
    print(f"{'participant':<28}{'min':>6}  " + "".join(f"{s:<10}" for s in stages) + "notes")
    for part in parts:
        src = part.source()
        proc = part.processing()
        cells = []
        for s in stages:
            st = proc.stages.get(s)
            cells.append("-" if st is None else ("ok" if st.status == "done" else f"{st.status}({st.attempts})"))
        notes = []
        if part.id in meta and id_col:
            notes.append(f"{id_col}={meta[part.id].get(id_col)}")
        err = next((st.last_error for st in proc.stages.values() if st.status == "failed"), None)
        if err:
            notes.append(err[:60])
        print(f"{part.id:<28}{src.duration_s / 60:>6.1f}  " + "".join(f"{c:<10}" for c in cells) + "; ".join(notes))


def cmd_show(a):
    p = Project(Path(a.project))
    part = p.participant(a.participant)
    t = part.transcript()
    for s in t.segments:
        print(f"[{_fmt_time(s.start)}-{_fmt_time(s.end)}] {s.speaker or '?':>10}: {s.text}")


def cmd_refine_timing(a):
    from .pipeline.timing_fix import refine_existing

    p = Project(Path(a.project))
    for part in p.participants():
        if a.only and part.id not in a.only:
            continue
        if not part.transcript_path.exists():
            continue
        s = refine_existing(part)
        print(f"{part.id}: {s['segments_changed']} segment(s) tightened, "
              f"max onset shift {s['max_onset_shift_s']} s, {s['speakers_changed']} speaker label(s) changed, "
              f"{s['vocal_onset_suggestions']} vocal-onset suggestion(s)")


def cmd_find_answers(a):
    from .pipeline.flagging import FlagRunner

    p = Project(Path(a.project))
    if a.no_llm:
        p.settings.flagging.use_llm = False
    r = FlagRunner(p).run(only=a.only)
    print(f"Done in {r['seconds']} s: {r['suggested']} suggestion(s), {r['kept_human']} human code(s) kept, "
          f"{r['not_found']} question(s) not found.")


def cmd_export(a):
    from .export import export_project

    r = export_project(Project(Path(a.project)), words=a.words)
    print(f"Exported {r.participants} recording(s) to {r.folder}")
    if r.skipped:
        print(f"  not transcribed yet (skipped): {', '.join(r.skipped)}")
    for f in r.files:
        if f.parent == r.folder:
            print(f"  {f.name}")
    print(f"  transcripts\\  ({sum(1 for f in r.files if f.parent != r.folder)} files)")


def cmd_app(a):
    from .ui.app import run

    run(Path(a.project) if a.project else None, browser=a.browser, port=a.port)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="whiscriber", description="Local research transcription assistant")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init", help="create a new project folder")
    s.add_argument("project")
    s.add_argument("--name")
    s.add_argument("--language", default="en", help="spoken language code, e.g. en, de, tr (default en)")
    s.add_argument("--model", default=None, help="Whisper model (default large-v3)")
    s.add_argument("--allow-cloud-folder", action="store_true", help=argparse.SUPPRESS)
    s.set_defaults(fn=cmd_init)

    s = sub.add_parser("questions", help="import the question protocol (.txt or .csv)")
    s.add_argument("project")
    s.add_argument("file")
    s.set_defaults(fn=cmd_questions)

    s = sub.add_parser("import", help="import a folder of media files")
    s.add_argument("project")
    s.add_argument("folder")
    s.add_argument("--recursive", action="store_true")
    s.add_argument("--metadata", help="CSV with one row per file")
    s.add_argument("--filename-column", help="CSV column holding the full original filename")
    s.add_argument("--id-column", help="CSV column to show as participant name")
    s.set_defaults(fn=cmd_import)

    s = sub.add_parser("metadata", help="import or replace the metadata CSV")
    s.add_argument("project")
    s.add_argument("file")
    s.add_argument("--filename-column", required=True)
    s.add_argument("--id-column")
    s.set_defaults(fn=cmd_metadata)

    s = sub.add_parser("set", help="change transcription settings, e.g. model=large-v3 prompt_mode=off")
    s.add_argument("project")
    s.add_argument("pairs", nargs="+", metavar="key=value")
    s.set_defaults(fn=cmd_set)

    s = sub.add_parser("transcribe", help="transcribe everything not yet done (safe to re-run)")
    s.add_argument("project")
    s.add_argument("--retry-failed", action="store_true", help="retry files that failed 3 times")
    s.add_argument("--only", nargs="+", metavar="PARTICIPANT")
    s.set_defaults(fn=cmd_transcribe)

    s = sub.add_parser("status", help="show per-file progress")
    s.add_argument("project")
    s.set_defaults(fn=cmd_status)

    s = sub.add_parser("show", help="print a participant's transcript")
    s.add_argument("project")
    s.add_argument("participant")
    s.set_defaults(fn=cmd_show)

    s = sub.add_parser("refine-timing", help="fix onsets stretched over silence in existing transcripts "
                                             "(only segments not yet checked by a person)")
    s.add_argument("project")
    s.add_argument("--only", nargs="+", metavar="PARTICIPANT")
    s.set_defaults(fn=cmd_refine_timing)

    s = sub.add_parser("find-answers", help="suggest each question's answer automatically (for review)")
    s.add_argument("project")
    s.add_argument("--only", nargs="+", metavar="PARTICIPANT")
    s.add_argument("--no-llm", action="store_true", help="rule-based only")
    s.set_defaults(fn=cmd_find_answers)

    s = sub.add_parser("export", help="write answer tables, transcripts and ELAN files to <project>\\exports")
    s.add_argument("project")
    s.add_argument("--words", action="store_true", help="also words.csv: timing of every question/answer word")
    s.set_defaults(fn=cmd_export)

    s = sub.add_parser("app", help="open the review window")
    s.add_argument("project", nargs="?")
    s.add_argument("--browser", action="store_true", help="serve for a normal browser instead of a window")
    s.add_argument("--port", type=int, default=0)
    s.set_defaults(fn=cmd_app)

    a = ap.parse_args(argv)
    try:
        a.fn(a)
    except ProjectError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
