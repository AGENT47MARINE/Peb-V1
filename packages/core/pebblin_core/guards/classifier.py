"""A two-label Hugging Face text classifier on the CPU."""

from pathlib import Path

from pebblin_core.models import HF_REVISIONS, hub_cache


class BinaryClassifier:
    model_id: str

    def __init__(self, device: str = "cpu", data_dir: Path | None = None):
        """Loads the pinned snapshot from `<data_dir>/models/hub`, or with no `data_dir`
        from `HF_HOME`. Never downloads."""
        from transformers import AutoModelForSequenceClassification, AutoTokenizer

        pinned = {
            "cache_dir": hub_cache(data_dir),
            "revision": HF_REVISIONS[self.model_id],
            "local_files_only": True,
        }
        self._tokenizer = AutoTokenizer.from_pretrained(self.model_id, **pinned)
        self._model = AutoModelForSequenceClassification.from_pretrained(
            self.model_id, **pinned
        ).to(device)
        self._model.eval()
        self._device = device

    def score(self, text: str) -> float:
        """Probability of the positive (second) label."""
        import torch

        inputs = self._tokenizer(text, return_tensors="pt", truncation=True, max_length=512)
        with torch.no_grad():
            logits = self._model(**inputs.to(self._device)).logits
        return logits.softmax(dim=-1)[0, 1].item()
