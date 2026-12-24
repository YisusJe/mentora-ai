"""Fluency metrics from per-word timestamps (pure functions, no AI)."""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass

from app.voice.types import Word

LONG_PAUSE_S = 1.0
# Only unambiguous fillers: "like" or "you know" also have legitimate uses.
FILLERS = frozenset({"um", "umm", "uh", "uhh", "uhm", "er", "erm", "ah", "eh", "hmm", "mm", "este"})
# Variants with repeated letters ("ummm", "uhh", "mmm"); "am", "me", or "hum" do not match.
_FILLER_RE = re.compile(r"^(?:u+h+m*|u+m+|e+r+m*|a+h+|e+h+|h+m+|m{2,})$")


@dataclass(frozen=True)
class Pause:
    after_word: str
    start: float
    duration: float


@dataclass(frozen=True)
class Fluency:
    wpm: float
    speaking_time: float
    word_count: int
    long_pauses: list[Pause]
    fillers: dict[str, int]

    def to_dict(self) -> dict:
        return asdict(self)


def _token(text: str) -> str:
    return re.sub(r"[^a-z']", "", text.lower())


def is_filler(text: str) -> bool:
    """Whether the word is a filler, using the same normalization as compute_fluency."""
    token = _token(text)
    return bool(token) and (token in FILLERS or bool(_FILLER_RE.match(token)))


def compute_fluency(words: list[Word]) -> Fluency:
    if not words:
        return Fluency(0.0, 0.0, 0, [], {})
    speaking_time = max(words[-1].end - words[0].start, 0.0)
    fillers: dict[str, int] = {}
    content = 0
    for word in words:
        token = _token(word.text)
        if not token:
            continue
        if is_filler(word.text):
            fillers[token] = fillers.get(token, 0) + 1
        else:
            content += 1
    pauses = [
        Pause(prev.text.strip(), round(prev.end, 2), round(cur.start - prev.end, 2))
        for prev, cur in zip(words, words[1:])
        if cur.start - prev.end >= LONG_PAUSE_S
    ]
    wpm = round(content / (speaking_time / 60), 1) if speaking_time >= 1.0 else 0.0
    return Fluency(wpm, round(speaking_time, 2), content, pauses, fillers)
