"""Tags for an interest photo, from the closed taxonomy only. Worker only: it calls the VLM.

Spec 6.2: the NSFW and "mostly a person" gates, a SigLIP 2 shortlist, then the VLM picks.
torch is imported only when SigLIP is first used.
"""

import asyncio
import io
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Literal

import numpy as np
from PIL import Image
from pydantic import BaseModel, Field, create_model

from pebblin_core.config import Settings
from pebblin_core.llm.types import LLM, Message, Role
from pebblin_core.models import HF_REVISIONS
from pebblin_core.photos.cpu_models import NsfwClassifier
from pebblin_core.taxonomy import denylist_hits, load_taxonomy

SIGLIP_MODEL = "google/siglip2-so400m-patch14-384"
SHORTLIST_SIZE = 25
MAX_TAGS = 5
MAX_CAPTION = 120

PERSON_THRESHOLD = 0.6
PERSON_PROMPTS = ["a selfie", "a photo of a person's face"]
# What the person prompts compete with. An activity with someone in it should pass.
OTHER_PROMPTS = [
    "a photo of a landscape",
    "a photo of a building or a room",
    "a photo of food or drink",
    "a photo of an animal",
    "a photo of an object",
    "a photo of people far away doing an activity",
]

SYSTEM_PROMPT = (
    "You label a photo of someone's interests. Choose up to 5 tag ids, only from the list, "
    "that are clearly visible in the photo; choose none if none fit. Also write a caption of "
    "at most 120 characters that says what is in the picture. Do not describe people, do not "
    "copy any text or names from the photo, and do not guess anything about its owner."
)


class SiglipShortlister:
    def __init__(self, device: str = "cpu", data_dir: Path | None = None) -> None:
        self._device = device
        self._models_dir = (data_dir or Settings().data_dir) / "models"
        self._model = None
        self._processor = None
        self._labels: np.ndarray | None = None
        self._person_vectors: np.ndarray | None = None
        self._lock = Lock()

    def _load(self) -> None:
        with self._lock:
            if self._model is not None:
                return
            from transformers import AutoModel, AutoProcessor

            pinned = {
                "cache_dir": self._models_dir / "hub",
                "revision": HF_REVISIONS[SIGLIP_MODEL],
                "local_files_only": True,
            }
            self._processor = AutoProcessor.from_pretrained(SIGLIP_MODEL, **pinned)
            self._model = (
                AutoModel.from_pretrained(SIGLIP_MODEL, **pinned).to(self._device).eval()
            )

    def _embed_texts(self, texts: list[str]) -> np.ndarray:
        import torch

        # max_length padding is how SigLIP was trained.
        inputs = self._processor(
            text=[text.lower() for text in texts],
            padding="max_length",
            max_length=64,
            truncation=True,
            return_tensors="pt",
        ).to(self._device)
        with torch.no_grad():
            features = self._model.get_text_features(**inputs).pooler_output
        return torch.nn.functional.normalize(features, dim=-1).cpu().numpy()

    def _embed_image(self, img: bytes) -> np.ndarray:
        import torch

        with Image.open(io.BytesIO(img)) as picture:
            inputs = self._processor(images=picture.convert("RGB"), return_tensors="pt")
        with torch.no_grad():
            features = self._model.get_image_features(**inputs.to(self._device)).pooler_output
        return torch.nn.functional.normalize(features, dim=-1)[0].cpu().numpy()

    def _label_embeddings(self) -> np.ndarray:
        """One row per tag. Kept on disk with its prompts, so a changed taxonomy rebuilds it."""
        if self._labels is not None:
            return self._labels
        prompts = [f"a photo of {tag.label}" for tag in load_taxonomy().values()]
        path = self._models_dir / "siglip_labels.npy"
        if path.exists():
            saved = np.load(path)
            if saved["prompt"].tolist() == prompts:
                self._labels = saved["vector"]
                return self._labels
        vectors = self._embed_texts(prompts)
        saved = np.empty(
            len(prompts),
            dtype=[("prompt", f"U{max(map(len, prompts))}"), ("vector", "f4", vectors.shape[1])],
        )
        saved["prompt"], saved["vector"] = prompts, vectors
        path.parent.mkdir(parents=True, exist_ok=True)
        np.save(path, saved)
        self._labels = vectors
        return vectors

    def shortlist(self, img: bytes, k: int = SHORTLIST_SIZE) -> list[str]:
        """The ids of the `k` tags closest to the picture, closest first."""
        self._load()
        similarity = self._label_embeddings() @ self._embed_image(img)
        ids = list(load_taxonomy())
        return [ids[i] for i in np.argsort(-similarity)[:k]]

    def is_person(self, img: bytes) -> bool:
        """Zero-shot: is the picture mostly a person?"""
        self._load()
        if self._person_vectors is None:
            self._person_vectors = self._embed_texts(PERSON_PROMPTS + OTHER_PROMPTS)
        similarity = self._person_vectors @ self._embed_image(img)
        # A softmax over competing prompts: SigLIP's own sigmoid scores are all far below 0.6.
        logits = similarity * self._model.logit_scale.exp().item()
        weights = np.exp(logits - logits.max())
        return bool(weights[: len(PERSON_PROMPTS)].sum() / weights.sum() >= PERSON_THRESHOLD)


def build_tag_schema(shortlist: list[str]) -> type[BaseModel]:
    """The VLM's answer: the grammar itself allows no tag outside `shortlist`."""
    return create_model(
        "PhotoTags",
        tag_ids=(list[Literal[tuple(shortlist)]], Field(max_length=MAX_TAGS)),
        caption=(str, Field(max_length=MAX_CAPTION)),
    )


@dataclass
class TagResult:
    status: Literal["tagged", "rejected_nsfw", "rejected_person"]
    tag_ids: list[str]
    caption: str | None


class PhotoTagger:
    def __init__(self, nsfw: NsfwClassifier, shortlister: SiglipShortlister, llm: LLM) -> None:
        self._nsfw = nsfw
        self._shortlister = shortlister
        self._llm = llm

    async def tag(self, img: bytes) -> TagResult:
        if await asyncio.to_thread(self._nsfw.is_nsfw, img):
            return TagResult("rejected_nsfw", [], None)
        if await asyncio.to_thread(self._shortlister.is_person, img):
            return TagResult("rejected_person", [], None)
        shortlist = await asyncio.to_thread(self._shortlister.shortlist, img)
        tags = load_taxonomy()
        listing = "\n".join(f"{tag_id}: {tags[tag_id].label}" for tag_id in shortlist)
        messages: list[Message] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"Tags:\n{listing}"},
        ]
        answer = await self._llm.generate_json(
            Role.VLM, messages, build_tag_schema(shortlist), images=[img]
        )
        caption = answer.caption.strip()
        if not caption or denylist_hits(caption):
            caption = None
        return TagResult("tagged", list(dict.fromkeys(answer.tag_ids)), caption)
