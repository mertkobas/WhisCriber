"""Who has a project open right now.

A project folder can sit on a shared drive. Nothing stops two people from opening it at the
same time, and then the later save of a recording overwrites the earlier one. Each running
app therefore leaves a small file in <project>/.open/ while the project is open and refreshes
it every minute; files that were not refreshed for a few minutes (a crashed app, a laptop
that went to sleep) are ignored and cleaned up. The app only warns: it never blocks.
"""

from __future__ import annotations

import json
import os
import socket
import time
from pathlib import Path

from .models import now_iso

FOLDER = ".open"
STALE_S = 180


class Presence:
    def __init__(self):
        self.file: Path | None = None
        self.since = ""

    def enter(self, root: Path, who: str) -> None:
        self.leave()
        self.file = Path(root) / FOLDER / f"{socket.gethostname()}-{os.getpid()}.json"
        self.since = now_iso()
        self.touch(who)

    def touch(self, who: str) -> None:
        """Say "still here" (called while the app is in use)."""
        if not self.file:
            return
        try:
            self.file.parent.mkdir(exist_ok=True)
            self.file.write_text(json.dumps({"who": who, "computer": socket.gethostname(), "since": self.since}),
                                 encoding="utf-8")
        except OSError:
            pass  # read-only folder: no warning for others, but the project still opens

    def others(self) -> list[dict]:
        """Other running apps that have this project open: [{who, computer, since}]."""
        if not self.file or not self.file.parent.exists():
            return []
        out = []
        for f in self.file.parent.glob("*.json"):
            if f == self.file:
                continue
            try:
                if time.time() - f.stat().st_mtime > STALE_S:
                    f.unlink(missing_ok=True)
                    continue
                out.append(json.loads(f.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
        return out

    def leave(self) -> None:
        if self.file:
            try:
                self.file.unlink(missing_ok=True)
            except OSError:
                pass
        self.file = None
