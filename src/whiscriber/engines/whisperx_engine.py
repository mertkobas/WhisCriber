"""WhisperX engine: faster-whisper ASR -> wav2vec2 alignment -> pyannote diarization."""

from __future__ import annotations

import gc
from contextlib import contextmanager
from importlib.metadata import version
from pathlib import Path

from ..project.questions import whisper_prompt
from .base import TranscriptionEngine


def _free_gpu():
    gc.collect()
    try:
        import torch

        if torch.cuda.is_available():
            torch.cuda.empty_cache()
            torch.cuda.ipc_collect()
    except Exception:
        pass


def _device(setting: str) -> str:
    if setting != "auto":
        return setting
    import torch

    return "cuda" if torch.cuda.is_available() else "cpu"


def listen_again(settings, media_path: Path, start: float, end: float, prompt: str | None = None,
                 log=print) -> list[dict]:
    """Transcribe only start..end of a recording, more sensitively than the batch run.

    The batch run lets a voice-activity filter skip quiet stretches, which is how soft
    child answers get lost. Here Whisper hears the whole stretch (no filter), with the
    preceding lines as context, and the words are aligned as usual. Returns lines with
    times in the recording's clock: [{start, end, text, words: [{text, start, end, score}]}].
    """
    import whisperx
    from faster_whisper import WhisperModel

    from .media import decode_audio

    device = _device(settings.device)
    compute_type = settings.compute_type if device == "cuda" else "int8"
    audio = decode_audio(media_path, start=start, end=end)
    if len(audio) < 1600:  # < 0.1 s
        return []
    model = align_model = None
    try:
        log(f"loading Whisper {settings.model} on {device}")
        model = WhisperModel(settings.model, device=device, compute_type=compute_type)
        segs, _ = model.transcribe(audio, language=settings.language, vad_filter=False, beam_size=5,
                                   condition_on_previous_text=False, initial_prompt=prompt or None)
        text = " ".join(s.text.strip() for s in segs if s.text.strip() and s.no_speech_prob < 0.9)
        del model
        model = None
        _free_gpu()
        if not text:
            return []
        # Whisper's own times are unreliable on a short stretch without the voice filter (they
        # collapse to its start). Only its text is used: the aligner finds the words anywhere in
        # the stretch, and the lines are split again at pauses below.
        heard = [{"start": 0.0, "end": len(audio) / 16000, "text": text}]
        name = WhisperXEngine.LARGE_ALIGN.get(settings.language) if settings.align_model == "auto" \
            else (settings.align_model or None)
        log("aligning words")
        align_model, meta = whisperx.load_align_model(language_code=settings.language, device=device,
                                                      model_name=name)
        aligned = whisperx.align(heard, align_model, meta, audio, device, return_char_alignments=False)["segments"]
    finally:
        del model, align_model
        _free_gpu()
    out = []
    for s in aligned:
        words = [{"text": w.get("word", ""), "start": _shift(w.get("start"), start), "end": _shift(w.get("end"), start),
                  "score": w.get("score")} for w in s.get("words", []) if w.get("word")]
        if not words:
            if s.get("text", "").strip():
                out.append({"start": _shift(s["start"], start), "end": _shift(s["end"], start),
                            "text": s["text"].strip(), "words": []})
            continue
        # a pause inside one heard line usually means another speaker (answer, then the echo)
        part = [words[0]]
        for w in words[1:]:
            prev_end = next((x["end"] for x in reversed(part) if x["end"] is not None), None)
            if w["start"] is not None and prev_end is not None and w["start"] - prev_end > PAUSE_SPLIT_S:
                out.append(_line(part, s, start))
                part = []
            part.append(w)
        out.append(_line(part, s, start))
    return out


PAUSE_SPLIT_S = 0.7


def _line(words: list[dict], seg: dict, offset: float) -> dict:
    """One output line; words the aligner could not place (e.g. digits) fall back to the line's times."""
    starts = [w["start"] for w in words if w["start"] is not None] or [_shift(seg["start"], offset)]
    ends = [w["end"] for w in words if w["end"] is not None] or [_shift(seg["end"], offset)]
    return {"start": min(starts), "end": max(max(ends), min(starts) + 0.05),
            "text": " ".join(w["text"] for w in words), "words": words}


def _shift(t, offset: float):
    return None if t is None else round(float(t) + offset, 3)


class WhisperXEngine(TranscriptionEngine):
    name = "whisperx"

    @property
    def stages(self) -> tuple[str, ...]:
        return ("asr", "align", "diarize") if self.settings.diarize else ("asr", "align")

    LARGE_ALIGN = {"en": "WAV2VEC2_ASR_LARGE_LV60K_960H"}

    def align_model_name(self) -> str | None:
        m = self.settings.align_model
        if m == "auto":
            return self.LARGE_ALIGN.get(self.settings.language)  # None -> WhisperX default for the language
        return m or None

    def _audio(self, media_path: Path):
        import whisperx

        return whisperx.load_audio(str(media_path))  # ffmpeg -> 16 kHz mono float32

    @contextmanager
    def load_stage(self, stage: str):
        import whisperx

        s = self.settings
        device = _device(s.device)
        compute_type = s.compute_type if device == "cuda" else "int8"
        model = None
        try:
            if stage == "asr":
                initial_prompt, hotwords = whisper_prompt(self.questions, s.prompt_mode)
                self.log(f"  loading Whisper {s.model} on {device} ({compute_type}); prompt mode: {s.prompt_mode}")
                model = whisperx.load_model(
                    s.model, device, compute_type=compute_type, language=s.language,
                    asr_options={"condition_on_previous_text": s.condition_on_previous_text,
                                 "initial_prompt": initial_prompt, "hotwords": hotwords},
                    vad_options={"vad_onset": s.vad_onset, "vad_offset": s.vad_offset},
                )

                def run(media_path: Path, previous):
                    audio = self._audio(media_path)
                    out = model.transcribe(audio, batch_size=s.batch_size, language=s.language)
                    out["prompt"] = {"initial_prompt": initial_prompt, "hotwords": hotwords}
                    return out

            elif stage == "align":
                name = self.align_model_name()
                self.log(f"  loading alignment model {name or 'default'} for '{s.language}' on {device}")
                model, meta = whisperx.load_align_model(language_code=s.language, device=device, model_name=name)

                def run(media_path: Path, previous):
                    audio = self._audio(media_path)
                    return whisperx.align(previous["segments"], model, meta, audio, device,
                                          return_char_alignments=False)

            elif stage == "diarize":
                from huggingface_hub import get_token
                from whisperx.diarize import DiarizationPipeline

                token = get_token()
                self.log(f"  loading pyannote diarization on {device}")
                try:
                    model = DiarizationPipeline(token=token, device=device)
                except Exception as e:
                    hint = "" if token else " No Hugging Face token found - see docs/M0_SETUP.md section 3."
                    raise RuntimeError(f"Could not load the diarization model: {e}.{hint}") from e

                def run(media_path: Path, previous):
                    audio = self._audio(media_path)
                    turns = model(audio, min_speakers=s.min_speakers, max_speakers=s.max_speakers)
                    result = whisperx.assign_word_speakers(turns, previous)
                    result["diarization_turns"] = [
                        {"start": round(float(r.start), 3), "end": round(float(r.end), 3), "speaker": r.speaker}
                        for r in turns.itertuples()
                    ]
                    return result
            else:
                raise ValueError(f"Unknown stage {stage!r}")

            yield run
        finally:
            del model
            _free_gpu()

    def recover_after_error(self, exc: BaseException) -> None:
        _free_gpu()

    def finalize(self, stage_outputs: dict[str, dict]) -> dict:
        last = stage_outputs[self.stages[-1]]
        segments = []
        for seg in last["segments"]:
            segments.append({
                "start": seg.get("start"), "end": seg.get("end"), "text": seg.get("text", ""),
                "speaker": seg.get("speaker"),
                "words": [
                    {k: w.get(k) for k in ("word", "start", "end", "score", "speaker") if k in w}
                    for w in seg.get("words", [])
                ],
            })
        return {
            "segments": segments,
            "diarization_turns": last.get("diarization_turns", []),
            "language": stage_outputs["asr"].get("language", self.settings.language),
            "engine": {
                "name": self.name,
                "versions": {p: version(p) for p in ("whisperx", "faster-whisper", "ctranslate2",
                                                     "torch", "pyannote-audio")},
                "settings": self.settings.model_dump(),
                "prompt": stage_outputs["asr"].get("prompt"),
                "align_model": self.align_model_name() or f"whisperx default for '{self.settings.language}'",
                "diarization_model": "pyannote/speaker-diarization-community-1" if self.settings.diarize else None,
            },
        }
