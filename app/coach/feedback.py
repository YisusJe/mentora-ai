"""Validation of the feedback JSON returned by the Coach."""
from __future__ import annotations

import json
import re
from collections.abc import Iterable
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ValidationError

CATEGORY_ROOTS = ("grammar", "vocab", "literal-translation", "pron")
# Closed list: so recurring errors group into a few categories and the counter accumulates.
ALLOWED_CATEGORIES = (
    "grammar/verb-tense", "grammar/agreement", "grammar/articles", "grammar/prepositions",
    "grammar/word-order", "grammar/gerund-infinitive", "grammar/missing-word", "grammar/questions-negatives",
    "vocab/word-choice", "vocab/collocation", "vocab/phrasal-verb", "vocab/false-friend",
    "literal-translation/calque", "literal-translation/structure",
)


class FeedbackParseError(ValueError):
    """The Coach's response is not valid feedback JSON."""


def _clamp_score(value: object) -> int:
    if isinstance(value, bool):
        raise ValueError("score cannot be a boolean")
    try:
        return max(1, min(5, round(float(value))))
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"invalid score: {value!r}") from exc


Score = Annotated[int, BeforeValidator(_clamp_score)]


class Correction(BaseModel):
    yours: str
    correct: str
    natural: str
    why: str
    category: str


class PronunciationNote(BaseModel):
    word: str
    issue: str
    tip: str


class Misheard(BaseModel):
    """A word the Coach thinks was misheard or misspoken and the one likely meant; verified by phonemes."""
    heard: str
    meant: str


class VarietyNote(BaseModel):
    overused: str
    alternatives: list[str]


class Scores(BaseModel):
    grammar: Score
    naturalness: Score
    clarity: Score


# Story warnings: blames others, mentions a private name, or exaggerates what was done with AI.
WARNING_KINDS = ("blame", "private_name", "ai_overclaim")


def _none_as(empty: object) -> BeforeValidator:
    return BeforeValidator(lambda value: empty if value is None else value)


# A warning is optional: a null or missing field never invalidates the enclosing feedback, report, or result
# (otherwise the whole item would be lost); keep_warnings later discards warnings without a known kind or quote.
WarningText = Annotated[str, _none_as("")]


class StoryWarning(BaseModel):
    kind: WarningText = ""
    quote: WarningText = ""  # what they said
    suggestion: WarningText = ""  # how to say it


StoryWarnings = Annotated[list[StoryWarning], _none_as([])]


def keep_warnings(items: Iterable[StoryWarning]) -> list[StoryWarning]:
    """Warnings of known kinds with a quote, with the kind normalized (" Blame" -> "blame"); others are
    discarded."""
    kept = []
    for item in items:
        kind = item.kind.strip().lower()
        if kind in WARNING_KINDS and item.quote.strip():
            kept.append(item.model_copy(update={"kind": kind}))
    return kept


class Feedback(BaseModel):
    corrections: list[Correction] = []
    pronunciation: list[PronunciationNote] = []
    misheard: list[Misheard] = []
    variety: list[VarietyNote] = []
    warnings: StoryWarnings = []  # story mode only; [] in all other modes
    content: str = ""
    native_version: str = ""
    scores: Scores


def normalize_category(raw: str) -> str:
    """Normalizes the category and restricts it to the closed list; unlisted ones fall into `<root>/other`."""
    slug = re.sub(r"[^a-z0-9/\-]+", "-", raw.strip().lower()).strip("-/")
    root, _, rest = slug.partition("/")
    slug = f"{root}/{rest.strip('-/')}" if rest.strip("-/") else root
    if slug in ALLOWED_CATEGORIES:
        return slug
    return f"{root}/other" if root in CATEGORY_ROOTS else "other/other"


def _comparable(text: str) -> str:
    return " ".join(re.sub(r"[.,!?;:'\"\-]", "", text.lower()).split())


def extract_json_object(text: str) -> dict:
    """Returns the first JSON object in the text; tolerates code blocks and surrounding prose (even with braces)."""
    decoder = json.JSONDecoder()
    for idx, char in enumerate(text):
        if char != "{":
            continue
        try:
            candidate, _ = decoder.raw_decode(text, idx)
        except json.JSONDecodeError:
            continue
        if isinstance(candidate, dict):
            return candidate
    raise FeedbackParseError("The response does not contain a JSON object")


def parse_feedback(text: str, detected_pron_words: Iterable[str] = ()) -> Feedback:
    data = extract_json_object(text)
    try:
        feedback = Feedback.model_validate(data)
    except ValidationError as exc:
        raise FeedbackParseError(str(exc)) from exc
    detected = {word.lower() for word in detected_pron_words}
    return feedback.model_copy(update={
        "corrections": [
            c.model_copy(update={"category": normalize_category(c.category)})
            for c in feedback.corrections
            if _comparable(c.yours) != _comparable(c.correct)  # an identical "correction" teaches nothing
        ],
        # Claude does not hear the audio: only notes about words measured by voice/pronounce are kept.
        "pronunciation": [p for p in feedback.pronunciation if p.word.lower() in detected],
        "warnings": keep_warnings(feedback.warnings),
    })
