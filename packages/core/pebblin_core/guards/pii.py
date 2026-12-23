"""Find contact details, names and organisations in free text."""

import re
from dataclasses import dataclass
from typing import Literal

from pebblin_core.config import Settings

PiiKind = Literal["phone", "email", "handle", "url", "address", "person", "org"]
CONTACT_KINDS = frozenset({"phone", "email", "handle", "url", "address"})
GLINER_MODEL = "knowledgator/gliner-pii-base-v1.0"


@dataclass(frozen=True)
class PiiSpan:
    text: str
    kind: PiiKind
    start: int
    end: int
    self_ref: bool


_SELF_PHRASES = re.compile(
    r"\b(?:i work at|i'm at|my office|my company|my name is|i'm|call me|my college|i study at)\b",
    re.IGNORECASE,
)


def _is_self_ref(text: str, start: int) -> bool:
    """True when the span begins within the 4 words after a self-describing phrase."""
    before = text[:start].replace("’", "'")  # phones type a curly apostrophe
    for phrase in _SELF_PHRASES.finditer(before):
        between = before[phrase.end() :]
        if not re.search(r"[.!?\n]", between) and len(between.split()) < 4:
            return True
    return False


def _span(text: str, kind: PiiKind, start: int, end: int) -> PiiSpan:
    return PiiSpan(text[start:end], kind, start, end, _is_self_ref(text, start))


def _dedupe(spans: list[PiiSpan]) -> list[PiiSpan]:
    """Drop repeats, and spans inside a contact span so a longer name never hides a contact."""
    kept: list[PiiSpan] = []
    for s in sorted(spans, key=lambda s: (s.start - s.end, s.kind not in CONTACT_KINDS)):
        if s not in kept and not any(
            k.kind in CONTACT_KINDS and k.start <= s.start and s.end <= k.end for k in kept
        ):
            kept.append(s)
    return sorted(kept, key=lambda s: s.start)


# An Indian PIN code: six digits, optionally spaced "560 038".
_PIN = r"(?<!\d)[1-9]\d{2}\s?\d{3}(?!\d)"
_STREET = r"(?:road|rd|street|nagar|layout|colony|sector|block|marg|lane|cross|main)"

_PATTERNS: list[tuple[PiiKind, re.Pattern]] = [
    ("email", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")),
    ("handle", re.compile(r"(?<![\w.@])@\w(?:[\w.]*\w)")),
    ("url", re.compile(r"(?i:https?://|www\.)\S*[\w/]")),
    (
        "url",  # a bare domain; the lower-case ending keeps "chai.Indeed" out
        re.compile(
            r"(?<![\w.@-])(?:[A-Za-z0-9-]+\.)+(?:com|in|me|io|co|org|net|app|ly|gg)\b"
            r"(?:/\S*[\w/])?"
        ),
    ),
    ("phone", re.compile(r"(?<!\d)(?:\+91[\s-]?|0)?[6-9]\d{4}[\s-]?\d{5}(?!\d)")),
    ("phone", re.compile(r"\+[1-9](?:[\s-]?\d){7,14}(?!\d)")),
    # House number, at least one comma, then the PIN.
    (
        "address",
        re.compile(
            r"(?i:(?:flat|house|plot|door|no\.?)\s*|#)?(?<!\d)\d{1,5}[A-Za-z]?(?:[/-]\d+)?"
            r"(?=[^.!?\n]{0,100}?,)[,\s][^.!?\n]{0,100}?" + _PIN
        ),
    ),
    # A street word, then the PIN.
    (
        "address",
        re.compile(
            rf"(?:\b[A-Z][\w']*\s){{0,3}}\b(?i:{_STREET})\b[^.!?\n]{{0,60}}?{_PIN}"
        ),
    ),
    # "Pune - 411001", "PIN: 560038".
    ("address", re.compile(rf"\b(?:[A-Z][a-z]+|(?i:pin\s?code|pin))\s*[-,:]\s*{_PIN}")),
]


class RegexPiiDetector:
    def find(self, text: str) -> list[PiiSpan]:
        return _dedupe(
            [
                _span(text, kind, m.start(), m.end())
                for kind, pattern in _PATTERNS
                for m in pattern.finditer(text)
            ]
        )


_PRESIDIO_KINDS: dict[str, PiiKind] = {
    "PERSON": "person",
    "ORGANIZATION": "org",
    "PHONE_NUMBER": "phone",
}
_GLINER_KINDS: dict[str, PiiKind] = {
    "person": "person",
    "organization": "org",
    "street address": "address",
}


def _load_analyzer():
    from presidio_analyzer import AnalyzerEngine
    from presidio_analyzer.nlp_engine import NlpEngineProvider

    engine = NlpEngineProvider(
        nlp_configuration={
            "nlp_engine_name": "spacy",
            "models": [{"lang_code": "en", "model_name": "en_core_web_sm"}],
            "ner_model_configuration": {
                # Presidio ignores spaCy's ORG unless it is mapped here.
                "model_to_presidio_entity_mapping": {"PERSON": "PERSON", "ORG": "ORGANIZATION"},
                "labels_to_ignore": [
                    "CARDINAL", "DATE", "EVENT", "FAC", "GPE", "LANGUAGE", "LAW", "LOC", "MONEY",
                    "NORP", "ORDINAL", "PERCENT", "PRODUCT", "QUANTITY", "TIME", "WORK_OF_ART",
                ],
            },
        }
    ).create_engine()
    return AnalyzerEngine(nlp_engine=engine, supported_languages=["en"])


def _load_gliner(device: str):
    from gliner import GLiNER
    from huggingface_hub import snapshot_download

    # Given the model id, GLiNER fetches the whole repo, with 1.2 GB of unused ONNX weights.
    path = snapshot_download(
        GLINER_MODEL,
        cache_dir=Settings().data_dir / "models" / "hub",
        allow_patterns=["*.json", "pytorch_model.bin", "spm.model"],
    )
    return GLiNER.from_pretrained(path, map_location=device)


class MlPiiDetector:
    """Presidio plus GLiNER. `analyzer` and `gliner` replace the loaded models in tests."""

    def __init__(self, device: str = "cpu", *, analyzer=None, gliner=None):
        self._analyzer = analyzer or _load_analyzer()
        self._gliner = gliner or _load_gliner(device)

    def find(self, text: str) -> list[PiiSpan]:
        # Email and URL recognisers are left out: regex covers them, and Presidio's
        # email check downloads a domain list from the internet.
        results = self._analyzer.analyze(text=text, language="en", entities=list(_PRESIDIO_KINDS))
        spans = [_span(text, _PRESIDIO_KINDS[r.entity_type], r.start, r.end) for r in results]
        spans += [
            _span(text, _GLINER_KINDS[e["label"]], e["start"], e["end"])
            for e in self._gliner.predict_entities(text, list(_GLINER_KINDS))
        ]
        return _dedupe(spans)


class CompositePiiDetector:
    def __init__(self, *detectors):
        self._detectors = detectors

    def find(self, text: str) -> list[PiiSpan]:
        return _dedupe([s for d in self._detectors for s in d.find(text)])
