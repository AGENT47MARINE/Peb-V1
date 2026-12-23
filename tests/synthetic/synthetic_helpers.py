"""Plain helpers for the persona tests: `from synthetic_helpers import draft_reply`."""

from pebblin_core.guards.entry import EntryResult
from pebblin_core.llm.fake import FakeLLM

RECORD_ID = "396f437fcf6a45e6b7f38f4fe5cf5e48"


def make_record(record_id: str = RECORD_ID, **columns) -> dict:
    """A dataset row, cut down to the columns the generator reads."""
    return {
        "uuid": record_id,
        "sex": "Female",
        "age": 27,
        "marital_status": "Never Married",
        "occupation": "Graphic Designer",
        "persona": "Meera sketches on the local train and argues about filter coffee.",
        "professional_persona": "Meera designs book covers.",
        "sports_persona": "Meera plays badminton on Sundays.",
        "arts_persona": "Meera goes to gigs.",
        "travel_persona": "Meera likes slow trains.",
        "culinary_persona": "Meera cooks khichdi.",
        "hobbies_and_interests": "Sketching, badminton, gigs.",
        "career_goals_and_ambitions": "To run a small studio.",
        "cultural_background": "CULTURAL-BACKGROUND-TEXT",
        **columns,
    }


def draft_reply(messages=None, **changes) -> str:
    """A model reply that answers every prompt id, so it fits whichever four are asked."""
    from pebblin_core.matching.synthetic import PersonaDraft
    from pebblin_core.persona.store import load_prompts

    draft = {
        "first_name": "Meera",
        "prompts": [{"prompt_id": i, "answer": f"Answer for {i}"} for i in load_prompts()],
        "quickfire": [],
        "pet_peeves": ["late", "spoilers", "honking"],
        "hot_takes": ["Filter coffee is overrated"],
        "dealbreakers": {"kids": "open", "smoking": "no", "intent": "long_term"},
        "topics": {
            "work": {"on": True, "line": "I draw book covers"},
            "family": {"on": False, "line": None},
            "past_relationships": {"on": False, "line": None},
        },
        "tag_ids": ["cycling", "hiking", "running", "swimming"],
        **changes,
    }
    return PersonaDraft.model_validate(draft).model_dump_json()


class StubEmbedder:
    def __init__(self) -> None:
        self.texts: list[str] = []

    def embed(self, texts):
        self.texts += texts
        return [[float(i == j) for i in range(1024)] for j in range(len(texts))]


def passes(text: str) -> EntryResult:
    """A stub entry check that lets everything through unchanged."""
    return EntryResult(text, [], None)


def scripted(*replies: str) -> FakeLLM:
    return FakeLLM(list(replies))
