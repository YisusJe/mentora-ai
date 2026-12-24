import io
import shutil
import subprocess

import numpy as np
import pytest
import soundfile as sf

from app.voice.audio import SAMPLE_RATE, AudioError, cut_wav, decode_to_samples, is_silent_or_short, samples_to_wav


def sine(seconds: float, rate: int, amplitude: float = 0.3) -> np.ndarray:
    t = np.arange(int(seconds * rate)) / rate
    return (amplitude * np.sin(2 * np.pi * 440.0 * t)).astype(np.float32)


def test_decode_wav_resamples_to_16k_mono():
    stereo = np.stack([sine(1.0, 44100), sine(1.0, 44100)], axis=1)
    buf = io.BytesIO()
    sf.write(buf, stereo, 44100, format="WAV")
    samples = decode_to_samples(buf.getvalue())
    assert samples.dtype == np.float32
    assert samples.ndim == 1
    assert abs(len(samples) - SAMPLE_RATE) <= SAMPLE_RATE * 0.01
    assert 0.2 < float(np.abs(samples).max()) <= 1.0


def test_decode_webm_opus_like_the_browser_sends():
    ffmpeg = shutil.which("ffmpeg")
    webm = subprocess.run(
        [ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
         "-c:a", "libopus", "-f", "webm", "pipe:1"],
        capture_output=True, check=True,
    ).stdout
    samples = decode_to_samples(webm)
    assert abs(len(samples) - SAMPLE_RATE) <= SAMPLE_RATE * 0.05


@pytest.mark.parametrize("data", [b"esto no es audio", b""])
def test_garbage_raises_audio_error(data):
    with pytest.raises(AudioError):
        decode_to_samples(data)


def test_samples_to_wav_roundtrip():
    wav = samples_to_wav(sine(0.5, 24000), 24000)
    data, rate = sf.read(io.BytesIO(wav), dtype="float32")
    assert rate == 24000
    assert len(data) == 12000


def test_silence_and_short_audio_are_rejected():
    assert is_silent_or_short(np.zeros(SAMPLE_RATE * 2, dtype=np.float32))
    assert is_silent_or_short(sine(0.3, SAMPLE_RATE))
    assert not is_silent_or_short(sine(1.0, SAMPLE_RATE))


def test_cut_wav_applies_the_margin_and_clamps_to_the_file(tmp_path):
    path = tmp_path / "turn.wav"
    path.write_bytes(samples_to_wav(sine(2.0, SAMPLE_RATE), SAMPLE_RATE))
    inside, rate = sf.read(io.BytesIO(cut_wav(path, 0.5, 1.0)))
    assert rate == SAMPLE_RATE
    assert len(inside) / rate == pytest.approx(0.7, abs=0.01)  # 0,4 s a 1,1 s
    whole, _ = sf.read(io.BytesIO(cut_wav(path, 0.0, 5.0)))
    assert len(whole) / SAMPLE_RATE == pytest.approx(2.0, abs=0.01)
