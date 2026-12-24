"""Everyday English words, from `data/common_words.txt` (see `scripts/build_common_words.py`).

A word on the list is matched less strictly than a name: "park" in a line is not part of
the never-share address "Hiranandani Park", and "Insta: love it" names no handle.
"""

from functools import cache
from pathlib import Path

_FILE = Path(__file__).resolve().parents[4] / "data" / "common_words.txt"


@cache
def _words() -> frozenset[str]:
    lines = _FILE.read_text(encoding="utf-8").splitlines()
    return frozenset(line.strip() for line in lines if line.strip() and not line.startswith("#"))


def is_common(word: str) -> bool:
    """Whether `word`, in any case, is one of the list's words (4 letters or more)."""
    return word.casefold() in _words()
