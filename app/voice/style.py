"""Companion voice style on top of Kokoro, without post-processing audio with effects (which leave echo and noise):
- pitch and expressiveness: the pitch curve predicted by Kokoro (and its range around the median) is scaled before
  the decoder generates the audio;
- question tags ("okay?", "right?"): that word is stretched and its pitch rises from start to finish;
- timbre: audio is played back faster, like a tape (clean resampling), raising formants and making her sound
  younger; pitch and speed are compensated by generating lower and slower beforehand;
- pauses: at commas and periods a silence gap is opened where Kokoro was already quiet.

What hooks into the model (`KokoroStyler`) depends on how KModel is implemented in kokoro 0.9.4 (pinned in
requirements.txt): `forward_with_tokens`, `predictor.F0Ntrain`, `predictor.duration_proj`, and `vocab`."""
from __future__ import annotations

import contextlib
from collections.abc import Collection, Iterator, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:  # torch is imported when used: reading character.yaml (VoiceStyle) must not load it
    import torch

SAMPLE_RATE = 24000
KNOBS = ("pitch", "timbre", "expressiveness", "pauses")  # adjusted in Companion Voice settings and saved per character
UNVOICED_HZ = 50.0  # below this, Kokoro predicts no voicing (voiceless consonants, silence)
COMMA_SHARE = 0.6  # comma pause relative to a period pause
COMMAS = frozenset(",;:—")
STOPS = frozenset(".?!…")
STRESS = str.maketrans("", "", "ˈˌ")
_QUIET_DB = -40.0  # below this (relative to the chunk peak) counts as silence
_HOP_S = 0.005
_SEARCH_S = 0.03  # how far outside the punctuation span to search for the point to open the pause
_FADE_S = 0.01


@dataclass(frozen=True)
class VoiceStyle:
    """Settings for companion voice (pitch in semitones, timbre in % brighter/younger, expressiveness, and pauses in
    seconds at periods) and question tags (from character.yaml). By default nothing changes."""

    pitch: float = 0.0
    timbre: float = 0.0
    expressiveness: float = 1.0
    pauses: float = 0.0
    tag_words: tuple[str, ...] = ()
    tag_rise: float = 0.0  # semitones the tag rises from start to finish
    tag_stretch: float = 1.0  # how much it stretches

    @property
    def timbre_factor(self) -> float:
        return 1.0 + self.timbre / 100.0

    @property
    def f0_ratio(self) -> float:
        """How much pitch is scaled inside Kokoro: the timbre tape raises it afterward by another `timbre_factor`."""
        return 2 ** (self.pitch / 12) / self.timbre_factor

    def pause_for(self, text: str) -> float:
        if text in STOPS:
            return self.pauses
        if text in COMMAS:
            return self.pauses * COMMA_SHARE
        return 0.0

    def knobs(self) -> dict[str, float]:
        """What is adjusted in Profile (and saved in the profile), by name (`KNOBS`)."""
        return {name: getattr(self, name) for name in KNOBS}


def tape(samples: np.ndarray, factor: float) -> np.ndarray:
    """Audio played back `factor` times faster, like a tape: pitch, formants, and speed are multiplied by `factor`.
    FFT resampling (with zero-padding against edge artifacts), without windows or overlap."""
    if abs(factor - 1.0) < 1e-6:
        return samples
    pad = 4096
    padded = np.concatenate([np.zeros(pad), samples.astype(np.float64), np.zeros(pad)])
    n_out = int(round(len(padded) / factor))
    spectrum = np.fft.rfft(padded)
    keep = min(len(spectrum), n_out // 2 + 1)
    out = np.zeros(n_out // 2 + 1, dtype=complex)
    out[:keep] = spectrum[:keep]
    taper = max(1, keep // 20)  # smooth roll-off avoids ringing at the band edge
    out[keep - taper:keep] *= np.hanning(2 * taper)[taper:]
    y = np.fft.irfft(out, n_out) * (n_out / len(padded))
    start = int(round(pad / factor))
    return y[start:start + int(round(len(samples) / factor))].astype(np.float32)


def scale_f0(f0: torch.Tensor, ratio: float, spread: float) -> torch.Tensor:
    """Pitch curve scaled by `ratio`, with its range widened (`spread` > 1) or narrowed around the median of voiced
    frames. Unvoiced frames are left untouched."""
    import torch

    voiced = f0 > UNVOICED_HZ
    if (ratio == 1.0 and spread == 1.0) or not voiced.any():
        return f0
    center = f0[voiced].median()
    scaled = center * ratio * torch.pow(torch.clamp(f0, min=1.0) / center, spread)
    return torch.where(voiced, scaled, f0)


def tag_spans(symbols: Sequence[str], tags: Collection[str]) -> list[tuple[int, int]]:
    """Positions (first, last) of question tags: the word right before each "?" whose phonemes (without stress) are
    in `tags`, if it follows a comma or starts the sentence ("..., okay?", "Okay?"). In a real question
    ("Is that okay?", "yes or no?") it is not a tag and stays as Kokoro says it. `symbols` is the symbol at each
    position of input_ids ("" for padding)."""
    spans = []
    for q, symbol in enumerate(symbols):
        if symbol != "?" or not tags:
            continue
        start = q
        while start > 0 and symbols[start - 1] and symbols[start - 1] != " " \
                and symbols[start - 1] not in COMMAS | STOPS:
            start -= 1
        before = start - 1
        if before >= 0 and symbols[before] == " ":
            before -= 1
        alone = before < 0 or not symbols[before] or symbols[before] in COMMAS | STOPS
        if alone and start < q and "".join(symbols[start:q]).translate(STRESS) in tags:
            spans.append((start, q - 1))
    return spans


def rise_word(f0: torch.Tensor, start: int, end: int, semitones: float) -> torch.Tensor:
    """The curve for frames [start, end) is replaced by a rise of `semitones` from the word's starting pitch, from its
    first to its last voiced frame (so a question Kokoro speaks falling rises instead). Unvoiced frames are left
    untouched. Returns a copy."""
    import torch

    segment = f0[..., start:end]
    voiced = segment > UNVOICED_HZ
    index = torch.nonzero(voiced.reshape(-1)).reshape(-1)
    if len(index) < 2:
        return f0
    first, last = int(index[0]), int(index[-1])
    base = segment.reshape(-1)[first]
    t = ((torch.arange(segment.shape[-1], device=f0.device) - first) / (last - first)).clamp(0, 1)
    target = base * torch.pow(2.0, semitones * t / 12).to(f0.dtype)
    out = f0.clone()
    out[..., start:end] = torch.where(voiced, target, segment)
    return out


def pause_marks(tokens: Sequence, style: VoiceStyle, factor: float, last: bool
                ) -> tuple[list[tuple[float, float, float]], float]:
    """Where to lengthen pauses in a Kokoro chunk: (start, end, requested pause) for each comma or period, in seconds of
    the audio already sped up by timbre, plus the pause at the end of the chunk if it is not the last. Consecutive
    marks ("...", "?!", which misaki splits) become a single pause, the largest. The end of the text is never lengthened."""
    groups: list[list] = []  # [start, end, pause, index of last mark]
    for i, token in enumerate(tokens):
        target = style.pause_for(getattr(token, "text", "") or "")
        if target <= 0 or token.start_ts is None:
            continue
        end = token.end_ts if token.end_ts is not None else token.start_ts
        if groups and groups[-1][3] == i - 1:
            groups[-1] = [groups[-1][0], end, max(groups[-1][2], target), i]
        else:
            groups.append([token.start_ts, end, target, i])
    marks: list[tuple[float, float, float]] = []
    tail = 0.0
    for start, end, target, index in groups:
        if index == len(tokens) - 1:
            tail = 0.0 if last else target
        else:
            marks.append((start / factor, end / factor, target))
    return marks, tail


def _frame_db(samples: np.ndarray, hop: int) -> np.ndarray:
    frames = len(samples) // hop
    if frames == 0:
        return np.zeros(0)
    rms = np.sqrt(np.mean(samples[:frames * hop].reshape(frames, hop).astype(np.float64) ** 2, axis=1))
    return 20 * np.log10(rms / (rms.max() + 1e-12) + 1e-12)


def insert_pauses(samples: np.ndarray, marks: Sequence[tuple[float, float, float]], tail: float = 0.0
                  ) -> tuple[np.ndarray, list[tuple[float, float]]]:
    """Open pauses: for each mark, find the quietest point in its punctuation span (±30 ms: Kokoro's timestamps are
    approximate, and farther away is already the next word, with its own short silences like a "t") and, if the silence
    already there is shorter than requested, insert zeros to fill it. If Kokoro did not pause at that punctuation,
    the gap is opened anyway at that word boundary. Each gap gets a fade on each side so there are no clicks. The
    trailing pause (`tail`) also subtracts any silence already at the end. Returns the audio and insertions (second in
    original audio, seconds added), to shift timestamps."""
    hop = int(_HOP_S * SAMPLE_RATE)
    db = _frame_db(samples, hop)
    cuts: dict[int, float] = {}
    for start_s, end_s, target in marks:
        lo = max(0, int((start_s - _SEARCH_S) / _HOP_S))
        hi = min(len(db), int((end_s + _SEARCH_S) / _HOP_S) + 1)
        if hi <= lo:
            continue
        k = lo + int(np.argmin(db[lo:hi]))
        added = target - _quiet_run(db, k) * _HOP_S
        if added > 1e-3:
            at = k * hop + hop // 2
            cuts[at] = max(cuts.get(at, 0.0), added)
    if tail > 0:
        trailing = 0
        while trailing < len(db) and db[len(db) - 1 - trailing] < _QUIET_DB:
            trailing += 1
        if tail - trailing * _HOP_S > 1e-3:
            cuts[len(samples)] = tail - trailing * _HOP_S
    if not cuts:
        return samples, []
    fade = int(_FADE_S * SAMPLE_RATE)
    pieces, previous = [], 0
    for at, added in sorted(cuts.items()):
        piece = samples[previous:at].astype(np.float32)  # astype copies: original is untouched
        if previous > 0:
            _fade(piece, fade, rising=True)
        if at < len(samples):
            _fade(piece, fade, rising=False)
        pieces += [piece, np.zeros(int(added * SAMPLE_RATE), dtype=np.float32)]
        previous = at
    rest = samples[previous:].astype(np.float32)
    _fade(rest, fade, rising=True)
    pieces.append(rest)
    return np.concatenate(pieces), [(at / SAMPLE_RATE, added) for at, added in sorted(cuts.items())]


def _quiet_run(db: np.ndarray, k: int) -> int:
    """How many consecutive silent frames surround frame k (0 if k is not silent)."""
    if db[k] >= _QUIET_DB:
        return 0
    a = b = k
    while a > 0 and db[a - 1] < _QUIET_DB:
        a -= 1
    while b + 1 < len(db) and db[b + 1] < _QUIET_DB:
        b += 1
    return b - a + 1


def _fade(piece: np.ndarray, length: int, rising: bool) -> None:
    """Fade-in (rising) or fade-out, in place; on a short piece, at most half of it."""
    n = min(length, len(piece) // 2)
    if n == 0:
        return
    ramp = np.linspace(0.0, 1.0, n, dtype=np.float32)
    if rising:
        piece[:n] *= ramp
    else:
        piece[-n:] *= ramp[::-1]


def shift_time(t: float | None, inserted: Sequence[tuple[float, float]]) -> float | None:
    """A timestamp from the original audio in the pause-opened audio."""
    if t is None:
        return None
    return t + sum(added for at, added in inserted if t > at)


class KokoroStyler:
    """Hooks style inside KModel. Only acts while a style is active (`active`), and the synthesizer activates it while
    holding Kokoro's lock. `forward_with_tokens` stretches question tags (per-symbol speed: Kokoro divides duration by
    `speed`, which accepts a tensor), a hook on `duration_proj` stores each symbol's duration, and `F0Ntrain` scales
    pitch and raises tags."""

    def __init__(self, model) -> None:
        import torch

        self._symbols = {index: symbol for symbol, index in model.vocab.items()}
        self._style: VoiceStyle | None = None
        self._tags: Collection[str] = ()
        self._spans: list[tuple[int, int]] = []
        self._speed: float | torch.Tensor = 1.0
        self._durations: torch.Tensor | None = None
        predictor = model.predictor
        forward_with_tokens = model.forward_with_tokens
        f0ntrain = predictor.F0Ntrain

        def styled_forward(input_ids, ref_s, speed=1):
            if self._style is None:
                return forward_with_tokens(input_ids, ref_s, speed)
            style = self._style
            self._spans, self._durations = [], None
            if style.tag_rise or style.tag_stretch != 1.0:
                self._spans = tag_spans([self._symbols.get(int(i), "") for i in input_ids[0]], self._tags)
            if self._spans and style.tag_stretch != 1.0:
                per_symbol = torch.full(input_ids.shape, float(speed), device=input_ids.device)
                for first, last in self._spans:
                    per_symbol[0, first:last + 1] = float(speed) / style.tag_stretch
                speed = per_symbol
            self._speed = speed
            return forward_with_tokens(input_ids, ref_s, speed)

        def keep_durations(_module, _inputs, output):
            if self._style is not None and self._spans:
                self._durations = torch.round(torch.sigmoid(output).sum(-1) / self._speed).clamp(min=1).long()[0]

        def styled_f0(x, s):
            f0, noise = f0ntrain(x, s)
            if self._style is None:
                return f0, noise
            style = self._style
            f0 = scale_f0(f0, style.f0_ratio, style.expressiveness)
            if self._spans and style.tag_rise and self._durations is not None:
                ends = torch.cumsum(self._durations, 0)
                per_unit = f0.shape[-1] / int(ends[-1])
                for first, last in self._spans:
                    a = int(round(int(ends[first - 1]) * per_unit)) if first > 0 else 0
                    b = int(round(int(ends[last]) * per_unit))
                    f0 = rise_word(f0, a, b, style.tag_rise)
            return f0, noise

        predictor.duration_proj.register_forward_hook(keep_durations)
        predictor.F0Ntrain = styled_f0
        model.forward_with_tokens = styled_forward

    @contextlib.contextmanager
    def active(self, style: VoiceStyle, tags: Collection[str]) -> Iterator[None]:
        """Apply `style` to everything generated inside; `tags` are the phonemes (without stress) of its question tags."""
        self._style, self._tags = style, tags
        try:
            yield
        finally:
            self._style, self._tags, self._spans, self._durations = None, (), [], None
