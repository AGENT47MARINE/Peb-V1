import pytest

from pebblin_api.privacy import PRIVATE_KEYS, assert_no_private


def test_private_keys_are_the_listed_ones():
    assert PRIVATE_KEYS == {
        "inner_thought", "signals", "interest_delta", "wants_to_end", "reciprocity",
        "shared_ground", "humour_fit", "friction_handled", "score", "rating", "overall",
    }


def test_assert_no_private_finds_nested():
    with pytest.raises(AssertionError, match=r"items\.0\.signals"):
        assert_no_private({"items": [{"signals": {}}]})


@pytest.mark.parametrize("key", sorted(PRIVATE_KEYS))
def test_each_private_key_is_caught(key):
    with pytest.raises(AssertionError, match=key):
        assert_no_private([{"a": ({key: None},)}])


def test_clean_payload_passes():
    assert_no_private({"items": [{"text": "score", "scores_seen": 1}], "n": None})
