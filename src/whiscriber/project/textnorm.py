"""Text normalisation shared by question matching and answer categories."""

from __future__ import annotations

import re

_NUM = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven",
        "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen", "twenty"]
_ORD = {"1st": "first", "2nd": "second", "3rd": "third", "4th": "fourth", "5th": "fifth"}


def norm(text: str) -> str:
    """Lower case, digits as words (0-20), no punctuation, single spaces."""
    t = text.lower().replace("’", "'")
    t = re.sub(r"\b(\d+)(st|nd|rd|th)\b", lambda m: _ORD.get(m.group(), m.group()), t)
    t = re.sub(r"\d+", lambda m: _NUM[int(m.group())] if int(m.group()) <= 20 else m.group(), t)
    t = re.sub(r"[^\w' ]+", " ", t)
    return " ".join(t.split())


def norm_word(w: str) -> str:
    return norm(w).replace(" ", "")
