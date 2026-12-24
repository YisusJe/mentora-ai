import io
import sys
import threading
import time
import types
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pytest
import soundfile as sf
import torch

from app.voice.style import VoiceStyle
from app.voice.tts import KokoroSynthesizer, spoken_text
from tests.test_voice_style import FakeKModel


class FakeResult:
    """Like KPipeline.Result: `audio`, `tokens` (with `phonemes`, `start_ts`, and `end_ts`), and unpacks into
    (graphemes, phonemes, audio)."""

    def __init__(self, text: str, audio: np.ndarray, tokens=()) -> None:
        self.graphemes = self.phonemes = text
        self.audio = audio
        self.tokens = list(tokens)

    def __iter__(self):
        return iter((self.graphemes, self.phonemes, self.audio))


def token(phonemes: str, start: float | None, end: float | None):
    return types.SimpleNamespace(phonemes=phonemes, start_ts=start, end_ts=end)


class OverlapPipeline:
    """Fake KPipeline (without loading Kokoro) that counts how many syntheses run concurrently."""

    def __init__(self, lang_code: str) -> None:
        self.active = 0
        self.max_active = 0
        self._count = threading.Lock()

    def _generate(self, text: str):
        with self._count:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            time.sleep(0.02)
            yield FakeResult(text, np.zeros(240, dtype=np.float32), [token("hˈæt", 0.0, 0.01)])
        finally:
            with self._count:
                self.active -= 1

    def __call__(self, text: str, voice: str, speed: float = 1):
        return self._generate(text)

    def generate_from_tokens(self, tokens: str, voice: str, speed: float = 1):
        return self._generate(tokens)

    def load_voice(self, voice: str):
        return voice


class TimedPipeline:
    """Fake KPipeline with audio chunks and per-word timings; records voice and speed of each synthesis."""

    def __init__(self, lang_code: str) -> None:
        self.chunks: list[FakeResult] = []
        self.calls: list[tuple[str, float]] = []
        self.texts: list[str] = []
        self.loaded: list[str] = []

    def __call__(self, text: str, voice: str, speed: float = 1):
        self.calls.append((voice, speed))
        self.texts.append(text)
        return iter(self.chunks or [FakeResult(text, np.zeros(240, dtype=np.float32))])

    def generate_from_tokens(self, tokens: str, voice: str, speed: float = 1):
        self.calls.append((voice, speed))
        return iter([FakeResult(tokens, np.zeros(240, dtype=np.float32))])

    def load_voice(self, voice: str):
        if voice == "bad":
            raise RuntimeError("no existe")
        self.loaded.append(voice)
        return voice


def timed_tts(monkeypatch) -> KokoroSynthesizer:
    monkeypatch.setitem(sys.modules, "kokoro", types.SimpleNamespace(KPipeline=TimedPipeline))
    return KokoroSynthesizer("af_heart")


@pytest.mark.parametrize("text, expected", [
    ("Hi, my love! Mwah!", "Hi, my love! [Mwah](/mwˈɑ/)!"),
    ("mwaah", "[mwaah](/mwˈɑ/)"),
    ("Muah! MWAH!", "[Muah](/mwˈɑ/)! [MWAH](/mwˈɑ/)!"),
    ("Mmmwah! mmwah", "[Mmmwah](/mwˈɑ/)! [mmwah](/mwˈɑ/)"),
    ("Mwahaha, that was fun.", "Mwahaha, that was fun."),
    ("My mom says hi.", "My mom says hi."),
])
def test_spoken_text_says_every_kiss_as_mwah(text, expected):
    assert spoken_text(text) == expected


def test_both_voices_say_the_kiss_with_its_phonemes(monkeypatch):
    tts = timed_tts(monkeypatch)
    tts.synthesize("Mwah!")
    tts.synthesize_timed("Mwah!")
    assert tts._pipeline.texts == ["[Mwah](/mwˈɑ/)!"] * 2


def test_synthesize_timed_offsets_each_chunk(monkeypatch):
    tts = timed_tts(monkeypatch)
    tts._pipeline.chunks = [
        FakeResult("hat", np.zeros(2400, dtype=np.float32), [token("hˈæt", 0.0, 0.09), token(None, None, None)]),
        FakeResult("me", np.zeros(2400, dtype=np.float32), [token("mˈi", 0.0, 0.08)]),
    ]
    speech = tts.synthesize_timed("hat. me")
    assert speech.visemes == [(0.0, 0.03, "ih"), (0.03, 0.06, "aa"), (0.06, 0.09, "ih"),
                              (0.1, 0.14, "sil"), (0.14, 0.18, "ih")]
    samples, rate = sf.read(io.BytesIO(speech.wav))
    assert rate == 24000 and len(samples) == 4800  # 0.2 s


def test_set_voice_loads_the_pack_and_uses_it_with_its_speed(monkeypatch):
    tts = timed_tts(monkeypatch)
    tts.set_voice("af_bella,af_sky", 1.1)
    tts.synthesize("hello")
    tts.synthesize_timed("hello")
    tts.synthesize_phones(["h", "ɛ"])
    assert tts._pipeline.loaded == ["af_bella,af_sky"]
    assert tts._pipeline.calls == [("af_bella,af_sky", 1.1)] * 3
    assert (tts.voice, tts.speed) == ("af_bella,af_sky", 1.1)


def test_set_voice_failure_keeps_the_previous_voice(monkeypatch):
    tts = timed_tts(monkeypatch)
    with pytest.raises(RuntimeError):
        tts.set_voice("bad", 1.0)
    assert (tts.voice, tts.speed) == ("af_heart", 1.0)


def test_synthesize_with_an_explicit_voice_does_not_change_the_default(monkeypatch):
    tts = timed_tts(monkeypatch)
    tts.synthesize("hello", voice="af_nicole", speed=0.9)
    tts.synthesize("hello")
    assert tts._pipeline.calls == [("af_nicole", 0.9), ("af_heart", 1.0)]
    assert tts.voice == "af_heart"


class LexiconPipeline:
    """Fake KPipeline with a small misaki dictionary (`g2p.lexicon`) of a few words."""

    def __init__(self, lang_code: str) -> None:
        golds = {"protagonist": "pɹətˈæɡənɪst", "read": {"DEFAULT": "ɹˈid", "VBD": "ɹˈɛd", "VBN": "ɹˈɛd"}}

        def get_word(word, tag, stress, ctx):
            entry = golds.get(word.lower())
            if entry is None and word.lower() == "aws":
                return "ˈɔz", 4  # misaki derives it from "aw" + s
            return (entry["DEFAULT"] if isinstance(entry, dict) else entry), (4 if entry else None)

        self.g2p = types.SimpleNamespace(lexicon=types.SimpleNamespace(golds=golds, get_word=get_word))


def test_kokoro_pronunciations_come_from_its_dictionary(monkeypatch):
    monkeypatch.setitem(sys.modules, "kokoro", types.SimpleNamespace(KPipeline=LexiconPipeline))
    tts = KokoroSynthesizer("af_heart")
    assert tts.pronunciations("protagonist") == ["pɹətˈæɡənɪst"]
    assert tts.pronunciations("Protagonist") == ["pɹətˈæɡənɪst"]
    assert tts.pronunciations("read") == ["ɹˈid"]  # default form only: the turn does not know POS
    assert tts.pronunciations("Zyxel") == []  # unknown word
    assert tts.pronunciations("AWS") == []  # no acronyms: it would say "oz"
    assert tts.pronunciations("") == []


def test_kokoro_synthesizes_one_request_at_a_time(monkeypatch):
    # /api/tts, /sound, and session speech arrive from different threads: KPipeline must not run in parallel.
    monkeypatch.setitem(sys.modules, "kokoro", types.SimpleNamespace(KPipeline=OverlapPipeline))
    tts = KokoroSynthesizer("af_heart")
    calls = [lambda: tts.synthesize("hello"), lambda: tts.synthesize_phones(["h", "ɛ", "l", "oʊ"]),
             lambda: tts.synthesize_timed("hello").wav] * 4
    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        wavs = list(pool.map(lambda call: call(), calls))
    assert tts._pipeline.max_active == 1
    assert len(wavs) == 12 and all(wav[:4] == b"RIFF" for wav in wavs)


class StyledPipeline(TimedPipeline):
    """Fake KPipeline with a fake KModel (from test_voice_style): the text is already its phonemes and passes through
    the model as in Kokoro, so the style hooks in and we can inspect what pitch it predicted."""

    def __init__(self, lang_code: str) -> None:
        super().__init__(lang_code)
        self.model = FakeKModel()

    def g2p(self, text: str):
        return {"okay": "ˌOkˈA"}.get(text, text), []

    def __call__(self, text: str, voice: str, speed=1):
        self.calls.append((voice, speed))
        ids = torch.LongTensor([[0] + [self.model.vocab[p] for p in text if p in self.model.vocab] + [0]])
        self.model.forward_with_tokens(ids, None, speed)
        return iter(self.chunks or [FakeResult(text, np.zeros(240, dtype=np.float32))])


def styled_tts(monkeypatch, pipeline=StyledPipeline) -> KokoroSynthesizer:
    monkeypatch.setitem(sys.modules, "kokoro", types.SimpleNamespace(KPipeline=pipeline))
    return KokoroSynthesizer("af_heart")


def tone(seconds: float) -> np.ndarray:
    t = np.arange(int(seconds * 24000)) / 24000
    return (0.5 * np.sin(2 * np.pi * 200 * t)).astype(np.float32)


def test_timbre_generates_slower_and_plays_faster_like_a_tape(monkeypatch):
    tts = styled_tts(monkeypatch)
    tts.set_voice("af_heart", 0.92, VoiceStyle(timbre=25.0))
    tts._pipeline.chunks = [FakeResult("nˈO", tone(1.0))]
    samples, rate = sf.read(io.BytesIO(tts.synthesize("nˈO")))
    assert tts._pipeline.calls == [("af_heart", pytest.approx(0.92 / 1.25))]
    assert rate == 24000 and len(samples) == 19200  # 1 s played 1.25x faster
    assert tts.style == VoiceStyle(timbre=25.0)


def test_pauses_open_silence_and_the_lips_wait_for_it(monkeypatch):
    tts = styled_tts(monkeypatch)
    tts.set_voice("af_heart", 1.0, VoiceStyle(pauses=0.5))  # comma: 0.3 s
    gap = np.zeros(int(0.05 * 24000), dtype=np.float32)
    tts._pipeline.chunks = [FakeResult("hat, me", np.concatenate([tone(0.3), gap, tone(0.3)]), [
        types.SimpleNamespace(text="hat", phonemes="hˈæt", start_ts=0.0, end_ts=0.3),
        types.SimpleNamespace(text=",", phonemes=",", start_ts=0.3, end_ts=0.35),
        types.SimpleNamespace(text="me", phonemes="mˈi", start_ts=0.35, end_ts=0.65)])]
    speech = tts.synthesize_timed("hat, me")
    samples, _rate = sf.read(io.BytesIO(speech.wav))
    assert len(samples) / 24000 == pytest.approx(0.9, abs=0.01)  # 0.65 s plus the missing 0.25 s
    assert speech.visemes[0] == (0.0, 0.1, "ih")  # "hat" does not move
    assert speech.visemes[-2][0] == pytest.approx(0.6, abs=0.01)  # "me" starts after the pause
    assert speech.visemes[-1][1] == pytest.approx(0.9, abs=0.01)


def test_a_question_tag_rises_with_the_phonemes_of_its_word(monkeypatch):
    tts = styled_tts(monkeypatch)
    style = VoiceStyle(tag_words=("okay",), tag_rise=12.0, tag_stretch=1.0)
    tts.synthesize("wˈATɪŋ, ˌOkˈA?", style=style)
    f0 = tts._pipeline.model.f0[0]
    assert float(f0.max()) == pytest.approx(400.0) and float(f0[0]) == pytest.approx(200.0)
    assert tts.style == VoiceStyle()  # a sample's style does not change the active voice


def test_synthesize_phones_uses_the_style_too(monkeypatch):
    tts = styled_tts(monkeypatch)
    tts.set_voice("af_heart", 1.0, VoiceStyle(timbre=25.0))
    samples, _rate = sf.read(io.BytesIO(tts.synthesize_phones(["h", "ɛ"])))
    assert tts._pipeline.calls == [("af_heart", pytest.approx(0.8))]
    assert len(samples) == 192  # 240 samples, 1.25x faster


class BrokenModelPipeline(TimedPipeline):
    """A Kokoro with a different KModel: the style cannot hook in."""

    def __init__(self, lang_code: str) -> None:
        super().__init__(lang_code)
        self.model = object()


def test_without_the_model_hooks_the_voice_stays_plain(monkeypatch):
    tts = styled_tts(monkeypatch, BrokenModelPipeline)
    tts.set_voice("af_heart", 1.0, VoiceStyle(pitch=5.0, timbre=25.0))
    samples, _rate = sf.read(io.BytesIO(tts.synthesize("hello")))
    assert tts._pipeline.calls == [("af_heart", 1.0)]  # without pitch compensation, tape would make it chipmunk-like
    assert len(samples) == 240


def test_synthesize_timed_with_an_explicit_speed_and_style_does_not_change_the_default(monkeypatch):
    tts = styled_tts(monkeypatch)
    tts.set_voice("af_heart", 0.92, VoiceStyle(timbre=25.0))
    tts._pipeline.chunks = [FakeResult("nˈO", tone(1.0))]
    speech = tts.synthesize_timed("nˈO", speed=1.1, style=VoiceStyle())
    samples, _rate = sf.read(io.BytesIO(speech.wav))
    assert tts._pipeline.calls == [("af_heart", pytest.approx(1.1))] and len(samples) == 24000  # without tape
    assert (tts.speed, tts.style) == (0.92, VoiceStyle(timbre=25.0))


def test_synthesize_timed_with_an_explicit_voice_uses_it_without_changing_default(monkeypatch):
    tts = styled_tts(monkeypatch)
    tts.set_voice("af_heart", 1.0, VoiceStyle())
    tts._pipeline.chunks = [FakeResult("nˈO", tone(0.5))]
    tts.synthesize_timed("nˈO", voice="af_bella")
    assert tts._pipeline.calls == [("af_bella", pytest.approx(1.0))]
    assert tts.voice == "af_heart"
