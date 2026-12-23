"""A two-label Hugging Face text classifier on the CPU."""

from pebblin_core.config import Settings


class BinaryClassifier:
    model_id: str

    def __init__(self, device: str = "cpu"):
        from transformers import AutoModelForSequenceClassification, AutoTokenizer

        cache = Settings().data_dir / "models" / "hub"
        self._tokenizer = AutoTokenizer.from_pretrained(self.model_id, cache_dir=cache)
        self._model = AutoModelForSequenceClassification.from_pretrained(
            self.model_id, cache_dir=cache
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
