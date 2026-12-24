"""Local voice synthesis with Kokoro."""
from __future__ import annotations

import contextlib
import logging
import re
import threading
from collections.abc import Callable, Iterable, Sequence

import numpy as np

from app.voice.audio import samples_to_wav
from app.voice.phones import to_misaki
from app.voice.style import STRESS, KokoroStyler, VoiceStyle, insert_pauses, pause_marks, shift_time, tape
from app.voice.types import TimedSpeech
from app.voice.visemes import TimedWord, viseme_timeline

log = logging.getLogger(__name__)
KOKORO_SAMPLE_RATE = 24000
# Kiss sound ("Mwah!", "Mwaah", "Muah", "Mmwah"...): misaki has no dictionary entry and spells it out ("em-wah",
# "myoo-ah").
KISS_RE = re.compile(r"\b[Mm]+[WwUu]+[Aa]+[Hh]*\b")
KISS_PHONEMES = "mwˈɑ"


def spoken_text(text: str) -> str:
    """Text as passed to Kokoro: each kiss carries its pronunciation using misaki syntax (`[Mwah](/mwˈɑ/)`), so it
    sounds like /mwɑ/. The original text remains visible in the chat."""
    return KISS_RE.sub(lambda match: f"[{match.group(0)}](/{KISS_PHONEMES}/)", text)


def _to_numpy(audio) -> np.ndarray:
    if hasattr(audio, "detach"):
        audio = audio.detach().cpu().numpy()
    return np.asarray(audio, dtype=np.float32).reshape(-1)


class KokoroSynthesizer:
    """Companion voice synthesizer. Always uses the American pipeline (lang_code "a"), even with British voices bf_:
    timbre changes, but reference phonemes stay American. Voice supports blends ("af_bella,af_sky"). Style
    (`VoiceStyle`: pitch, timbre, expressiveness, pauses, and question tags, see app/voice/style.py) applies to
    everything spoken. If hooking into Kokoro's model fails (another version), the voice plays without style."""

    def __init__(self, voice: str = "af_heart", lang_code: str = "a", speed: float = 1.0,
                 style: VoiceStyle | None = None) -> None:
        from kokoro import KPipeline

        self._pipeline = KPipeline(lang_code=lang_code)
        self._voice = voice
        self._speed = speed
        self._style = style or VoiceStyle()
        # /api/tts, /sound, and session voice arrive from different threads: KPipeline runs one at a time.
        self._lock = threading.Lock()
        self._styler = self._hook_styler()
        self._tag_phonemes: dict[str, str] = {}

    def _hook_styler(self) -> KokoroStyler | None:
        model = getattr(self._pipeline, "model", None)
        if model is None:
            return None
        try:
            return KokoroStyler(model)
        except AttributeError as exc:
            log.warning("Could not hook voice styling into Kokoro (%s): playing without pitch, timbre, or "
                        "question tags. Check that kokoro matches requirements.txt.", exc)
            return None

    @property
    def voice(self) -> str:
        return self._voice

    @property
    def speed(self) -> float:
        return self._speed

    @property
    def style(self) -> VoiceStyle:
        return self._style

    def set_voice(self, voice: str, speed: float, style: VoiceStyle | None = None) -> None:
        """Change the voice for everything the companion says (and style, if given). Loads its pack first (first time
        Kokoro downloads it): if loading fails, raises the exception and the previous voice remains."""
        with self._lock:
            self._pipeline.load_voice(voice)
            self._voice, self._speed = voice, speed
            if style is not None:
                self._style = style

    def synthesize(self, text: str, voice: str | None = None, speed: float | None = None,
                   style: VoiceStyle | None = None) -> bytes:
        """Speak the text with the current voice, speed, and style, or with the given ones (voice preview sample)."""
        with self._lock:
            voice = voice or self._voice
            speed = self._speed if speed is None else speed
            pieces = self._render(lambda s: self._pipeline(spoken_text(text), voice=voice, speed=s), speed,
                                  style or self._style)
        return self._wav(samples for samples, _words in pieces)

    def synthesize_timed(
        self, text: str, speed: float | None = None, style: VoiceStyle | None = None, *, voice: str | None = None
    ) -> TimedSpeech:
        """Speak the text and also return the viseme timeline: each Kokoro chunk carries its word timestamps from its own
        start (already shifted by timbre and pauses), so they are offset by the duration of preceding chunks. With
        `speed`, `style`, or `voice`, use those instead of the current ones."""
        with self._lock:
            chosen_voice = voice or self._voice
            speed = self._speed if speed is None else speed
            pieces = self._render(lambda s: self._pipeline(spoken_text(text), voice=chosen_voice, speed=s), speed,
                                  style or self._style)
        visemes: list[tuple[float, float, str]] = []
        offset = 0
        for samples, words in pieces:
            visemes += viseme_timeline(words, offset=offset / KOKORO_SAMPLE_RATE)
            offset += len(samples)
        return TimedSpeech(self._wav(samples for samples, _words in pieces), visemes)

    def pronunciations(self, word: str) -> list[str]:
        """How Kokoro says the standalone word according to its dictionary (misaki), in its notation: the default form.
        Forms for other parts of speech (verb prəˈdʒɛkt of project, adjective learned) are excluded because a turn does
        not know POS and they would show non-existent errors (or hide real ones). [] if unknown and for acronyms, which
        it spells badly (AWS comes out as "oz", from "aw" + s). Only reads the dictionary, without the synthesis lock."""
        if not word or (len(word) > 1 and word.isupper()) or any(c.isdigit() for c in word):
            return []
        from misaki.en import TokenContext

        # No POS tag: with "" (with None, misaki fails on am and an) it picks the default form.
        phonemes, _rating = self._pipeline.g2p.lexicon.get_word(word, "", None, TokenContext())
        return [phonemes] if phonemes else []

    def synthesize_phones(self, phones: Sequence[str]) -> bytes:
        """Speak the phonemes as-is ("what was heard"), without going through spelling."""
        tokens = to_misaki(phones)
        with self._lock:
            pieces = self._render(lambda s: self._pipeline.generate_from_tokens(tokens, voice=self._voice, speed=s),
                                  self._speed, self._style)
        return self._wav(samples for samples, _words in pieces)

    def _render(self, generate: Callable[[float], Iterable], speed: float, style: VoiceStyle
                ) -> list[tuple[np.ndarray, list[TimedWord]]]:
        """Generate with style (with the lock held) and return each Kokoro chunk with timbre and pauses already
        applied, and its words with final-audio timestamps. For timbre, Kokoro generates slower (and lower: the styler
        compensates) and the tape speeds it up."""
        factor = style.timbre_factor if self._styler else 1.0
        active = self._styler.active(style, self._tags(style)) if self._styler else contextlib.nullcontext()
        with active:  # Kokoro generates while iterating the generator: inside the style
            results = [result for result in generate(speed / factor) if result.audio is not None]
        pieces = []
        for n, result in enumerate(results):
            tokens = list(getattr(result, "tokens", None) or [])
            marks, tail = pause_marks(tokens, style, factor, last=n == len(results) - 1)
            samples, inserted = insert_pauses(tape(_to_numpy(result.audio), factor), marks, tail)
            words = [TimedWord(t.phonemes or "", _moved(t.start_ts, factor, inserted),
                               _moved(t.end_ts, factor, inserted)) for t in tokens]
            pieces.append((samples, words))
        return pieces

    def _tags(self, style: VoiceStyle) -> set[str]:
        """Phonemes (without stress) of the style's question tags, as Kokoro says them; each word is computed once."""
        if not style.tag_words or not (style.tag_rise or style.tag_stretch != 1.0):
            return set()
        for word in style.tag_words:
            if word not in self._tag_phonemes:
                phonemes, _tokens = self._pipeline.g2p(word)
                self._tag_phonemes[word] = (phonemes or "").translate(STRESS).strip()
        return {self._tag_phonemes[word] for word in style.tag_words if self._tag_phonemes[word]}

    @staticmethod
    def _wav(chunks: Iterable[np.ndarray]) -> bytes:
        chunks = list(chunks)
        samples = np.concatenate(chunks) if chunks else np.zeros(KOKORO_SAMPLE_RATE // 5, dtype=np.float32)
        return samples_to_wav(samples, KOKORO_SAMPLE_RATE)


def _moved(t: float | None, factor: float, inserted: Sequence[tuple[float, float]]) -> float | None:
    """A Kokoro timestamp in the final audio: sped up by timbre and shifted by earlier opened pauses."""
    return None if t is None else shift_time(t / factor, inserted)
