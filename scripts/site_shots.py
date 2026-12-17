"""Takes the website's screenshots and the data of its opening picture from the demo project.

    uv run python scripts/site_shots.py "C:/ResearchProjects/Animal questions (demo)"

Needs the demo project (see make_demo.py) and Microsoft Edge. Writes docs/img/*.webp,
docs/demo.mp3 and docs/demo.js. Only ever point it at invented recordings.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SITE = REPO / "docs"
EDGE = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft/Edge/Application/msedge.exe"
PORT = 9333
CLIP = (9.5, 21.2)  # seconds of the first demo recording shown in the opening picture


def api(base: str, token: str, path: str, body: dict | None = None):
    req = urllib.request.Request(base + path, headers={"X-Token": token, "Content-Type": "application/json"},
                                 data=None if body is None else json.dumps(body).encode())
    with urllib.request.urlopen(req) as r:
        return json.loads(r.read())


def prepare(base: str, token: str) -> None:
    """A believable half-way state: one recording in progress, one finished, one not started."""
    api(base, token, "/api/reviewer", {"name": "RA 1"})
    api(base, token, "/api/role", {"role": "transcribe"})

    def op(pid, name, **kw):
        return api(base, token, f"/api/p/{pid}/op", {"op": name, **kw})

    p1 = api(base, token, "/api/p/P01_session1")
    if p1["transcript"]["review_status"] == "not_started":
        line = {s["text"]: s["id"] for s in p1["transcript"]["segments"]}
        for pid, text in (("P01_session1", "P01"), ("P02_session1", "P02"), ("P03_session1", "P03")):
            op(pid, "set_participant_id", value=text)
        for q in ("Q1", "Q2", "Q4"):
            op("P01_session1", "confirm_answer", qid=q)
        op("P01_session1", "tag", code="C1", seg_id=line["That is a tricky one."])
        for q in ("Q1", "Q2", "Q3", "Q4"):
            op("P02_session1", "confirm_answer", qid=q)
        op("P02_session1", "set_review_status", status="done")


def opening_picture(project: Path) -> None:
    """Sound levels, lines and codes of the clip -> docs/demo.js; its sound -> docs/demo.mp3."""
    import numpy as np

    from whiscriber.engines.media import decode_audio
    from whiscriber.project.store import Project

    a, b = CLIP
    p = Project(project).participant("P01_session1")
    x = np.abs(decode_audio(p.proxy_path, start=a, end=b))
    n = 420
    peaks = [float(x[int(i * len(x) / n):int((i + 1) * len(x) / n)].max()) for i in range(n)]
    top = max(peaks)
    lines = [{"a": round(s.start - a, 2), "b": round(s.end - a, 2), "t": s.text,
              "w": [[w.text, round((w.start or s.start) - a, 2), round((w.end or s.end) - a, 2)] for w in s.words]}
             for s in p.transcript().segments if s.end > a and s.start < b]
    answers = [{"q": q, "qa": round(v.question_start - a, 2), "qb": round(v.question_end - a, 2), "a": round(v.start - a, 2),
                "b": round(v.end - a, 2), "t": v.text, "cat": v.category, "at": round(v.start, 3)}
               for q, v in p.flags().answers.items() if v.start is not None and a <= v.start <= b]
    data = {"len": round(b - a, 2), "from": a, "peaks": [round(v / top, 3) for v in peaks], "lines": lines, "answers": answers}
    (SITE / "demo.js").write_text("window.DEMO = " + json.dumps(data, ensure_ascii=False, separators=(",", ":")) + ";\n", encoding="utf-8")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", str(a), "-to", str(b), "-i", str(p.proxy_path), "-vn",
                    "-ac", "1", "-c:a", "libmp3lame", "-b:a", "96k", str(SITE / "demo.mp3")], check=True)


async def shoot(url: str, base: str, only: list[str]) -> None:
    import aiohttp
    from PIL import Image

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as prof:
        edge = subprocess.Popen([str(EDGE), "--headless=new", f"--remote-debugging-port={PORT}", f"--user-data-dir={prof}",
                                 "--no-first-run", "--mute-audio", "--autoplay-policy=no-user-gesture-required", "about:blank"])
        try:
            async with aiohttp.ClientSession() as http:
                for _ in range(60):
                    try:
                        async with http.get(f"http://127.0.0.1:{PORT}/json") as r:
                            tab = next(t for t in await r.json(content_type=None) if t["type"] == "page")
                        break
                    except (aiohttp.ClientError, StopIteration):
                        await asyncio.sleep(0.5)
                async with http.ws_connect(tab["webSocketDebuggerUrl"], max_msg_size=0) as ws:
                    n = 0

                    async def cdp(method, **params):
                        nonlocal n
                        n += 1
                        await ws.send_json({"id": n, "method": method, "params": params})
                        while True:
                            m = await ws.receive_json()
                            if m.get("id") == n:
                                if "error" in m:
                                    raise RuntimeError(f"{method}: {m['error']}")
                                return m["result"]

                    async def js(code):
                        r = await cdp("Runtime.evaluate", expression=f"(async()=>{{{code}}})()", awaitPromise=True, returnByValue=True)
                        if "exceptionDetails" in r:
                            raise RuntimeError(r["exceptionDetails"].get("exception", {}).get("description", "script error"))
                        return r["result"].get("value")

                    async def wait(sel, secs=30):
                        for _ in range(secs * 5):
                            if await js(f"return !!document.querySelector({sel!r})"):
                                return
                            await asyncio.sleep(0.2)
                        raise RuntimeError(f"never appeared: {sel}")

                    async def size(w, h):
                        await cdp("Emulation.setDeviceMetricsOverride", width=w, height=h, deviceScaleFactor=1.5, mobile=False)

                    async def snap(name, sel=None, pad=0):
                        if only and name not in only:
                            return
                        clip = {}
                        if sel:
                            x, y, w, h = await js(f"const r=document.querySelector({sel!r}).getBoundingClientRect();return [r.x,r.y,r.width,r.height]")
                            clip = {"clip": {"x": x - pad, "y": y - pad, "width": w + 2 * pad, "height": h + 2 * pad, "scale": 1}}
                        data = (await cdp("Page.captureScreenshot", format="png", **clip))["data"]
                        im = Image.open(io.BytesIO(base64.b64decode(data))).convert("RGB")
                        im.save(SITE / "img" / f"{name}.webp", quality=86, method=6)
                        print("shot", name, im.size)

                    await cdp("Page.enable")
                    await cdp("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": "light"}])
                    await size(1440, 900)
                    await cdp("Page.navigate", url=url)
                    await asyncio.sleep(2)
                    await js("localStorage.setItem('snd-mode','wave');localStorage.setItem('show-timeline','1')")
                    await cdp("Page.navigate", url=url)
                    await wait("#parts-table tbody tr")
                    await asyncio.sleep(1)
                    await cdp("Emulation.setScrollbarsHidden", hidden=True)
                    await size(1240, 560)
                    await asyncio.sleep(.5)
                    await snap("project")

                    async def dialog(button, sel, name):
                        await size(1240, 900)
                        await js(f"document.querySelector({button!r}).click()")
                        await wait(sel)
                        await asyncio.sleep(.8)
                        await js("document.activeElement.blur(); const d=document.querySelector('#modal'); d.style.maxHeight='none'; d.style.borderRadius='0'; d.style.border='0'; d.style.boxShadow='none'; return 1")
                        await snap(name, "#modal")
                        await js("document.querySelector('#modal').close()")
                        await asyncio.sleep(.4)

                    await dialog("#st-codes", "#cd-rows tr", "codes")
                    await dialog("#st-tw", "#tw-rows tr", "targets")
                    await dialog("#export", "#ex-go", "export")

                    await size(1440, 900)
                    await js("location.hash='#/p/P01_session1'")
                    await wait("#video")
                    await asyncio.sleep(2)
                    await js("const s=[...document.querySelectorAll('.seg')].find(e=>/South Pole/.test(e.textContent)); s.querySelector('.time').click();"
                             "document.querySelector('#snd-zoom').value='4'; document.querySelector('#snd-zoom').dispatchEvent(new Event('change'));"
                             "document.querySelector('#video').currentTime=19.62; return 1")
                    await asyncio.sleep(3)
                    await js("document.querySelector('.seg.selected').scrollIntoView({block:'center'}); document.querySelector('#toast').hidden=true;"
                             "document.querySelector('#save-status').textContent='All changes saved'; return 1")
                    await asyncio.sleep(.6)
                    await snap("review")
                    await snap("sound", "#sound")
                    await js("document.querySelector('#sound').hidden=true; document.querySelector('#snd-mode').value='spec'; document.querySelector('#snd-mode').dispatchEvent(new Event('change')); return 1")
                    await asyncio.sleep(1.5)
                    await snap("spectrogram", "#sound")
                    print("errors:", await js("return window.__err||'none'"))
        finally:
            edge.terminate()
            edge.wait(10)


if __name__ == "__main__":
    project = Path(sys.argv[1])
    os.environ["WHISCRIBER_CONFIG"] = str(Path(tempfile.gettempdir()) / "whiscriber_site_shots.json")
    Path(os.environ["WHISCRIBER_CONFIG"]).unlink(missing_ok=True)
    from whiscriber.ui.app import start_server

    (SITE / "img").mkdir(parents=True, exist_ok=True)
    server, thread, url = start_server(project)
    base, token = url.split("/?t=")
    prepare(base, token)
    opening_picture(project)
    asyncio.run(shoot(url, base, sys.argv[2:]))
    server.should_exit = True
    thread.join(5)
