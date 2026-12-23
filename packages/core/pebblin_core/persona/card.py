"""The date card: everything a user's agent may know, built from shareable fields only."""

from typing import Literal

from pydantic import BaseModel, Field

AgeBand = Literal["18–24", "25–29", "30–34", "35–40", "40+"]


class PromptAnswer(BaseModel):
    question: str
    answer: str


class QuickfireAnswer(BaseModel):
    left: str
    right: str
    choice: Literal["left", "right"]

    def as_text(self) -> str:
        chosen, other = (self.left, self.right) if self.choice == "left" else (self.right, self.left)
        return f"prefers {chosen} over {other}"


class DateCard(BaseModel):
    first_name: str
    age_band: AgeBand
    region: str
    interests: list[str]
    prompts: list[PromptAnswer]
    quickfire: list[QuickfireAnswer]
    pet_peeves: list[str]
    hot_takes: list[str]
    dealbreakers: dict
    topics: dict[str, str]
    """Only topics switched on. The value is the user's line, or "general"."""
    style_summary: str
    style_notes: list[str] = Field(max_length=5)
    version: int
    hash: str
