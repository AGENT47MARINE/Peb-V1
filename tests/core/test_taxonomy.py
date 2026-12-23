import pytest

from pebblin_core.taxonomy import denylist_hits, load_taxonomy

CATEGORIES = {"activity", "place", "object", "aesthetic", "food", "media"}


def test_taxonomy_size_unique():
    tags = load_taxonomy()
    assert 150 <= len(tags) <= 300
    # A repeated id in the file would leave fewer entries than labels.
    labels = [tag.label.casefold() for tag in tags.values()]
    assert len(set(labels)) == len(labels)
    assert {tag.category for tag in tags.values()} == CATEGORIES


def test_no_tag_hits_denylist():
    hits = {
        text: denylist_hits(text)
        for tag in load_taxonomy().values()
        for text in (tag.id.replace("_", " "), tag.label, *tag.synonyms)
        if denylist_hits(text)
    }
    assert hits == {}


@pytest.mark.parametrize(
    "p",
    [
        "temple architecture",
        "pride parade",
        "halal food",
        "church choir",
        "keto diet",
        "insulin",
        "Two Mosques at dusk",
        "a wheelchair-friendly path",
        "BJP election rally",
        "vegetarian thali",
    ],
)
def test_proxies_denied(p):
    assert denylist_hits(p)


@pytest.mark.parametrize(
    "text",
    [
        "a contemporary dance class",  # "temple" is not a word in it
        "black and white photography",
        "cross-country running",
        "window blinds in morning light",
    ],
)
def test_ordinary_text_is_not_denied(text):
    assert denylist_hits(text) == []
