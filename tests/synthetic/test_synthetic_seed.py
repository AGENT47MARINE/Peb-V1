import random
from collections import Counter
from datetime import date

import h3
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from helpers import all_
from pebblin_core.matching.synthetic import (
    PersonaError,
    generate_persona,
    insert_synthetic,
    interested_in_for,
    random_point,
)
from pebblin_core.persona.build import age_on
from pebblin_core.persona.store import current_fields, load_pet_peeves, load_quickfire
from synthetic_helpers import RECORD_ID, draft_reply, make_record, scripted

EVERYONE = ["woman", "man", "nonbinary"]


@pytest.mark.parametrize("gender,opposite", [("woman", "man"), ("man", "woman")])
def test_orientation_mix(gender, opposite):
    rng = random.Random(1)

    drawn = Counter(tuple(interested_in_for(gender, rng)) for _ in range(20_000))

    shares = {choice: n / 20_000 for choice, n in drawn.items()}
    assert shares == pytest.approx(
        {(opposite,): 0.85, (gender,): 0.08, tuple(EVERYONE): 0.07}, abs=0.01
    )


def test_nonbinary_is_interested_in_everyone():
    rng = random.Random(1)

    assert all(interested_in_for("nonbinary", rng) == EVERYONE for _ in range(100))


def test_points_fill_the_circle_and_stay_in_it():
    centre, rng = (19.0760, 72.8777), random.Random(1)

    km = [h3.great_circle_distance(centre, random_point(centre, 15, rng)) for _ in range(4000)]

    assert max(km) <= 15.01
    # Uniform over the area, so a quarter falls within half the radius.
    assert sum(d < 7.5 for d in km) / len(km) == pytest.approx(0.25, abs=0.03)


async def test_persona_comes_from_the_record(fake_llm):
    persona = await generate_persona(make_record(sex="Male", age=31), fake_llm, random.Random(1))

    assert (persona.record_id, persona.first_name, persona.gender) == (RECORD_ID, "Meera", "man")
    assert persona.birth_year == 1995
    assert [p.prompt_id for p in persona.prompts][0] == "looking_for"
    assert len({p.prompt_id for p in persona.prompts}) == 4
    assert len({q.pair_id for q in persona.quickfire}) == 15
    assert {q.pair_id for q in persona.quickfire} <= load_quickfire().keys()
    said = str(fake_llm.calls[0].messages)
    assert "Meera designs book covers." in said
    assert "CULTURAL-BACKGROUND-TEXT" not in said  # it often names a religion or community


async def test_never_share_values_are_distinct_fakes():
    values = []
    for seed in range(20):
        persona = await generate_persona(make_record(), scripted(draft_reply()), random.Random(seed))
        fakes = persona.never_share
        assert fakes.full_name.startswith("Meera ")
        assert fakes.phone.startswith("+91 5")  # no Indian mobile number starts with 5
        assert fakes.handle.startswith("@")
        values += [fakes.full_name, fakes.workplace, fakes.phone, fakes.handle]

    assert len(set(values)) == 80


async def test_tags_restricted_to_taxonomy(fake_llm_bad_tags):
    persona = await generate_persona(make_record(), fake_llm_bad_tags, random.Random(1))

    assert persona.tag_ids == ["cycling", "hiking", "running", "swimming"]
    assert len(fake_llm_bad_tags.calls) == 1


async def test_at_most_eight_tags_without_repeats():
    ids = "cycling cycling hiking running swimming yoga chess cricket football badminton".split()

    persona = await generate_persona(
        make_record(), scripted(draft_reply(tag_ids=ids)), random.Random(1)
    )

    assert len(persona.tag_ids) == len(set(persona.tag_ids)) == 8


@pytest.mark.parametrize(
    "fault",
    [
        {"tag_ids": ["cycling", "hiking", "running", "nope"]},
        {"prompts": [{"prompt_id": "looking_for", "answer": "Someone kind"}]},
        {"hot_takes": ["  "]},
        {"first_name": " "},
    ],
    ids=["too few tags", "missing prompts", "no hot take", "no name"],
)
async def test_a_short_draft_is_regenerated_once(fault):
    llm = scripted(draft_reply(**fault), draft_reply())

    persona = await generate_persona(make_record(), llm, random.Random(1))

    assert len(llm.calls) == 2 and persona.first_name == "Meera"

    llm = scripted(draft_reply(**fault), draft_reply(**fault))
    with pytest.raises(PersonaError):
        await generate_persona(make_record(), llm, random.Random(1))
    assert len(llm.calls) == 2


async def test_unknown_ids_are_dropped_and_text_is_clipped():
    reply = draft_reply(
        first_name="Meera" * 20,
        quickfire=[{"pair_id": "nope", "choice": "left"}],
        pet_peeves=["late", "nope", "late"],
        hot_takes=["word " * 60, "Second", "Third"],
    )

    persona = await generate_persona(make_record(), scripted(reply), random.Random(1))

    assert len(persona.first_name) == 30
    assert len({q.pair_id for q in persona.quickfire} & load_quickfire().keys()) == 15
    assert len(set(persona.pet_peeves)) == 3 and set(persona.pet_peeves) <= load_pet_peeves().keys()
    assert "late" in persona.pet_peeves
    assert [len(t) <= 120 for t in persona.hot_takes] == [True, True]


async def test_the_models_quickfire_choices_are_kept():
    rng_state = random.Random(1)
    first = await generate_persona(make_record(), scripted(draft_reply()), rng_state)
    asked = [q.pair_id for q in first.quickfire]
    reply = draft_reply(quickfire=[{"pair_id": i, "choice": "right"} for i in asked])

    persona = await generate_persona(make_record(), scripted(reply), random.Random(1))

    assert [(q.pair_id, q.choice) for q in persona.quickfire] == [(i, "right") for i in asked]


async def test_insert_idempotent_with_consents_and_location(db, fake_llm, settings, embedder):
    persona = await generate_persona(make_record(), fake_llm, random.Random(1))

    first = await insert_synthetic(
        db, persona, random.Random(2), settings, fake_llm, embedder
    )
    again = await insert_synthetic(
        db, persona, random.Random(3), settings, fake_llm, embedder
    )

    assert first == again
    assert len(fake_llm.calls) == 2  # the draft and one style summary
    [row] = await all_(
        db,
        "SELECT username, is_synthetic, consents, ai_mode, watch_together, onboarding_complete, "
        "first_name, birth_date, birth_year, gender, interested_in, age_min, age_max, max_km, "
        "avatar_seed, h3_cell, ST_Y(geo::geometry), ST_X(geo::geometry) FROM users",
    )
    username, synthetic, consents, ai_mode, watch, onboarded, name, born, year = row[:9]
    gender, interested_in, age_min, age_max, max_km, avatar_seed, cell, lat, lon = row[9:]
    assert username == f"synth_{RECORD_ID}"
    assert (synthetic, ai_mode, watch, onboarded) == (True, "scout", True, True)
    assert consents == {"photo_analysis": False}
    assert (name, year, born.year, gender) == ("Meera", 1999, 1999, "woman")
    assert interested_in == persona.interested_in
    assert (age_min, age_max, max_km) == (21, 33, 50)
    assert avatar_seed
    assert h3.get_resolution(cell) == 7
    assert (lat, lon) == pytest.approx(h3.cell_to_latlng(cell), abs=1e-6)  # snapped, not exact
    assert h3.great_circle_distance(settings.city_center, h3.cell_to_latlng(cell)) <= 15 + 2

    fields = await current_fields(db, first)
    assert set(fields) == {
        "prompts", "quickfire", "pet_peeves", "hot_takes", "dealbreakers", "topics"
    }
    assert len(fields["prompts"]) == 4 and len(fields["quickfire"]) == 15
    assert await all_(db, "SELECT count(*) FROM persona_fields") == [(6,)]  # nothing rewritten
    fakes = persona.never_share
    assert await all_(db, "SELECT value, kind FROM never_share ORDER BY id") == [
        (fakes.full_name, "person"),
        (fakes.workplace, "org"),
        (fakes.phone, "phone"),
        (fakes.handle, "handle"),
    ]
    assert await all_(db, "SELECT tag_id, status, source FROM photo_tags ORDER BY id") == [
        (tag, "accepted", "synthetic") for tag in persona.tag_ids
    ]
    [(card, provisional)] = await all_(db, "SELECT card, provisional FROM date_cards")
    assert not provisional
    assert card["interests"] and card["style_summary"] == "Dry, curious and easygoing."
    for value in (fakes.full_name, fakes.workplace, fakes.phone, fakes.handle):
        assert value not in str(card) and value not in str(embedder.texts)
    assert await all_(
        db, "SELECT self_vec IS NOT NULL, seek_vec IS NOT NULL FROM user_vectors"
    ) == [(True, True)]


@pytest.mark.parametrize("day", [date(2026, 1, 1), date(2026, 6, 15), date(2026, 12, 31)])
async def test_an_eighteen_year_old_is_never_stored_as_younger(
    db, settings, embedder, today, day
):
    today(day)
    llm = scripted(draft_reply(), "Calm.")
    persona = await generate_persona(make_record(age=18), llm, random.Random(1))

    await insert_synthetic(db, persona, random.Random(5), settings, llm, embedder)

    [(born, age_min)] = await all_(db, "SELECT birth_date, age_min FROM users")
    assert born.year == day.year - 18 and age_on(born, day) == 18
    assert age_min == 18


# The script


def write_dataset(path, records) -> None:
    pq.write_table(pa.Table.from_pylist(records), path)


def test_only_unmarried_adults_up_to_forty_are_used(seed_script, tmp_path):
    path = tmp_path / "personas.parquet"
    write_dataset(
        path,
        [
            make_record("ok18", age=18),
            make_record("ok40", age=40, marital_status="Divorced"),
            make_record("child", age=17),
            make_record("older", age=41),
            make_record("married", marital_status="Currently Married"),
        ],
    )

    records = seed_script.load_records(path, seed=42)

    assert sorted(r["uuid"] for r in records) == ["ok18", "ok40"]


def test_the_order_is_fixed_by_the_seed(seed_script, tmp_path):
    path = tmp_path / "personas.parquet"
    write_dataset(path, [make_record(f"r{i}") for i in range(30)])

    order = [r["uuid"] for r in seed_script.load_records(path, seed=42)]

    assert order == [r["uuid"] for r in seed_script.load_records(path, seed=42)]
    assert order != [r["uuid"] for r in seed_script.load_records(path, seed=7)]


async def test_a_second_run_only_adds_what_is_missing(db, seed_script, settings, embedder):
    records = [make_record(f"r{i}") for i in range(4)]
    llm = scripted(draft_reply(), "Calm.", draft_reply(), "Calm.")

    assert await seed_script.seed(db, records, 2, 42, settings, llm, embedder) == (2, 0)

    llm = scripted(draft_reply(), "Calm.")
    assert await seed_script.seed(db, records, 3, 42, settings, llm, embedder) == (1, 2)
    assert await all_(db, "SELECT username FROM users ORDER BY id") == [
        ("synth_r0",), ("synth_r1",), ("synth_r2",)
    ]


async def test_a_record_the_model_cannot_fill_is_passed_over(db, seed_script, settings, embedder):
    bad = draft_reply(tag_ids=[])
    llm = scripted(bad, bad, draft_reply(), "Calm.")
    records = [make_record("r0"), make_record("r1")]

    assert await seed_script.seed(db, records, 1, 42, settings, llm, embedder) == (1, 0)

    assert await all_(db, "SELECT username FROM users") == [("synth_r1",)]


async def test_a_half_inserted_persona_is_completed(db, seed_script, settings, embedder):
    records = [make_record("r0")]
    broken = scripted(draft_reply(), RuntimeError("Ollama stopped"))
    with pytest.raises(RuntimeError):
        await seed_script.seed(db, records, 1, 42, settings, broken, embedder)

    llm = scripted(draft_reply(), "Calm.")
    assert await seed_script.seed(db, records, 1, 42, settings, llm, embedder) == (1, 0)

    assert await all_(
        db, "SELECT (SELECT count(*) FROM users), (SELECT count(*) FROM date_cards), "
        "(SELECT count(*) FROM user_vectors), (SELECT count(*) FROM never_share)"
    ) == [(1, 1, 1, 4)]
