import pytest

from app.coach.correction import TranscriptChange, corrected_words
from app.voice.types import Word
from tests.helpers import FakeSTT


def whisper(text):
    return FakeSTT(text).transcribe(None).words


def test_a_replaced_word_takes_the_timing_of_the_heard_one():
    heard = whisper("eggs with red and")
    words, changes = corrected_words(heard, "eggs with bread and")
    assert [w.text for w in words] == ["eggs", "with", "bread", "and"]
    assert (words[2].start, words[2].end, words[2].prob) == (1.0, 1.4, 1.0)
    assert words[0] == heard[0]
    assert changes == [TranscriptChange("red", "bread", (2,), (2,), 1.0, 1.4)]


def test_several_heard_words_for_one_meant_word_share_their_window():
    words, [change] = corrected_words(whisper("I call it done"), "I called done")
    assert (words[1].text, words[1].start, words[1].end) == ("called", 0.5, 1.4)
    assert (change.heard, change.meant, change.heard_indices, change.meant_indices) == ("call it", "called", (1, 2), (1,))


def test_one_heard_word_for_two_meant_words_splits_its_window():
    words, _ = corrected_words(whisper("I wanna go"), "I want to go")
    assert [(w.text, w.start, w.end) for w in words[1:3]] == [
        ("want", 0.5, pytest.approx(0.7)), ("to", pytest.approx(0.7), pytest.approx(0.9))]


def test_an_added_word_takes_the_gap_between_its_neighbours():
    words, [change] = corrected_words(whisper("eggs red"), "eggs with red")
    assert (words[1].start, words[1].end) == (0.4, 0.5)
    assert change == TranscriptChange("", "with", (), (1,), 0.4, 0.5)


def test_an_added_first_word_gets_an_empty_window_at_the_start():
    _, [change] = corrected_words(whisper("red"), "some red")  # "red" starts at 0.0
    assert (change.start, change.end) == (0.0, 0.0)


def test_a_removed_word_is_a_change_without_new_words():
    words, [change] = corrected_words(whisper("uh eggs"), "eggs")
    assert [w.text for w in words] == ["eggs"]
    assert change == TranscriptChange("uh", "", (0,), (), 0.0, 0.4)


def test_case_and_punctuation_are_not_changes_but_are_kept():
    words, changes = corrected_words(whisper("eggs with red"), "Eggs, with red.")
    assert changes == []
    assert [w.text for w in words] == ["Eggs,", "with", "red."]


def test_a_token_of_only_punctuation_is_not_a_change_but_is_kept():
    # "red ." is not a new word: the period attaches to the previous word (or to the next one if it comes first).
    words, changes = corrected_words(whisper("eggs with red"), "eggs with red .")
    assert changes == []
    assert [w.text for w in words] == ["eggs", "with", "red."]
    assert words[2] == Word("red.", 1.0, 1.4, 0.9)
    words, changes = corrected_words(whisper("eggs red bread"), "¿ eggs red , bread")
    assert changes == []
    assert [w.text for w in words] == ["¿eggs", "red,", "bread"]


def test_a_whisper_word_of_only_punctuation_takes_no_part():
    words, changes = corrected_words(whisper("eggs — red"), "eggs red")
    assert changes == []
    assert [w.text for w in words] == ["eggs", "red"]
    words, [change] = corrected_words(whisper("eggs — red"), "eggs — bread")
    assert [w.text for w in words] == ["eggs—", "bread"]
    assert change == TranscriptChange("red", "bread", (2,), (1,), 1.0, 1.4)


def test_an_added_word_after_a_whisper_punctuation_takes_the_gap_before_the_next_word():
    _, [change] = corrected_words(whisper("eggs — red"), "eggs — with red")
    assert change == TranscriptChange("", "with", (), (1,), 0.9, 1.0)  # between "—" (0.5–0.9) and "red" (1.0)


def test_a_text_of_only_punctuation_is_still_a_change():
    words, [change] = corrected_words(whisper("eggs"), ".")
    assert [w.text for w in words] == ["."]
    assert (change.heard, change.meant) == ("eggs", ".")
