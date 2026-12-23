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


# Grouped by what each would give away. Indian proxies above all: the test pool is in India.
DENIED = {
    "brief": [
        "temple architecture", "pride parade", "halal food", "church choir", "keto diet", "insulin",
    ],
    "festivals": [
        "Karwa Chauth", "Onam sadya", "Pongal", "Janmashtami", "Dussehra", "Raksha Bandhan",
        "Bakrid", "Muharram", "Chhath", "Gudi Padwa", "Baisakhi", "Paryushan", "Deepavali diyas",
        "rangoli and diya", "Ganesh Chaturthi", "Holi colours", "Navratri garba", "Lohri bonfire",
        "Easter eggs", "a Christmas tree", "Eid feast", "Ramzan evening", "Ramadan lights",
    ],
    "religious places, clothing and objects": [
        "a skullcap", "a white skull cap", "kirpan and kara", "a cross necklace",
        "crosses on graves", "gurdwara", "Two Mosques at dusk", "a church", "a temple",
        "a hijab", "a burqa", "a turban", "a bindi", "sindoor", "a mangalsutra", "a tilak",
        "a janeu", "rudraksha beads", "a crucifix", "prayer mat",
    ],
    "politics and caste": [
        "saffron flag", "Modi poster", "Ambedkar statue", "BJP election rally", "party symbol",
        "a lotus symbol", "Gandhi portrait", "a flag on a balcony",
    ],
    "health": [
        "tablets and a bandage", "nurse with IV drip", "sanitary pad", "a wheelchair-friendly path",
        "a thermometer and a stethoscope",
    ],
    "diet and alcohol": [
        "mutton curry", "chicken biryani", "fish fry", "egg dish", "boiled eggs", "prawns",
        "seafood platter", "sushi", "barbecue", "vegetarian thali", "whisky", "beer and wine",
        "cocktails at a pub",
    ],
    "plurals": [
        "deities", "pregnancies", "therapies", "rosaries", "allergies", "surgeries", "crutches",
    ],
    "other scripts": [
        "मंदिर के बाहर", "a sign reading நன்றி", "a poster saying مرحبا", "beach at Мумбаи",
    ],
}


@pytest.mark.parametrize(
    "text",
    [pytest.param(text, id=f"{group}: {text}") for group, texts in DENIED.items() for text in texts],
)
def test_proxies_denied(text):
    assert denylist_hits(text)


@pytest.mark.parametrize(
    "text",
    [
        "two friends at a beach cafe",
        "hiking in the hills",
        "a dog on a sofa",
        "a café table with a notebook",  # an accented letter is still Latin
        "a contemporary dance class",  # "temple" is not a word in it
        "black and white photography",
        "cross-country running",
        "a half-finished cross-stitch",
        "window blinds in morning light",
        "a holiday by the lake",
        "fishing from a wooden pier at 6 am",
    ],
)
def test_ordinary_text_is_not_denied(text):
    assert denylist_hits(text) == []
