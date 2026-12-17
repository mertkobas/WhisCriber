"""Automatic answer finding (M3): question matching + local LLM, results for human review.

For each transcribed recording and each question:
  1. find where the question was asked (engines/flagging.match_questions),
  2. take the lines between that question and the next one,
  3. ask the local LLM (Ollama) for the child's answer - first reply, ignoring
     the experimenter's echo - as exact words + confidence,
  4. validate the reply (lines exist, words really occur); otherwise fall back
     to a simple rule (first reply by someone other than the questioner).

Suggestions go into flags.json with status "llm_suggested" (or "auto" for
the rule) and NEVER replace an answer a person has confirmed. Every run is
also saved unchanged in auto_codes/<timestamp>.json, so agreement between the
automatic coding and human coders can be computed later (reliability).
"""

from __future__ import annotations

import time
from datetime import datetime

from ..engines import llm
from ..engines.flagging import answer_candidates, locate_words, marked_question, match_questions, rule_answer
from ..project.answers import derive
from ..project.categories import refresh_category
from ..project.models import Answer, Flags, Question, Segment, WordRef, now_iso
from ..project.store import Participant, Project, write_json_atomic

SYSTEM = ("You help a developmental psychologist code video-recorded interviews with children. "
          "You only answer with the requested JSON.")

SCHEMA = {
    "type": "object",
    "properties": {
        "answered": {"type": "boolean"},
        "lines": {"type": "array", "items": {"type": "string"}},
        "answer_words": {"type": "string"},
        "confidence": {"type": "number"},
    },
    "required": ["answered", "lines", "answer_words", "confidence"],
}


def _fmt(t: float) -> str:
    m, s = divmod(t, 60)
    return f"{int(m):02d}:{s:04.1f}"


def build_prompt(q: Question, q_lines: list[Segment], cands: list[Segment], speaker_name,
                 show_speakers: bool = False) -> str:
    """show_speakers: only when researchers assigned roles. Raw diarization labels mislead the
    model (on the pilot files the child's answer often had the questioner's label)."""
    if show_speakers:
        lines = "\n".join(f"L{k} | {_fmt(s.start)} | {speaker_name(s.speaker)} | {s.text}"
                          for k, s in enumerate(cands, start=1))
        header = "id | time | speaker | words"
        speaker_rule = "- Speaker roles were checked by a researcher but can still be wrong for short replies."
    else:
        lines = "\n".join(f"L{k} | {_fmt(s.start)} | {s.text}" for k, s in enumerate(cands, start=1))
        header = "id | time | words"
        speaker_rule = "- Speakers are not labelled: judge who is talking from the content and the order."
    return f"""In a recorded interview, this question was put to a child:
"{q.text}"

Transcript lines right after the question ({header}):
{lines}

Find the CHILD's answer to this question.
How these interviews go: the question is asked, the child answers (often with just a word or two),
and then the experimenter usually repeats the child's answer back ("First place?", "Water.",
"Did you say water?") before moving on.
Rules:
- The answer is the child's FIRST reply that actually answers the question. Skip comments, hedges and
  remarks that are not an answer ("Oh, this is easy", "It depends", "This is a trick question", "Um").
- When the same short reply appears twice in a row, the FIRST one is the child's answer and the second
  is the experimenter's echo - choose the first.
- If the answer is inside a longer sentence, answer_words is only the answer itself:
  "I'm going with water" -> "water"; "I do this all the time, Emily" -> "Emily".
- The transcript is automatic and can mishear children: a word that sounds like a likely answer
  (e.g. "Mom" for "Mo") still counts as the answer.
{speaker_rule}
- Many questions are trick questions and children often give the WRONG answer. A wrong answer is still
  an answer - do not judge whether it is correct. A one-word reply that completes a rhyme or phrase
  from the question (e.g. "Mo" after "Eenie, Meenie, Miney") is also an answer.
- "I don't know" or a guess counts as an answer. Only if nobody replies to the question at all,
  set answered to false and lines to [].
- answer_words: copy ONLY the words that form the answer, exactly as written in the chosen line
  (leave out fillers like "um" and unrelated words).
- lines: the id(s) of the line(s) containing answer_words, usually one.
- confidence: 0 to 1, how sure you are.

Example 1. Question: "What colour is the sky?" Lines: L1 | Um, blue. / L2 | Blue? / L3 | Okay, next one.
Answer: {{"answered": true, "lines": ["L1"], "answer_words": "blue", "confidence": 0.9}}
Example 2. Question: "What is 2 plus 2?" Lines: L1 | Oh, that's easy. / L2 | I think it's four. / L3 | Four?
Answer: {{"answered": true, "lines": ["L2"], "answer_words": "four", "confidence": 0.85}}

Reply as JSON: {{"answered": true/false, "lines": ["L1"], "answer_words": "...", "confidence": 0.0}}"""


class FlagRunner:
    def __init__(self, project: Project, echo=print, progress=None, cancel=None):
        self.project = project
        self.settings = project.settings.flagging
        self.echo = echo
        self.progress = progress or (lambda *a: None)
        self.cancel = cancel
        self.llm_ok = False
        self.llm_problem: str | None = None

    def _prepare_llm(self):
        if not self.settings.use_llm:
            self.llm_problem = "LLM switched off in settings"
            return
        try:
            llm.ensure_running()
        except llm.LLMError as e:
            self.llm_problem = str(e)
            return
        if not llm.has_model(self.settings.llm_model):
            self.llm_problem = (f"model {self.settings.llm_model} is not downloaded "
                                f"(run: ollama pull {self.settings.llm_model})")
            return
        self.llm_ok = True

    def run(self, only: list[str] | None = None) -> dict:
        t0 = time.perf_counter()
        qs = self.project.settings.questions
        if not qs:
            raise ValueError("Add the questions first.")
        parts = [p for p in self.project.participants()
                 if p.transcript_path.exists() and (not only or p.id in only)]
        self._prepare_llm()
        self.echo(f"Finding answers to {len(qs)} question(s) in {len(parts)} recording(s) - "
                  + (f"using {self.settings.llm_model}" if self.llm_ok
                     else f"rule-based only ({self.llm_problem})"))
        done, stats = [], {"suggested": 0, "kept_human": 0, "not_found": 0}
        try:
            for i, p in enumerate(parts):
                if self.cancel is not None and self.cancel.is_set():
                    self.echo("Stopped by user.")
                    break
                self.progress("flag", i, len(parts), p.id)
                s = self.flag_participant(p)
                for k in stats:
                    stats[k] += s[k]
                done.append(p.id)
                self.echo(f"  [answers] {p.id}: {s['suggested']} suggested, {s['kept_human']} already coded "
                          f"by a person kept, {s['not_found']} question(s) not found")
        finally:
            if self.llm_ok:
                llm.unload(self.settings.llm_model)
        return {"done": done, **stats, "llm": self.settings.llm_model if self.llm_ok else None,
                "llm_problem": self.llm_problem, "seconds": round(time.perf_counter() - t0, 1)}

    # ------------------------------------------------------------------ one recording
    def flag_participant(self, p: Participant) -> dict:
        t = p.transcript()
        segs = sorted(t.segments, key=lambda s: s.start)
        by_id = {s.id: s for s in segs}
        spk = p.speakers().speakers if p.speakers_path.exists() else {}
        roles = {k: v.role for k, v in spk.items()}

        def speaker_name(label):
            if not label:
                return "unknown speaker"
            r = roles.get(label)
            return f"{r} ({label})" if r else label

        qs = self.project.settings.questions
        matches = match_questions(qs, segs, roles, self.settings.min_question_score)
        flags = p.flags()
        # A question location marked by a coder replaces what the search found, for any question.
        marked = {q.id: flags.answers[q.id] for q in qs if q.id in flags.answers
                  and flags.answers[q.id].question_source == "human" and flags.answers[q.id].question_segment_ids}
        whole = {i for a in marked.values() for i in a.question_segment_ids if i not in {r.seg for r in a.question_words}}
        matches = {k: m for k, m in matches.items() if k not in marked and not whole & set(m.segment_ids)}
        for qid, e in marked.items():
            matches[qid] = marked_question(qid, e.question_segment_ids, e.question_start, e.question_end,
                                           e.question_words, by_id)
        auto: dict[str, dict] = {}
        stats = {"suggested": 0, "kept_human": 0, "not_found": 0}
        for q in qs:
            m = matches.get(q.id)
            a = self._suggest(q, m, matches, segs, by_id, roles, speaker_name)
            derive(a, by_id)
            if q.id in marked:
                e = marked[q.id]
                a.question_source, a.question_coded_by, a.question_words = "human", e.question_coded_by, e.question_words
            refresh_category(a, q)
            auto[q.id] = a.model_dump()
            if m is None:
                stats["not_found"] += 1
            existing = flags.answers.get(q.id)
            if existing and existing.status == "human_confirmed":
                stats["kept_human"] += 1
                if m and not existing.question_segment_ids:  # add question position for latency
                    existing.question_segment_ids = m.segment_ids
                    existing.question_start, existing.question_end = m.start, m.end
                continue
            flags.answers[q.id] = a
            stats["suggested"] += 1

        write_json_atomic(p.flags_path, Flags.model_validate(flags.model_dump()))
        stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
        record = {"created": now_iso(), "method": f"llm:{self.settings.llm_model}" if self.llm_ok else "rule",
                  "settings": self.settings.model_dump(),
                  "questions": [q.model_dump() for q in qs], "answers": auto}
        write_json_atomic(p.dir / "auto_codes" / f"{stamp}.json", record)
        p.append_history(record["method"], "auto_codes", after={**stats, "file": f"auto_codes/{stamp}.json"})
        return stats

    def _suggest(self, q, m, matches, segs, by_id, roles, speaker_name) -> Answer:
        if m is None:
            return Answer(outcome="not_asked", status="auto", source="rule", confidence=0.3,
                          note="The question was not found in the transcript.")
        base = dict(question_segment_ids=m.segment_ids, question_start=m.start, question_end=m.end)
        qfactor = 0.6 + 0.4 * min(m.score, 100) / 100  # weaker question match -> lower confidence
        cands, offsets = answer_candidates(m, matches, segs, self.settings.max_answer_window_s)
        cands = cands[:14]
        if not cands:
            return Answer(outcome="no_answer", status="auto", source="rule", confidence=round(0.5 * qfactor, 2),
                          note="No speech between this question and the next.", **base)
        if self.llm_ok:
            try:
                q_lines = [by_id[i] for i in m.segment_ids if i in by_id]
                show = any(roles.get(s.speaker or "") for s in cands)
                r = llm.generate_json(self.settings.llm_model,
                                      build_prompt(q, q_lines, cands, speaker_name, show_speakers=show),
                                      SCHEMA, system=SYSTEM, think=self.settings.llm_think)
                a = self._from_llm(r, cands, offsets, qfactor, base)
                if a.outcome == "no_answer" and cands[0].start - m.end < 6:
                    # someone spoke right after the question: a "no answer" verdict needs a human look
                    a.confidence = round((a.confidence or 0) * 0.4, 2)
                    a.note = "The LLM found no answer, but there is speech right after the question."
                return a
            except (llm.LLMError, ValueError, KeyError, TypeError) as e:
                self.echo(f"    LLM reply for {q.id} unusable ({e}); using the simple rule")
        s = rule_answer(m, cands, roles)
        return Answer(**self._target([s], offsets), outcome="answered", status="auto", source="rule",
                      confidence=round(0.45 * qfactor, 2), note="First reply after the question (rule).", **base)

    @staticmethod
    def _target(lines: list[Segment], offsets: dict[str, int]) -> dict:
        """Whole lines -> segment_ids; partial lines (sharing a line with a question) -> word refs."""
        if not any(s.id in offsets for s in lines):
            return {"segment_ids": [s.id for s in lines]}
        refs = [WordRef(seg=s.id, i0=offsets.get(s.id, 0), i1=offsets.get(s.id, 0) + max(len(s.words) - 1, 0))
                for s in lines]
        return {"words": refs, "segment_ids": [s.id for s in lines]}

    def _from_llm(self, r: dict, cands: list[Segment], offsets: dict[str, int], qfactor: float,
                  base: dict) -> Answer:
        conf = float(r.get("confidence", 0.5))
        conf = max(0.0, min(1.0, conf)) * qfactor
        src = f"llm:{self.settings.llm_model}"
        if not r.get("answered"):
            return Answer(outcome="no_answer", status="llm_suggested", source=src, confidence=round(conf, 2),
                          note="The LLM found no answer from the child.", **base)
        ids = {f"L{k}": s for k, s in enumerate(cands, start=1)}
        chosen = [ids[x] for x in r.get("lines", []) if x in ids]
        if not chosen:
            raise ValueError(f"lines {r.get('lines')} not among the candidates")
        words = locate_words(str(r.get("answer_words", "")), chosen) if r.get("answer_words") else []
        if not words:  # words not found exactly: keep whole lines, trust it a bit less
            return Answer(**self._target(chosen, offsets), status="llm_suggested", source=src,
                          confidence=round(conf * 0.8, 2), note=f"LLM answer: {r.get('answer_words')!r}", **base)
        refs = [WordRef(seg=sid, i0=i0 + offsets.get(sid, 0), i1=i1 + offsets.get(sid, 0)) for sid, i0, i1 in words]
        return Answer(words=refs, segment_ids=[w.seg for w in refs], status="llm_suggested", source=src,
                      confidence=round(conf, 2), **base)
