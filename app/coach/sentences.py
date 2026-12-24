"""Pronunciation practice sentences: Claude writes sentences with the word the student is training."""
from __future__ import annotations

from pydantic import BaseModel, ValidationError

from app.coach.feedback import FeedbackParseError, extract_json_object
from app.voice.phones import word_key

SENTENCES_PER_REQUEST = 5  # 4 from their domain and 1 everyday sentence
SENTENCE_MAX_WORDS = 18  # prompt asks for 6 to 14; with margin, because Claude often goes over (E2E: 15)
SENTENCES_TIMEOUT_S = 30.0
SENTENCE_REFILL_BELOW = 2  # with fewer unused sentences in a word's cache, more are requested in the background
SENTENCES_REQUEST = "Write the sentences now. Return ONLY the JSON object."
FIX_SENTENCES_MESSAGE = (
    "Your previous reply was not valid JSON with the requested shape. "
    'Return ONLY the corrected JSON object: {"sentences": ["..."]}'
)


class SentencesParseError(ValueError):
    """Claude's response is not a JSON object with a `sentences` list."""


class _Sentences(BaseModel):
    sentences: list[str]


def parse_sentences(text: str, word: str) -> tuple[str, ...]:
    """Sentences usable to practice `word`: contain it as a whole word (via `word_key`, matching how it is searched
    in the attempt transcript), have at most SENTENCE_MAX_WORDS words, and do not repeat (case- and space-insensitive).
    At most SENTENCES_PER_REQUEST; may be empty."""
    try:
        reply = _Sentences.model_validate(extract_json_object(text))
    except (FeedbackParseError, ValidationError) as exc:
        raise SentencesParseError(str(exc)) from exc
    key = word_key(word)
    seen: set[str] = set()
    kept: list[str] = []
    for raw in reply.sentences:
        tokens = raw.split()
        sentence = " ".join(tokens)
        if len(tokens) > SENTENCE_MAX_WORDS or sentence.casefold() in seen or key not in map(word_key, tokens):
            continue
        seen.add(sentence.casefold())
        kept.append(sentence)
    return tuple(kept[:SENTENCES_PER_REQUEST])
