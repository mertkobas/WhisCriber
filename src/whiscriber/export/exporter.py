"""Export a project: answer tables (CSV/XLSX), transcripts (TXT/CSV/SRT/VTT) and ELAN files.

Optionally words.csv: every word of each question and answer with its own start, end and duration.

Read-only with respect to project data. Everything goes into
<project>/exports/<YYYY-MM-DD_HHMMSS>/ so earlier exports are never overwritten.
"""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field
from datetime import datetime
from importlib.metadata import version
from pathlib import Path

from ..project.categories import score, slug
from ..project.metadata import load_metadata, read_csv_rows
from ..project.models import Answer, Question, Segment, now_iso
from ..project.store import Participant, Project, safe_folder_name
from ..project.targets import find_hits

OUTCOME_TEXT = {"answered": "answered", "no_answer": "no answer", "not_asked": "not asked"}
# How an answer was coded: by a person (manual) or suggested by the software (automatic).
CODING_TEXT = {"human_confirmed": "manual", "llm_suggested": "automatic", "auto": "automatic"}


def _source_text(source: str | None) -> str:
    """"human" -> "manual", "llm:gemma4:e4b" -> "automatic (gemma4:e4b)", "rule" -> "automatic (rule)"."""
    if not source or source == "human":
        return "manual" if source else ""
    return f"automatic ({source.removeprefix('llm:')})"


TRANSCRIPT_FORMATS = ("txt", "csv", "srt", "vtt", "eaf", "json", "textgrid")


@dataclass
class ExportOptions:
    """What an export contains. The defaults are the files WhisCriber has always written."""

    answers: bool = True  # answers_wide.csv, answers_long.csv, answers.xlsx
    formats: tuple[str, ...] = ("txt", "csv", "srt", "vtt", "eaf")  # per-recording transcript files
    qa_words: bool = False  # words.csv: the words of each question and answer
    all_words: bool = False  # transcript_words.csv: every word of every transcript
    targets: bool = True  # target_words.csv, target_counts.csv (if the project has target words)
    codes: bool = True  # codes.csv, code_counts.csv (if the project has custom codes)
    only_reviewed: bool = False  # leave out recordings not marked "Reviewed"
    checked_only: bool = False  # leave out answers no person has checked (automatic suggestions)

    @classmethod
    def from_dict(cls, d: dict | None) -> "ExportOptions":
        d = d or {}
        o = cls()
        for k in ("answers", "qa_words", "all_words", "targets", "codes", "only_reviewed", "checked_only"):
            if k in d:
                setattr(o, k, bool(d[k]))
        if "formats" in d:
            o.formats = tuple(f for f in TRANSCRIPT_FORMATS if f in (d["formats"] or []))
        return o


@dataclass
class ExportResult:
    folder: Path
    files: list[Path] = field(default_factory=list)
    participants: int = 0
    skipped: list[str] = field(default_factory=list)  # not transcribed yet
    not_reviewed: list[str] = field(default_factory=list)  # left out by "only reviewed"


# ---------------------------------------------------------------- helpers
def _ts(t: float, sep: str = ",") -> str:
    """Seconds -> HH:MM:SS,mmm (SRT) or HH:MM:SS.mmm (VTT)."""
    ms = int(round(max(t, 0) * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}{sep}{ms:03d}"


def _clock(t: float | None) -> str:
    """Seconds -> minutes:seconds.milliseconds, as in the app (348.546 -> "5:48.546")."""
    if t is None:
        return ""
    m, s = divmod(round(t, 3), 60)
    return f"{int(m)}:{s:06.3f}"


def _write_csv(path: Path, header: list[str], rows: list[list]) -> Path:
    # utf-8-sig: Excel opens it with the right characters (ü, ş, é ...)
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    return path


def _r3(x):
    return None if x is None else round(float(x), 3)


class _SpeakerNames:
    """SPEAKER_xx -> role name (following merges), or the label if no role was given."""

    def __init__(self, p: Participant):
        self.info = p.speakers().speakers if p.speakers_path.exists() else {}

    def resolve(self, label: str | None) -> str | None:
        seen = set()
        while label and label in self.info and self.info[label].merged_into and label not in seen:
            seen.add(label)
            label = self.info[label].merged_into
        return label

    def role(self, label: str | None) -> str:
        label = self.resolve(label)
        if not label:
            return "Unknown speaker"
        info = self.info.get(label)
        return info.role if info and info.role else label


# ---------------------------------------------------------------- main
def export_project(project: Project, out_root: Path | None = None, words: bool = False,
                   options: ExportOptions | None = None) -> ExportResult:
    opt = options or ExportOptions(qa_words=words)
    words = opt.qa_words
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    folder = Path(out_root or project.root / "exports") / stamp
    folder.mkdir(parents=True, exist_ok=False)
    if opt.formats:
        (folder / "transcripts").mkdir()
    res = ExportResult(folder=folder)

    questions = project.settings.questions
    meta = load_metadata(project)
    fn_col = project.settings.metadata.filename_column
    meta_cols: list[str] = []
    if project.metadata_path.exists() and fn_col:
        meta_cols = [c for c in read_csv_rows(project.metadata_path)[0] if c != fn_col]

    scoring = project.settings.scoring
    cat_ids = scoring.ids()  # the project's answer columns, then "other"
    cat_name = {c: slug(scoring.label(c)) for c in cat_ids}  # "Half correct" -> "half_correct"
    wide_header = ["participant_id", "file_name", "duration_s", *meta_cols, "review_status", "score_total",
                   *[f"n_{cat_name[c]}" for c in cat_ids], "n_no_answer"]
    for i, q in enumerate(questions, start=1):
        pre = f"Q{i}"
        wide_header += [f"{pre}_answer", f"{pre}_outcome", f"{pre}_category", f"{pre}_score",
                        f"{pre}_question_onset_s", f"{pre}_question_offset_s", f"{pre}_answer_onset_s",
                        f"{pre}_answer_offset_s", f"{pre}_latency_s", f"{pre}_question_duration_s",
                        f"{pre}_answer_duration_s", f"{pre}_question_coding", f"{pre}_coding",
                        f"{pre}_confidence", f"{pre}_coded_by"]
    long_header = ["participant_id", "file_name", *meta_cols, "question_number", "question_id", "question_label", "question",
                   "outcome", "answer", "category", "category_coding", "score",
                   "question_onset_s", "question_offset_s", "answer_onset_s", "answer_offset_s",
                   "question_onset", "answer_onset", "answer_offset",
                   "latency_s", "question_duration_s", "answer_duration_s", "question_coding",
                   "coding", "source", "confidence", "coded_by", "segment_ids"]
    words_header = ["participant_id", "file_name", "question_number", "question_id", "part", "word_index",
                    "word", "onset_s", "offset_s", "duration_s", "speaker"]
    # Target words: one row per occurrence, and a count per recording x target.
    targets = project.settings.targets if opt.targets else []
    all_words_header = ["participant_id", "file_name", "segment_id", "word_index", "word", "onset_s", "offset_s",
                        "duration_s", "speaker", "timing", "answer_to", "target"]
    all_word_rows = []
    target_no = {tg.id: n for n, tg in enumerate(targets, start=1)}
    target_header = ["participant_id", "file_name", *meta_cols, "target_number", "target_id", "category", "target", "matched_text",
                     "occurrence", "onset_s", "offset_s", "duration_s", "onset", "offset", "speaker", "timing",
                     "segment_id", "line_text", "line_checked"]
    count_names: list[str] = []
    for tg in targets:  # "I don't know" -> n_i_don_t_know; two targets with the same name get their id added
        name = f"n_{slug(tg.text) or tg.id}"
        count_names.append(f"{name}_{tg.id}" if name in count_names else name)
    count_header = ["participant_id", "file_name", *meta_cols, "review_status", "n_total", *count_names]
    # per category: how many target words of that category were said (when categories are used)
    cats = list(dict.fromkeys(tg.category for tg in targets if tg.category))
    count_header += [f"n_cat_{slug(c) or n}" for n, c in enumerate(cats, start=1)]
    target_rows, count_rows = [], []
    # Custom codes: one row per coded line / words, and per recording how often and how long each code.
    codes = project.settings.codes if opt.codes else []
    code_label = {c.id: c.label for c in project.settings.codes}
    code_header = ["participant_id", "file_name", *meta_cols, "code_id", "code", "onset_s", "offset_s", "duration_s",
                   "onset", "offset", "speaker", "text", "whole_line", "segment_id", "line_text", "coded_by"]
    code_names: list[str] = []
    for c in codes:
        name = slug(c.label) or c.id
        code_names.append(f"{name}_{c.id}" if name in code_names else name)
    code_count_header = ["participant_id", "file_name", *meta_cols, "review_status", "n_total",
                         *[f"n_{n}" for n in code_names], *[f"seconds_{n}" for n in code_names]]
    code_rows, code_count_rows = [], []
    wide_rows, long_rows, word_rows = [], [], []
    orphan_codes: list[str] = []

    for p in project.participants():
        if not p.transcript_path.exists():
            res.skipped.append(p.id)
            continue
        t = p.transcript()
        if opt.only_reviewed and t.review_status != "done":
            res.not_reviewed.append(p.id)
            continue
        res.participants += 1
        src = p.source()
        flags = p.flags().answers
        if opt.checked_only:
            flags = {k: a for k, a in flags.items() if a.status == "human_confirmed"}
        info = p.info()
        m = meta.get(p.id, {})
        id_col = project.settings.metadata.id_column
        pid = info.participant_id or (m.get(id_col) if id_col else None) or p.id
        mvals = [m.get(c, "") for c in meta_cols]

        row = [pid, src.file_name, round(src.duration_s, 3), *mvals, t.review_status]
        points, counts = [], {c: 0 for c in [*cat_ids, "no_answer"]}
        segs = {s.id: s for s in t.segments}
        names = _SpeakerNames(p) if words else None
        for i, q in enumerate(questions, start=1):
            a: Answer | None = flags.get(q.id)
            if a is None:
                row += [""] * 15
                long_rows.append([pid, src.file_name, *mvals, i, q.id, q.label, q.text, "not coded"] + [""] * 22)
                continue
            answered = a.outcome == "answered"
            text = a.text if answered else ""
            latency = (_r3(a.start - a.question_end) if answered and a.start is not None
                       and a.question_end is not None else None)
            coder = (a.coded_by or "").removeprefix("human:") if a.status == "human_confirmed" else ""
            cat = (cat_name.get(a.category, a.category or "")) if answered else ""
            pts = _num(score(a, scoring))
            if pts is not None:
                points.append(pts)
            if answered and a.category in counts:
                counts[a.category] += 1
            elif a.outcome == "no_answer":
                counts["no_answer"] += 1
            q_dur = _dur(a.question_start, a.question_end)
            a_dur = _dur(a.start, a.end) if answered else None
            a_on, a_off = (_r3(a.start), _r3(a.end)) if answered else (None, None)
            coding = CODING_TEXT.get(a.status, a.status)
            q_coding = ("manual" if a.question_source == "human" else "automatic") if a.question_segment_ids else ""
            cat_coding = {"human": "manual", "rule": "automatic"}.get(a.category_source or "", "") if answered else ""
            row += [text, OUTCOME_TEXT[a.outcome], cat, pts, _r3(a.question_start), _r3(a.question_end), a_on, a_off,
                    latency, q_dur, a_dur, q_coding, coding, a.confidence, coder]
            long_rows.append([pid, src.file_name, *mvals, i, q.id, q.label, q.text, OUTCOME_TEXT[a.outcome], text, cat,
                              cat_coding, pts, _r3(a.question_start), _r3(a.question_end), a_on, a_off,
                              _clock(a.question_start), _clock(a_on), _clock(a_off),
                              latency, q_dur, a_dur, q_coding, coding, _source_text(a.source), a.confidence, coder,
                              " ".join(a.segment_ids)])
            if words:
                for part, ws in (("question", _question_words(a, segs)), ("answer", _answer_words(a, segs))):
                    for n, (w, spk) in enumerate(ws, start=1):
                        word_rows.append([pid, src.file_name, i, q.id, part, n, w.text, _r3(w.start), _r3(w.end),
                                          _dur(w.start, w.end), names.role(spk)])
        orphan_codes += [f"{pid}:{qid}" for qid in flags if qid not in {q.id for q in questions}]
        at = 4 + len(mvals)  # after review_status
        row[at:at] = [_num(round(sum(points), 3)) if points else "", *[counts[c] for c in cat_ids],
                      counts["no_answer"]]
        wide_rows.append(row)

        hits = find_hits(t.segments, project.settings.targets)
        spk = names or _SpeakerNames(p)
        tags = sorted(p.flags().tags, key=lambda x: (x.start or 0, x.end or 0, x.code))
        if opt.formats:
            res.files += _export_transcript(p, pid, t, questions, flags, folder / "transcripts", opt.formats, hits,
                                            [(code_label.get(x.code, x.code), x) for x in tags])
        if codes:
            n_code = {c.id: 0 for c in codes}
            s_code = {c.id: 0.0 for c in codes}
            for x in tags:
                line = segs.get(x.seg)
                if line is None:
                    continue
                first = line.words[x.i0] if x.i0 is not None and x.i0 < len(line.words) else None
                code_rows.append([pid, src.file_name, *mvals, x.code, code_label.get(x.code, x.code), _r3(x.start),
                                  _r3(x.end), _dur(x.start, x.end), _clock(x.start), _clock(x.end),
                                  spk.role((first.speaker if first else None) or line.speaker), x.text,
                                  "yes" if x.i0 is None else "no", x.seg, line.text,
                                  (x.coded_by or "").removeprefix("human:")])
                if x.code in n_code:
                    n_code[x.code] += 1
                    s_code[x.code] += _dur(x.start, x.end) or 0
            code_count_rows.append([pid, src.file_name, *mvals, t.review_status, sum(n_code.values()),
                                    *[n_code[c.id] for c in codes], *[round(s_code[c.id], 3) for c in codes]])
        if opt.all_words:
            in_answer = _word_labels(t.segments, questions, flags)
            in_target = {(r["seg"], k): h["target"] for h in hits for r in h["refs"] for k in range(r["i0"], r["i1"] + 1)}
            for s in t.segments:
                for k, w in enumerate(s.words):
                    timing = "none" if w.start is None or w.end is None else "estimated" if w.score is None else "word"
                    all_word_rows.append([pid, src.file_name, s.id, k + 1, w.text, _r3(w.start), _r3(w.end),
                                          _dur(w.start, w.end), spk.role(w.speaker or s.speaker), timing,
                                          in_answer.get((s.id, k), ""), in_target.get((s.id, k), "")])

        if targets:
            nth = {tg.id: 0 for tg in targets}
            for h in hits:
                nth[h["target_id"]] += 1
                line = segs[h["seg"]]
                target_rows.append([pid, src.file_name, *mvals, target_no[h["target_id"]], h["target_id"], h["category"], h["target"],
                                    h["matched"], nth[h["target_id"]], h["start"], h["end"],
                                    _dur(h["start"], h["end"]), _clock(h["start"]), _clock(h["end"]),
                                    spk.role(h["speaker"]), h["timing"], h["seg"], line.text,
                                    "yes" if line.status == "human_confirmed" else "no"])
            count_rows.append([pid, src.file_name, *mvals, t.review_status, sum(nth.values()),
                               *[nth[tg.id] for tg in targets],
                               *[sum(nth[tg.id] for tg in targets if tg.category == c) for c in cats]])

    if opt.answers:
        res.files.append(_write_csv(folder / "answers_wide.csv", wide_header, wide_rows))
        res.files.append(_write_csv(folder / "answers_long.csv", long_header, long_rows))
        res.files.append(_write_xlsx(folder / "answers.xlsx", project, questions, wide_header, wide_rows,
                                     long_header, long_rows, orphan_codes))
    if words:
        res.files.append(_write_csv(folder / "words.csv", words_header, word_rows))
    if opt.all_words:
        res.files.append(_write_csv(folder / "transcript_words.csv", all_words_header, all_word_rows))
    if codes:
        res.files.append(_write_csv(folder / "codes.csv", code_header, code_rows))
        res.files.append(_write_csv(folder / "code_counts.csv", code_count_header, code_count_rows))
    if targets:
        res.files.append(_write_csv(folder / "target_words.csv", target_header, target_rows))
        res.files.append(_write_csv(folder / "target_counts.csv", count_header, count_rows))
    info_path = folder / "export_info.json"
    info_path.write_text(json.dumps({
        "exported": now_iso(), "project": project.settings.name, "project_folder": str(project.root),
        "participants": res.participants, "not_transcribed": res.skipped,
        "options": {**opt.__dict__, "formats": list(opt.formats)},
        "left_out_not_reviewed": res.not_reviewed,
        "questions": [{"number": i, "id": q.id, "label": q.label, "text": q.text, "expected": q.expected}
                      for i, q in enumerate(questions, 1)],
        "scoring": scoring.model_dump(),
        "target_words": [{"number": target_no[tg.id], "id": tg.id, "category": tg.category, "text": tg.text, "variants": tg.variants}
                         for tg in targets],
        "custom_codes": [c.model_dump() for c in project.settings.codes],
        "target_words_note": "Upper/lower case and punctuation ignored; * = any ending. timing: word = the word's "
                             "own aligned time, estimated = text was edited after alignment, line = the times of "
                             "the whole transcript line.",
        "codes_for_removed_questions": orphan_codes,
        "transcription_settings": project.settings.transcription.model_dump(),
        "whiscriber_version": version("whiscriber"),
    }, indent=2, ensure_ascii=False), encoding="utf-8")
    res.files.append(info_path)
    return res


def _num(x):
    """1.0 -> 1 (scores read better as whole numbers)."""
    return int(x) if isinstance(x, float) and x.is_integer() else x


def _pts(x) -> str:
    return "not scored" if x is None else f"{_num(x)} pt"


def _dur(a, b):
    return None if a is None or b is None else round(float(b) - float(a), 3)


def _answer_words(a: Answer, segs: dict[str, Segment]) -> list[tuple]:
    """(word, speaker) of the answer: the chosen words, or all words of its lines."""
    if a.outcome != "answered":
        return []
    refs = [(r.seg, range(r.i0, r.i1 + 1)) for r in a.words] or [(sid, None) for sid in a.segment_ids]
    out = []
    for sid, idx in refs:
        s = segs.get(sid)
        if s is None:
            continue
        ws = s.words if idx is None else [s.words[i] for i in idx if 0 <= i < len(s.words)]
        out += [(w, w.speaker or s.speaker) for w in ws]
    return out


def _question_words(a: Answer, segs: dict[str, Segment]) -> list[tuple]:
    """(word, speaker) of the question as located automatically: the words inside its start..end."""
    lo, hi = a.question_start, a.question_end
    out = []
    for sid in a.question_segment_ids:
        s = segs.get(sid)
        if s is None:
            continue
        refs = [r for r in a.question_words if r.seg == sid]
        if refs:  # a coder marked only these words of the line
            out += [(w, w.speaker or s.speaker) for r in refs for w in s.words[r.i0:r.i1 + 1]]
            continue
        for w in s.words:
            timed = None not in (lo, hi, w.start, w.end)
            if timed and (w.end <= lo or w.start >= hi):
                continue
            out.append((w, w.speaker or s.speaker))
    return out


def _answer_of(seg_id: str, questions: list[Question], flags: dict[str, Answer]) -> str:
    for i, q in enumerate(questions, start=1):
        a = flags.get(q.id)
        if a and seg_id in a.segment_ids:
            return f"Q{i}"
    return ""


def _word_labels(segs: list[Segment], questions, flags) -> dict[tuple[str, int], str]:
    """(segment id, word index) -> "Q3" for every word that is part of a coded answer."""
    by_id = {s.id: s for s in segs}
    out = {}
    for i, q in enumerate(questions, start=1):
        a = flags.get(q.id)
        if not a or a.outcome != "answered":
            continue
        refs = [(r.seg, range(r.i0, r.i1 + 1)) for r in a.words] or [
            (sid, range(len(by_id[sid].words))) for sid in a.segment_ids if sid in by_id]
        for sid, idx in refs:
            for k in idx:
                out[(sid, k)] = f"Q{i}"
    return out


def _export_transcript(p: Participant, pid: str, t, questions, flags, out: Path,
                       formats: tuple[str, ...] = ("txt", "csv", "srt", "vtt", "eaf"),
                       hits: list[dict] | None = None, tags: list[tuple] | None = None) -> list[Path]:
    segs = t.segments
    names = _SpeakerNames(p)
    # the extension is added to the whole name (a participant id may contain dots)
    stem = safe_folder_name(pid if pid == p.id else f"{pid}_{p.id}")

    def path(ext: str) -> Path:
        return out / f"{stem}{ext}"

    files = []

    if "csv" in formats:  # one row per line
        rows = [[s.id, _r3(s.start), _r3(s.end), _clock(s.start), _clock(s.end), names.resolve(s.speaker) or "",
                 names.role(s.speaker), s.text, s.status, _answer_of(s.id, questions, flags)] for s in segs]
        files.append(_write_csv(path(".csv"),
                                ["segment_id", "start_s", "end_s", "start", "end", "speaker_label", "speaker",
                                 "text", "status", "answer_to"], rows))

    if "txt" in formats:
        lines = [f"{pid} - {p.source().file_name}", ""]
        for s in segs:
            code = _answer_of(s.id, questions, flags)
            lines.append(f"[{_clock(s.start)}] {names.role(s.speaker)}: {s.text}" + (f"   <{code}>" if code else ""))
        txt = path(".txt")
        txt.write_text("\n".join(lines) + "\n", encoding="utf-8-sig")
        files.append(txt)

    # Subtitles
    srt, vtt = [], ["WEBVTT", ""]
    for n, s in enumerate(segs, start=1):
        label = f"{names.role(s.speaker)}: {s.text}"
        srt += [str(n), f"{_ts(s.start)} --> {_ts(s.end)}", label, ""]
        vtt += [f"{_ts(s.start, '.')} --> {_ts(s.end, '.')}", label, ""]
    for suffix, content in ((".srt", srt), (".vtt", vtt)):
        if suffix[1:] in formats:
            f = path(suffix)
            f.write_text("\n".join(content), encoding="utf-8")
            files.append(f)

    if "eaf" in formats:
        files.append(_export_eaf(p, segs, names, questions, flags, path(".eaf")))

    answers = [(i, q, flags[q.id]) for i, q in enumerate(questions, start=1) if q.id in flags]
    if "json" in formats:
        src = p.source()
        data = {
            "participant_id": pid, "file_name": src.file_name, "duration_s": _r3(src.duration_s),
            "language": t.language, "review_status": t.review_status,
            "segments": [{"id": s.id, "start": _r3(s.start), "end": _r3(s.end), "speaker": names.role(s.speaker),
                          "text": s.text, "checked": s.status == "human_confirmed",
                          "words": [{"text": w.text, "start": _r3(w.start), "end": _r3(w.end),
                                     "speaker": names.role(w.speaker or s.speaker)} for w in s.words]} for s in segs],
            "answers": [{"question_number": i, "question_id": q.id, "question": q.text,
                         "outcome": OUTCOME_TEXT[a.outcome], "answer": a.text if a.outcome == "answered" else "",
                         "category": a.category, "question_onset_s": _r3(a.question_start),
                         "question_offset_s": _r3(a.question_end),
                         "answer_onset_s": _r3(a.start) if a.outcome == "answered" else None,
                         "answer_offset_s": _r3(a.end) if a.outcome == "answered" else None,
                         "coding": CODING_TEXT.get(a.status, a.status), "segment_ids": a.segment_ids}
                        for i, q, a in answers],
            "target_words": [{"target": h["target"], "category": h["category"], "matched": h["matched"], "onset_s": h["start"],
                              "offset_s": h["end"], "speaker": names.role(h["speaker"]), "segment_id": h["seg"]}
                             for h in hits or []],
            "codes": [{"code": label, "code_id": x.code, "onset_s": _r3(x.start), "offset_s": _r3(x.end),
                       "text": x.text, "whole_line": x.i0 is None, "segment_id": x.seg,
                       "coded_by": (x.coded_by or "").removeprefix("human:")} for label, x in tags or []],
        }
        f = path(".json")
        f.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        files.append(f)

    if "textgrid" in formats:
        tiers: dict[str, list] = {}
        for s in segs:  # one tier per speaker, then every word, the answers and the target words
            tiers.setdefault(names.role(s.speaker), []).append((s.start, s.end, s.text))
        tiers["words"] = [(w.start, w.end, w.text) for s in segs for w in s.words
                          if w.start is not None and w.end is not None]
        tiers["answers"] = [(a.start, a.end, f"Q{i}: {a.text}") for i, _q, a in answers
                            if a.outcome == "answered" and a.start is not None and a.end is not None]
        if hits:
            tiers["target words"] = [(h["start"], h["end"], h["target"]) for h in hits]
        for label, x in tags or []:  # one tier per code (the same code can overlap another, not itself)
            if x.start is not None and x.end is not None:
                tiers.setdefault(f"code: {label}", []).append((x.start, x.end, x.text))
        xmax = max([p.source().duration_s, *[s.end for s in segs]])
        f = path(".TextGrid")
        f.write_text(_textgrid(tiers, xmax), encoding="utf-8")
        files.append(f)
    return files


def _textgrid(tiers: dict[str, list[tuple[float, float, str]]], xmax: float) -> str:
    """Praat TextGrid (long text format). Interval tiers must cover 0..xmax without gaps or
    overlaps, so gaps become empty intervals and an overlapping start is moved to the previous end."""
    def q(s: str) -> str:
        return '"' + " ".join(str(s).split()).replace('"', '""') + '"'

    xmax = round(float(xmax), 3)
    out = ['File type = "ooTextFile"', 'Object class = "TextGrid"', "", "xmin = 0", f"xmax = {xmax}",
           "tiers? <exists>", f"size = {len(tiers)}", "item []:"]
    for n, (name, items) in enumerate(tiers.items(), start=1):
        ivs, at = [], 0.0
        for a, b, text in sorted(items):
            a, b = max(round(a, 3), at), min(round(b, 3), xmax)
            if b - a < 0.001:
                continue
            if a > at:
                ivs.append((at, a, ""))
            ivs.append((a, b, text))
            at = b
        if at < xmax or not ivs:
            ivs.append((at, xmax, ""))
        out += [f"    item [{n}]:", '        class = "IntervalTier"', f"        name = {q(name)}",
                "        xmin = 0", f"        xmax = {xmax}", f"        intervals: size = {len(ivs)}"]
        for k, (a, b, text) in enumerate(ivs, start=1):
            out += [f"        intervals [{k}]:", f"            xmin = {a}", f"            xmax = {b}",
                    f"            text = {q(text)}"]
    return "\n".join(out) + "\n"


def _export_eaf(p: Participant, segs, names: _SpeakerNames, questions, flags, path: Path) -> Path:
    from pympi.Elan import Eaf

    eaf = Eaf(author="WhisCriber")
    src = p.source()
    mime = "video/mp4" if src.video else "audio/x-wav"
    eaf.add_linked_file(Path(src.original_path).resolve().as_uri(), relpath=src.file_name, mimetype=mime)

    def add(tier: str, start: float, end: float, value: str, last_end: dict):
        if tier not in eaf.tiers:
            eaf.add_tier(tier)
        a, b = int(round(start * 1000)), int(round(end * 1000))
        a = max(a, last_end.get(tier, 0))  # ELAN tiers cannot overlap
        if b <= a:
            return
        eaf.add_annotation(tier, a, b, value)
        last_end[tier] = b

    last: dict[str, int] = {}
    for s in sorted(segs, key=lambda s: s.start):
        add(names.role(s.speaker), s.start, s.end, s.text, last)
    for i, q in enumerate(questions, start=1):
        a = flags.get(q.id)
        if a and a.outcome == "answered" and a.start is not None and a.end is not None:
            add("Answers", a.start, a.end, f"Q{i}: {a.text}", last)
    if "default" in eaf.tiers and len(eaf.tiers) > 1:
        eaf.remove_tier("default")
    eaf.to_file(str(path))
    return path


def _write_xlsx(path: Path, project: Project, questions, wide_header, wide_rows, long_header, long_rows,
                orphan_codes) -> Path:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "Answers (wide)"
    for sheet, header, rows in ((ws, wide_header, wide_rows), (wb.create_sheet("Answers (long)"), long_header, long_rows)):
        sheet.append(header)
        for r in rows:
            sheet.append(r)
        for c in sheet[1]:
            c.font = Font(bold=True)
        sheet.freeze_panes = "B2"
        for i, h in enumerate(header, start=1):
            width = 44 if h.endswith("answer") or h in ("answer", "question") else max(10, min(24, len(h) + 2))
            sheet.column_dimensions[get_column_letter(i)].width = width
    qs = wb.create_sheet("Questions")
    cats = project.settings.scoring.categories
    qs.append(["number", "id", "name", "question", *[f"{c.label} ({_pts(c.score)})" for c in cats], "other wordings"])
    for i, q in enumerate(questions, start=1):
        qs.append([i, q.id, q.label, q.text, *["; ".join(q.expected.get(c.id, [])) for c in cats], " | ".join(q.variants)])
    qs.column_dimensions["D"].width = 70
    for k in range(5, 6 + len(cats)):
        qs.column_dimensions[get_column_letter(k)].width = 28
    for c in qs[1]:
        c.font = Font(bold=True)
    info = wb.create_sheet("Export info")
    for k, v in [("Project", project.settings.name), ("Exported", now_iso()),
                 ("Language", project.settings.transcription.language),
                 ("Model", project.settings.transcription.model),
                 ("Outcomes", "answered / no answer (asked, not answered) / not asked / not coded"),
                 ("Times", "onset = start, offset = end; *_s columns in seconds from the start of the recording, "
                           "the others as minutes:seconds.milliseconds"),
                 ("Latency", "answer onset minus question offset (where the question ended, found automatically)"),
                 ("Score", "points per answer: " + ", ".join(
                     f"{label} = {_pts(v)}" for label, v in [
                         *[(c.label, c.score) for c in project.settings.scoring.categories],
                         (project.settings.scoring.other_label, project.settings.scoring.other),
                         ("no answer", project.settings.scoring.no_answer),
                         ("not asked", project.settings.scoring.not_asked)])
                  + ". score_total adds the scored questions."),
                 ("Coding", "manual = coded or checked by a person; automatic = suggested by WhisCriber, "
                            "not yet checked (filter on this before analysing)"),
                 ("Codes for removed questions", ", ".join(orphan_codes) or "none")]:
        info.append([k, v])
    info.column_dimensions["A"].width = 28
    info.column_dimensions["B"].width = 80
    for row in info.iter_rows():
        row[1].alignment = Alignment(wrap_text=True)
    wb.save(path)
    return path
