"""scripts/eval_speed.py on the real worker loop with a fake model: a premiere is timed from
the chat opening to its review, a first drop from `drop.first` to delivery, and the lines
report the ETA beside the measured time."""

import pytest

import eval_speed
from helpers import TEST_DSN
from pebblin_core.config import Settings
from pebblin_core.dates.editor import Quote, ReviewDraft, TrailerDraft
from pebblin_core.dates.editor_models import Signals
from pebblin_core.dates.engine import TurnGuards, TurnOutput
from pebblin_core.drops import eta_minutes
from pebblin_core.guards.output import OutputChecker
from pebblin_core.guards.pii import RegexPiiDetector
from pebblin_worker.handlers import Deps

SIGNALS = Signals(reciprocity=3, shared_ground=3, humour_fit=3, friction_handled=3)
NOUNS = ["chai", "cricket", "monsoon", "trekking", "biryani", "cycling", "books", "films",
         "coffee", "dosa", "rain", "music", "beaches", "hills", "trains", "kites", "mangoes",
         "puzzles", "dogs", "cats", "plants"]


class NoRisk:
    def score(self, text):
        return 0.0


class Models:
    def __init__(self):
        self.n = 0

    async def generate_json(self, role, messages, schema, *, images=None):
        self.n += 1
        if schema is TurnOutput:
            noun = NOUNS[self.n % len(NOUNS)]
            return TurnOutput(inner_thought="t", response=f"Honestly, {noun} wins on day {self.n}.",
                              interest_delta=1, wants_to_end=True)
        if schema is TrailerDraft:
            # In every line above, so in turn 0: a trailer with no quote is not published.
            quote = Quote(turn=0, speaker="a", text="wins on day")
            return TrailerDraft(flags=[], best_lines=[quote], why_click="You both mentioned chai.",
                                worth_knowing=None, icebreaker="Chai or coffee?", signals=SIGNALS)
        if schema is ReviewDraft:
            return ReviewDraft(flags=[], default_moments=[0, 1, 2],
                               ask_in_person="Mountains or the sea?", signals=SIGNALS)
        raise AssertionError(schema)


class Embedder:
    def embed(self, texts):
        return [[1.0] + [0.0] * 1023 for _ in texts]


@pytest.fixture
def worker(pool):
    deps = Deps(Settings(_env_file=None, database_url=TEST_DSN), llm=Models(),
                turn_guards=TurnGuards(OutputChecker(RegexPiiDetector()), NoRisk(), NoRisk()),
                embedder=Embedder())
    return eval_speed.Worker(pool, deps, tick_every=0, idle=0.01)


async def test_a_premiere_is_timed_from_chat_open_to_review(worker):
    run = await eval_speed.time_premiere(worker, eval_speed.load_cards(), 0)
    assert run["seconds"] > 0 and 10 <= run["turns"] <= 20
    async with worker.pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM premiere_reviews")
        assert (await cur.fetchone())[0] == 1


async def test_a_first_drop_is_timed_to_delivery_with_both_etas(worker):
    run = await eval_speed.time_first_drop(worker, eval_speed.load_cards(), personas=2)
    settings = worker.deps.settings
    assert run["eta_queued"] == eta_minutes(settings, 5, 5)  # every free slot, before picks
    assert run["dates"] == 2 and run["trailers"] == 2
    assert run["eta_picked"] is not None and run["eta_picked"] <= run["eta_queued"]
    async with worker.pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM jobs WHERE kind = 'vectors.refresh'")
        assert (await cur.fetchone())[0] == 1  # queued as the confirm route does


async def test_the_worker_gives_up_at_the_timeout(worker):
    async def never(conn):
        return False

    with pytest.raises(TimeoutError):
        await worker.until(never, timeout=0.05)


def test_premiere_pass_mark_is_six_minutes_for_every_run():
    line, passed = eval_speed.premiere_verdict([{"seconds": 300}, {"seconds": 360}])
    assert passed and line.startswith("eval_speed premiere (§10.4): PASS: 2 premieres")
    assert "5.0, 6.0 min" in line and "worst 6.0" in line
    line, passed = eval_speed.premiere_verdict([{"seconds": 200}, {"seconds": 361}])
    assert passed is False and ": FAIL: " in line
    assert eval_speed.premiere_verdict([])[1] is None


def test_first_drop_line_reports_the_etas_plainly():
    settings = Settings(_env_file=None)
    run = {"seconds": 16.5 * 60, "eta_queued": 14, "eta_picked": 13, "dates": 5, "trailers": 5}
    line = eval_speed.first_drop_line(run, settings)
    assert "delivered 16.5 min after drop.first was queued" in line
    assert "ETA when queued 14 min (off by +2.5 min, 1.18x)" in line
    assert "ETA once picked 13 min (off by +3.5 min" in line
    assert f"formula with 5 dates: {eta_minutes(settings, 5, 5)} min" in line
    assert eval_speed.first_drop_line(None, settings).endswith("not measured")


def test_first_drop_line_reads_a_row_stored_before_the_rename():
    """The smoke's stored row says `eta_prepared`; a resumed run must still report it."""
    run = {"seconds": 210, "eta_queued": 14, "eta_prepared": 6, "dates": 1, "trailers": 1}
    line = eval_speed.first_drop_line(run, Settings(_env_file=None))
    assert "ETA once picked 6 min" in line
