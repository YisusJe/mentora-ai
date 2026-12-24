import types

import numpy as np
import pytest
import torch

from app.voice.style import (SAMPLE_RATE, KokoroStyler, VoiceStyle, insert_pauses, pause_marks, rise_word,
                             scale_f0, shift_time, tag_spans, tape)

SR = SAMPLE_RATE


def tone(seconds: float, hz: float = 200.0) -> np.ndarray:
    t = np.arange(int(seconds * SR)) / SR
    return (0.5 * np.sin(2 * np.pi * hz * t)).astype(np.float32)


def test_neutral_style_changes_nothing():
    style = VoiceStyle()
    assert (style.timbre_factor, style.f0_ratio, style.expressiveness) == (1.0, 1.0, 1.0)
    assert style.pause_for(".") == style.pause_for(",") == 0.0


def test_style_ratio_compensates_the_timbre_and_commas_pause_less_than_stops():
    style = VoiceStyle(pitch=12.0, timbre=25.0, pauses=0.5)
    assert style.timbre_factor == pytest.approx(1.25)
    assert style.f0_ratio == pytest.approx(2.0 / 1.25)  # tape raises pitch another 25%: generate lower
    assert style.pause_for(".") == style.pause_for("?") == 0.5
    assert style.pause_for(",") == pytest.approx(0.3)
    assert style.pause_for("okay") == 0.0
    assert style.knobs() == {"pitch": 12.0, "timbre": 25.0, "expressiveness": 1.0, "pauses": 0.5}


def test_tape_plays_faster_and_higher_like_a_tape():
    x = tone(1.0, 200.0)
    y = tape(x, 1.25)
    assert len(y) == round(SR / 1.25)
    spectrum = np.abs(np.fft.rfft(y))
    assert np.fft.rfftfreq(len(y), 1 / SR)[spectrum.argmax()] == pytest.approx(250.0, abs=2.0)
    assert y.dtype == np.float32
    assert tape(x, 1.0) is x


def test_scale_f0_raises_and_widens_around_the_median_of_the_voiced_frames():
    f0 = torch.tensor([[0.0, 100.0, 200.0, 400.0, 30.0]])
    assert scale_f0(f0, 2.0, 1.0).tolist() == [[0.0, 200.0, 400.0, 800.0, 30.0]]
    assert scale_f0(f0, 1.0, 2.0).tolist() == [[0.0, 50.0, 200.0, 800.0, 30.0]]
    assert scale_f0(f0, 1.0, 1.0) is f0
    silent = torch.zeros(1, 4)
    assert scale_f0(silent, 2.0, 1.5).tolist() == silent.tolist()


def symbols(ps: str) -> list[str]:
    """Like Kokoro's input_ids: padding at the start and end."""
    return [""] + list(ps) + [""]


def test_tag_spans_find_the_tags_right_before_a_question_mark():
    ps = "dˈOnt kˈip mˌi wˈATɪŋ, ˌOkˈA? ˌIl bi ɹˈIt hˈɪɹ, ɹˈIt?"
    tags = {"OkA", "ɹIt"}
    okay = 1 + ps.index("ˌOkˈA")
    right = 1 + ps.rindex("ɹˈIt")
    assert tag_spans(symbols(ps), tags) == [(okay, okay + 4), (right, right + 3)]  # not "right here": not a tag question


def test_tag_spans_ignore_other_questions_and_statements():
    assert tag_spans(symbols("wˈI dˈu ju kˈɛɹ?"), {"OkA"}) == []
    assert tag_spans(symbols("ˌOkˈA."), {"OkA"}) == []
    assert tag_spans(symbols("ˌOkˈA?"), set()) == []


def test_rise_word_glides_the_voiced_frames_up_from_where_the_word_starts():
    f0 = torch.tensor([[200.0, 220.0, 180.0, 0.0, 150.0, 160.0, 0.0, 0.0]])
    out = rise_word(f0, 1, 8, 12.0)
    expected = [200.0, 220.0, 220 * 2 ** 0.25, 0.0, 220 * 2 ** 0.75, 440.0, 0.0, 0.0]
    assert out[0].tolist() == pytest.approx(expected, rel=1e-4)
    assert f0[0, 2] == 180.0  # does not mutate the original


def test_rise_word_needs_two_voiced_frames():
    f0 = torch.tensor([[0.0, 200.0, 0.0]])
    assert rise_word(f0, 0, 3, 12.0).tolist() == f0.tolist()


def tok(text: str, start: float | None, end: float | None, phonemes: str = ""):
    return types.SimpleNamespace(text=text, phonemes=phonemes or text, start_ts=start, end_ts=end)


def test_pause_marks_skip_the_end_of_the_text_and_pause_between_chunks():
    tokens = [tok("Oh", 0.0, 0.2), tok(",", 0.2, 0.25), tok("please", 0.25, 0.6), tok(".", 0.6, 0.62)]
    style = VoiceStyle(pauses=0.5)
    assert pause_marks(tokens, style, factor=1.0, last=True) == ([(0.2, 0.25, 0.3)], 0.0)
    marks, tail = pause_marks(tokens, style, factor=2.0, last=False)
    assert marks == [(0.1, 0.125, 0.3)] and tail == 0.5  # timings in the already sped-up audio
    assert pause_marks(tokens, VoiceStyle(), factor=1.0, last=False) == ([], 0.0)
    assert pause_marks([tok(",", None, None)], style, 1.0, last=False) == ([], 0.0)


def test_insert_pauses_opens_silence_at_the_quiet_point_up_to_the_target():
    audio = np.concatenate([tone(0.3), np.zeros(int(0.05 * SR), np.float32), tone(0.3)])
    out, inserted = insert_pauses(audio, [(0.29, 0.31, 0.3)])
    assert len(inserted) == 1
    at, added = inserted[0]
    assert 0.3 <= at <= 0.35
    assert added == pytest.approx(0.25, abs=0.006)  # 0.3 requested minus the 0.05 already present
    assert len(out) == len(audio) + int(added * SR)
    assert not out[int(0.31 * SR):int(0.55 * SR)].any()
    assert out.dtype == np.float32


def test_insert_pauses_leaves_long_enough_pauses_and_adds_the_tail():
    audio = np.concatenate([tone(0.3), np.zeros(int(0.5 * SR), np.float32), tone(0.3)])
    out, inserted = insert_pauses(audio, [(0.29, 0.31, 0.3)], tail=0.2)
    assert inserted == [(len(audio) / SR, 0.2)]
    assert len(out) == len(audio) + int(0.2 * SR)


def test_shift_time_moves_what_comes_after_each_insertion():
    inserted = [(0.5, 0.2), (1.0, 0.3)]
    assert shift_time(0.4, inserted) == 0.4
    assert shift_time(0.5, inserted) == 0.5  # what ends right where the pause opens does not shift
    assert shift_time(0.6, inserted) == pytest.approx(0.8)
    assert shift_time(1.2, inserted) == pytest.approx(1.7)
    assert shift_time(None, inserted) is None


class FakeKModel:
    """What the style uses from KModel 0.9.4: `vocab`, `predictor.duration_proj` (a module: each symbol's duration is
    the sum of its sigmoids), `predictor.F0Ntrain`, and `forward_with_tokens`, called like Kokoro. Each symbol lasts
    4 units at speed 1 and predicted pitch is 200 Hz in all frames (two per unit)."""

    vocab = {s: i for i, s in enumerate(" ,.?!ˈˌabdeiknoptwɪŋAIOTɹ", start=1)}

    def __init__(self) -> None:
        self.predictor = types.SimpleNamespace(duration_proj=torch.nn.Identity(), F0Ntrain=self._f0ntrain)
        self.f0 = None
        self.speed = None
        self.pred_dur = None

    def _f0ntrain(self, en, s):
        frames = en.shape[-1] * 2
        return torch.full((1, frames), 200.0), torch.zeros(1, frames)

    def forward_with_tokens(self, input_ids, ref_s, speed=1):
        logits = torch.full((1, input_ids.shape[1], 50), -20.0)
        logits[..., :4] = 20.0
        duration = torch.sigmoid(self.predictor.duration_proj(logits)).sum(axis=-1) / speed
        pred_dur = torch.round(duration).clamp(min=1).long().squeeze()
        self.f0, _n = self.predictor.F0Ntrain(torch.zeros(1, 8, int(pred_dur.sum())), None)
        self.speed, self.pred_dur = speed, pred_dur
        return torch.zeros(int(pred_dur.sum()) * 600), pred_dur


def ids(model: FakeKModel, ps: str) -> torch.LongTensor:
    return torch.LongTensor([[0] + [model.vocab[p] for p in ps] + [0]])


def test_styler_scales_the_pitch_only_while_a_style_is_active():
    model = FakeKModel()
    styler = KokoroStyler(model)
    model.forward_with_tokens(ids(model, "nˈO"), None, 1.0)
    assert model.f0.unique().tolist() == [200.0]
    with styler.active(VoiceStyle(pitch=12.0), set()):
        model.forward_with_tokens(ids(model, "nˈO"), None, 1.0)
    assert model.f0.unique().tolist() == [400.0]
    model.forward_with_tokens(ids(model, "nˈO"), None, 1.0)
    assert model.f0.unique().tolist() == [200.0]


def test_styler_generates_lower_to_leave_room_for_the_timbre():
    model = FakeKModel()
    styler = KokoroStyler(model)
    with styler.active(VoiceStyle(timbre=25.0), set()):
        model.forward_with_tokens(ids(model, "nˈO"), None, 1.0)
    assert model.f0.unique().tolist() == [pytest.approx(160.0)]


def test_styler_stretches_and_raises_the_question_tag():
    model = FakeKModel()
    styler = KokoroStyler(model)
    ps = "wˈATɪŋ, ˌOkˈA?"
    start = 1 + ps.index("ˌOkˈA")
    end = start + 4
    style = VoiceStyle(tag_words=("okay",), tag_rise=12.0, tag_stretch=2.0)
    with styler.active(style, {"OkA"}):
        model.forward_with_tokens(ids(model, ps), None, 1.0)
    dur = model.pred_dur.tolist()
    assert dur[start:end + 1] == [8] * 5 and dur[:start] == [4] * start and dur[end + 1:] == [4, 4]
    first, last = sum(dur[:start]) * 2, sum(dur[:end + 1]) * 2  # frames of "okay"
    f0 = model.f0[0].tolist()
    assert f0[:first] == [200.0] * first and f0[last:] == [200.0] * (len(f0) - last)
    assert f0[first] == pytest.approx(200.0) and f0[last - 1] == pytest.approx(400.0)
    assert all(a < b for a, b in zip(f0[first:last - 1], f0[first + 1:last]))  # rises monotonically


def test_tags_count_only_after_a_comma_or_at_the_start_of_a_sentence():
    assert tag_spans(symbols("ɪz ðˈæt ˌOkˈA?"), {"OkA"}) == []  # a real question, not a tag
    assert tag_spans(symbols("jˈɛs ɔɹ nˈO?"), {"nO"}) == []
    assert tag_spans(symbols("ˌOkˈA?"), {"OkA"}) == [(1, 5)]
    fine = "fˈIn. ˌOkˈA?"
    start = 1 + fine.index("ˌOkˈA")
    assert tag_spans(symbols(fine), {"OkA"}) == [(start, start + 4)]


def test_pause_marks_merge_repeated_punctuation_into_one_pause():
    tokens = [tok("Wait", 0.0, 0.3), tok(".", 0.3, 0.32), tok(".", 0.32, 0.34), tok(".", 0.34, 0.36),
              tok("really", 0.36, 0.7), tok("?", 0.7, 0.72), tok("!", 0.72, 0.74), tok("fine", 0.74, 1.0),
              tok(",", 1.0, 1.02), tok("okay", 1.02, 1.3), tok("?", 1.3, 1.32), tok("!", 1.32, 1.34)]
    style = VoiceStyle(pauses=0.5)
    marks, tail = pause_marks(tokens, style, factor=1.0, last=True)
    assert marks == [(0.3, 0.36, 0.5), (0.7, 0.74, 0.5), (1.0, 1.02, pytest.approx(0.3))] and tail == 0.0
    assert pause_marks(tokens, style, factor=1.0, last=False)[1] == 0.5  # trailing "?!": one pause


def test_insert_pauses_never_cuts_into_the_next_word():
    # Kokoro did not go silent on the comma (0.30-0.32) and the next word has a short silence (a "t") at 0.38-0.40.
    audio = np.concatenate([tone(0.38), np.zeros(int(0.02 * SR), np.float32), tone(0.3)])
    _out, inserted = insert_pauses(audio, [(0.30, 0.32, 0.2)])
    at, added = inserted[0]
    assert 0.27 <= at <= 0.35 and added == pytest.approx(0.2)


def test_every_piece_after_a_pause_fades_in():
    audio = tone(1.0)
    out, inserted = insert_pauses(audio, [(0.3, 0.32, 0.2), (0.6, 0.62, 0.2)])
    for at, added in inserted:
        after = int(round((shift_time(at + 1e-9, inserted)) * SR))  # first sample after the gap
        assert abs(out[after]) < 0.01 and np.abs(out[after:after + 24]).max() < 0.2  # starts in silence and ramps up


def test_tail_counts_the_silence_already_at_the_end():
    audio = np.concatenate([tone(0.3), np.zeros(int(0.2 * SR), np.float32)])
    out, inserted = insert_pauses(audio, [], tail=0.35)
    assert inserted[0][1] == pytest.approx(0.15, abs=0.006)
    assert len(out) == len(audio) + int(inserted[0][1] * SR)
