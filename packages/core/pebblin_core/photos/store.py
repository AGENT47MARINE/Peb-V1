"""Photo files. Every stored photo is a re-encoded WebP with no metadata.

The `path` columns hold what `save_photo` returns. A photo's key, as used in its URL, is
the file name without the suffix.
"""

import io
import uuid
from pathlib import Path

from PIL import Image, ImageOps

from pebblin_core.config import MAX_PHOTO_PIXELS, Settings

FORMATS = ("JPEG", "PNG", "WEBP")  # Pillow tries no other plugin

# `reencode` applies its own, lower cap. Pillow's check would only warn first: it cannot
# be silenced for one call in a thread-safe way, and it runs inside `Image.open`.
Image.MAX_IMAGE_PIXELS = None


class UnsupportedImage(ValueError):
    """The bytes are not a whole JPEG, PNG or WebP of at most `max_pixels`."""


def reencode(data: bytes, max_side: int = 768, max_pixels: int = MAX_PHOTO_PIXELS) -> bytes:
    """The picture as an upright WebP of at most `max_side`, with all metadata dropped."""
    try:
        with Image.open(io.BytesIO(data), formats=FORMATS) as source:
            if source.width * source.height > max_pixels:  # from the header: nothing decoded yet
                raise UnsupportedImage("too many pixels")
            img = ImageOps.exif_transpose(source)
            img = img.convert("RGBA" if img.has_transparency_data else "RGB")
    except UnsupportedImage:
        raise
    except (OSError, ValueError, SyntaxError) as exc:
        raise UnsupportedImage(type(exc).__name__) from exc
    img.thumbnail((max_side, max_side))
    img.info.clear()  # Pillow would copy EXIF, XMP and the colour profile from here
    out = io.BytesIO()
    img.save(out, "WEBP", quality=85)
    return out.getvalue()


def photo_path(settings: Settings, key: str) -> str:
    """Where the photo with this key is stored."""
    return str(settings.data_dir / "photos" / f"{key}.webp")


def photo_url(path: str) -> str:
    """The API route that serves the photo stored at `path`."""
    return f"/photos/{Path(path).stem}"


def save_photo(settings: Settings, data: bytes) -> str:
    """Write `reencode` output under a new key and return its path."""
    path = Path(photo_path(settings, uuid.uuid4().hex))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return str(path)


def delete_photo(path: str) -> None:
    Path(path).unlink(missing_ok=True)
