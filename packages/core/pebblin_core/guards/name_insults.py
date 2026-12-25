"""Whether a first name is an insult, by a list: the abuse model misjudges names (D3)."""

import re
import unicodedata
from functools import cache
from pathlib import Path

_FILE = Path(__file__).parents[4] / "data" / "name_insults.txt"


def _flat(word: str) -> str:
    """Any case, Latin accents dropped, repeated letters as one: "Chutiyaaa" is "chutiya". The
    vowel signs of Devanagari are marks too, and stay."""
    bare = "".join(
        c for c in unicodedata.normalize("NFKD", word.casefold()) if not "\u0300" <= c <= "\u036f"
    )
    return re.sub(r"(.)\1+", r"\1", bare)


def _words(text: str) -> list[str]:
    """The runs of letters and their marks. Invisible characters join, all else parts."""
    shown = "".join(c for c in text if unicodedata.category(c) != "Cf")
    return "".join(c if unicodedata.category(c)[0] in "LM" else " " for c in shown).split()


def _as_typed(word: str) -> str:
    """Any case, and three letters or more in a row as two: "Kuttte" is "kutte"."""
    return re.sub(r"(.)\1{2,}", r"\1\1", word.casefold())


@cache
def _entries() -> list[str]:
    lines = _FILE.read_text(encoding="utf-8").splitlines()
    return [line for line in lines if line and not line.startswith("#")]


@cache
def _insults() -> frozenset[str]:
    return frozenset(_flat("".join(_words(e))) for e in _entries() if not e.startswith("="))


@cache
def _exact() -> frozenset[str]:
    return frozenset(e[1:] for e in _entries() if e.startswith("="))


@cache
def _phrases() -> list[str]:
    return [f" {' '.join(map(_flat, e.split()))} " for e in _entries() if " " in e]


def word_count(name: str) -> int:
    return len(_words(name))


def is_insult(name: str) -> bool:
    """True when a word of `name` is on the list, never a part of one ("Rakshit"). So is the
    whole name spelled apart ("Chu tiya"), a word in single letters ("C h u t i y a"), or a
    listed phrase anywhere in it ("kill yourself")."""
    words = _words(name)
    letters = "".join(w for w in words if len(w) == 1)
    whole = f" {' '.join(map(_flat, words))} "
    return (
        any(_flat(w) in _insults() for w in [*words, "".join(words), letters])
        or any(_as_typed(w) in _exact() for w in words)
        or any(phrase in whole for phrase in _phrases())
    )
