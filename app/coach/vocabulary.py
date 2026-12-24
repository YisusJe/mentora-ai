"""Profile keywords: proper names and technical terms the student says when talking about their work."""
from __future__ import annotations

from collections.abc import Iterable

from pydantic import BaseModel, ValidationError

from app.coach.feedback import FeedbackParseError, extract_json_object

PROFILE_VOCABULARY_MAX = 30  # keywords saved in the profile
VOCABULARY_TERM_MAX = 60  # characters per keyword


def normalize_terms(terms: Iterable[str]) -> tuple[str, ...]:
    """Cleans the list: collapsed whitespace, no blanks or overly long items, no duplicates (case-insensitive, first
    spelling wins), capped at PROFILE_VOCABULARY_MAX."""
    seen: set[str] = set()
    kept: list[str] = []
    for raw in terms:
        term = " ".join(raw.split())
        if not term or len(term) > VOCABULARY_TERM_MAX or term.casefold() in seen:
            continue
        seen.add(term.casefold())
        kept.append(term)
    return tuple(kept[:PROFILE_VOCABULARY_MAX])


MAX_SUGGESTED_TERMS = 20  # terms Claude proposes at once
VOCABULARY_TIMEOUT_S = 60.0
VOCABULARY_REQUEST = "Extract the vocabulary now. Return ONLY the JSON object."
FIX_VOCABULARY_MESSAGE = (
    "Your previous reply was not valid JSON with the requested shape. "
    'Return ONLY the corrected JSON object: {"vocabulary": ["..."]}'
)


class VocabularyParseError(ValueError):
    """Claude's response is not a JSON object with a `vocabulary` list."""


class _Suggestion(BaseModel):
    vocabulary: list[str]


def parse_vocabulary(text: str) -> tuple[str, ...]:
    try:
        suggestion = _Suggestion.model_validate(extract_json_object(text))
    except (FeedbackParseError, ValidationError) as exc:
        raise VocabularyParseError(str(exc)) from exc
    return normalize_terms(suggestion.vocabulary)[:MAX_SUGGESTED_TERMS]
