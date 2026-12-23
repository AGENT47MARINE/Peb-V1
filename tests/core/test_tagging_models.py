"""The tagger against the real models. Run with `-m models`, `HF_HOME` set and Ollama up."""

import io

import httpx
import pytest
from PIL import Image, ImageDraw

from pebblin_core.llm.gateway import OllamaGateway
from pebblin_core.photos.tagging import PhotoTagger, SiglipShortlister
from pebblin_core.taxonomy import load_taxonomy

pytestmark = pytest.mark.models


def chessboard() -> bytes:
    img = Image.new("RGB", (384, 384), "white")
    draw = ImageDraw.Draw(img)
    for row in range(8):
        for col in range(8):
            if (row + col) % 2:
                draw.rectangle([col * 48, row * 48, col * 48 + 47, row * 48 + 47], fill="black")
    out = io.BytesIO()
    img.save(out, "WEBP")
    return out.getvalue()


class Fixed:
    """Stands in for NSFW and SigLIP, so this needs only Ollama."""

    def is_nsfw(self, img: bytes) -> bool:
        return False

    def is_person(self, img: bytes) -> bool:
        return False

    def shortlist(self, img: bytes, k: int = 25) -> list[str]:
        return ["cycling", "chessboard", "beach", "dog", "coffee"]


async def test_vlm_picks_from_the_shortlist(settings):
    async with httpx.AsyncClient() as http:
        tagger = PhotoTagger(Fixed(), Fixed(), OllamaGateway(settings, http))
        result = await tagger.tag(chessboard())

    assert result.status == "tagged"
    assert "chessboard" in result.tag_ids
    assert set(result.tag_ids) <= set(Fixed().shortlist(b""))


def test_siglip_shortlists_and_passes_a_picture_without_people(tmp_path, settings):
    cache = settings.data_dir / "models" / "hub"
    if list(cache.glob("models--google--siglip2*/blobs/*.incomplete")):
        pytest.skip("SigLIP 2 is still downloading")
    shortlister = SiglipShortlister(device="cpu", data_dir=settings.data_dir)

    ids = shortlister.shortlist(chessboard())

    assert len(ids) == 25 and set(ids) <= load_taxonomy().keys()
    assert {"chessboard", "chess"} & set(ids)
    assert not shortlister.is_person(chessboard())
