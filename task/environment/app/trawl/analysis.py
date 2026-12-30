"""Turning text into words."""

from __future__ import annotations

import re

MAX_WORD = 64
_WORDS = re.compile(r"[^\W_]+")


def tokenize(text: str) -> list[str]:
    """The words of a text, in order: runs of letters and digits, in lower case, cut after 64 characters."""
    return [word[:MAX_WORD] for word in _WORDS.findall(text.lower())]
