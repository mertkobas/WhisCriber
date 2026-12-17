"""Builds three invented "interviews" for screenshots, the website and for trying WhisCriber out.

    uv run python scripts/make_demo.py <output folder>

Nobody is recorded: the voices are Windows' own computer voices (the "child" is one of them,
pitched up), the picture is drawn, and the answers are made up. Use these, never recordings of
real participants, for anything public. Needs Windows (speech), ffmpeg and Pillow.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import wave
from pathlib import Path

from PIL import Image, ImageDraw

# (speaker, text, pause before it in seconds); E = experimenter, P = participant
ASK = {
    "cow": "Here is the first one. What do cows drink?",
    "penguin": "Good. Do penguins live at the North Pole?",
    "months": "Okay. How many months of the year have twenty eight days?",
    "birds": "Last one. Why do birds have feathers?",
}
HELLO = ("E", "Hi! Thank you for coming today. I am going to ask you some questions about animals and other things.", 0.4)
BYE = ("E", "Great job. Those were all my questions. Thank you!", 0.8)
DEMOS = {
    "P01_session1": [HELLO, ("E", ASK["cow"], 0.7), ("P", "Milk.", 1.2), ("E", "Milk?", 0.8),
                     ("E", ASK["penguin"], 0.9), ("P", "No, they live at the South Pole.", 1.6),
                     ("E", ASK["months"], 0.9), ("P", "That is a tricky one. One. February.", 2.1), ("E", "One, okay.", 0.8),
                     ("E", ASK["birds"], 0.9), ("P", "Because they want to fly, and because it is cold up there.", 1.4), BYE],
    "P02_session1": [HELLO, ("E", ASK["cow"], 0.7), ("P", "Cows drink water.", 1.9), ("E", "Water, okay.", 0.8),
                     ("E", ASK["penguin"], 0.9), ("P", "Yes, I think so.", 1.1),
                     ("E", ASK["months"], 0.9), ("P", "All of them.", 2.8), ("E", "All of them?", 0.8),
                     ("E", ASK["birds"], 0.9), ("P", "So that they stay warm.", 1.7), BYE],
    "P03_session1": [HELLO, ("E", ASK["cow"], 0.7), ("P", "I think milk.", 1.0),
                     ("E", ASK["penguin"], 0.9), ("P", "Yes.", 0.9), ("E", "Yes?", 0.8),
                     ("E", ASK["months"], 0.9), ("P", "Twelve.", 2.4),
                     ("E", ASK["birds"], 0.9), ("P", "To fly, because wings need feathers.", 1.5), BYE],
}
VOICE = {"E": "Microsoft David Desktop", "P": "Microsoft Zira Desktop"}


def speak(lines: list[tuple[str, str]], folder: Path) -> None:
    """Each line -> folder/NN_raw.wav with Windows' speech synthesiser."""
    ps = ["Add-Type -AssemblyName System.Speech", "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer"]
    for i, (who, text) in enumerate(lines):
        ps += [f"$s.SelectVoice('{VOICE[who]}')", f"$s.Rate = {1 if who == 'P' else 0}",
               f"$s.SetOutputToWaveFile('{folder / f'{i:02d}_raw.wav'}')", f"$s.Speak('{text}')", "$s.SetOutputToNull()"]
    script = folder / "speak.ps1"
    script.write_text("\n".join(ps), encoding="utf-8-sig")
    subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)], check=True)


def ffmpeg(*args) -> None:
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *map(str, args)], check=True)


def figure(d: ImageDraw.ImageDraw, x: int, base: int, size: float, shirt: str, shade: str, hair: str, skin: str, talking: bool,
           flip: int) -> None:
    """Head and shoulders, seen from the front, sitting behind the table."""
    s = lambda v: v * size  # noqa: E731
    d.rounded_rectangle((x - s(130), base - s(170), x + s(130), base + s(120)), radius=s(90), fill=shirt)
    d.pieslice((x - s(130), base - s(170), x + s(130), base + s(90)), 270 if flip > 0 else 90, 90 if flip > 0 else 270, fill=shade)
    d.rounded_rectangle((x - s(30), base - s(215), x + s(30), base - s(140)), radius=s(26), fill=skin)
    d.ellipse((x - s(88), base - s(398), x + s(88), base - s(248)), fill=hair)
    d.ellipse((x - s(76), base - s(375), x + s(76), base - s(195)), fill=skin)
    d.pieslice((x - s(84), base - s(398), x + s(84), base - s(250)), 180, 360, fill=hair)
    for dx in (-30, 30):
        d.ellipse((x + s(dx - 7), base - s(298), x + s(dx + 7), base - s(280)), fill="#23303f")
    if talking:
        d.ellipse((x - s(16), base - s(250), x + s(16), base - s(222)), fill="#7a2f35")
    else:
        d.arc((x - s(22), base - s(258), x + s(22), base - s(228)), 20, 160, fill="#7a2f35", width=max(2, int(s(5))))


def scene(talking: str | None, path: Path) -> None:
    k = 2  # drawn at twice the size, then reduced: smooth edges
    img = Image.new("RGB", (1280 * k, 720 * k), "#f3dfb8")
    d = ImageDraw.Draw(img)
    r = lambda *v: tuple(int(a * k) for a in v)  # noqa: E731
    d.rectangle(r(0, 0, 1280, 720), fill="#f6e3bf")
    d.rectangle(r(0, 430, 1280, 720), fill="#e7c88f")
    d.rounded_rectangle(r(450, 70, 830, 330), radius=14 * k, fill="#8a5a36")  # window
    view = Image.new("RGB", (352 * k, 232 * k), "#9ed0ee")  # what is outside, cut to the window
    v = ImageDraw.Draw(view)
    v.ellipse(r(236, 20, 306, 90), fill="#ffe08a")
    v.ellipse(r(-60, 130, 240, 400), fill="#7fb36a")
    v.ellipse(r(140, 150, 440, 400), fill="#6aa058")
    img.paste(view, r(464, 84))
    d.rectangle(r(634, 84, 646, 316), fill="#8a5a36")
    d.rectangle(r(450, 316, 830, 332), fill="#8a5a36")
    big = ImageDraw.Draw(img)
    figure(big, 330 * k, 560 * k, 1.0 * k * .92, "#2458c6", "#1c479f", "#3b2a22", "#e2b08c", talking == "E", 1)
    figure(big, 950 * k, 580 * k, 1.0 * k * .74, "#e2683c", "#c3552d", "#7a4a25", "#f0c6a0", talking == "P", -1)
    d.rounded_rectangle(r(90, 560, 1190, 760), radius=26 * k, fill="#b98550")
    d.rectangle(r(90, 560, 1190, 584), fill="#cf9a62")
    for x, c in ((560, "#ffffff"), (640, "#ffffff"), (720, "#ffffff")):  # cards on the table
        d.rounded_rectangle(r(x - 34, 600, x + 34, 690), radius=8 * k, fill=c)
    d.ellipse(r(545, 625, 575, 655), fill="#3b2a22")
    d.polygon(r(640, 618, 662, 662, 618, 662), fill="#2458c6")
    d.rounded_rectangle(r(704, 624, 736, 660), radius=6 * k, fill="#e2683c")
    who = {"E": 330, "P": 950}.get(talking or "")
    if who:
        top = 170 if talking == "E" else 250
        for i, w in enumerate((16, 34, 24)):  # a small sound mark beside whoever is talking
            x = who + (112 + i * 20) * (-1 if talking == "E" else 1)
            d.rounded_rectangle(r(x - 5, top - w, x + 5, top + w), radius=5 * k, fill="#23303f")
    img.resize((1280, 720), Image.LANCZOS).save(path)


def build(name: str, lines: list[tuple[str, str, float]], out: Path) -> Path:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        speak([(who, text) for who, text, _ in lines], tmp)
        for w in ("E", "P", None):
            scene(w, tmp / f"{w or 'idle'}.png")
        audio, pics = [], []
        for i, (who, _text, pause) in enumerate(lines):
            pitch = "asetrate=22050*1.28,aresample=16000,atempo=0.92," if who == "P" else "aresample=16000,"
            ffmpeg("-i", tmp / f"{i:02d}_raw.wav", "-af",
                   pitch + "silenceremove=start_periods=1:start_threshold=-50dB,areverse,"
                   "silenceremove=start_periods=1:start_threshold=-50dB,areverse", "-ac", 1, "-ar", 16000, tmp / f"{i:02d}.wav")
            ffmpeg("-f", "lavfi", "-i", "anoisesrc=colour=pink:amplitude=0.0006:sample_rate=16000", "-t", pause, "-ac", 1,
                   tmp / f"{i:02d}_gap.wav")  # quiet room noise instead of digital silence
            with wave.open(str(tmp / f"{i:02d}.wav")) as w:
                dur = w.getnframes() / w.getframerate()
            audio += [f"file '{i:02d}_gap.wav'", f"file '{i:02d}.wav'"]
            pics += ["file 'idle.png'", f"duration {pause:.3f}", f"file '{who}.png'", f"duration {dur:.3f}"]
        pics += ["file 'idle.png'", "duration 1.0", "file 'idle.png'"]
        (tmp / "a.txt").write_text("\n".join(audio), encoding="ascii")
        (tmp / "v.txt").write_text("\n".join(pics), encoding="ascii")
        ffmpeg("-f", "concat", "-safe", 0, "-i", tmp / "a.txt", "-c:a", "pcm_s16le", tmp / "a.wav")
        mp4 = out / f"{name}.mp4"
        ffmpeg("-f", "concat", "-safe", 0, "-i", tmp / "v.txt", "-i", tmp / "a.wav", "-vf", "fps=25,format=yuv420p",
               "-c:v", "libx264", "-preset", "medium", "-crf", 20, "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", mp4)
    return mp4


if __name__ == "__main__":
    folder = Path(sys.argv[1] if len(sys.argv) > 1 else "demo")
    folder.mkdir(parents=True, exist_ok=True)
    for demo, script in DEMOS.items():
        print("made", build(demo, script, folder))
