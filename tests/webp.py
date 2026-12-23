"""A WebP that claims a huge canvas, and a spy on what would allocate it."""

import io

import pytest
from PIL import Image, _webp


def webp_bomb(side: int) -> bytes:
    """A tiny animated WebP whose header claims a `side` x `side` canvas."""
    out = io.BytesIO()
    first, second = (Image.new("RGB", (16, 16), c) for c in ((255, 0, 0), (0, 255, 0)))
    first.save(out, "WEBP", save_all=True, append_images=[second])
    data = bytearray(out.getvalue())
    assert data[12:16] == b"VP8X"
    data[24:27] = data[27:30] = (side - 1).to_bytes(3, "little")
    return bytes(data)


@pytest.fixture
def webp_decoders(monkeypatch) -> list:
    """Records each WebP decoder Pillow builds. Building one allocates the whole canvas."""
    built = []
    real = _webp.WebPAnimDecoder

    def spy(data):
        built.append(len(data))
        return real(data)

    monkeypatch.setattr(_webp, "WebPAnimDecoder", spy)
    return built
