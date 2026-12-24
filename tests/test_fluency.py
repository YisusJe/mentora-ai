import json

from app.voice.fluency import LONG_PAUSE_S, Pause, compute_fluency, is_filler
from app.voice.types import Transcript, Word


def w(text: str, start: float, end: float) -> Word:
    return Word(text, start, end, 0.9)


def test_empty_words_gives_zeros():
    f = compute_fluency([])
    assert (f.wpm, f.speaking_time, f.word_count, f.long_pauses, f.fillers) == (0.0, 0.0, 0, [], {})


def test_words_per_minute_counts_content_words():
    f = compute_fluency([w("I", 0.0, 0.3), w("like", 0.4, 0.7), w("my", 0.8, 1.1), w("job.", 1.2, 2.0)])
    assert f.word_count == 4
    assert f.speaking_time == 2.0
    assert f.wpm == 120.0


def test_fillers_are_counted_and_excluded_from_wpm():
    words = [w("Um,", 0.0, 0.3), w("I", 0.4, 0.6), w("uh", 0.7, 0.9), w("think", 1.0, 1.4), w("umm...", 1.5, 1.8), w("so.", 1.9, 3.0)]
    f = compute_fluency(words)
    assert f.fillers == {"um": 1, "uh": 1, "umm": 1}
    assert f.word_count == 3
    assert f.wpm == 60.0


def test_long_pause_detected_only_from_threshold():
    assert LONG_PAUSE_S == 1.0
    f = compute_fluency([w("So", 0.0, 0.4), w("I", 1.9, 2.2), w("was", 3.1, 3.5)])
    assert f.long_pauses == [Pause(after_word="So", start=0.4, duration=1.5)]


def test_very_short_speech_has_no_wpm():
    f = compute_fluency([w("Yes.", 0.0, 0.6)])
    assert f.wpm == 0.0
    assert f.word_count == 1


def test_to_dict_is_json_ready():
    f = compute_fluency([w("Um", 0.0, 0.2), w("hello", 1.5, 2.0)])
    data = json.loads(json.dumps(f.to_dict()))
    assert data["fillers"] == {"um": 1}
    assert data["long_pauses"][0]["after_word"] == "Um"


def test_transcript_to_dict():
    t = Transcript("Hi there", [w("Hi", 0.0, 0.2), w("there", 0.3, 0.6)])
    assert t.to_dict() == {
        "text": "Hi there",
        "words": [{"text": "Hi", "start": 0.0, "end": 0.2, "prob": 0.9}, {"text": "there", "start": 0.3, "end": 0.6, "prob": 0.9}],
    }


def test_repeated_letter_filler_variants_are_counted():
    f = compute_fluency([w("Mmm", 0.0, 0.3), w("Ummm,", 0.4, 0.7), w("uhh", 0.8, 1.0), w("hello", 1.1, 1.5)])
    assert f.fillers == {"mmm": 1, "ummm": 1, "uhh": 1}
    assert f.word_count == 1


def test_real_words_are_not_fillers():
    f = compute_fluency([w("am", 0.0, 0.2), w("me", 0.3, 0.5), w("ah-ha", 0.6, 0.9), w("hum", 1.0, 1.2), w("error", 1.3, 1.6)])
    assert f.fillers == {}


def test_is_filler_matches_the_fillers_counted_by_fluency():
    for text in ["um", "Um,", "uhh", "Ummm...", "mmm", "este", "hmm"]:
        assert is_filler(text)
    for text in ["am", "me", "hum", "error", "-", ""]:
        assert not is_filler(text)
    words = [w("Um,", 0.0, 0.3), w("uhh", 0.4, 0.6), w("error", 0.7, 1.0), w("me", 1.1, 1.3)]
    assert sum(is_filler(word.text) for word in words) == sum(compute_fluency(words).fillers.values())
