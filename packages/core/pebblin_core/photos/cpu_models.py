"""Image models that run on the CPU. torch is imported only when a model is first used."""

import io
from pathlib import Path
from threading import Lock

from PIL import Image

NSFW_MODEL = "Falconsai/nsfw_image_detection"
NSFW_THRESHOLD = 0.8


class NsfwClassifier:
    def __init__(self, cache_dir: Path | None = None) -> None:
        """`cache_dir` is where the model is cached; None leaves it to `HF_HOME`."""
        self._cache_dir = cache_dir
        self._model = None
        self._processor = None
        self._lock = Lock()

    def _load(self) -> None:
        with self._lock:
            if self._model is not None:
                return
            from transformers import AutoImageProcessor, AutoModelForImageClassification

            self._processor = AutoImageProcessor.from_pretrained(
                NSFW_MODEL, cache_dir=self._cache_dir
            )
            self._model = (
                AutoModelForImageClassification.from_pretrained(
                    NSFW_MODEL, cache_dir=self._cache_dir
                )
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
        return next(probabilities[i].item() for i, label in labels.items() if label == "nsfw")

    def is_nsfw(self, img: bytes) -> bool:
        return self.score(img) >= NSFW_THRESHOLD
