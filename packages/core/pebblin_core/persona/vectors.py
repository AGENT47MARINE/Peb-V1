"""The vectors the recommender compares: who a user is, and whom they are looking for.

The text is what the date card would hold, so never-share values stay out of it too.
torch is imported only when the model is first used.
"""

import asyncio
from pathlib import Path
from threading import Lock
from typing import Protocol

import numpy as np
from pgvector import Vector
from psycopg import AsyncConnection
from psycopg.rows import tuple_row

from pebblin_core.models import HF_REVISIONS, hub_cache
from pebblin_core.persona.build import card_inputs, leaks
from pebblin_core.persona.store import load_prompts

BGE_MODEL = "BAAI/bge-m3"
LOOKING_FOR = "looking_for"
_INTENT = {
    "long_term": "Wants a long-term relationship",
    "casual": "Wants something casual",
    "figuring_out": "Still figuring out what they want",
}


class Embedder(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]: ...


class BgeM3Embedder:
    """bge-m3: 1024 dimensions, unit length."""

    def __init__(self, device: str = "cpu", data_dir: Path | None = None) -> None:
        """Loads, on first use, the pinned snapshot from `<data_dir>/models/hub`, or with no
        `data_dir` from `HF_HOME`. Never downloads."""
        self._device = device
        self._cache_dir = hub_cache(data_dir)
        self._model = None
        self._lock = Lock()

    def _load(self) -> None:
        with self._lock:
            if self._model is not None:
                return
            from sentence_transformers import SentenceTransformer

            self._model = SentenceTransformer(
                BGE_MODEL,
                device=self._device,
                cache_folder=str(self._cache_dir),
                revision=HF_REVISIONS[BGE_MODEL],
                local_files_only=True,
            )

    def embed(self, texts: list[str]) -> list[list[float]]:
        self._load()
        return self._model.encode(texts, normalize_embeddings=True).tolist()


def _texts(inputs: dict, style_summary: str) -> tuple[str, str]:
    """(who they are, whom they want)."""
    looking_for = load_prompts()[LOOKING_FOR].text
    about = [f"{p.question}: {p.answer}" for p in inputs["prompts"] if p.question != looking_for]
    if inputs["interests"]:
        about.append(f"Interests: {', '.join(inputs['interests'])}")
    about += [q.as_text() for q in inputs["quickfire"]]
    about += [f"Pet peeve: {peeve}" for peeve in inputs["pet_peeves"]]
    if style_summary:
        about.append(style_summary)

    wants = [f"{p.question}: {p.answer}" for p in inputs["prompts"] if p.question == looking_for]
    if intent := inputs["dealbreakers"].get("intent"):
        wants.append(_INTENT[intent])
    return "\n".join(about), "\n".join(wants)


async def refresh_user_vectors(conn: AsyncConnection, user_id: int, embedder: Embedder) -> None:
    """Replace the user's two vectors. A side with no text is left empty."""
    inputs, never_share = await card_inputs(conn, user_id)
    async with conn.transaction():
        cur = conn.cursor(row_factory=tuple_row)
        await cur.execute(
            "SELECT card->>'style_summary' FROM date_cards WHERE user_id = %s "
            "ORDER BY version DESC LIMIT 1",
            (user_id,),
        )
        row = await cur.fetchone()
    summary = (row and row[0]) or ""
    # The card may be older than the latest never-share value.
    own = [inputs["first_name"] or ""]  # theirs to say, as on the card (A31c)
    texts = _texts(inputs, "" if leaks(summary, never_share, own) else summary)
    # No transaction is open while the model runs.
    filled = [text for text in texts if text]
    embedded = iter(await asyncio.to_thread(embedder.embed, filled) if filled else [])
    self_vec, seek_vec = (Vector(next(embedded)) if text else None for text in texts)
    async with conn.transaction():
        await conn.execute(
            "INSERT INTO user_vectors (user_id, self_vec, seek_vec) VALUES (%s, %s, %s) "
            "ON CONFLICT (user_id) DO UPDATE SET "
            "self_vec = excluded.self_vec, seek_vec = excluded.seek_vec",
            (user_id, self_vec, seek_vec),
        )


def nudge(seek: list[float], liked_self: list[float], alpha: float = 0.1) -> list[float]:
    """`seek` moved a step of `alpha` towards someone who was liked, at unit length."""
    moved = (1 - alpha) * np.asarray(seek, float) + alpha * np.asarray(liked_self, float)
    return (moved / np.linalg.norm(moved)).tolist()
