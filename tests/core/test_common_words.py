"""C0: the shared common-English-word list and its loader."""

import json
import sys
from pathlib import Path

import pytest

from pebblin_core.guards import common_words
from pebblin_core.guards.common_words import is_common

_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    "word",
    "park garden home coffee cricket view green golden kitchen guitar mall love work "
    "consultancy analytics masala chai roti dosa biryani chaat dhaba auto".split(),
)
def test_everyday_words_are_common(word):
    assert is_common(word)


@pytest.mark.parametrize(
    "word",
    "tata zorvathi quillmark tokai hiranandani powai bandra asha mehta patil pune mumbai".split(),
)
def test_names_and_places_are_not_common(word):
    assert not is_common(word)


def test_is_common_ignores_case_and_rejects_non_words():
    assert is_common("Park") and is_common("PARK")
    assert not is_common("") and not is_common("pa") and not is_common("park road")


def test_the_list_loads_once(monkeypatch):
    common_words._words.cache_clear()
    reads = []
    real = Path.read_text

    def spy(self, *args, **kwargs):
        reads.append(self.name)
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", spy)
    for _ in range(3):
        is_common("park")
    assert reads.count("common_words.txt") == 1


def test_the_list_says_where_it_came_from():
    lines = (_ROOT / "data" / "common_words.txt").read_text(encoding="utf-8").splitlines()
    header = "\n".join(line for line in lines[:8] if line.startswith("#"))
    assert "protectai/deberta-v3-base-prompt-injection-v2" in header
    assert "Apache-2.0" in header
    assert "uv run python scripts/build_common_words.py" in header
    words = [line for line in lines if line and not line.startswith("#")]
    hand = lines[lines.index(next(x for x in lines if "Supplement" in x)) + 1 :]
    assert 20_000 <= len(words) < 20_100 and len(hand) < 100


@pytest.mark.parametrize(
    "word",
    "kuch mera meri tera sab log koi hum roz aaj kal wala wali karti karta hoon raha rahi "
    "hota hoti bahut nahi".split(),
)
def test_hinglish_stop_words(word):
    assert common_words.is_hinglish(word) and common_words.is_hinglish(word.upper())


@pytest.mark.parametrize(
    "word", "asha khushi pooja priya neha tanvi ashakul rohanwrites park love".split()
)
def test_names_and_english_words_are_not_hinglish_stop_words(word):
    assert not common_words.is_hinglish(word)


def test_the_hinglish_list_has_a_header_and_about_100_words():
    lines = (_ROOT / "data" / "hinglish_stop_words.txt").read_text(encoding="utf-8").splitlines()
    assert lines[0].startswith("#")
    words = [line for line in lines if line and not line.startswith("#")]
    assert 90 <= len(words) <= 130
    assert len(set(words)) == len(words)
    assert all(w == w.strip().lower() and w.isalpha() for w in words)


def test_the_build_reads_a_unigram_vocab_by_score(tmp_path):
    sys.path.insert(0, str(_ROOT / "scripts"))
    import build_common_words as build

    vocab = [
        ["[PAD]", 0.0], ["\u2581park", -5.0], ["\u2581the", -1.0], ["\u2581Park", -4.0],
        ["\u2581garden", -6.0], ["park", -2.0], ["\u2581zorvathi", -20.0], ["\u2581co-op", -3.0],
    ]
    tokenizer = tmp_path / "tokenizer.json"
    tokenizer.write_text(json.dumps({"model": {"type": "Unigram", "vocab": vocab}}))
    out = tmp_path / "words.txt"
    assert build.main(["--tokenizer", str(tokenizer), "--out", str(out)]) == 0
    words = [line for line in out.read_text().splitlines() if not line.startswith("#")]
    # 4+ lower-case letters, word-initial only, best score first; then the hand list.
    assert words[:3] == ["park", "garden", "zorvathi"]
    assert "chai" in words[3:]
    assert build.top_words(json.loads(tokenizer.read_text()), top=1) == ["park"]
