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
