from app.voice.visemes import TimedWord, viseme_of, viseme_timeline


def test_each_symbol_gets_an_equal_share_of_the_word():
    # Stress and length marks are not symbols: "hˈæt" is three (h, æ, t).
    assert viseme_timeline([TimedWord("hˈæt", 0.0, 0.3)]) == [(0.0, 0.1, "ih"), (0.1, 0.2, "aa"), (0.2, 0.3, "ih")]


def test_bilabials_close_the_mouth():
    assert viseme_timeline([TimedWord("mˈi", 0.0, 0.2)]) == [(0.0, 0.1, "sil"), (0.1, 0.2, "ih")]


def test_equal_neighbours_merge():
    assert viseme_timeline([TimedWord("sɪt", 1.0, 1.3)]) == [(1.0, 1.3, "ih")]


def test_offset_shifts_every_segment():
    assert viseme_timeline([TimedWord("hˈæt", 0.0, 0.3)], offset=2.0) == [
        (2.0, 2.1, "ih"), (2.1, 2.2, "aa"), (2.2, 2.3, "ih")]


def test_words_without_time_or_phonemes_are_skipped():
    words = [TimedWord("", 0.0, 0.2), TimedWord("hi", None, None), TimedWord("hi", 0.5, 0.5)]
    assert viseme_timeline(words) == []


def test_diphthongs_and_rounded_vowels():
    assert viseme_of("I") == "aa"  # aɪ
    assert viseme_of("A") == "ee"  # eɪ
    assert viseme_of("O") == "oh"  # oʊ
    assert viseme_of("ʊ") == "ou"
    assert viseme_of("k") == "ih"  # any consonant leaves the mouth half-open


def test_punctuation_keeps_the_mouth_closed():
    words = [TimedWord("hˈæt", 0.0, 0.3), TimedWord(",", 0.3, 0.6), TimedWord("mˈi", 0.6, 0.9),
             TimedWord("?!", 0.9, 1.2)]
    segments = viseme_timeline(words)
    assert all(not (0.3 <= start < 0.6) and start < 0.9 for start, _end, _v in segments)
    assert segments[-1] == (0.75, 0.9, "ih")
