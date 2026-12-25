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


@cache
def _insults() -> frozenset[str]:
    lines = _FILE.read_text(encoding="utf-8").splitlines()
    return frozenset(_flat("".join(_words(w))) for w in lines if w and not w.startswith("#"))


def is_insult(name: str) -> bool:
    """True when a word of `name` is on the list, never a part of one ("Rakshit"). So is the
    whole name spelled apart ("Chu tiya"), or a word in single letters ("C h u t i y a")."""
    words = _words(name)
    letters = "".join(w for w in words if len(w) == 1)
    return any(_flat(w) in _insults() for w in [*words, "".join(words), letters])
