"""How far the automatic onsets were from the onsets reviewers set by hand.

Read from the edit history: every time a reviewer set a line's start, the history holds the
start before and after. The first "before" of a line is its automatic start; the last "after"
is the onset the reviewer settled on. Lines nobody moved are not in these numbers (they may
have been checked and found right, or not looked at), so this describes the size and direction
of corrections, not the share of onsets that are right.
"""

from __future__ import annotations

import json
import statistics as st

from ..project.store import Project


def onset_report(project: Project) -> dict:
    shifts: list[float] = []  # hand-set start minus automatic start (negative = reviewer moved it earlier)
    per_reviewer: dict[str, int] = {}
    recordings = 0
    for p in project.participants():
        if not p.history_path.exists():
            continue
        first: dict[str, float] = {}
        last: dict[str, float] = {}
        for line in p.history_path.read_text(encoding="utf-8").splitlines():
            if '"set_times"' not in line and '"use_vocal_onset"' not in line:
                continue
            try:
                e = json.loads(line)
                a, b = e["before"]["segments"][0], e["after"]["segments"][0]
            except (ValueError, KeyError, IndexError, TypeError):
                continue
            if e.get("action") not in ("set_times", "use_vocal_onset") or abs(a["start"] - b["start"]) < 0.001:
                continue
            first.setdefault(a["id"], a["start"])
            last[a["id"]] = b["start"]
            who = str(e.get("actor", "")).removeprefix("human:")
            per_reviewer[who] = per_reviewer.get(who, 0) + 1
        moved = [last[k] - first[k] for k in first if abs(last[k] - first[k]) >= 0.001]
        if moved:
            recordings += 1
            shifts += moved
    n = len(shifts)
    if not n:
        return {"n": 0, "recordings": 0, "text": "No line onsets have been set by hand in this project yet."}
    a = sorted(abs(x) for x in shifts)
    pct = lambda lim: round(100 * sum(x <= lim for x in a) / n, 1)  # noqa: E731
    r = {
        "n": n, "recordings": recordings, "reviewers": per_reviewer,
        "earlier_pct": round(100 * sum(x < 0 for x in shifts) / n, 1),
        "median_signed_ms": round(st.median(shifts) * 1000), "mean_signed_ms": round(st.mean(shifts) * 1000),
        "median_abs_ms": round(st.median(a) * 1000), "p90_abs_ms": round(a[min(n - 1, int(n * 0.9))] * 1000),
        "within_50_pct": pct(0.05), "within_100_pct": pct(0.1), "within_250_pct": pct(0.25),
    }
    r["text"] = (
        f"Reviewers set the onset of {n} transcript lines by hand ({recordings} recordings). "
        f"The hand-set onset was earlier than the automatic (forced-alignment) onset in {r['earlier_pct']:.0f}% of them; "
        f"the median difference was {r['median_signed_ms']:+d} ms (median absolute difference {r['median_abs_ms']} ms, "
        f"90th percentile {r['p90_abs_ms']} ms). The automatic onset was within 50 ms of the hand-set onset in "
        f"{r['within_50_pct']:.0f}%, within 100 ms in {r['within_100_pct']:.0f}% and within 250 ms in "
        f"{r['within_250_pct']:.0f}% of these lines. Lines whose onset was not changed are not included.")
    return r
