import asyncio

import pytest

from helpers import all_
from pebblin_core.guards.pii import PiiSpan
from pebblin_core.persona.store import (
    add_never_share,
    current_fields,
    load_pet_peeves,
    load_prompts,
    load_quickfire,
    never_share_for,
    set_field,
)


def phone(text: str) -> PiiSpan:
    return PiiSpan(text, "phone", 0, len(text), False)


async def test_set_field_versions(db, make_users):
    [uid] = await make_users()
    await set_field(db, uid, "hot_takes", ["chai beats coffee"], "user")
    await set_field(db, uid, "hot_takes", ["coffee beats chai"], "synthetic")
    assert await current_fields(db, uid) == {"hot_takes": ["coffee beats chai"]}
    rows = await all_(
        db, "SELECT value, source, valid_from, valid_to FROM persona_fields ORDER BY id"
    )
    assert [(value, source) for value, source, _, _ in rows] == [
        (["chai beats coffee"], "user"),
        (["coffee beats chai"], "synthetic"),
    ]
    (_, _, _, old_end), (_, _, new_start, new_end) = rows
    assert old_end == new_start and new_end is None


async def test_fields_are_per_user_and_per_path(db, make_users):
    one, two = await make_users(2)
    await set_field(db, one, "dealbreakers", {"kids": "open"}, "user")
    await set_field(db, one, "pet_peeves", ["a", "b", "c"], "user")
    await set_field(db, two, "dealbreakers", {"kids": "want"}, "user")
    assert await current_fields(db, one) == {
        "dealbreakers": {"kids": "open"},
        "pet_peeves": ["a", "b", "c"],
    }
    assert await current_fields(db, two) == {"dealbreakers": {"kids": "want"}}


async def test_parallel_saves_leave_one_current_value(pool, db, make_users):
    [uid] = await make_users()

    async def save(n: int) -> None:
        async with pool.connection() as conn:
            await set_field(conn, uid, "hot_takes", [str(n)], "user")

    await asyncio.gather(*(save(n) for n in range(6)))
    assert await all_(db, "SELECT count(*) FROM persona_fields WHERE valid_to IS NULL") == [(1,)]


async def test_never_share_keeps_each_value_once(db, make_users):
    one, two = await make_users(2)
    await add_never_share(db, one, [phone("9876543210"), phone("9876543210")])
    await add_never_share(db, one, [phone("9876543210"), phone("9123456780")])
    await add_never_share(db, two, [phone("9000000000")])
    assert await never_share_for(db, one) == ["9876543210", "9123456780"]
    assert await all_(db, "SELECT DISTINCT kind FROM never_share") == [("phone",)]


async def test_never_share_skips_a_name_or_employer_span_of_the_first_name(db, make_users):
    """In any case, spacing and accent form, whether or not the text said it was the
    writer's; an organisation too, which is how the models read "ASHA"."""
    [uid] = await make_users(first_name=" Jos\u00e9 ")
    spans = [PiiSpan(text, kind, 0, len(text), own) for text, kind, own in [
        ("JOSE\u0301", "person", True), (" jos\u00e9 ", "person", False), ("JOS\u00c9", "org", True),
        ("Jos\u00e9 Rao", "person", True), ("Jos\u00e9", "handle", True),
    ]]
    await add_never_share(db, uid, spans)
    assert await never_share_for(db, uid) == ["Jos\u00e9 Rao", "Jos\u00e9"]


async def test_unlist_first_name_deletes_only_one_word_names_equal_to_it(db, make_users):
    from pebblin_core.persona.store import unlist_first_name

    one, two = await make_users(2)
    rows = [("ASHA", "person"), ("Asha Kulkarni", "person"), ("Asha", "org"),
            ("asha", "handle"), ("Rao", "person")]
    for uid in (one, two):
        for value, kind in rows:
            await db.execute(
                "INSERT INTO never_share (user_id, value, kind) VALUES (%s, %s, %s)",
                (uid, value, kind),
            )
    await unlist_first_name(db, one, " asha ")
    left = ["Asha Kulkarni", "asha", "Rao"]
    assert await never_share_for(db, one) == left
    await unlist_first_name(db, one, "Asha  Kulkarni")
    assert await never_share_for(db, one) == left
    assert await never_share_for(db, two) == [value for value, _ in rows]


async def test_never_share_skips_spans_that_would_withhold_everyday_words(db, make_users):
    """C4: a cut span that is one common word, has no letters or is under 3 characters is
    never listed, so a misread "Insta: love it" cannot withhold "love" everywhere. Phone
    numbers, which have no letters by nature, are still listed."""
    from pebblin_core.guards.output import leaks

    [uid] = await make_users(first_name="Asha")
    spans = [PiiSpan(text, kind, 0, len(text), True) for text, kind in [
        ("love", "handle"), ("@Love", "handle"), ("work", "org"), ("1080", "handle"),
        ("2.0", "handle"), ("ab", "person"), ("Mo", "org"), ("  park  ", "address"),
        ("9876543210", "phone"), ("asha_k", "handle"), ("Zorvathi", "person"),
        ("Hiranandani Park", "address"), ("love_it", "handle"),
    ]]
    await add_never_share(db, uid, spans)
    listed = await never_share_for(db, uid)
    assert listed == ["9876543210", "asha_k", "Zorvathi", "Hiranandani Park", "love_it"]
    assert not leaks("I love chai", listed, ["Asha"])
    assert not leaks("Let's get to work, then the park", listed, ["Asha"])


@pytest.mark.parametrize(
    "word", "fun yes meh why gym tea Men ray Kuch MERA sab log koi hum roz aaj karti hoon".split()
)
def test_a_short_or_hinglish_word_is_never_listed(word):
    """D1: a letters-only span of 3 letters or fewer, or one Hinglish stop word, is never
    listed, whatever misread it as a contact."""
    from pebblin_core.persona.store import _worth_listing

    assert not _worth_listing(PiiSpan(word, "handle", 0, len(word), True))


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("asha_k99", "handle"), ("a.k", "handle"), ("k99", "handle"), ("kuch_bhi", "handle"),
        ("mera.naam", "handle"), ("9876543210", "phone"), ("Zorvathi", "person"),
        ("Ravi", "person"), ("Asha Rao", "person"),
        # A short name or employer is a real value: the 3-letter rule is for misread
        # contacts, not for names and organisations.
        ("TCS", "org"), ("IBM", "org"), ("Rao", "person"),
    ],
)
def test_marked_spans_and_names_are_still_listed(text, kind):
    from pebblin_core.persona.store import _worth_listing

    assert _worth_listing(PiiSpan(text, kind, 0, len(text), True))


async def test_a_number_in_words_is_listed_as_its_digits(db, make_users):
    """C5: listed as typed, its everyday words withheld "saat baje milte hain?"."""
    from pebblin_core.guards.output import OutputChecker, leaks
    from pebblin_core.guards.pii import RegexPiiDetector

    hindi = "nau aath saat chhe paanch chaar teen do ek shunya"
    english = "nine eight seven six five four three two one zero"
    [uid] = await make_users(first_name="Asha")
    await add_never_share(db, uid, [phone(hindi), phone(english)])
    listed = await never_share_for(db, uid)
    assert listed == ["9876543210"]
    checker = OutputChecker(RegexPiiDetector())
    for said in ["saat baje milte hain?", "paanch minute mein aati hoon", "do teen din baad",
                 "Give me three two minute breaks"]:
        assert not leaks(said, listed, ["Asha"]), said
        assert checker.check(said, listed).ok, said
    for said in ["it's 9876543210", "it's 98765 43210", f"it's {hindi}", f"it's {english}, ok"]:
        assert not checker.check(said, listed).ok, said


async def test_never_share_skips_short_and_hinglish_words(db, make_users):
    from pebblin_core.guards.output import leaks

    [uid] = await make_users(first_name="Asha")
    spans = [PiiSpan(text, "handle", 0, len(text), True) for text in [
        "fun", "Men", "ray", "kuch", "Mera", "sab", "log", "asha_k99", "k99", "asha.k99",
    ]]
    await add_never_share(db, uid, spans)
    listed = await never_share_for(db, uid)
    assert listed == ["asha_k99", "k99", "asha.k99"]
    for said in ["Men are from Mars", "a ray of sunshine", "kuch bhi chalega",
                 "mera naam Asha", "sab log aa rahe hain", "so much fun", "log in later"]:
        assert not leaks(said, listed, ["Asha"]), said


def test_prompt_bank():
    assert list(load_prompts()) == [
        "perfect_sunday",
        "argue_about",
        "looking_for",
        "green_flag",
        "weekend_plan",
        "cant_live_without",
        "travel_story",
        "simple_pleasures",
    ]
    assert all(p.text for p in load_prompts().values())


@pytest.mark.parametrize(
    "load,fields,size", [(load_quickfire, ("left", "right"), 40), (load_pet_peeves, ("text",), 30)]
)
def test_banks_have_unique_ids_and_text(load, fields, size):
    bank = load()
    assert len(bank) == size  # a repeated id would collapse two entries into one
    values = [getattr(item, f) for item in bank.values() for f in fields]
    assert all(values) and len(set(values)) == len(values)
    assert all(key == item.id for key, item in bank.items())
