"""Transcription with faster-whisper (GPU, with CPU fallback)."""
from __future__ import annotations

import logging

import numpy as np

from app.i18n import WarningSpec, warning
from app.voice.types import Transcript, Word

log = logging.getLogger(__name__)

# A prompt containing fillers makes Whisper keep them instead of stripping them.
FILLER_PROMPT = "Umm, let me think, uh... So, hmm, I was, like, working on it, you know."


def whisper_prompt(vocabulary: list[str] | None) -> str:
    """Filler prompt embedding topic vocabulary (so Whisper gets names right and preserves fillers)."""
    if not vocabulary:
        return FILLER_PROMPT
    return f"Umm, so, uh, {', '.join(vocabulary)}... hmm, let me think, uh, I was, like, working on it, you know."


class WhisperTranscriber:
    def __init__(self, model_name: str = "large-v3-turbo", device: str = "cuda") -> None:
        self.warning: WarningSpec | None = None
        try:
            self._model = self._load(model_name, device)
            self.device = device
        except Exception as exc:
            if device == "cpu":
                raise
            log.warning("Whisper could not use %s (%s); falling back to CPU.", device, exc)
            self._model = self._load(model_name, "cpu")
            self.device = "cpu"
            self.warning = warning("voice.whisper_cpu")

    @staticmethod
    def _load(model_name: str, device: str):
        if device == "cuda":
            import torch  # noqa: F401  load the CUDA/cuDNN DLLs that ctranslate2 needs on Windows
        from faster_whisper import WhisperModel

        model = WhisperModel(model_name, device=device, compute_type="float16" if device == "cuda" else "int8")
        # Warmup: CUDA failures show up on the first inference, not at load time.
        segments, _ = model.transcribe(np.zeros(16000, dtype=np.float32), language="en")
        list(segments)
        return model

    def transcribe(self, samples: np.ndarray, vocabulary: list[str] | None = None) -> Transcript:
        segments, _info = self._model.transcribe(
            samples, language="en", word_timestamps=True, vad_filter=True,
            initial_prompt=whisper_prompt(vocabulary), condition_on_previous_text=False, beam_size=5,
        )
        texts: list[str] = []
        words: list[Word] = []
        for segment in segments:
            if segment.text.strip():
                texts.append(segment.text.strip())
            for word in segment.words or []:
                words.append(Word(word.word.strip(), round(word.start, 2), round(word.end, 2), round(word.probability, 3)))
        return Transcript(" ".join(texts), words)
