import threading
import time

from app.voice.phones import (
    WEAK_FORMS,
    EspeakPhonemizer,
    align_phones,
    from_misaki,
    ipa,
    normalize_phones,
    phone_cost,
    similarity,
    split_ipa,
    to_misaki,
    word_key,
)


def test_normalize_splits_compounds_renames_and_merges_offglides():
    assert normalize_phones(["b", "ɛɹ"]) == ["b", "ɛ", "ɹ"]
    assert normalize_phones(["s", "aɪ", "ɪ", "ŋ"]) == ["s", "aɪ", "ŋ"]
    assert normalize_phones(["b", "ɛ", "ɑːɹ"]) == ["b", "ɛ", "ɹ"]
    assert normalize_phones(["ᵻ", "ʔ", "oɪ", "i"]) == ["ɪ", "t", "ɔɪ", "iː"]
    assert normalize_phones(["n̩"]) == ["ə", "n"]


def test_cost_is_zero_for_free_pairs_and_higher_between_vowel_and_consonant():
    assert phone_cost("ð", "d") == 0
    assert phone_cost("s", "z") == 0
    assert phone_cost("ɪ", "iː") == 1
    assert phone_cost("k", "iː") == 1.5


def test_align_prefers_vowel_substitution_and_consonant_deletion():
    dist, ops = align_phones("s t ɹ ɪ k t".split(), "s t ɹ iː t".split())
    assert dist == 2
    assert ops == [("s", "s"), ("t", "t"), ("ɹ", "ɹ"), ("ɪ", "iː"), ("k", None), ("t", "t")]


def test_similarity_values_from_the_calibration():
    assert similarity("ɹ eɪ ɾ ɪ n".split(), "ɹ aɪ ɾ ɪ ŋ".split()) == 0.8
    assert similarity("ɹ oʊ".split(), "ɹ ɔː".split()) == 0.5
    assert similarity([], ["a"]) == 0.0


def test_ipa_and_misaki_notation():
    assert ipa(["s", "aɪ", "ŋ", "k"]) == "/saɪŋk/"
    assert to_misaki(["k", "ɔː", "l", "ɪ", "d"]) == "kˈɔlɪd"
    assert to_misaki(["s", "aɪ", "ŋ", "k"]) == "sˈIŋk"
    assert to_misaki(["ɹ", "aɪ", "ɾ", "ɪ", "ŋ"]) == "ɹˈITɪŋ"


def test_split_ipa_inverts_ipa():
    assert split_ipa("/zaɪŋɡ/") == ["z", "aɪ", "ŋ", "ɡ"]
    assert split_ipa("/kɑːlɪd/") == ["k", "ɑː", "l", "ɪ", "d"]
    assert split_ipa("/tʃeɪndʒ/") == ["tʃ", "eɪ", "n", "dʒ"]
    for p in (["s", "aɪ", "ŋ", "k"], ["k", "ɔː", "l", "ɪ", "d"], ["ɹ", "aɪ", "ɾ", "ɪ", "ŋ"]):
        assert split_ipa(ipa(p)) == p
    assert split_ipa("") == []


def test_from_misaki_reads_kokoros_notation_with_espeaks_symbols():
    assert from_misaki("pɹətˈæɡənɪst") == ("p", "ɹ", "ə", "t", "æ", "ɡ", "ə", "n", "ɪ", "s", "t")
    assert from_misaki("dˈOnt") == ("d", "oʊ", "n", "t")
    assert from_misaki("ʤˈʌʤ") == ("dʒ", "ʌ", "dʒ")
    assert from_misaki("Idˈiə") == ("aɪ", "d", "iː", "ə")
    assert from_misaki("ɹˈɪʔn") == ("ɹ", "ɪ", "t", "n")
    # The r in ɜɹ and əɹ without a following vowel corresponds to espeak's ɜː and ɚ (first = f ɜː s t, water = w ɔː ɾ ɚ).
    assert from_misaki("ʧˈɜɹʧ") == ("tʃ", "ɜː", "tʃ")
    assert from_misaki("wˈɔɾəɹ") == ("w", "ɔː", "ɾ", "ɚ")
    assert from_misaki("fˈIəɹ") == ("f", "aɪ", "ɚ")
    assert from_misaki("hˈɜɹi") == ("h", "ɜː", "ɹ", "iː")
    assert from_misaki("əɹˈWnd") == ("ə", "ɹ", "aʊ", "n", "d")


def test_from_misaki_gives_nothing_for_an_unknown_symbol():
    assert from_misaki("pˈi❓") == ()
    assert from_misaki("") == ()


def test_word_key_strips_edge_punctuation_and_lowercases():
    assert word_key('"Square,"') == "square"
    assert word_key("I'd") == "i'd"
    assert word_key("...") == ""
    assert word_key("market.co") == "market.co"


def test_weak_forms_cover_the_common_function_words():
    for w in ("the", "a", "to", "and", "of", "for", "our", "his", "him", "her", "had", "will"):
        assert w in WEAK_FORMS
    assert (WEAK_FORMS["his"], WEAK_FORMS["him"], WEAK_FORMS["will"]) == (("ɪ z",), ("ɪ m",), ("w ə l", "l"))
    assert (WEAK_FORMS["her"], WEAK_FORMS["had"]) == (("ɚ", "h ɚ"), ("ə d", "h ə d"))


def test_espeak_phonemizer_never_runs_two_words_at_once():
    # phonemizer reuses a single espeak backend, which is not thread-safe: analysis runs on worker threads.
    phonemizer = EspeakPhonemizer()
    active, peak, guard = [0], [0], threading.Lock()

    def fake_phonemize(words, **kwargs):
        with guard:
            active[0] += 1
            peak[0] = max(peak[0], active[0])
        time.sleep(0.01)
        with guard:
            active[0] -= 1
        return ["s|t|ɹ|ɪ|k|t"]

    phonemizer._phonemize = fake_phonemize
    threads = [threading.Thread(target=phonemizer.expected, args=(f"word{k}",)) for k in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert peak[0] == 1
    assert phonemizer.expected("word0")[0] == ("s", "t", "ɹ", "ɪ", "k", "t")


def test_espeak_phonemizer_adds_kokoros_pronunciations_after_espeaks():
    # espeak mis-stresses protagonist (PRO-ta-go-nist, with schwa on TAG) and Kokoro, the reference model, says it
    # right: what the model says also counts. espeak's form goes first (the turn aligns with it) and nothing is repeated.
    asked = []

    def reference(word):
        asked.append(word)
        return {"protagonist": ["pɹətˈæɡənɪst", "pɹˈOɾəɡənɪst", "x❓"], "her": ["hɜɹ", "hˈʌɹ"]}.get(word, [])

    phonemizer = EspeakPhonemizer(reference=reference)
    phonemizer._phonemize = lambda words, **kwargs: {
        "protagonist,": ["p|ɹ|oʊ|ɾ|ɐ|ɡ|ə|n|ɪ|s|t"], "her": ["h|ɜː"]}[words[0]]
    # They differ in oʊ/ə and ə/æ (ɾ/t is a free pair): on Kokoro's form, each can take espeak's, so
    # pro-TAG-o-nist with /oʊ/ also counts.
    assert phonemizer.expected("protagonist,") == (
        ("p", "ɹ", "oʊ", "ɾ", "ə", "ɡ", "ə", "n", "ɪ", "s", "t"),
        ("p", "ɹ", "ə", "t", "æ", "ɡ", "ə", "n", "ɪ", "s", "t"),
        ("p", "ɹ", "oʊ", "t", "æ", "ɡ", "ə", "n", "ɪ", "s", "t"),
        ("p", "ɹ", "ə", "t", "ə", "ɡ", "ə", "n", "ɪ", "s", "t"),
    )
    # After weak forms; hɜɹ matches espeak's form and is not repeated.
    assert phonemizer.expected("her") == (("h", "ɜː"), ("ɚ",), ("h", "ɚ"), ("h", "ʌ", "ɹ"))
    assert asked == ["protagonist", "her"]  # without Whisper's punctuation


def test_espeak_and_kokoro_forms_mix_only_when_they_differ_in_a_few_positions():
    forms = {"mineral": ["bˈæmʌk"], "more": ["mˈɔɹz"], "sit": ["stɪ"]}
    phonemizer = EspeakPhonemizer(reference=lambda word: forms[word])
    phonemizer._phonemize = lambda words, **kwargs: {
        "mineral": ["m|ɪ|n|ɛ|l"], "more": ["m|ɔː|ɹ"], "sit": ["s|ɪ|t"]}[words[0]]
    assert phonemizer.expected("mineral") == (("m", "ɪ", "n", "ɛ", "l"), ("b", "æ", "m", "ʌ", "k"))  # 5 different
    assert phonemizer.expected("more") == (("m", "ɔː", "ɹ"), ("m", "ɔː", "ɹ", "z"))  # different length
    # Shifted (a vowel vs. a consonant): mixing them would yield forms nobody says.
    assert phonemizer.expected("sit") == (("s", "ɪ", "t"), ("s", "t", "ɪ"))


def test_espeak_phonemizer_ignores_a_failing_reference():
    def reference(word):
        raise KeyError(word)

    phonemizer = EspeakPhonemizer(reference=reference)
    phonemizer._phonemize = lambda words, **kwargs: ["s|t|ɹ|ɪ|k|t"]
    assert phonemizer.expected("strict") == (("s", "t", "ɹ", "ɪ", "k", "t"),)
