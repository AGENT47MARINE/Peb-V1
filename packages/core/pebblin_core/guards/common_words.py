"""Everyday English words, from `data/common_words.txt` (see `scripts/build_common_words.py`),
and everyday romanised Hindi and Hinglish words, from `data/hinglish_stop_words.txt`.

A word on the list is matched less strictly than a name: "park" in a line is not part of
the never-share address "Hiranandani Park", and "Insta: love it" names no handle.
"""

from functools import cache
from pathlib import Path

_DATA = Path(__file__).resolve().parents[4] / "data"
_FILE = _DATA / "common_words.txt"
_HINGLISH_FILE = _DATA / "hinglish_stop_words.txt"


def _read(path: Path) -> frozenset[str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return frozenset(line.strip() for line in lines if line.strip() and not line.startswith("#"))


@cache
def _words() -> frozenset[str]:
    return _read(_FILE)


@cache
def _hinglish() -> frozenset[str]:
    return _read(_HINGLISH_FILE)


def is_common(word: str) -> bool:
    """Whether `word`, in any case, is one of the list's words (4 letters or more)."""
    return word.casefold() in _words()


def is_hinglish(word: str) -> bool:
    """Whether `word`, in any case, is an everyday Hindi or Hinglish word ("kuch", "mera"),
    which follows "insta pe" or "fb:" in ordinary talk (D1)."""
    return word.casefold() in _hinglish()
