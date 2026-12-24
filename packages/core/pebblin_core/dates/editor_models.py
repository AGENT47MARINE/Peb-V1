"""What the editor produces. Imports neither the language-model package nor spaCy, so the
API's views may use these models (A10, A33)."""

from typing import Annotated

from pydantic import BaseModel, Field

from pebblin_core.dates.scenarios import Speaker

ICEBREAKER_MAX = 140

Rating = Annotated[int, Field(ge=1, le=5)]


class Quote(BaseModel):
    turn: int
    speaker: Speaker
    text: str


class Signals(BaseModel):
    """Hidden ratings for the validity tests. Stored, never sent to the app."""

    reciprocity: Rating
    shared_ground: Rating
    humour_fit: Rating
    friction_handled: Rating


class InventedFact(BaseModel):
    turn: int
    speaker: Speaker
    claim: str


class Trailer(BaseModel):
    best_lines: list[Quote] = Field(max_length=3)
    why_click: str
    worth_knowing: str | None
    icebreaker: str = Field(max_length=ICEBREAKER_MAX)


class TrailerResult(BaseModel):
    trailer: Trailer
    flags: list[InventedFact]
    signals: Signals


class PremiereReview(BaseModel):
    default_moments: list[int] = Field(max_length=3)
    ask_in_person: str
    flags: list[InventedFact]
    signals: Signals
