"""Custom codes: the researcher's own coding scheme for lines and words.

Next to answers (to the project's questions) and target words (found automatically), a
project can have any codes of its own, for example "Prompted", "Off-task", "Self-correction".
A reviewer puts them on a line, or on some words of it, by hand.

The list is typed one code per line, an optional explanation after " | ":
    Prompted | the experimenter repeated or rephrased the question
    Off-task
A code keeps its id when it is renamed in place (same line position is not enough: ids go by
name, so a renamed code is matched by its position only if its old name is gone from the list).
"""

from __future__ import annotations

from .models import CustomCode
from .store import ProjectError


def parse_codes_text(text: str, old: list[CustomCode] | None = None) -> list[CustomCode]:
    """One code per line; explanation after ' | '; '#' lines are comments."""
    old = old or []
    rows = []
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        label, _, desc = line.partition("|")
        label = " ".join(label.split())
        if label and label.lower() not in {r[0].lower() for r in rows}:
            rows.append((label, " ".join(desc.split())))
    by_label = {c.label.lower(): c.id for c in old}
    new_labels = {r[0].lower() for r in rows}
    # codes whose name disappeared, in their old order: a renamed code takes over the id of the
    # vanished name at the same position, so lines coded with it keep their code
    free = {i: c.id for i, c in enumerate(old) if c.label.lower() not in new_labels}
    nums = [int(c.id[1:]) for c in old if c.id[1:].isdigit()]
    nxt = max(nums, default=0) + 1
    out = []
    for i, (label, desc) in enumerate(rows):
        cid = by_label.get(label.lower()) or free.pop(i, None)
        if not cid:
            cid = f"C{nxt}"
            nxt += 1
        out.append(CustomCode(id=cid, label=label, description=desc))
    return out


def codes_from_rows(rows: list[dict], old: list[CustomCode] | None = None,
                    reserved: set[str] | None = None) -> list[CustomCode]:
    """Rows of the codes table -> codes: [{"id"?, "label", "description"}]. A row keeps its id,
    so renaming a code keeps everything coded with it; rows without a name are dropped.
    reserved: ids still found in coded recordings (of codes removed earlier). A new code never
    gets one of those, or it would take over what was coded with the removed code."""
    old = old or []
    nums = [int(i[1:]) for i in {c.id for c in old} | (reserved or set()) if i[1:].isdigit()]
    nxt = max(nums, default=0) + 1
    known = {c.id for c in old}
    out, seen_ids, seen_labels = [], set(), set()
    for r in rows:
        label = " ".join(str(r.get("label") or "").split())
        if not label:
            continue
        if label.lower() in seen_labels:
            raise ProjectError(f"Two codes are called “{label}”. Give each code its own name.")
        seen_labels.add(label.lower())
        cid = str(r.get("id") or "")
        if cid not in known or cid in seen_ids:
            while f"C{nxt}" in known or f"C{nxt}" in seen_ids:
                nxt += 1
            cid = f"C{nxt}"
        seen_ids.add(cid)
        out.append(CustomCode(id=cid, label=label, description=" ".join(str(r.get("description") or "").split())))
    return out


def codes_to_text(codes: list[CustomCode]) -> str:
    return "\n".join(c.label + (f" | {c.description}" if c.description else "") for c in codes)
