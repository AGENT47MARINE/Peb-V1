import unicodedata


def normalise(text: str) -> str:
    """Lower-case words separated by single spaces. Apostrophes vanish, other punctuation splits."""
    text = text.lower().replace("'", "").replace("’", "")
    # By category, not `\w`, so that Devanagari vowel signs stay inside their word.
    return " ".join(
        "".join(" " if unicodedata.category(c).startswith("P") else c for c in text).split()
    )


def jaccard(a: str, b: str) -> float:
    """Word-set overlap, 0 to 1."""
    words_a, words_b = set(normalise(a).split()), set(normalise(b).split())
    union = words_a | words_b
    return len(words_a & words_b) / len(union) if union else 0.0
