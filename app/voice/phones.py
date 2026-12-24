"""Phoneme symbols, edit distance, and expected phonemes (espeak-ng).

Pure module: only `EspeakPhonemizer` imports `phonemizer`, and does so on construction.
"""
import logging
import os
import re
import threading
from collections.abc import Callable, Sequence
from functools import lru_cache
from itertools import combinations
from typing import Protocol

log = logging.getLogger(__name__)

Op =tuple[str | None, str | None]  # (expected, produced); None = deletion or insertion

VOWEL_CONSONANT_COST = 1.5
MAX_MIXED_POSITIONS = 3  # distinct positions between espeak and Kokoro still combined (2^3 - 2 = 6 mixes)
NOT_FINAL = frozenset({"ɹ"})
ESPEAK_LIBRARY = r"C:\Program Files\eSpeak NG\libespeak-ng.dll"

# Compound symbols split into multiple phones.
SPLIT: dict[str, tuple[str, ...]] = {
    "ɛɹ": ("ɛ", "ɹ"), "ɪɹ": ("ɪ", "ɹ"), "ʊɹ": ("ʊ", "ɹ"),
    "ɔːɹ": ("ɔː", "ɹ"), "ɑːɹ": ("ɑː", "ɹ"), "oːɹ": ("oː", "ɹ"),
    "aɪə": ("aɪ", "ə"), "aɪɚ": ("aɪ", "ɚ"),
    "n̩": ("ə", "n"), "l̩": ("ə", "l"), "əl": ("ə", "l"),
    "iə": ("iː", "ə"),
}

# espeak / wav2vec2 variants unified into canonical symbols.
RENAME: dict[str, str] = {
    "ᵻ": "ɪ", "ɨ": "ɪ", "ʔ": "t", "r": "ɹ", "g": "ɡ", "eː": "eɪ", "oː": "oʊ",
    "ɜ": "ɜː", "i": "iː", "u": "uː", "ʉ": "uː", "oɪ": "ɔɪ", "ɑ": "ɑː",
    "ɔ": "ɔː", "ɒ": "ɔː", "ɐ": "ə", "ɫ": "l",
}

# Diphthong followed by its own repeated offglide.
OFFGLIDES: dict[tuple[str, str], str] = {
    ("aɪ", "ɪ"): "aɪ", ("eɪ", "ɪ"): "eɪ", ("ɔɪ", "ɪ"): "ɔɪ",
    ("oʊ", "ʊ"): "oʊ", ("aʊ", "ʊ"): "aʊ",
}
SUPPORT_VOWELS = frozenset({"ə", "ɑː", "ʌ"})

DIPHTHONGS = frozenset({"eɪ", "aɪ", "oʊ", "aʊ", "ɔɪ"})
VOWELS: frozenset[str] = frozenset({
    "ɪ", "iː", "ə", "ɚ", "ɛ", "æ", "ʌ", "ɑː", "ɔː", "ʊ", "uː", "ɜː",
    "e", "a", "o",
}) | DIPHTHONGS
CONSONANTS = frozenset({
    "p", "b", "t", "d", "k", "ɡ", "f", "v", "θ", "ð", "s", "z", "ʃ", "ʒ", "h",
    "m", "n", "ŋ", "l", "ɹ", "j", "w", "ɾ", "tʃ", "dʒ", "β", "ɣ", "x",
})
_INVENTORY = VOWELS | CONSONANTS | {"ː"}
_MAX_SYMBOL = max(len(s) for s in _INVENTORY)

FREE_PAIRS: frozenset[frozenset[str]] = frozenset(
    frozenset(p.split("/")) for p in (
        "ɾ/t ɾ/d t/d s/z k/ɡ n/ŋ d/ð b/β ɡ/ɣ ə/ʌ ə/ɚ ɚ/ɜː ə/ɜː ʌ/ɜː ʌ/ɚ ɑː/ɔː "
        "o/oʊ o/ɔː e/ɛ e/eɪ a/æ a/ʌ æ/ʌ a/ɑː ɪ/ə ʊ/ə ʃ/ʒ"
    ).split()
)

WEAK_FORMS: dict[str, tuple[str, ...]] = {
    "a": ("ə",), "an": ("ə n",), "the": ("ð iː", "ð ɪ"), "to": ("t ə", "t ʊ"),
    "and": ("ə n d", "ə n", "æ n"), "of": ("ə v", "ə"), "for": ("f ɚ",),
    "or": ("ɚ",), "our": ("ɑː ɹ",), "you": ("j ə",), "your": ("j ɚ",),
    "that": ("ð ə t",), "them": ("ð ə m",), "can": ("k ə n",), "have": ("h ə v",),
    "has": ("h ə z",), "was": ("w ə z",), "were": ("w ɚ",), "are": ("ɚ",),
    "at": ("ə t",), "from": ("f ɹ ə m",), "as": ("ə z",), "than": ("ð ə n",),
    "there": ("ð ɚ",), "some": ("s ə m",), "but": ("b ə t",), "do": ("d ə",),
    "does": ("d ə z",), "with": ("w ɪ θ",), "i": ("ə",), "my": ("m ə",),
    "be": ("b ɪ",), "he": ("h ɪ",), "she": ("ʃ ɪ",), "we": ("w ɪ",), "me": ("m ɪ",),
    "is": ("ɪ z", "z"), "it": ("ɪ t", "ɪ"), "on": ("ɔː n", "ɑː n"),
    "because": ("b ɪ k ʌ z", "k ʌ z"), "into": ("ɪ n t ə",), "then": ("ð ə n",),
    "when": ("w ə n",), "so": ("s ə",), "yeah": ("j æ", "j ɛ"),
    "okay": ("oʊ k eɪ", "k eɪ"),
    "his": ("ɪ z",), "him": ("ɪ m",), "her": ("ɚ", "h ɚ"), "had": ("ə d", "h ə d"), "will": ("w ə l", "l"),
}

_MISAKI = {
    "eɪ": "A", "aɪ": "I", "oʊ": "O", "aʊ": "W", "ɔɪ": "Y", "iː": "i", "uː": "u",
    "ɑː": "ɑ", "ɔː": "ɔ", "ɜː": "ɜ", "ɚ": "əɹ", "ɾ": "T", "tʃ": "ʧ", "dʒ": "ʤ",
}
# From misaki to IPA (non-IPA letters); the rest are unified via RENAME.
_FROM_MISAKI = {
    "A": "eɪ", "I": "aɪ", "O": "oʊ", "Q": "oʊ", "W": "aʊ", "Y": "ɔɪ", "T": "ɾ", "ʧ": "tʃ", "ʤ": "dʒ", "ᵊ": "ə",
}
_MISAKI_SYMBOLS = _INVENTORY | set(RENAME)
_MAX_MISAKI_SYMBOL = max(len(s) for s in _MISAKI_SYMBOLS)


def is_vowel(phone: str) -> bool:
    return phone in VOWELS


def normalize_phones(tokens: Sequence[str]) -> list[str]:
    """Unify espeak and model symbols into a single inventory."""
    out: list[str] = []
    for token in tokens:
        for part in SPLIT.get(token, (token,)):
            part = RENAME.get(part, part)
            if out and OFFGLIDES.get((out[-1], part)) == out[-1]:
                continue  # repeated offglide
            out.append(part)
    # Support vowel between a vowel and ɹ.
    result: list[str] = []
    for i, p in enumerate(out):
        if (p in SUPPORT_VOWELS and result and is_vowel(result[-1])
                and i + 1 < len(out) and out[i + 1] == "ɹ"):
            continue
        result.append(p)
    return result


def phone_cost(a: str, b: str) -> float:
    if a == b or frozenset((a, b)) in FREE_PAIRS:
        return 0.0
    if is_vowel(a) != is_vowel(b):
        return VOWEL_CONSONANT_COST
    return 1.0


def align_phones(expected: Sequence[str], produced: Sequence[str]) -> tuple[float, list[Op]]:
    """Weighted edit distance and alignment (expected, produced)."""
    n, m = len(expected), len(produced)
    d = [[0.0] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        d[i][0] = float(i)
    for j in range(1, m + 1):
        d[0][j] = float(j)
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            d[i][j] = min(
                d[i - 1][j - 1] + phone_cost(expected[i - 1], produced[j - 1]),
                d[i - 1][j] + 1,
                d[i][j - 1] + 1,
            )
    ops: list[Op] = []
    i, j = n, m
    while i > 0 or j > 0:
        if i > 0 and j > 0 and d[i][j] == d[i - 1][j - 1] + phone_cost(expected[i - 1], produced[j - 1]):
            ops.append((expected[i - 1], produced[j - 1]))
            i, j = i - 1, j - 1
        elif i > 0 and d[i][j] == d[i - 1][j] + 1:
            ops.append((expected[i - 1], None))
            i -= 1
        else:
            ops.append((None, produced[j - 1]))
            j -= 1
    ops.reverse()
    return d[n][m], ops


def similarity(expected: Sequence[str], produced: Sequence[str]) -> float:
    if not expected or not produced:
        return 0.0
    dist, _ = align_phones(expected, produced)
    return 1 - dist / max(len(expected), len(produced))


def ipa(phones: Sequence[str]) -> str:
    return "/" + "".join(phones) + "/"


def split_ipa(text: str) -> list[str]:
    """Inverse of `ipa()`: longest match over the normalized inventory."""
    text = text.strip("/")
    out: list[str] = []
    i = 0
    while i < len(text):
        for size in range(min(_MAX_SYMBOL, len(text) - i), 0, -1):
            if text[i:i + size] in _INVENTORY:
                out.append(text[i:i + size])
                i += size
                break
        else:
            out.append(text[i])
            i += 1
    return out


def to_misaki(phones: Sequence[str]) -> str:
    """Kokoro/misaki notation, with ˈ before the first vowel."""
    out: list[str] = []
    stressed = False
    for p in phones:
        if not stressed and is_vowel(p):
            out.append("ˈ")
            stressed = True
        out.append(_MISAKI.get(p, p))
    return "".join(out)


def from_misaki(text: str) -> tuple[str, ...]:
    """Inverse of `to_misaki`: a Kokoro pronunciation in espeak symbols; () if it contains an unknown symbol.

    As in espeak, the r of ɜɹ and əɹ with no following vowel is part of the vowel (first = f ɜː s t, water = w ɔː ɾ ɚ).
    Joined before normalizing so the support-vowel rule does not swallow the ə of fˈIəɹ (fire)."""
    for symbol, replacement in _FROM_MISAKI.items():
        text = text.replace(symbol, replacement)
    text = text.replace("ˈ", "").replace("ˌ", "")
    tokens: list[str] = []
    i = 0
    while i < len(text):
        for size in range(min(_MAX_MISAKI_SYMBOL, len(text) - i), 0, -1):
            if text[i:i + size] in _MISAKI_SYMBOLS:
                tokens.append(text[i:i + size])
                i += size
                break
        else:
            return ()
    merged: list[str] = []
    for i, token in enumerate(tokens):
        following = tokens[i + 1] if i + 1 < len(tokens) else None
        if (token == "ɹ" and merged and merged[-1] in ("ɜ", "ə")
                and (following is None or not is_vowel(RENAME.get(following, following)))):
            merged[-1] = "ɜː" if merged[-1] == "ɜ" else "ɚ"
            continue
        merged.append(token)
    return tuple(normalize_phones(merged))


def word_key(text: str) -> str:
    return re.sub(r"^[^\w]+|[^\w]+$", "", text.lower())


def _mixes(espeak: Sequence[str], kokoro: Sequence[str]) -> list[tuple[str, ...]]:
    """Kokoro's form with some positions taken from espeak's (espeak says pro-, Kokoro -TAG-: pro-TAG-o-nist is also
    accepted). Only if both have the same length and differ in 2-MAX_MIXED_POSITIONS positions excluding free pairs
    (ɾ/t), all vowel-with-vowel or consonant-with-consonant; otherwise they would be misaligned."""
    if len(espeak) != len(kokoro):
        return []
    differ = [i for i, (x, y) in enumerate(zip(espeak, kokoro)) if phone_cost(x, y) > 0]
    if not 2 <= len(differ) <= MAX_MIXED_POSITIONS or any(is_vowel(espeak[i]) != is_vowel(kokoro[i]) for i in differ):
        return []
    return [tuple(espeak[i] if i in chosen else p for i, p in enumerate(kokoro))
            for size in range(1, len(differ)) for chosen in map(set, combinations(differ, size))]


class PhonemizerError(Exception):
    pass


class Phonemizer(Protocol):
    def expected(self, word: str) -> tuple[tuple[str, ...], ...]:
        """Normalized variants: espeak's, weak forms, and Kokoro's; () if there are no letters."""
        ...


class EspeakPhonemizer:
    """Expected phonemes for a word: espeak's form (used for turn alignment), its weak forms, and, with `reference`,
    how Kokoro says it (in misaki notation), which is the "How it's said" model. espeak stresses some words poorly
    (protagonist as PRO-ta-go-nist, with schwa in TAG): saying it like the model is never an error."""

    def __init__(self, library: str = ESPEAK_LIBRARY, reference: Callable[[str], Sequence[str]] | None = None) -> None:
        os.environ.setdefault("PHONEMIZER_ESPEAK_LIBRARY", library)
        from phonemizer import phonemize
        from phonemizer.separator import Separator

        self._phonemize = phonemize
        self._separator = Separator(phone=" ", word="|")
        self._cached = lru_cache(maxsize=4096)(self._expected)
        # phonemizer reuses a single espeak backend, which is not thread-safe, and analysis runs on worker threads
        # (a turn, the next one, and a practice attempt can overlap): one word at a time.
        self._lock = threading.Lock()
        self._reference = reference

    def expected(self, word: str) -> tuple[tuple[str, ...], ...]:
        with self._lock:
            return self._cached(word)

    def _expected(self, word: str) -> tuple[tuple[str, ...], ...]:
        if not any(c.isalpha() for c in word):
            return ()
        try:
            raw = self._phonemize(
                [word], language="en-us", backend="espeak", strip=True,
                with_stress=False, preserve_punctuation=False, separator=self._separator,
                language_switch="remove-flags",
            )
        except RuntimeError as e:
            raise PhonemizerError(f"espeak-ng could not process word '{word}': {e}") from e
        tokens = raw[0].replace("|", " ").split() if raw else []
        variants: list[tuple[str, ...]] = []
        main = tuple(normalize_phones(tokens))
        if main:
            variants.append(main)
        for weak in WEAK_FORMS.get(word_key(word), ()):
            form = tuple(weak.split())
            if form not in variants:
                variants.append(form)
        for form in self._reference_forms(word):
            for mixed in [form, *_mixes(main, form)]:
                if mixed not in variants:
                    variants.append(mixed)
        return tuple(variants)

    def _reference_forms(self, word: str) -> list[tuple[str, ...]]:
        if self._reference is None:
            return []
        spelling = re.sub(r"^[^\w']+|[^\w']+$", "", word)  # strip Whisper punctuation; keep case and apostrophes
        try:
            pronunciations = self._reference(spelling)
        except Exception:
            log.exception("Could not read Kokoro pronunciation for '%s'; falling back to espeak", spelling)
            return []
        return [form for form in map(from_misaki, pronunciations) if form]
