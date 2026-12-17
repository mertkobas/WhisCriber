"""ffmpeg/ffprobe: probing, hashing and browser-playable proxies."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

from ..project.models import AudioInfo, SourceFile, VideoInfo

MEDIA_EXTENSIONS = {
    ".mp4", ".mov", ".m4v", ".mkv", ".avi", ".wmv", ".mts", ".m2ts", ".webm", ".mpg", ".mpeg",
    ".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wma",
}

# Windows: don't flash a console window when called from the GUI later.
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class MediaError(Exception):
    pass


def require_ffmpeg() -> None:
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            raise MediaError(f"{tool} was not found. Install ffmpeg: in WhisCriber open Setup, step 2.")


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       creationflags=_NO_WINDOW)
    if r.returncode != 0:
        raise MediaError(f"{cmd[0]} failed ({r.returncode}): {r.stderr.strip()[-1500:]}")
    return r


def sha256(path: Path, chunk: int = 4 * 2**20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while b := f.read(chunk):
            h.update(b)
    return h.hexdigest()


def probe(path: Path) -> SourceFile:
    r = _run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)])
    info = json.loads(r.stdout)
    fmt = info.get("format", {})
    video = audio = None
    for s in info.get("streams", []):
        if s.get("codec_type") == "video" and video is None and s.get("disposition", {}).get("attached_pic") != 1:
            fps = None
            if "/" in s.get("avg_frame_rate", ""):
                n, d = s["avg_frame_rate"].split("/")
                fps = round(float(n) / float(d), 3) if float(d) else None
            video = VideoInfo(codec=s.get("codec_name", "?"), width=s.get("width", 0),
                              height=s.get("height", 0), fps=fps, pix_fmt=s.get("pix_fmt"))
        elif s.get("codec_type") == "audio" and audio is None:
            audio = AudioInfo(codec=s.get("codec_name", "?"), sample_rate=int(s.get("sample_rate", 0)),
                              channels=int(s.get("channels", 0)))
    if audio is None:
        raise MediaError(f"{path.name}: no audio track")
    duration = float(fmt.get("duration") or 0)
    if duration <= 0:
        raise MediaError(f"{path.name}: could not read duration")
    return SourceFile(
        original_path=str(path.resolve()), file_name=path.name, sha256=sha256(path),
        size_bytes=path.stat().st_size, duration_s=round(duration, 3),
        container=fmt.get("format_name", "?"), video=video, audio=audio,
    )


def decode_audio(path: str | Path, sr: int = 16000, start: float | None = None, end: float | None = None):
    """Decode any media file (or only start..end seconds of it) to mono float32 samples at `sr` Hz."""
    import numpy as np

    span = []
    if start is not None:
        span += ["-ss", f"{max(start, 0):.3f}"]
    if end is not None:
        span += ["-to", f"{end:.3f}"]
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", *span, "-i", str(path), "-f", "s16le", "-ac", "1",
                        "-ar", str(sr), "-"], capture_output=True, creationflags=_NO_WINDOW)
    if r.returncode != 0:
        raise MediaError(f"ffmpeg could not decode {path}: {r.stderr.decode(errors='replace')[-800:]}")
    return np.frombuffer(r.stdout, np.int16).astype(np.float32) / 32768.0


def proxy_can_copy(src: SourceFile) -> bool:
    """True if the original already plays in a browser: H.264 8-bit 4:2:0 + AAC."""
    v, a = src.video, src.audio
    video_ok = v is None or (v.codec == "h264" and v.pix_fmt in ("yuv420p", "yuvj420p"))
    return video_ok and a is not None and a.codec == "aac" and "mp4" in src.container


def make_proxy(src: SourceFile, dst: Path) -> str:
    """Create proxy.mp4. Returns 'copied' (lossless remux, seconds) or 'transcoded'."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.stem + ".partial.mp4")
    base = ["ffmpeg", "-y", "-v", "error", "-i", src.original_path, "-map", "0:v:0?", "-map", "0:a:0",
            "-sn", "-dn", "-map_metadata", "-1"]
    if proxy_can_copy(src):
        cmd = base + ["-c", "copy", "-movflags", "+faststart", str(tmp)]
        mode = "copied"
    else:
        # Cap at 720p: plenty for reviewing, much smaller and faster to seek.
        cmd = base + ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
                      "-vf", "scale=-2:'min(720,ih)'", "-c:a", "aac", "-b:a", "128k", "-ac", "2",
                      "-movflags", "+faststart", str(tmp)]
        mode = "transcoded"
    _run(cmd)
    tmp.replace(dst)
    return mode
