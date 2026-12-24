"""Types shared across the voice modules."""
from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class Word:
    text: str
    start: float
    end: float
    prob: float


@dataclass(frozen=True)
class TimedSpeech:
    """What the companion says: the wav and the viseme timeline (start, end, viseme) in seconds to animate her mouth."""
    wav: bytes
    visemes: list[tuple[float, float, str]]


@dataclass(frozen=True)
class Transcript:
    text: str
    words: list[Word]

    def to_dict(self) -> dict:
        return {"text": self.text, "words": [asdict(w) for w in self.words]}
