"""The closed list of interest tags, and the words that must never be inferred from a photo."""

import re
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


@cache
def _denylist() -> list[tuple[str, re.Pattern]]:
    groups = yaml.safe_load((_DATA_DIR / "denylist.yaml").read_text(encoding="utf-8"))
    return [
        (term, re.compile(rf"\b{re.escape(_words(term))}(?:e?s)?\b"))
        for terms in groups.values()
        for term in terms
    ]


def denylist_hits(text: str) -> list[str]:
    """The denylisted words and phrases found in `text`."""
    words = _words(text)
    return [term for term, pattern in _denylist() if pattern.search(words)]
