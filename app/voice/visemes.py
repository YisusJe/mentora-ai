"""Viseme timeline to animate the companion's mouth: derived from Kokoro phonemes (misaki notation) and when each word
starts and ends in the audio."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

VISEME_SILENCE = "sil"
Segment = tuple[float, float, str]

# Misaki notation: A = eɪ, I = aɪ, W = aʊ, Y = ɔɪ, O = oʊ, Q = əʊ. Any other consonant leaves the mouth half-open
# ("ih"); bilabials close it.
_VISEMES = {
    "aa": "ɑæaʌɐəɚɜIW",
    "ih": "ɪiᵻ",
    "ee": "ɛeA",
    "ou": "uʊw",
    "oh": "ɔoɒOQY",
    VISEME_SILENCE: "pbm",
}
PHONEME_VISEMES = {symbol: viseme for viseme, symbols in _VISEMES.items() for symbol in symbols}
# Primary stress, secondary stress, length, spaces, and punctuation: punctuation marks pauses (which the voice style lengthens)
# and the mouth closes during them.
_NOT_SYMBOLS = frozenset("ˈˌː ") | frozenset(",.!?;:—…\"“”()")


@dataclass(frozen=True)
class TimedWord:
    """A word spoken by Kokoro: its phonemes and when it sounds (None if Kokoro gave it no timestamp, e.g. punctuation)."""
    phonemes: str
    start: float | None
    end: float | None


def viseme_of(symbol: str) -> str:
    return PHONEME_VISEMES.get(symbol, "ih")


def viseme_timeline(words: Sequence[TimedWord], offset: float = 0.0) -> list[Segment]:
    """Segments (start, end, viseme) for the words, shifted by `offset` seconds. Each symbol gets an equal share of its
    word and consecutive identical ones are merged; between words there is no segment (the browser closes the mouth)."""
    segments: list[Segment] = []
    for word in words:
        symbols = [s for s in word.phonemes if s not in _NOT_SYMBOLS]
        if not symbols or word.start is None or word.end is None or word.end <= word.start:
            continue
        step = (word.end - word.start) / len(symbols)
        for i, symbol in enumerate(symbols):
            start = offset + word.start + i * step
            end = start + step
            viseme = viseme_of(symbol)
            if segments and segments[-1][2] == viseme and abs(segments[-1][1] - start) < 1e-9:
                segments[-1] = (segments[-1][0], end, viseme)
            else:
                segments.append((start, end, viseme))
    return [(round(start, 3), round(end, 3), viseme) for start, end, viseme in segments]
