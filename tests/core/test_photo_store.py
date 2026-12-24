import io
import subprocess
import sys
import warnings
from pathlib import Path

import pytest
from PIL import ExifTags, Image

from webp import webp_bomb, webp_decoders  # noqa: F401  (fixture)

from pebblin_core.photos.cpu_models import NsfwClassifier
from pebblin_core.photos.store import (
    ImageTooLarge,
    UnsupportedImage,
    delete_photo,
    photo_path,
    photo_url,
    reencode,
    save_photo,
)


def jpeg(size=(40, 20), color=(200, 30, 30), **save) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, "JPEG", **save)
    return out.getvalue()


@pytest.fixture
def gps_jpeg() -> bytes:
    """A 40x20 JPEG with a GPS position, a camera name, XMP and "turn me 90 degrees"."""
    exif = Image.Exif()
    exif[ExifTags.Base.Orientation] = 6
    exif[ExifTags.Base.Model] = "SecretPhone"
    gps = exif.get_ifd(ExifTags.IFD.GPSInfo)
    gps[ExifTags.GPS.GPSLatitudeRef] = "N"
    gps[ExifTags.GPS.GPSLatitude] = (12.0, 58.0, 17.0)
    return jpeg(exif=exif, xmp=b"<x:xmpmeta>SecretPhone</x:xmpmeta>")


def test_reencode_strips_gps(gps_jpeg):
    assert ExifTags.IFD.GPSInfo in Image.open(io.BytesIO(gps_jpeg)).getexif()

    out = reencode(gps_jpeg)

    img = Image.open(io.BytesIO(out))
    assert img.format == "WEBP"
    assert dict(img.getexif()) == {}
    assert not {"exif", "xmp", "icc_profile"} & set(img.info)
    assert b"SecretPhone" not in out
    assert img.size == (20, 40)  # the orientation was applied before it was dropped


@pytest.mark.parametrize(("size", "expected"), [((2000, 1000), (768, 384)), ((100, 50), (100, 50))])
def test_reencode_limits_the_longest_side_without_enlarging(size, expected):
    assert Image.open(io.BytesIO(reencode(jpeg(size)))).size == expected


def test_reencode_keeps_transparency():
    out = io.BytesIO()
    Image.new("RGBA", (10, 10), (0, 0, 0, 0)).save(out, "PNG")
    assert Image.open(io.BytesIO(reencode(out.getvalue()))).mode == "RGBA"


@pytest.mark.parametrize("data", [b"", b"not a photo", jpeg((400, 400))[:200]])
def test_reencode_rejects_what_is_not_a_whole_image(data):
    with pytest.raises(UnsupportedImage):
        reencode(data)


def encoded(format: str, size=(40, 20), mode="RGB", **save) -> bytes:
    out = io.BytesIO()
    Image.new(mode, size).save(out, format, **save)
    return out.getvalue()


@pytest.mark.parametrize("format", ["JPEG", "PNG", "WEBP"])
def test_reencode_accepts_the_three_photo_formats(format):
    assert Image.open(io.BytesIO(reencode(encoded(format)))).format == "WEBP"


def test_reencode_accepts_a_multi_picture_jpeg():
    """Many phones write these; Pillow reads them as MPO."""
    data = encoded("MPO", save_all=True, append_images=[Image.new("RGB", (40, 20))])
    assert Image.open(io.BytesIO(data)).format == "MPO"
    reencode(data)


@pytest.mark.parametrize("format", ["GIF", "TIFF", "BMP", "PPM", "ICO"])
def test_reencode_refuses_other_formats(format):
    with pytest.raises(UnsupportedImage):
        reencode(encoded(format))


@pytest.mark.parametrize("size", [(8000, 5001), (6400, 6400), (10_000, 10_000), (15_000, 15_000)])
def test_reencode_refuses_too_many_pixels_without_decoding(monkeypatch, size):
    data = encoded("PNG", size, mode="1")

    def decode(self):
        raise AssertionError("decoded")

    monkeypatch.setattr("PIL.ImageFile.ImageFile.load", decode)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        with pytest.raises(ImageTooLarge):
            reencode(data)
    assert caught == []


def test_a_large_photo_under_the_cap_is_accepted_without_a_warning():
    """In a new process: pytest undoes warning filters that are installed at import."""
    script = """
import io, warnings
warnings.simplefilter("always")
from PIL import Image
from pebblin_core.photos.store import reencode

out = io.BytesIO()
Image.new("1", (6000, 5000)).save(out, "PNG")
reencode(out.getvalue())
"""
    run = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)
    assert (run.returncode, run.stderr) == (0, "")


@pytest.mark.parametrize("side", [6400, 16_000])
def test_an_oversized_webp_canvas_is_never_allocated(webp_decoders, side):
    with pytest.raises(ImageTooLarge):
        reencode(webp_bomb(side))
    assert webp_decoders == []

    reencode(encoded("WEBP"))
    assert webp_decoders  # the spy is on the path Pillow takes


def test_reencode_pixel_cap_is_inclusive():
    data = encoded("PNG", (40, 20))
    reencode(data, max_pixels=800)
    with pytest.raises(UnsupportedImage):
        reencode(data, max_pixels=799)


def test_photo_caps(settings):
    assert settings.max_photo_bytes == 10 * 1024 * 1024
    assert settings.max_photo_pixels == 40_000_000


def test_save_photo_writes_under_data_dir(settings, tmp_path):
    settings = settings.model_copy(update={"data_dir": tmp_path})
    data = reencode(jpeg())

    path = Path(save_photo(settings, data))

    assert path.parent == tmp_path / "photos"
    assert path.suffix == ".webp"
    assert path.read_bytes() == data
    assert str(path) == photo_path(settings, path.stem)
    assert photo_url(str(path)) == f"/photos/{path.stem}"
    assert save_photo(settings, data) != str(path)

    delete_photo(str(path))
    assert not path.exists()
    delete_photo(str(path))  # already gone


def test_photos_dir_not_synced(settings):
    assert "onedrive" not in str(settings.data_dir).lower()


@pytest.mark.parametrize(
    ("score", "flagged"), [(0.79, False), (0.8, True), (0.99, True), (float("nan"), True)]
)
def test_nsfw_threshold(monkeypatch, score, flagged):
    classifier = NsfwClassifier()
    monkeypatch.setattr(classifier, "score", lambda img: score)
    assert classifier.is_nsfw(b"") is flagged


@pytest.mark.models
def test_nsfw_model_passes_a_plain_picture():
    classifier = NsfwClassifier()
    score = classifier.score(reencode(jpeg((384, 384), (40, 120, 200))))
    assert 0 <= score < 0.5
    assert not classifier.is_nsfw(reencode(jpeg()))
    assert str(classifier._model.device) == "cpu"
