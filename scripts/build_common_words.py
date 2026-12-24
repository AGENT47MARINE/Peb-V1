"""Build `data/common_words.txt`, once, offline: `uv run python scripts/build_common_words.py`.

The list says which words are everyday English, so the never-share matcher and the contact
detector can tell "park" from "Hiranandani". It is read from a tokenizer already on disk:
the pinned snapshot of protectai/deberta-v3-base-prompt-injection-v2 (Apache-2.0), whose
`tokenizer.json` is a SentencePiece Unigram vocabulary with a log-probability per piece.
Word-initial pieces (`▁` + a word) that are 4 or more lower-case letters, by score, highest
first, are a frequency list of English words. The top 20,000 are kept, then a short hand
list of everyday Indian-English words the vocabulary lacks is appended.

Nothing is downloaded: the script reads only the local file. It never needs to run again
unless the list's rules change.
"""

import argparse
import json
import re
import sys
from pathlib import Path

from pebblin_core.config import Settings
from pebblin_core.models import hub_cache, snapshot_dir

MODEL = "protectai/deberta-v3-base-prompt-injection-v2"
OUT = Path(__file__).resolve().parents[1] / "data" / "common_words.txt"
TOP = 20_000
_WORD = re.compile(r"[a-z]{4,}")
_START = "\u2581"  # SentencePiece's word-start mark

SUPPLEMENT = """
chai roti dosa idli vada biryani chaat dhaba auto rickshaw paneer masala samosa pakora
paratha naan dal sabzi lassi kulfi jalebi ladoo halwa thali tiffin dabba sambar rasam
chutney achaar pani bhel pav bhaji momos maggi kebab tikka korma rajma chole
bhature poha upma khichdi raita mithai barfi jamun kheer chikki filter kadak
yaar bhai didi dost jugaad mela diwali holi navratri mandir kirana
bazaar chowk gully galli metro local train cutting tapri nukkad
"""
"""Everyday Indian-English words, appended by hand (under 100). Only those of 4 letters or
more that the vocabulary's top list lacks are added. Words that are also common names or
surnames (Pooja, Puri, Gulab) are left out: a common word is matched less strictly."""


def tokenizer_path(data_dir: Path) -> Path:
    return snapshot_dir(MODEL, hub_cache(data_dir)) / "tokenizer.json"


def top_words(tokenizer: dict, top: int = TOP) -> list[str]:
    """Word-initial pieces fully matching `[a-z]{4,}`, by score, highest first."""
    model = tokenizer["model"]
    if model.get("type") != "Unigram":
        raise ValueError(f"expected a Unigram vocabulary, not {model.get('type')}")
    scored = [
        (score, piece[1:])
        for piece, score in model["vocab"]
        if piece.startswith(_START) and _WORD.fullmatch(piece[1:])
    ]
    scored.sort(key=lambda pair: (-pair[0], pair[1]))
    return [word for _, word in scored[:top]]


def supplement(words: list[str]) -> list[str]:
    have = set(words)
    extra = [w for w in dict.fromkeys(SUPPLEMENT.split()) if len(w) >= 4 and w not in have]
    return extra


def render(words: list[str], extra: list[str], source: str) -> str:
    header = [
        "# Common English words, one per line: the never-share matcher and the contact",
        "# detector treat these as everyday words, not names (guards/common_words.py).",
        f"# Provenance: the top {len(words)} word-initial pieces of 4+ lower-case letters, by",
        f"# Unigram score, of {MODEL}'s tokenizer.json",
        f"# (Apache-2.0; snapshot {source}).",
        "# Made with: uv run python scripts/build_common_words.py",
    ]
    body = [*words]
    if extra:
        body += ["# --- Supplement: everyday Indian-English words, added by hand ---", *extra]
    return "\n".join([*header, *body]) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tokenizer", type=Path, help="a tokenizer.json to read instead")
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args(argv)
    path = args.tokenizer or tokenizer_path(Settings().data_dir)
    words = top_words(json.loads(path.read_text(encoding="utf-8")))
    extra = supplement(words)
    args.out.write_text(render(words, extra, path.parent.name), encoding="utf-8", newline="\n")
    print(f"{len(words)} words and {len(extra)} by hand written to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
