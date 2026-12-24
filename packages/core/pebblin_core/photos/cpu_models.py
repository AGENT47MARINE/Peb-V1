"""Image models that run on the CPU. torch is imported only when a model is first used."""

import io
from pathlib import Path
from threading import Lock

from PIL import Image

from pebblin_core.models import HF_REVISIONS

NSFW_MODEL = "Falconsai/nsfw_image_detection"
NSFW_THRESHOLD = 0.8


class NsfwClassifier:
    def __init__(self, cache_dir: Path | None = None) -> None:
        """`cache_dir` is where the model is cached; None leaves it to `HF_HOME`. The pinned
        snapshot is loaded on first use and never downloaded."""
        self._cache_dir = cache_dir
        self._model = None
        self._processor = None
        self._lock = Lock()

    def warm(self) -> None:
        """Load the model now, as a process starts, rather than at the first score.
        Idempotent and thread-safe; blocking, so run it in a thread."""
        self._load()

    def _load(self) -> None:
        with self._lock:
            if self._model is not None:
                return
            from transformers import AutoImageProcessor, AutoModelForImageClassification

            pinned = {
                "cache_dir": self._cache_dir,
                "revision": HF_REVISIONS[NSFW_MODEL],
                "local_files_only": True,
            }
            self._processor = AutoImageProcessor.from_pretrained(NSFW_MODEL, **pinned)
            self._model = (
                AutoModelForImageClassification.from_pretrained(NSFW_MODEL, **pinned)
                .to("cpu")
                .eval()
            )

    def score(self, img: bytes) -> float:
        """The probability, from 0 to 1, that the image is not safe for work."""
        self._load()
        import torch

        with Image.open(io.BytesIO(img)) as picture:
            inputs = self._processor(images=picture.convert("RGB"), return_tensors="pt")
        with torch.no_grad():
            probabilities = self._model(**inputs).logits.softmax(-1)[0]
        # By id2label: this model's config.json stores the label2id numbers as strings.
        labels = self._model.config.id2label
        nsfw = next((i for i, label in labels.items() if label == "nsfw"), None)
        if nsfw is None:
            # A StopIteration here would escape asyncio.to_thread as a baffling error.
            raise RuntimeError(f"{NSFW_MODEL} has no 'nsfw' label: {sorted(labels.values())}")
        return probabilities[nsfw].item()

    def is_nsfw(self, img: bytes) -> bool:
        return not self.score(img) < NSFW_THRESHOLD  # NaN fails closed
