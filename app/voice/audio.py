"""Audio conversion with ffmpeg and silence detection."""
from __future__ import annotations

import io
import shutil
import subprocess
from pathlib import Path

import numpy as np
import soundfile as sf

from app.i18n import t

SAMPLE_RATE = 16000
MIN_DURATION_S = 0.5
SILENCE_RMS = 0.005
CLIP_MARGIN_S = 0.1  # margin on each side when clipping a word from a turn


class AudioError(Exception):
    """The received audio could not be decoded."""


def decode_to_samples(data: bytes) -> np.ndarray:
    """Decode any format supported by ffmpeg (browser webm/opus, wav...) to 16 kHz mono float32."""
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise AudioError(t("voice.ffmpeg_missing"))
    try:
        proc = subprocess.run(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-i", "pipe:0",
             "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le", "-acodec", "pcm_s16le", "pipe:1"],
            input=data, capture_output=True, timeout=30, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise AudioError(t("voice.ffmpeg_timeout")) from exc
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", "replace").strip()[-300:]
        raise AudioError(t("voice.ffmpeg_failed", detail=detail))
    pcm = np.frombuffer(proc.stdout, dtype=np.int16)
    return pcm.astype(np.float32) / 32768.0


def samples_to_wav(samples: np.ndarray, sample_rate: int) -> bytes:
    buf = io.BytesIO()
    sf.write(buf, np.asarray(samples, dtype=np.float32), sample_rate, format="WAV", subtype="PCM_16")
    return buf.getvalue()


def is_silent_or_short(samples: np.ndarray, sample_rate: int = SAMPLE_RATE) -> bool:
    if len(samples) < MIN_DURATION_S * sample_rate:
        return True
    rms = float(np.sqrt(np.mean(np.square(samples, dtype=np.float64))))
    return rms < SILENCE_RMS


def clip_samples(samples: np.ndarray, start: float, end: float, sample_rate: int = SAMPLE_RATE,
                 margin_s: float = CLIP_MARGIN_S) -> np.ndarray:
    """The slice [start, end] of samples, with `margin_s` padding on each side, clamped to its bounds."""
    first = max(0, round((start - margin_s) * sample_rate))
    last = min(len(samples), round((end + margin_s) * sample_rate))
    return samples[first:last]


def cut_wav(path: Path, start: float, end: float, margin_s: float = CLIP_MARGIN_S) -> bytes:
    """The slice [start, end] of a wav, with `margin_s` padding on each side, clamped to file bounds."""
    samples, rate = sf.read(path, dtype="float32", always_2d=False)
    return samples_to_wav(clip_samples(samples, start, end, rate, margin_s), rate)
