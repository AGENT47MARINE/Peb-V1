"""C1/C2: the never-share matcher, `guards.output.leaks`.

A line leaks a value when it holds the whole value, two or more of its words in a row, or
one distinctive word of it that is either not an everyday word or is capitalised mid-
sentence; possessives ("Zorvathi's") count. Everyday words in ordinary talk never do.
"""

import pytest

from pebblin_core.guards.output import OutputChecker, leaks, mask_never_share
from pebblin_core.guards.pii import RegexPiiDetector

ADDRESS = "Flat 4, Hiranandani Park, Powai"


@pytest.mark.parametrize(
    ("line", "value", "own"),
    [
        ("Call me by my surname, Zorvathi.", "Asha Zorvathi", ["Asha"]),
        ("zorvathi is my surname", "Asha Zorvathi", ["Asha"]),  # lower case, not common
        ("I am at Quillmark these days", "Quillmark Analytics", []),
        ("Tata Consultancy is where I work", "Tata Consultancy Services", []),
        ("My sister works at Tata", "Tata Consultancy Services", []),  # capitalised
        ("TCS", "TCS", []),
        ("Tokai", "Blue Tokai Coffee", []),
        ("Hiranandani Park", ADDRESS, []),
        # Two everyday words of the value in a row.
        ("We lived near the rose garden apartments", "Rose Garden Apartments", []),
        ("I grew up by Rose Garden.", "Rose Garden Apartments", []),
        # An everyday word written with a capital mid-sentence.
        ("Meet me at Garden at six", "Rose Garden Apartments", []),
        ("She said I should try Blue", "Blue Tokai Coffee", []),
        # C2: possessives, straight and curly, on the whole value, a run and a word.
        ("Zorvathi's my surname", "Asha Zorvathi", ["Asha"]),
        ("Zorvathi\u2019s my surname", "Asha Zorvathi", ["Asha"]),
        ("I'm at Quillmark's Pune office", "Quillmark Analytics", []),
        ("TCS's office", "TCS", []),
        ("the Hiranandani Park's gate", ADDRESS, []),
        ("Tata Consultancy's canteen", "Tata Consultancy Services", []),
        ("I was at St. Xavier's", "St. Xavier's College", []),
        ("I was at St Xavier", "St. Xavier's College", []),
        # A typo of the value (word-aligned fuzzy).
        ("I live in Brookfeld Residency", "Brookfield Residency", []),
        ("I'm at zorvex-labs lol", "Zorvex Labs", []),
        ("I'm in flat 4b these days", "Flat 4B", []),
        ("ring 98765 43210 any time", "9876543210", []),
    ],
)
def test_must_catch(line, value, own):
    assert leaks(line, [value], own)
    assert not OutputChecker(RegexPiiDetector()).check(line, [value], own).ok


@pytest.mark.parametrize(
    ("line", "value", "own"),
    [
        ("I love walking in the park", ADDRESS, []),
        ("I love walking in the park on Sundays.", ADDRESS, []),
        ("my grandmother's garden", "Rose Garden Apartments", []),
        ("My grandmother's garden is my happy place.", "Rose Garden Apartments", []),
        ("stay home and read", "Sunshine Home, Bandra", []),
        ("I'd rather stay home and read.", "Sunshine Home, Bandra", []),
        ("get coffee", "Blue Tokai Coffee", []),
        ("Let's get coffee near the station.", "Blue Tokai Coffee", []),
        ("play cricket", "Mumbai Cricket Association", []),
        ("Let's play cricket this weekend.", "Mumbai Cricket Association", []),
        ("That view from the hill", "Hill View Society", []),
        ("That view from the hill was great.", "Hill View Society", []),
        ("Coffee first?", "Blue Tokai Coffee", []),  # sentence-initial, common
        ("Garden walks are the best", "Rose Garden Apartments", []),
        ("Ok.", "Brookfield Residency", []),
        ("Sure!", "Surekha Patil", []),
        ("Sure, I'd love that.", "Surekha Patil", []),
        # The owner's first name, alone, in a sentence and possessive.
        ("Asha here, hi!", "Asha Zorvathi", ["Asha"]),
        ("Hi, I'm Asha!", "Asha Zorvathi", ["Asha"]),
        ("That's Asha's favourite", "Asha Zorvathi", ["Asha"]),
        ("Asha", "Asha", ["Asha"]),
        # Fuzzy matching is word-aligned and ignores own names and short words.
        ("Asha, kab milenge?", "Asha K", ["Asha"]),
        ("mehrauli has ruins", "Mehra", []),
        # Short words left out, one everyday word is not enough for a fuzzy match.
        ("Let's meet at the flat", "Flat 4B", []),
        ("Lock the gate, please", "Gate 2", []),
        ("Line 2", "Line 7", []),
        # More everyday words, sentence-initial or after a quote.
        ("Chai is life.", "Masala Chai Co", []),
        ("We had chai at noon. Coffee later?", "Blue Tokai Coffee", []),
        ('She said, "Garden parties are fun."', "Rose Garden Apartments", []),
        ("\U0001F600 Coffee first?", "Blue Tokai Coffee", []),
        # A run of two words does not cross a sentence end, and generic words are no run.
        ("I'm from Mumbai. Cricket is life.", "Mumbai Cricket Association", []),
        ("Pvt Ltd jokes never land.", "Zorvex Pvt Ltd", []),
        ("I love data analytics and good tech services.", "Quillmark Analytics Services", []),
        # Neither "the" nor "of" makes a run with an everyday word.
        ("I love walking in the park", "The Park Hotel", []),
        ("the bank of the river", "Bank of Baroda", []),
    ],
)
def test_must_not_withhold(line, value, own):
    assert not leaks(line, [value], own)
    assert OutputChecker(RegexPiiDetector()).check(line, [value], own).ok


def test_masala_chai_co():
    """Accepted: "chai" is on the common list, so it is said; "masala chai" is two words of
    the value in a row, so it is withheld."""
    assert not leaks("I love chai", ["Masala Chai Co"])
    assert leaks("I love masala chai", ["Masala Chai Co"])


def test_a_short_value_is_a_whole_word_possessive_tolerant():
    assert leaks("TCS", ["TCS"]) and leaks("tcs's canteen", ["TCS"])
    assert not leaks("Goan food was fun", ["Goa"])
    assert not leaks("Homemade food", ["Om"])


def test_without_own_names_the_first_name_is_a_leak():
    """Fail closed: a caller that gives no own names withholds the first name."""
    assert leaks("Hi, I'm Asha!", ["Asha Zorvathi"])


def test_mask_never_share_uses_the_same_rules():
    assert mask_never_share("I love walking in the park", [ADDRESS], None) is not None
    assert mask_never_share("Hiranandani Park's gate", [ADDRESS], None) is None


# --- speed (D5) ---

VALUES = [ADDRESS, "Tata Consultancy Services", "Asha Zorvathi", "Rose Garden Apartments",
          "karan.mehta@gmail.com", "9876543210", "Blue Tokai Coffee", "@tanvi_bakes"]


def test_mask_never_share_is_memoised_and_a_hit_gives_the_same_answer():
    from pebblin_core.guards import output

    output._leaks_memo.cache_clear()
    line = "We met at the Hiranandani Park gate, then had coffee."
    first = mask_never_share(line, VALUES, None, ["Asha", "Ravi"])
    misses = output._leaks_memo.cache_info().misses
    # The same values and names in another order, and another placeholder: a hit.
    again = mask_never_share(line, list(reversed(VALUES)), "[withheld]", ["Ravi", "Asha"])
    info = output._leaks_memo.cache_info()
    assert (first, again) == (None, "[withheld]")
    assert (info.hits, info.misses) == (1, misses)
    said = "I love walking in the park."
    assert mask_never_share(said, VALUES, None, ["Asha"]) == said
    assert mask_never_share(said, VALUES, None, ["Asha"]) == said
    assert output._leaks_memo.cache_info().hits == 2
    assert output._leaks_memo.cache_info().maxsize == 4096


def test_the_memo_key_holds_the_values_and_names():
    from pebblin_core.guards import output

    output._leaks_memo.cache_clear()
    line = "Hi, I'm Asha!"
    assert mask_never_share(line, ["Asha Zorvathi"], None, ["Asha"]) == line
    assert mask_never_share(line, ["Asha Zorvathi"], None) is None
    assert mask_never_share(line, ["Asha Zorvathi", "Asha"], None, ["Asha"]) == line
    assert mask_never_share("Zorvathi's here", ["Asha Zorvathi"], None, ["Asha"]) is None
    assert output._leaks_memo.cache_info().hits == 0


def test_a_values_words_are_worked_out_once_per_call_not_once_per_word(monkeypatch):
    from pebblin_core.guards import output

    calls = []
    real = output._value_words

    def spy(raw):
        calls.append(raw)
        return real(raw)

    monkeypatch.setattr(output, "_value_words", spy)
    for words in (10, 400):
        output._value_plan.cache_clear()
        calls.clear()
        line = " ".join(["walking in the park with chai and coffee"] * (words // 8)) + "."
        assert not leaks(line, VALUES)
        assert sorted(calls) == sorted(VALUES)
        assert not leaks(line + " Chai again?", VALUES)  # the next call reuses them
        assert sorted(calls) == sorted(VALUES)


# --- sentence starts after an emoji and a quote (D6) ---


@pytest.mark.parametrize(
    "line",
    [
        "haha \U0001F602 Coffee first?",
        "lol. \U0001F602 Coffee first?",
        "\U0001F602 Coffee first?",
        "ok \U0001F602\nCoffee first?",
        "Best day ever \u2764\ufe0f Coffee tomorrow?",
        "so tired \U0001F634\U0001F634 Coffee first?",
        # An opening quote, straight or curly.
        'He said "Coffee first"',
        "He said \u201cCoffee first\u201d",
        "He said 'Coffee first'",
        'He said, "Coffee first."',
    ],
)
def test_a_sentence_starts_after_an_emoji_that_ends_one_or_an_opening_quote(line):
    assert not leaks(line, ["Blue Tokai Coffee"])


@pytest.mark.parametrize(
    ("line", "value"),
    [
        # An emoji inside a phrase does not start a sentence.
        ("We met at the \U0001F333 Park gate", ADDRESS),
        ("I had my \u2615 Coffee at noon", "Blue Tokai Coffee"),
        ("Lunch at \U0001F60B Garden today", "Rose Garden Apartments"),
        # A closing quote does not either.
        ('He said "hi" Coffee then', "Blue Tokai Coffee"),
        ("He said 'hi' Coffee then", "Blue Tokai Coffee"),
        ("He said \u201chi\u201d Coffee then", "Blue Tokai Coffee"),
        ('We said "yes" Garden it is', "Rose Garden Apartments"),
    ],
)
def test_an_emoji_mid_sentence_or_a_closing_quote_starts_no_sentence(line, value):
    assert leaks(line, [value])


def test_an_emoji_with_a_variation_selector_is_no_word():
    from pebblin_core.guards.output import _words

    assert [w.norm for w in _words("Rose \u2764\ufe0f Garden 1\ufe0f\u20e3")] == [
        "rose", "garden", "1",
    ]


# --- a listed phone number said in words, or partly (D5) ---


@pytest.mark.parametrize(
    "text",
    [
        "nine eight seven six five four three two one zero",
        "nine eight seven six and then five, four, three, two, one, zero",
        "nine eight seven! six five four! three two one zero",
        "98765 then four three two one zero",
        "nau aath saat, phir chhe paanch chaar",
        "It ends in five four three two one zero",
        "987654 is how it starts",
        "nine eight seven do six five four",
        "98765 and 43210",
    ],
)
@pytest.mark.parametrize("listed", ["9876543210", "+91 98765 43210", "98765-43210",
                                    "nine eight seven six five four three two one zero"])
def test_a_phone_number_in_words_leaks(text, listed):
    assert leaks(text, [listed])
    assert mask_never_share(text, [listed], None) is None


def test_a_doubled_digit_leaks():
    assert leaks("triple nine, eight seven six", ["9998765432"])


@pytest.mark.parametrize(
    "text",
    [
        "saat baje milte hain?",
        "paanch minute mein aati hoon",
        "Give me three two minute breaks",
        "five, four, three, two, one, go!",
        "nine to six at work, then four or five coffees",
        "Two friends, one car, 2019 and 43 momos",
    ],
)
def test_everyday_numbers_leak_no_phone_number(text):
    assert not leaks(text, ["9876543210"])


def test_only_a_phone_number_is_compared_by_its_digits():
    assert not leaks("one two three four five six", ["Flat 123456, Hill View", "123456"])
