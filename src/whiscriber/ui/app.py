"""Desktop launcher: runs the local API server and shows it in a native window."""

from __future__ import annotations

import os
import secrets
import sys
import threading
import time
from pathlib import Path

import uvicorn

from ..firstrun import app_home
from .server import create_app


# What the "open file" window offers, per kind of file. Windows accepts only this exact form:
# words, then extensions as *.ext in brackets (no apostrophes, no whole file names).
FILE_TYPES: dict[str, tuple[str, ...]] = {
    "csv": ("CSV files (*.csv)", "All files (*.*)"),
    "questions": ("Question tables (*.xlsx;*.csv;*.txt)", "All files (*.*)"),
    "project": ("WhisCriber projects (*.whiscriber)", "All files (*.*)"),
    "scheme": ("WhisCriber coding schemes (*.wscheme)", "All files (*.*)"),
    "review": ("WhisCriber reviews (*.wreview)", "All files (*.*)"),
}


class _JsApi:
    """Functions the page can call via window.pywebview.api (native dialogs).

    pywebview exposes every public attribute to JavaScript and walks into it,
    so the window reference must stay private (leading underscore).
    """

    def __init__(self):
        self._window = None

    def pick_folder(self):
        import webview

        kind = getattr(getattr(webview, "FileDialog", None), "FOLDER", None) or webview.FOLDER_DIALOG
        res = self._window.create_file_dialog(kind)
        return res[0] if res else None

    def quit(self):
        self._window.destroy()

    def pick_file(self, kind: str = "any"):
        import webview

        open_kind = getattr(getattr(webview, "FileDialog", None), "OPEN", None) or webview.OPEN_DIALOG
        res = self._window.create_file_dialog(open_kind, file_types=FILE_TYPES.get(kind, ("All files (*.*)",)))
        return res[0] if res else None


def start_server(project: Path | None = None, port: int = 0, window: bool = False):
    token = secrets.token_urlsafe(24)
    app = create_app(token, project)
    app.state.window = window  # shown in the app's own window (file pickers available), not a browser
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    while not server.started:
        if not th.is_alive():
            raise RuntimeError("Server failed to start")
        time.sleep(0.05)
    real_port = server.servers[0].sockets[0].getsockname()[1]
    return server, th, f"http://127.0.0.1:{real_port}/?t={token}"


def _log_to_file_if_windowless() -> None:
    """Started without a console (pythonw / the launcher): keep a log file instead."""
    if sys.stdout is not None and sys.stderr is not None:
        return  # (the Mac launcher sends these to the log file itself)
    logs = app_home() / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    f = open(logs / "app.log", "a", encoding="utf-8", buffering=1)  # noqa: SIM115 - lives for the process
    f.write(f"\n=== WhisCriber started {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n")
    sys.stdout = sys.stderr = f


def _mac_name_and_icon() -> None:
    """On a Mac the app runs inside Python: without this, the menu bar says "python" and the Dock
    shows a blank icon."""
    if sys.platform != "darwin":
        return
    try:
        from AppKit import NSApplication, NSImage
        from Foundation import NSBundle

        bundle = NSBundle.mainBundle()
        for info in (bundle.localizedInfoDictionary(), bundle.infoDictionary()):
            if info is not None:
                info["CFBundleName"] = "WhisCriber"
        icon = os.environ.get("WHISCRIBER_ICON")
        if icon and os.path.exists(icon):
            from PyObjCTools import AppHelper

            image = NSImage.alloc().initWithContentsOfFile_(icon)
            AppHelper.callAfter(NSApplication.sharedApplication().setApplicationIconImage_, image)  # on the main thread
    except Exception:  # noqa: BLE001 - only looks; the app works without it
        pass


def _finder_files(names) -> list[str]:
    """The files the user really asked to open. macOS also reports the words of the command that
    started the app ("app") as files; the Finder always gives the full path of a file that exists."""
    return [n for n in map(str, names) if os.path.isabs(n) and os.path.exists(n)]


def _mac_open_files(server, window) -> None:
    """A double-clicked .whiscriber file on a Mac does not arrive as an argument (as on Windows) but
    as a message from the Finder, also when WhisCriber is already running. Hand it to the page."""
    if sys.platform != "darwin":
        return
    try:
        import objc
        from webview.platforms.cocoa import BrowserView

        def application_openFiles_(self, app, filenames):
            for path in _finder_files(filenames):
                print(f"Opened from the Finder: {path}", flush=True)
                server.config.app.state.pending_open = path
            # the page asks for it (at start-up it asks by itself, once it has loaded)
            threading.Thread(target=lambda: _call_page(window, "window.whiscriberCheckOpen && whiscriberCheckOpen()"),
                             daemon=True).start()
            app.replyToOpenOrPrint_(0)  # NSApplicationDelegateReplySuccess

        objc.classAddMethods(BrowserView.AppDelegate, [
            objc.selector(application_openFiles_, selector=b"application:openFiles:", signature=b"v@:@@")])
    except Exception as e:  # noqa: BLE001 - double-click is a convenience; Open project… always works
        print(f"Opening by double-click is not available: {e}", flush=True)


def _call_page(window, js: str) -> None:
    try:
        window.evaluate_js(js)
    except Exception:  # noqa: BLE001 - the page is not loaded yet: it asks by itself
        pass


def run(project: Path | None = None, browser: bool = False, port: int = 0):
    _log_to_file_if_windowless()
    server, th, url = start_server(project, port, window=not browser)
    if browser:
        print(f"WhisCriber is running at:\n  {url}\nPress Ctrl+C to stop.", flush=True)
        try:
            th.join()
        except KeyboardInterrupt:
            server.should_exit = True
        return
    import webview

    api = _JsApi()
    api._window = webview.create_window("WhisCriber", url, width=1440, height=900, min_size=(1000, 640),
                                       js_api=api, text_select=True)
    _mac_name_and_icon()
    _mac_open_files(server, api._window)
    # the Dock icon only holds once the app is running, so it is set again from inside it
    webview.start(_mac_name_and_icon if sys.platform == "darwin" else None)  # blocks until the window is closed
    server.should_exit = True
    th.join(timeout=5)
