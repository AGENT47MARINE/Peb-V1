"""Phase 0 statistics and the designed pairs (spec §9)."""

import numpy as np
import pytest

from pebblin_core.dates.editor_models import Signals
from pebblin_core.persona.card import DateCard
from pebblin_core.recs.picks import dealbreaker_clash
from pebblin_core.validity.designed import (
    PEEVE_HABITS,
    agreement,
    designed_pairs,
    shared_interests,
    triggered_peeves,
)
from pebblin_core.validity.stats import auc, icc_2_1, mean_signal, spearman


def test_icc_perfect_and_noise():
    assert icc_2_1(np.repeat(np.arange(10)[:, None], 5, axis=1).astype(float)) == pytest.approx(1.0)
    assert icc_2_1(np.random.default_rng(0).normal(size=(50, 5))) < 0.2


def test_icc_matches_shrout_and_fleiss():
    # Shrout & Fleiss (1979), table 2: 6 targets, 4 judges. ICC(2,1) = 0.29.
    ratings = np.array(
        [[9, 2, 5, 8], [6, 1, 3, 2], [8, 4, 6, 8], [7, 1, 2, 6], [10, 5, 6, 9], [6, 2, 4, 7]],
        dtype=float,
    )
    assert icc_2_1(ratings) == pytest.approx(0.2898, abs=1e-3)


def test_icc_counts_a_run_that_rates_everyone_higher_as_disagreement():
    # Absolute agreement: a constant offset in one run lowers ICC(2,1).
    base = np.repeat(np.arange(10)[:, None], 2, axis=1).astype(float)
    shifted = base + np.array([0.0, 3.0])
    assert icc_2_1(shifted) < icc_2_1(base) == pytest.approx(1.0)


def test_icc_drops_pairs_with_a_missing_run_and_needs_two_of_each():
    ratings = np.repeat(np.arange(6)[:, None], 3, axis=1).astype(float)
    ratings[2, 1] = np.nan
    assert icc_2_1(ratings) == pytest.approx(1.0)
    assert np.isnan(icc_2_1(np.ones((1, 5))))
    assert np.isnan(icc_2_1(np.ones((5, 1))))
    assert np.isnan(icc_2_1(np.ones((5, 5))))  # no variance at all: undefined


def test_auc():
    assert auc([0, 0, 1, 1], [0.1, 0.2, 0.8, 0.9]) == 1.0


def test_auc_ties_reversals_and_one_class():
    assert auc([0, 1], [0.5, 0.5]) == 0.5
    assert auc([0, 0, 1, 1], [0.9, 0.8, 0.2, 0.1]) == 0.0
    assert auc([0, 1, 0, 1], [1, 2, 3, 4]) == 0.75
    assert np.isnan(auc([1, 1], [0.2, 0.3]))


def test_spearman():
    assert spearman([1, 2, 3, 4], [10, 20, 30, 40]) == pytest.approx(1.0)
    assert spearman([1, 2, 3, 4], [4, 3, 2, 1]) == pytest.approx(-1.0)
    # Ties take their average rank: ranks (1, 2.5, 2.5, 4) against (1, 2, 3, 4).
    assert spearman([1, 2, 2, 3], [1, 2, 3, 4]) == pytest.approx(0.9487, abs=1e-4)
    assert np.isnan(spearman([1, 1, 1], [1, 2, 3]))


def test_mean_signal():
    s = Signals(reciprocity=4, shared_ground=3, humour_fit=5, friction_handled=2)
    assert mean_signal(s) == 3.5


def test_designed_pairs_balanced():
    ps = designed_pairs()
    assert len(ps) == 60 and sum(p.label == "click" for p in ps) == 30


def test_designed_pairs_are_real_cards_and_distinct():
    ps = designed_pairs()
    assert len({p.key for p in ps}) == 60
    for p in ps:
        for card in (p.card_a, p.card_b):
            assert isinstance(card, DateCard) and card.first_name
            assert card.prompts and card.quickfire and card.pet_peeves and card.interests
        assert p.card_a.first_name != p.card_b.first_name, p.key
        assert {(p.card_a.hash, p.card_b.hash), (p.card_b.hash, p.card_a.hash)}.isdisjoint(
            {(q.card_a.hash, q.card_b.hash) for q in ps if q is not p}
        ), p.key


def test_every_persona_both_clicks_and_clashes():
    # So a persona's own manner can't decide the AUC: each one is in pairs of both labels.
    labels: dict[str, set[str]] = {}
    for p in designed_pairs():
        for card in (p.card_a, p.card_b):
            labels.setdefault(card.hash, set()).add(p.label)
    assert all(found == {"click", "clash"} for found in labels.values()), labels


def test_click_pairs_share_interests_dealbreakers_and_quickfire():
    for p in designed_pairs():
        if p.label != "click":
            continue
        a, b = p.card_a, p.card_b
        assert len(shared_interests(a, b)) >= 2, p.key
        assert dealbreaker_clash(a.dealbreakers, b.dealbreakers) is None, p.key
        assert a.dealbreakers["intent"] == b.dealbreakers["intent"], p.key
        same, opposed = agreement(a, b)
        assert same >= 4 and opposed <= 1, p.key
        assert not triggered_peeves(a, b) and not triggered_peeves(b, a), p.key


def test_clash_pairs_oppose_quickfire_trigger_a_peeve_and_want_different_things():
    for p in designed_pairs():
        if p.label != "clash":
            continue
        a, b = p.card_a, p.card_b
        same, opposed = agreement(a, b)
        assert opposed >= 4 and same <= 1, p.key
        assert triggered_peeves(a, b) or triggered_peeves(b, a), p.key
        intents = {a.dealbreakers["intent"], b.dealbreakers["intent"]}
        assert intents == {"long_term", "casual"}, p.key
        assert dealbreaker_clash(a.dealbreakers, b.dealbreakers) is not None, p.key
        assert len(shared_interests(a, b)) <= 1, p.key


def test_designed_cards_use_the_banks_labels():
    from pebblin_core.taxonomy import load_taxonomy

    labels = {tag.label for tag in load_taxonomy().values()}
    for p in designed_pairs():
        for card in (p.card_a, p.card_b):
            assert set(card.interests) <= labels, (p.key, set(card.interests) - labels)
            assert len(card.quickfire) == 15 and len(card.pet_peeves) == 3, p.key
            assert all(len(x.answer) <= 300 for x in card.prompts), p.key
            assert all(len(t) <= 120 for t in card.hot_takes), p.key


def test_peeve_habits_name_real_quickfire_answers():
    from pebblin_core.persona.store import load_pet_peeves, load_quickfire

    pairs, peeves = load_quickfire(), load_pet_peeves()
    for peeve, (pair_id, choice) in PEEVE_HABITS.items():
        assert peeve in peeves and pair_id in pairs and choice in ("left", "right")
