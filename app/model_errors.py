"""Failures from local models (Whisper, phonemes, Kokoro), shared by `main.py` and the routers."""
from __future__ import annotations

import logging

from fastapi import HTTPException

from app.i18n import DEFAULT_LOCALE, t

log = logging.getLogger("app.main")

ANALYSIS_FAILED_KEY = "model.analysis_failed"
AUDIO_FAILED_KEY = "model.audio_failed"
# Kept for callers in other routers that import ANALYSIS_FAILED / AUDIO_FAILED directly.
ANALYSIS_FAILED = ANALYSIS_FAILED_KEY
AUDIO_FAILED = AUDIO_FAILED_KEY


def _failure_label(what: str, *, locale: str | None = None) -> str:
    if what == ANALYSIS_FAILED_KEY:
        return t("model.analysis_failed", locale=locale)
    if what == AUDIO_FAILED_KEY:
        return t("model.audio_failed", locale=locale)
    return what


def model_failure(what: str, exc: Exception) -> HTTPException:
    """Log a local model failure (e.g., GPU out of memory) and return a localized 503.

    Called from inside `except`.
    """
    log.exception("%s", _failure_label(what, locale=DEFAULT_LOCALE))
    reason = str(exc).rstrip(".") or type(exc).__name__
    return HTTPException(status_code=503, detail=f"{_failure_label(what)}: {reason}.")
