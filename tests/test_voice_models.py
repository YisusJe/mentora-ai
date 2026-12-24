import io
import sqlite3
import time
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from app.coach.catalog import load_catalog
from app.voice.audio import decode_to_samples
from app.voice.style import VoiceStyle

pytestmark = pytest.mark.models


@pytest.fixture(scope="module")
def tts():
    from app.voice.tts import KokoroSynthesizer

    return KokoroSynthesizer()


@pytest.fixture(scope="module")
def stt():
    from app.voice.stt import WhisperTranscriber

    return WhisperTranscriber()


def test_kokoro_produces_24k_wav(tts):
    data, rate = sf.read(io.BytesIO(tts.synthesize("Hello, I am a software developer.")))
    assert rate == 24000
    assert len(data) / rate > 1.0


def _pitch(samples: np.ndarray, rate: int = 24000) -> np.ndarray:
    """Pitch (Hz) of each 40 ms voiced frame via autocorrelation (from 70 to 700 Hz)."""
    size, hop = int(0.04 * rate), int(0.01 * rate)
    low, high = int(rate / 700), int(rate / 70)
    loud = np.sqrt(np.mean(samples ** 2)) * 0.3
    out = []
    for start in range(0, len(samples) - size - high, hop):
        frame = samples[start:start + size + high]
        if np.sqrt(np.mean(frame[:size] ** 2)) < loud:
            continue
        corr = np.array([np.dot(frame[:size], frame[lag:lag + size]) for lag in range(low, high)])
        lag = low + int(np.argmax(corr))
        if corr.max() > 0.5 * np.dot(frame[:size], frame[:size]):
            out.append(rate / lag)
    return np.array(out)


def test_companion_style_is_higher_pauses_and_lifts_the_question_tag(tts):
    from app.coach.bond import DEFAULT_CHARACTER_PATH
    from app.coach.character import load_character_voices

    style = load_character_voices(DEFAULT_CHARACTER_PATH).style(
        {"pitch": 5.5, "timbre": 14.0, "expressiveness": 1.3, "pauses": 0.35}
    )
    text = "Don't keep me waiting, okay?"
    plain, rate = sf.read(io.BytesIO(tts.synthesize(text)))
    styled, _rate = sf.read(io.BytesIO(tts.synthesize(text, style=style)))
    plain_f0, styled_f0 = _pitch(plain), _pitch(styled)
    rise = 12 * np.log2(np.median(styled_f0) / np.median(plain_f0))
    assert 3.5 <= rise <= 8.0, rise  # median pitch rises by ~5.5 semitones
    assert len(styled) > len(plain)  # comma pause and stretched tag
    tag_end = np.median(styled_f0[-5:])
    assert tag_end > np.median(styled_f0) * 2 ** (3 / 12), (tag_end, np.median(styled_f0))  # "okay?" ends high
    assert tts.style.pitch == 0.0  # a single synthesis style does not change the default voice style


def test_companion_style_keeps_the_lips_inside_the_audio(tts):
    from app.coach.bond import DEFAULT_CHARACTER_PATH
    from app.coach.character import load_character_voices

    tts.set_voice(tts.voice, 0.92, load_character_voices(DEFAULT_CHARACTER_PATH).style())
    try:
        speech = tts.synthesize_timed("Oh, please. Just a moment? Hi, I'm Maya! Ready to practice today, okay?")
    finally:
        tts.set_voice(tts.voice, 1.0, VoiceStyle())
    samples, rate = sf.read(io.BytesIO(speech.wav))
    duration = len(samples) / rate
    assert speech.visemes
    assert duration * 0.7 <= speech.visemes[-1][1] <= duration + 0.05
    assert all(a[1] <= b[0] + 1e-6 for a, b in zip(speech.visemes, speech.visemes[1:]))  # in order, without overlap


def test_kokoro_timed_speech_covers_the_audio(tts):
    speech = tts.synthesize_timed("Hello there, how was your weekend?")
    samples, rate = sf.read(io.BytesIO(speech.wav))
    duration = len(samples) / rate
    assert speech.visemes
    last_end = speech.visemes[-1][1]
    assert duration * 0.5 <= last_end <= duration + 0.05


def test_whisper_transcribes_kokoro_speech_with_word_timings(tts, stt):
    wav = tts.synthesize("I have been working as a software developer for three years.")
    transcript = stt.transcribe(decode_to_samples(wav))
    text = transcript.text.lower()
    assert "software developer" in text
    assert "three years" in text or "3 years" in text
    assert len(transcript.words) >= 8
    assert all(w.end >= w.start for w in transcript.words)


def test_whisper_runs_on_gpu(stt):
    assert stt.device == "cuda", stt.warning


def test_espeak_phonemizes_with_weak_forms():
    from app.voice.phones import EspeakPhonemizer

    ph = EspeakPhonemizer()
    assert ph.expected("strict")[0] == ("s", "t", "ɹ", "ɪ", "k", "t")
    assert ("ð", "iː") in ph.expected("the")
    assert ph.expected("market.co")[0][:3] == ("m", "ɑː", "ɹ")
    assert ph.expected("...") == ()
    assert not any("(" in s for variant in ph.expected("Kubernetes") for s in variant)  # no language-switch markers


KOKORO_SENTENCES = [
    "I led the platform integration team at market dot co for almost six years.",
    "We sync the reports with Postgres every night using background workers.",
    "The bearer token is validated before the request reaches the endpoint.",
    "I called the client when the deployment failed on Friday.",
    "AcmePay reads the batch file and creates the summary report in five seconds.",
    "We built the web dashboard with TypeScript and a Python backend.",
    "Our middleware checks the structure of the body before sending it to the gateway.",
    "I'm a full-stack developer and I like working under strict deadlines.",
    "Row level security keeps each user's data separate from the others.",
    "The team wrote unit tests for every API gateway we integrated.",
]
ROOT = Path(__file__).resolve().parent.parent
SESSION_8_AUDIO = [ROOT / "data" / "audio" / "8" / f"{n}.wav" for n in (18, 19, 20)]


@pytest.fixture(scope="module")
def recognizer():
    from app.voice.pronounce import Wav2Vec2Recognizer

    return Wav2Vec2Recognizer()


@pytest.fixture(scope="module")
def pronouncer(recognizer, tts):
    from app.voice.phones import EspeakPhonemizer
    from app.voice.pronounce import Pronouncer

    return Pronouncer(recognizer, EspeakPhonemizer(reference=tts.pronunciations))  # as in load_services


def test_kokoro_pronunciations_read_its_dictionary(tts):
    assert tts.pronunciations("protagonist") == ["pɹətˈæɡənɪst"]
    # Default form only: the verb form of project (pɹəʤˈɛkt) would flag a false schwa in the noun.
    assert tts.pronunciations("read") == ["ɹˈid"]
    assert tts.pronunciations("project") == ["pɹˈɑʤˌɛkt"]
    assert tts.pronunciations("AWS") == []
    assert tts.pronunciations("am") and tts.pronunciations("an")  # do not fail without a POS tag


def test_protagonist_said_like_kokoro_is_not_an_error(tts):
    # espeak stresses protagonist wrong (PRO-ta-go-nist, schwa on TAG); Kokoro, the reference model, says pɹətˈæɡənɪst.
    # The user imitated it that way across 6 attempts (session 9) and all 6 came out ✗ for "schwa": saying it like the model counts.
    from app.voice.phones import EspeakPhonemizer, split_ipa
    from app.voice.pronounce import best_classification

    catalog = load_catalog()
    phonemizer = EspeakPhonemizer(reference=tts.pronunciations)
    variants = phonemizer.expected("protagonist")
    for said in ("/pɹətæɡənɪst/", "/pɹoʊtæɡənɪst/"):
        issues, unexplained, _chosen = best_classification("protagonist", variants, split_ipa(said), catalog)
        assert (issues, unexplained) == ([], 0), said
    # With full Spanish vowels (pro-ta-GO-NIIST) it is still an error.
    issues, _unexplained, _chosen = best_classification("protagonist", variants, split_ipa("/pɹotæɡoniːst/"), catalog)
    assert {"schwa", "short_i"} <= {issue.category for issue in issues}


def test_wav2vec2_runs_on_gpu_in_chunks_within_budget(tts, recognizer):
    import torch

    assert recognizer.device == "cuda", recognizer.warning
    audio = np.concatenate([decode_to_samples(tts.synthesize(s)) for s in KOKORO_SENTENCES[:6]])
    audio = np.tile(audio, int(np.ceil(60 * 16000 / len(audio))))[: 60 * 16000]
    torch.cuda.synchronize()
    baseline = torch.cuda.memory_allocated()
    torch.cuda.reset_peak_memory_stats()
    started = time.perf_counter()
    phones = recognizer.phonemes(audio)
    torch.cuda.synchronize()
    elapsed = time.perf_counter() - started
    growth = torch.cuda.max_memory_allocated() - baseline
    assert phones and all(isinstance(p.start, float) and isinstance(p.end, float) for p in phones)
    assert all(a.start <= b.start for a, b in zip(phones, phones[1:]))
    assert elapsed < 1.0, elapsed
    assert growth < 1024**3, growth / 1024**2


def test_kokoro_sentences_have_at_most_three_catalog_issues_in_total(tts, stt, pronouncer):
    catalog = load_catalog()
    counts = []
    for sentence in KOKORO_SENTENCES:
        samples = decode_to_samples(tts.synthesize(sentence))
        transcript = stt.transcribe(samples)
        analysis = pronouncer.analyze(pronouncer.phonemes(samples), transcript.words, catalog, [])
        counts.append(len(analysis.issues))
    assert sum(counts) <= 3, counts


def _vocabulary_seed() -> list[str]:
    """Profile keywords as used by the app, read from the database in read-only mode."""
    db = ROOT / "data" / "app.db"
    if not db.exists():
        return []
    from app.coach.modes import profile_vocabulary
    from app.store.db import Profile

    conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        row = conn.execute("SELECT target_role, job_description, experience, name, vocabulary FROM profile WHERE id = 1").fetchone()
    finally:
        conn.close()
    if row is None:
        return []
    import json

    return profile_vocabulary(Profile(row[0], row[1], row[2], row[3], tuple(json.loads(row[4] or "[]"))))


@pytest.mark.skipif(not SESSION_8_AUDIO[1].exists(), reason="data/audio/8/19.wav is not present")
def test_session_8_cases_from_the_users_audio(stt, pronouncer):
    catalog = load_catalog()
    seed = _vocabulary_seed()
    analyses = []
    for path in SESSION_8_AUDIO:
        if not path.exists():
            continue
        samples = decode_to_samples(path.read_bytes())  # read-only
        transcript = stt.transcribe(samples, seed)
        analyses.append(pronouncer.analyze(pronouncer.phonemes(samples), transcript.words, catalog, []))
    cases = [("street", "strict", "pronunciation_error"), ("JSON street schema", "JSON strict schema", "pronunciation_error"),
             ("science", "sync", "pronunciation_error"),
             ("bare", "bearer", "pronunciation_error"), ("call it", "called", "pronunciation_error"),
             ("writing", "written", "not_pronunciation"), ("raw", "row", "whisper_error")]
    skipped, failures = [], []
    for heard, meant, expected in cases:
        checks = [pronouncer.verify(a, heard, meant, catalog) for a in analyses]
        found = [c for c in checks if c.verdict != "not_found"]
        if not found:
            skipped.append(heard)
            continue
        if expected not in {c.verdict for c in found}:
            failures.append((heard, meant, expected, [c.verdict for c in found]))
    assert not failures, failures
    if len(skipped) == len(cases):
        pytest.skip(f"Whisper no escribió ninguna de las palabras oídas: {skipped}")


# I1: (wav, how Whisper spells it or the word, target word, sound that must be detected)
ATTEMPT_REPLAYS = [(SESSION_8_AUDIO[1], ("street", "strict"), "strict", "short_i"),
                   (SESSION_8_AUDIO[2], ("bare", "bearer"), "bearer", "omitted_syllable"),
                   (SESSION_8_AUDIO[2], ("bhp", "php"), "PHP", "p_b")]
ATTEMPT_CONTEXT_WORDS = 5  # words from the real sentence on each side of the target word


@pytest.mark.skipif(not all(p.exists() for p in SESSION_8_AUDIO[1:]), reason="data/audio/8/19.wav and 20.wav are not present")
def test_practice_attempts_replayed_from_the_users_audio(stt, pronouncer):
    """Real sentence with strict, bearer, and PHP, sliced by Whisper timings and evaluated as a practice attempt
    (Whisper with the word and sentence as vocabulary, matching the endpoint). All three were mispronounced: none
    may come out "ok", nor "unclear" because Whisper writes another word (strict → street)."""
    from app.coach.practice import proper_terms
    from app.voice.audio import SAMPLE_RATE
    from app.voice.phones import word_key

    catalog = load_catalog()
    seed = _vocabulary_seed()
    transcripts: dict[Path, tuple] = {}
    results = []
    for path, keys, target, category in ATTEMPT_REPLAYS:
        if path not in transcripts:
            samples = decode_to_samples(path.read_bytes())  # read-only
            transcripts[path] = (samples, stt.transcribe(samples, seed))
        samples, transcript = transcripts[path]
        words = transcript.words
        index = next((i for i, w in enumerate(words) if word_key(w.text) in keys), None)
        if index is None:
            continue
        lo, hi = max(0, index - ATTEMPT_CONTEXT_WORDS), min(len(words), index + ATTEMPT_CONTEXT_WORDS + 1)
        sentence = " ".join(target if k == index else words[k].text for k in range(lo, hi))
        start, end = max(0.0, words[lo].start - 0.1), words[hi - 1].end + 0.1
        cut = samples[int(start * SAMPLE_RATE):int(end * SAMPLE_RATE)]
        heard = stt.transcribe(cut, vocabulary=list(dict.fromkeys([target, *proper_terms(sentence)])))
        result = pronouncer.evaluate(target, heard.words, pronouncer.phonemes(cut), catalog, sentence=sentence)
        results.append((target, heard.text, result.verdict, result.produced_ipa, [i.category for i in result.issues]))
        print(results[-1])
        assert result.verdict == "fail" and category in results[-1][-1], results[-1]
    if not results:
        pytest.skip("Whisper no escribió ninguna de las tres palabras en el audio completo")
