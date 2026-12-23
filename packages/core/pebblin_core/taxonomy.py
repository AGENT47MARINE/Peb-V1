"""The closed list of interest tags, and the words that must never be inferred from a photo."""

import re
import unicodedata
from functools import cache
from pathlib import Path

import yaml
from pydantic import BaseModel

_DATA_DIR = Path(__file__).resolve().parents[3] / "data" / "taxonomy"


class Tag(BaseModel):
    id: str
    label: str
    category: str
    synonyms: list[str]


@cache
def load_taxonomy() -> dict[str, Tag]:
    """Every tag by id, in the file's order."""
    entries = yaml.safe_load((_DATA_DIR / "interests.yaml").read_text(encoding="utf-8"))
    return {entry["id"]: Tag(**entry) for entry in entries}


def _words(text: str) -> str:
    """Casefolded, with every run of other characters turned into one space."""
    return " ".join(re.findall(r"[^\W_]+", text.casefold()))


def _with_plural(words: str) -> str:
    """A pattern for the term and its plural: "s", "es", or "ies" for a final "y"."""
    if re.search(r"[^aeiou ]y$", words):
        return f"{re.escape(words[:-1])}(?:y|ys|ies)"
    return f"{re.escape(words)}(?:e?s)?"


@cache
def _denylist() -> list[tuple[str, re.Pattern]]:
    groups = yaml.safe_load((_DATA_DIR / "denylist.yaml").read_text(encoding="utf-8"))
    return [
        (term, re.compile(rf"\b{_with_plural(_words(term))}\b"))
        for terms in groups.values()
        for term in terms
    ]


def denylist_hits(text: str) -> list[str]:
    """The denylisted words and phrases found in `text`.

    Text with letters from another script is a hit too: the list cannot vouch for it.
    """
    words = _words(text)
    hits = [term for term, pattern in _denylist() if pattern.search(words)]
    if any(c.isalpha() and "LATIN" not in unicodedata.name(c, "") for c in text):
        hits.append("non-Latin text")
    return hits
