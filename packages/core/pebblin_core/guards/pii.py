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


_I_AM = r"(?:i'm|i am|im)"
# These bind a name anywhere in the next 4 words.
_WINDOW_PHRASES = re.compile(
    rf"\b(?:i work (?:at|for)|i study at|{_I_AM} (?:currently )?(?:working (?:at|for)|studying at)"
    r"|my name is|my name's|my (?:office|company|college)(?=\s*(?:is\b|'s\b|[:,])))",
    re.IGNORECASE,
)
# These are too common in other talk, so they bind only the word that comes right after.
_ADJACENT_PHRASES = re.compile(
    rf"\b(?:{_I_AM}(?: (?:currently|now))?(?: (?:at|from|with)(?: the)?)?|call me"
    r"""|my (?:office|company|college))[\s,:"'-]*$""",
    re.IGNORECASE,
)
# Dots that do not end a sentence: titles, "St." and initials.
_ABBREVIATION = re.compile(r"\b(?:(?i:st|dr|mr|mrs|ms|prof|mt|sr|jr|smt|shri)|[A-HJ-Z])\.")


def _is_self_ref(text: str, start: int) -> bool:
    """True when the words before the span say that it is about the writer."""
    before = text[:start].replace("’", "'")  # phones type a curly apostrophe
    before = _ABBREVIATION.sub(lambda m: m[0][:-1], before)
    if _ADJACENT_PHRASES.search(before):
        return True
    for phrase in _WINDOW_PHRASES.finditer(before):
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
# Six digits are usually money or a count, so an address also needs a cue (a numbered
# house or a street word) and a locality just before the PIN.
_HOUSE = (
    r"(?:(?i:\b(?:flat|house|plot|door))\s*(?:(?i:no)\.?\s*)?#?|\b(?i:no)\.|#)"
    r"\s*\d{1,5}[A-Za-z]?(?:[/-]\d+)?"
)
_STREET = (
    r"(?:\b[A-Z0-9][\w'.]*\s){0,3}"
    r"\b(?i:road|rd|street|\w*nagar|layout|colony|sector|block|marg|lane|cross|main)\b"
    r"(?:\s\d{1,3}(?!\d))?"
)
_CUE = rf"(?:(?<![\w/])\d{{1,5}}[A-Za-z]?(?:[/-]\d+)?\s*,\s*)?(?:{_HOUSE}|{_STREET})"
_GAP = r"(?:[^.!?\n]|\.(?=,)){0,80}?"
_PLACE = r"(?:[A-Z][A-Za-z]+\s){0,2}[A-Z][A-Za-z]+"
_LOCALITY_AND_PIN = (
    # "..., Bengaluru 560001" or "..., bengaluru - 560001"
    rf"(?:{_GAP},\s*(?:{_PLACE}\s*[-,]?|[A-Za-z]+\s*-)"
    # "Road, bengaluru 560001": lower case only when a comma follows the cue at once
    rf"|\.?(?=\s*,){_GAP},\s*(?:[A-Za-z]+\s){{0,2}}[A-Za-z]+\s*[-,]?"
    # "Cross Indiranagar Bengaluru 560038"
    rf"|(?:\s[A-Z][a-z]+){{1,3}}\s*[-,]?)\s*{_PIN}"
)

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
    ("phone", re.compile(r"(?<!\d)(?:\+?91[\s-]?|0)?[6-9]\d{4}[\s-]?\d{5}(?!\d)")),
    ("phone", re.compile(r"\+[1-9](?:[\s-]?\d){7,14}(?!\d)")),
    ("address", re.compile(_CUE + _LOCALITY_AND_PIN)),
    ("address", re.compile(rf"\b(?i:pin\s?code|pin)\s*(?:is\s+)?[-,:]?\s*{_PIN}")),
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
