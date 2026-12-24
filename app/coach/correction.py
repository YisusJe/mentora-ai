"""Last-turn transcript correction: what the user changed compared to what Whisper heard."""
from __future__ import annotations

import difflib
from collections.abc import Sequence
from dataclasses import dataclass

from app.voice.phones import word_key
from app.voice.types import Word

MAX_CORRECTION_CHARS = 8000


@dataclass(frozen=True)
class TranscriptChange:
    heard: str  # Whisper words that change, joined with spaces ("" if the user added)
    meant: str  # replacement words ("" if the user removed)
    heard_indices: tuple[int, ...]  # in the Whisper words
    meant_indices: tuple[int, ...]  # in the corrected words
    start: float | None  # time window of the change; None if there are no Whisper words
    end: float | None


def _split_window(tokens: Sequence[str], start: float, end: float) -> list[Word]:
    """Splits the window evenly across the new words (confirmed by the user: prob 1)."""
    step = (end - start) / len(tokens)
    return [Word(token, start + k * step, start + (k + 1) * step, 1.0) for k, token in enumerate(tokens)]


def _attach_punctuation(tokens: Sequence[str]) -> list[str]:
    """Tokens with detached punctuation ("red .", "? hello") attached to the preceding word, or the following one if
    it comes first: a token without `word_key` is not a word and does not enter the comparison. If there are no words,
    tokens stay as-is. Matches `attachPunctuation` in web/session/diff.js."""
    if not any(word_key(token) for token in tokens):
        return list(tokens)
    joined: list[str] = []
    leading = ""
    for token in tokens:
        if word_key(token):
            joined.append(leading + token)
            leading = ""
        elif joined:
            joined[-1] += token
        else:
            leading += token
    return joined


def corrected_words(words: Sequence[Word], text: str) -> tuple[list[Word], list[TranscriptChange]]:
    """Words of the corrected text with timestamps, and the changes relative to Whisper's words.

    Compared by `word_key` (casing and punctuation do not count as changes, but are preserved): detached punctuation in
    the text is attached to its neighbor and Whisper words without `word_key` ("—") do not enter the comparison. An
    unchanged word keeps Whisper's timing and confidence; new words take the window of the heard ones (or the gap
    before the next word). `heard_indices` are positions in `words` and `meant_indices` in the returned words."""
    tokens = _attach_punctuation(text.split())
    kept = [i for i, word in enumerate(words) if word_key(word.text)] or list(range(len(words)))
    matcher = difflib.SequenceMatcher(None, [word_key(words[i].text) for i in kept], [word_key(t) for t in tokens],
                                      autojunk=False)
    result: list[Word] = []
    changes: list[TranscriptChange] = []
    for tag, h1, h2, m1, m2 in matcher.get_opcodes():
        if tag == "equal":
            result += [Word(tokens[m1 + k], words[i].start, words[i].end, words[i].prob)
                       for k, i in enumerate(kept[h1:h2])]
            continue
        heard_indices = kept[h1:h2]
        heard = [words[i] for i in heard_indices]
        new_tokens = tokens[m1:m2]
        if heard:
            start, end = heard[0].start, heard[-1].end
        else:  # insertion: the gap right before the next counted word (or after the last one)
            at = kept[h1] if h1 < len(kept) else len(words)
            start = words[at - 1].end if at > 0 else 0.0
            end = max(words[at].start if at < len(words) else start, start)
        if new_tokens:
            if len(heard) == len(new_tokens):
                result += [Word(token, w.start, w.end, 1.0) for token, w in zip(new_tokens, heard)]
            else:
                result += _split_window(new_tokens, start, end)
        changes.append(TranscriptChange(
            " ".join(w.text for w in heard), " ".join(new_tokens), tuple(heard_indices),
            tuple(range(len(result) - len(new_tokens), len(result))),
            start if words else None, end if words else None))
    return result, changes
