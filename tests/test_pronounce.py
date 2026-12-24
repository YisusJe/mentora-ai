import numpy as np
import pytest

from app.coach.catalog import load_catalog
from app.coach.correction import corrected_words
from app.voice.phones import split_ipa, word_key
from app.voice.pronounce import (
    MAX_ISSUES_PER_TURN,
    Issue,
    Phone,
    analyze_turn,
    assign_phones,
    best_classification,
    chunk_bounds,
    classify_word,
    evaluate_word,
    reanalyze_turn,
    verify_misheard,
)
from app.voice.types import Word
from tests.helpers import FakePhonemizer, FakeSTT, fake_pronouncer, timed_phones

EGGS = "eggs with red"


def whisper(text):
    return FakeSTT(text).transcribe(None).words


def run(word, expected, produced):
    return classify_word(word, expected.split(), produced.split(), load_catalog())


def test_initial_consonant_only_counts_in_corrections():
    catalog = load_catalog()
    expected, produced = ("b", "ɹ", "ɛ", "d"), ("ɹ", "ɛ", "d")
    assert classify_word("bread", expected, produced, catalog) == ([], 1)
    assert classify_word("bread", expected, produced, catalog, corrections=True) == (
        [Issue("initial_consonant", "b", "")], 0)


def test_initial_consonant_never_fires_outside_corrections():
    words = [Word("eggs", 0.0, 0.4, 0.9), Word("with", 0.5, 0.9, 0.9), Word("bread", 1.0, 1.4, 0.9)]
    phones = timed_phones(words, ["ɛ ɡ z", "w ɪ ð", "ɹ ɛ d"])
    analysis = analyze_turn(words, phones, load_catalog(), FakePhonemizer(), ())
    assert analysis.issues == ()
    heard = [Word("eggs", 0.0, 0.4, 0.9), Word("with", 0.5, 0.9, 0.9), Word("red", 1.0, 1.4, 0.9)]
    heard_phones = timed_phones(heard, ["ɛ ɡ z", "w ɪ ð", "ɹ ɛ d"])
    turn = analyze_turn(heard, heard_phones, load_catalog(), FakePhonemizer(), ())
    check = verify_misheard(turn, "red", "bread", load_catalog(), FakePhonemizer())
    assert check.verdict == "not_pronunciation"  # Coach: as today
    result = evaluate_word("bread", heard, heard_phones, load_catalog(), FakePhonemizer(), sentence="eggs with bread")
    assert result.verdict == "unclear"  # practice attempt: as today, never a fail


@pytest.mark.parametrize("word, expected, produced, categories, unexplained", [
    ("strict", "s t ɹ ɪ k t", "s t ɹ iː t", ["short_i", "final_consonant"], 0),
    ("sync", "s ɪ ŋ k", "z aɪ ŋ ɡ", ["short_i"], 0),
    ("bearer", "b ɛ ɹ ɚ", "b ɛ", ["omitted_syllable"], 0),
    ("called", "k ɔː l d", "k ɑː l ɪ d", ["ed_ending"], 0),
    ("written", "ɹ ɪ t ə n", "ɹ eɪ ɾ ɪ n", [], 1),
    ("row", "ɹ oʊ", "ɹ oʊ", [], 0),
    ("PHP", "p iː eɪ tʃ p iː", "b iː tʃ p iː", ["p_b"], 0),
])
def test_classify_the_session_8_cases(word, expected, produced, categories, unexplained):
    issues, count = run(word, expected, produced)
    assert [i.category for i in issues] == categories
    assert count == unexplained
    if word == "bearer":
        assert issues[0].expected == "ɹɚ"
    if word == "called":
        assert issues[0].produced == "ɪd"


def test_rules_run_before_free_pairs():
    issues, count = run("the", "ð ə", "d ə")
    assert [i.category for i in issues] == ["th"]
    assert count == 0


def test_vowel_rules_skip_vowel_sequences():
    issues, count = run("React", "ɹ ɪ æ k t", "ɹ iː æ k t")
    assert issues == [] and count == 0


def test_omitted_syllable_needs_two_phones_or_the_word_end():
    issues, _ = run("security", "s ɪ k j ʊ ɹ ɹ ɪ ɾ iː", "s ə k j ɜː ɹ ɪ ɾ iː")
    assert "omitted_syllable" not in [i.category for i in issues]
    issues, count = run("real", "ɹ iː ə l", "ɹ iː l")
    assert issues == [] and count == 0
    # A single isolated vowel deleted mid-word (syncope) is not an omitted syllable.
    issues, count = run("family", "f æ m ə l iː", "f æ m l iː")
    assert issues == [] and count == 1
    # If the run reaches the end of the word, it is.
    issues, count = run("data", "d eɪ ɾ ə", "d eɪ ɾ")
    assert [i.category for i in issues] == ["omitted_syllable"]
    assert issues[0].expected == "ə"


def test_final_consonant_ignores_r_and_ed_ending_needs_an_inserted_vowel():
    issues, _ = run("years", "j ɪ ɹ z", "j ɪ z")
    assert issues == []
    issues, count = run("led", "l ɛ d", "l ɛ t")
    assert issues == [] and count == 0
    issues, _ = run("needed", "n iː d ɪ d", "n iː d ɪ d")
    assert issues == []


def test_epenthesis_only_with_e():
    issues, _ = run("Stripe", "s t ɹ aɪ p", "e s t ɹ aɪ p")
    assert [i.category for i in issues] == ["epenthesis"]
    issues, count = run("Stripe", "s t ɹ aɪ p", "ə s t ɹ aɪ p")
    assert issues == [] and count == 1


def test_best_classification_picks_the_weak_form():
    result = best_classification("the", (("ð", "ə"), ("ð", "iː")), ["ð", "iː"], load_catalog())
    assert result == ([], 0, ("ð", "iː"))


def make_words(text, probs=None):
    """Whisper words like FakeSTT's: one every 0.5 s lasting 0.4 s."""
    return [Word(token, i * 0.5, i * 0.5 + 0.4, probs[i] if probs else 0.9) for i, token in enumerate(text.split())]


def first_variants(words, phonemizer):
    return [phonemizer.expected(w.text)[0] for w in words]


def test_assign_phones_keeps_inside_insertions_and_drops_boundary_ones():
    phonemizer = FakePhonemizer()
    words = make_words("JSON street schema")
    # The ə falls on the boundary between JSON and street, already inside street's window.
    phones = timed_phones(words, ["dʒ eɪ s ɔː n", "ə s t ɹ iː t", "s k iː m ə"])
    assigned = assign_phones(words, first_variants(words, phonemizer), phones)
    assert [a.produced for a in assigned] == [
        ("dʒ", "eɪ", "s", "ɔː", "n"), ("s", "t", "ɹ", "iː", "t"), ("s", "k", "iː", "m", "ə"),
    ]
    # street starts at its first assigned phoneme (the s), not at the discarded ə.
    assert assigned[1].start == pytest.approx(phones[6].start)
    assert assigned[1].end == pytest.approx(words[1].end)

    called = make_words("called")
    assigned = assign_phones(called, first_variants(called, phonemizer), timed_phones(called, ["k ɑː l ɪ d"]))
    assert assigned[0].produced == ("k", "ɑː", "l", "ɪ", "d")


def test_assign_phones_gives_an_epenthetic_e_to_the_next_s_cluster_word():
    phonemizer = FakePhonemizer()
    words = make_words("the Stripe")
    assigned = assign_phones(words, first_variants(words, phonemizer), timed_phones(words, ["ð ə", "e s t ɹ aɪ p"]))
    assert assigned[0].produced == ("ð", "ə")
    assert assigned[1].produced == ("e", "s", "t", "ɹ", "aɪ", "p")
    # Before a word that does not start with s + consonant, the boundary e is discarded.
    words = make_words("the data")
    assigned = assign_phones(words, first_variants(words, phonemizer), timed_phones(words, ["ð ə", "e d eɪ ɾ ə"]))
    assert [a.produced for a in assigned] == [("ð", "ə"), ("d", "eɪ", "ɾ", "ə")]


def test_assign_phones_uses_time_when_whisper_and_phones_disagree():
    phonemizer = FakePhonemizer()
    words = [Word("that", 0.0, 0.4, 0.9), Word("that", 1.0, 1.4, 0.9)]
    # By phonemes alone, the first t of the second window would be the final t of the first word (cost 1 vs.
    # 2); it is 0.6 s away from that word and timing brings it back to its own.
    phones = timed_phones(words, ["ð æ", "t æ t"]) + [Phone("s", 3.4, 3.45)]  # 2 s away from any word
    assigned = assign_phones(words, first_variants(words, phonemizer), phones)
    assert assigned[0].produced == ("ð", "æ")
    assert assigned[1].produced == ("t", "æ", "t")
    assert assigned[1].end == pytest.approx(words[1].end)


def test_assign_phones_normalizes_the_model_symbols_and_keeps_their_times():
    phonemizer = FakePhonemizer()
    words = make_words("bearer sync")
    phones = [
        Phone("b", 0.0, 0.1), Phone("ɛɹ", 0.1, 0.2), Phone("ɚ", 0.2, 0.3),  # ɛɹ splits into ɛ ɹ
        Phone("s", 0.5, 0.6), Phone("aɪ", 0.6, 0.7), Phone("ɪ", 0.7, 0.75),  # repeated offglide of aɪ
        Phone("ŋ", 0.75, 0.8), Phone("k", 0.8, 0.9),
    ]
    assigned = assign_phones(words, first_variants(words, phonemizer), phones)
    assert assigned[0].produced == ("b", "ɛ", "ɹ", "ɚ")
    assert (assigned[0].start, assigned[0].end) == (0.0, 0.3)
    assert assigned[1].produced == ("s", "aɪ", "ŋ", "k")
    assert (assigned[1].start, assigned[1].end) == (0.5, 0.9)


def test_analyze_turn_selects_up_to_three_words_by_repeated_category():
    words = make_words("very think zero three method both", probs=[0.99, 0.7, 0.99, 0.9, 0.8, 0.6])
    said = ["b ɛ ɹ iː", "t ɪ ŋ k", "s iː ɹ oʊ", "t ɹ iː", "m ɛ t ə d", "b oʊ t"]
    # Phonemes start 0.1 s after Whisper's word: issue timings come from them.
    phones = timed_phones([Word(w.text, w.start + 0.1, w.end, w.prob) for w in words], said)
    result = analyze_turn(words, phones, load_catalog(), FakePhonemizer(), doubtful=[])
    assert all(w.issues for w in result.words)
    assert len(result.issues) == MAX_ISSUES_PER_TURN == 3
    # th appears 4 times and beats z and v_b even though they have higher confidence; within th, ordered by confidence.
    assert [i.indices for i in result.issues] == [(3,), (4,), (1,)]
    first = result.issues[0]
    assert first.word == "three"
    assert (first.expected_ipa, first.produced_ipa) == ("/θɹiː/", "/tɹiː/")
    assert first.categories == ("th",)
    assert first.meant is None
    assert first.start == pytest.approx(words[3].start + 0.1)
    assert first.end == pytest.approx(words[3].end)
    assert first.to_dict() == {
        "indices": [3], "word": "three", "expected_ipa": "/θɹiː/", "produced_ipa": "/tɹiː/", "categories": ["th"],
        "start": first.start, "end": first.end, "meant": None,
    }
    assert result.to_dict() == {"issues": [i.to_dict() for i in result.issues], "confirmed": []}


def test_analyze_turn_skips_fillers_short_words_unexplained_and_unconfirmed_doubtful():
    phonemizer = FakePhonemizer({"uh": (("ʌ", "h"),)})  # filler with a measurable issue (dropped final h)
    words = make_words("uh the with e method think other data", probs=[0.9, 0.9, 0.9, 0.9, 0.9, 0.2, 0.2, 0.9])
    said = [
        "ʌ",          # uh: filler
        "d ə",        # the: function word, th
        "w ɪ t",      # with: function word, th
        "ɪ",          # e: single expected phoneme (iː → ɪ, short i)
        "b ɛ t ə ɡ",  # method: th, but m → b and d → ɡ unexplained
        "t ɪ m k",    # think: doubtful; th and ŋ → m, similarity 0.5
        "ʌ d ɚ",      # other: doubtful; th with a free pair, similarity 1.0
        "",           # data: no phonemes (everything deleted looks like an omitted syllable)
    ]
    result = analyze_turn(words, timed_phones(words, said), load_catalog(), phonemizer, doubtful=[5, 6])
    analyzed = result.words
    # All have a catalog issue: they are filtered out by the rule, not for lack of issues.
    assert all(w.issues for w in analyzed)
    assert analyzed[3].expected == ("iː",)
    assert analyzed[4].unexplained == 2
    assert analyzed[5].doubtful and analyzed[5].similarity == 0.5 and not analyzed[5].confirmed
    assert analyzed[6].doubtful and analyzed[6].similarity == 1.0 and analyzed[6].confirmed
    assert analyzed[7].produced == ()
    assert [i.indices for i in result.issues] == [(6,)]
    assert result.confirmed == (6,)


def test_his_him_her_had_and_will_are_function_words_with_weak_forms():
    catalog, phonemizer = load_catalog(), FakePhonemizer()
    words = make_words("his him her had will data")
    # Their weak forms, without /h/ or with schwa: neither issue nor candidate (previously, his /ɪz/ was a dropped h).
    weak = analyze_turn(words, timed_phones(words, ["ɪ z", "ɪ m", "ɚ", "ə d", "l", "d eɪ ɾ ə"]), catalog, phonemizer,
                        doubtful=[])
    assert [w.issues for w in weak.words[:5]] == [()] * 5 and weak.issues == ()
    assert [w.expected for w in weak.words[:5]] == [("ɪ", "z"), ("ɪ", "m"), ("ɚ",), ("ə", "d"), ("l",)]
    # Even when flagged with a catalog issue, a function word is never reported.
    odd = analyze_turn(words[:1], timed_phones(words[:1], ["h iː z"]), catalog, phonemizer, doubtful=[])
    assert odd.words[0].issues and odd.issues == ()


def test_analyze_turn_without_phones_reports_nothing():
    words = make_words("method data science", probs=[0.9, 0.2, 0.9])
    result = analyze_turn(words, [], load_catalog(), FakePhonemizer(), doubtful=[1])
    assert result.issues == () and result.confirmed == ()


def test_tokens_without_letters_are_skipped_without_errors():
    phonemizer, catalog = FakePhonemizer(), load_catalog()
    words = make_words("think - three")
    result = analyze_turn(words, timed_phones(words, ["t ɪ ŋ k", "", "t ɹ iː"]), catalog, phonemizer, doubtful=[1])
    assert result.words[1].expected == () and result.words[1].issues == ()
    assert [i.indices for i in result.issues] == [(0,), (2,)]
    assert verify_misheard(result, "-", "three", catalog, phonemizer).verdict == "not_found"
    assert verify_misheard(result, "three", "...", catalog, phonemizer).verdict == "not_pronunciation"
    assert evaluate_word("-", words, [], catalog, phonemizer).verdict == "unclear"


def test_analyze_turn_priority_breaks_ties_with_the_users_weak_sounds():
    phonemizer, catalog = FakePhonemizer(), load_catalog()
    words = make_words("think zero", probs=[0.9, 0.5])
    phones = timed_phones(words, ["t ɪ ŋ k", "s iː ɹ oʊ"])
    plain = analyze_turn(words, phones, catalog, phonemizer, doubtful=[])
    assert [i.categories for i in plain.issues] == [("th",), ("z",)]  # tie: Whisper confidence decides
    weak = analyze_turn(words, phones, catalog, phonemizer, doubtful=[], priority=("z",))
    assert [i.categories for i in weak.issues] == [("z",), ("th",)]


def block(word: str, category: str):
    """`allowed` for analyze_turn with a false alarm: `category` blocked on `word` (like Store.allowed_categories)."""
    def allowed(text, categories):
        return [c for c in categories if not (word_key(text) == word and c == category)]
    return allowed


def test_analyze_turn_applies_false_alarms_before_the_cap():
    words = make_words("think three zero very")
    phones = timed_phones(words, ["t ɪ ŋ k", "t ɹ iː", "s iː ɹ oʊ", "b ɛ ɹ iː"])
    catalog, phonemizer = load_catalog(), FakePhonemizer()
    # Without false alarms, think and three (th twice) and zero fill the three slots.
    plain = analyze_turn(words, phones, catalog, phonemizer, doubtful=[])
    assert [i.word for i in plain.issues] == ["think", "three", "zero"]
    # think blocked for th: its slot goes to very instead of dropping to two issues.
    result = analyze_turn(words, phones, catalog, phonemizer, doubtful=[], allowed=block("think", "th"))
    assert len(result.issues) == MAX_ISSUES_PER_TURN
    assert {i.word for i in result.issues} == {"three", "zero", "very"}
    assert result.words[0].issues  # per-word analysis is unchanged: only turn selection changes
    assert analyze_turn(words, phones, catalog, phonemizer, doubtful=[], allowed=None) == plain


def test_blocked_categories_do_not_count_in_the_ranking():
    words = make_words("think three zero reads very", probs=[0.95, 0.9, 0.7, 0.6, 0.5])
    phones = timed_phones(words, ["t ɪ ŋ k", "t ɹ iː", "s iː ɹ oʊ", "ɹ iː d s", "b ɛ ɹ iː"])
    result = analyze_turn(words, phones, load_catalog(), FakePhonemizer(), doubtful=[], allowed=block("think", "th"))
    # th only counts once (three) and z twice (zero, reads): if the blocked one counted, three would come first by confidence.
    assert [i.word for i in result.issues] == ["zero", "reads", "three"]


def test_verify_misheard_three_verdicts_and_two_word_spans():
    phonemizer, catalog = FakePhonemizer(), load_catalog()
    words = make_words("street raw writing call it data science")
    said = ["s t ɹ iː t", "ɹ oʊ", "ɹ eɪ ɾ ɪ n", "k ɑː l", "ɪ d", "d eɪ ɾ ə", "z aɪ ŋ ɡ"]
    analysis = analyze_turn(words, timed_phones(words, said), catalog, phonemizer, doubtful=[])

    def check(heard, meant):
        return verify_misheard(analysis, heard, meant, catalog, phonemizer)

    strict = check("street", "strict")
    assert (strict.heard, strict.meant, strict.verdict) == ("street", "strict", "pronunciation_error")
    assert strict.issue.meant == "strict" and strict.issue.word == "strict"
    assert strict.issue.categories == ("short_i", "final_consonant")
    assert strict.issue.indices == (0,)
    assert (strict.issue.expected_ipa, strict.issue.produced_ipa) == ("/stɹɪkt/", "/stɹiːt/")
    assert (strict.issue.start, strict.issue.end) == (analysis.words[0].start, analysis.words[0].end)

    row = check("raw", "row")
    assert row.verdict == "whisper_error" and row.issue is None

    written = check("writing", "written")
    assert written.verdict == "not_pronunciation" and written.issue is None

    called = check("call it", "called")
    assert called.verdict == "pronunciation_error"
    assert called.issue.indices == (3, 4)
    assert called.issue.categories == ("ed_ending",)
    assert called.issue.produced_ipa == "/kɑːlɪd/"
    assert (called.issue.start, called.issue.end) == (analysis.words[3].start, analysis.words[4].end)

    # Same word count: only the changed word is checked (data was said right).
    sync = check("data science", "data sync")
    assert sync.verdict == "pronunciation_error"
    assert sync.issue.indices == (6,)
    assert sync.issue.word == sync.issue.meant == "sync"
    assert sync.issue.categories == ("short_i",)
    assert sync.issue.produced_ipa == "/zaɪŋɡ/"

    assert check("banana", "x").verdict == "not_found"

    # Same word count and nothing changed: nothing to check.
    same = check("street", "Street")
    assert same.verdict == "not_pronunciation" and same.issue is None


def test_verify_misheard_skips_function_words_and_long_hypotheses():
    phonemizer, catalog = FakePhonemizer(), load_catalog()
    words = make_words("data wit street")
    analysis = analyze_turn(words, timed_phones(words, ["d eɪ ɾ ə", "w ɪ t", "s t ɹ iː t"]), catalog, phonemizer,
                            doubtful=[])
    # /wɪt/ vs. with would be explained by th (ð → t), but function words are never flagged.
    for heard, meant in (("wit", "with"), ("data wit", "data with")):
        result = verify_misheard(analysis, heard, meant, catalog, phonemizer)
        assert result.verdict == "not_pronunciation" and result.issue is None

    # With different word counts, `meant` must be ONE word (the one to practice): multiple pieces that together
    # sound exactly like what was said are neither a Whisper error nor a word to practice.
    pieces = FakePhonemizer({"st": (("s", "t"),), "r": (("ɹ",),), "eet": (("iː", "t"),)})
    for meant in ("st r eet", "strict data"):
        result = verify_misheard(analysis, "street", meant, catalog, pieces)
        assert result.verdict == "not_pronunciation" and result.issue is None


def test_verify_misheard_narrows_a_three_word_span_to_the_word_that_changed():
    # The real E2E case: the Coach proposed the entire span "JSON street schema" → "JSON strict schema".
    phonemizer, catalog = FakePhonemizer({"scheme": (("s", "k", "iː", "m"),)}), load_catalog()
    words = make_words("a JSON street schema")
    analysis = analyze_turn(words, timed_phones(words, ["ə", "dʒ eɪ s ɑː n", "s t ɹ iː t", "s k iː m ə"]), catalog,
                            phonemizer, doubtful=[])

    def check(heard, meant):
        return verify_misheard(analysis, heard, meant, catalog, phonemizer)

    strict = check("JSON street schema", "JSON strict schema")
    assert strict.verdict == "pronunciation_error"
    assert (strict.issue.word, strict.issue.meant, strict.issue.indices) == ("strict", "strict", (2,))
    assert strict.issue.categories == ("short_i", "final_consonant")
    assert (strict.issue.start, strict.issue.end) == (analysis.words[2].start, analysis.words[2].end)
    # With the same word count, ONE word must change: two changed words are not a single word to practice.
    two = check("street schema", "strict scheme")
    assert two.verdict == "not_pronunciation" and two.issue is None
    # More than 3 words in `heard` is already a phrase, not a misheard span.
    assert check("a JSON street schema", "a JSON strict schema").verdict == "not_found"


def test_verify_misheard_prefers_an_occurrence_without_an_issue_yet():
    phonemizer, catalog = FakePhonemizer(), load_catalog()
    words = make_words("street data street")
    analysis = analyze_turn(words, timed_phones(words, ["s t ɹ iː t", "d eɪ ɾ ə", "s t ɹ iː t"]), catalog, phonemizer,
                            doubtful=[])

    def indices(covered):
        return verify_misheard(analysis, "street", "strict", catalog, phonemizer, covered=covered).issue.indices

    assert indices(()) == (0,)  # nothing covered yet: first occurrence
    assert indices({0}) == (2,)  # first already has an issue: next one without an issue
    assert indices({0, 2}) == (0,)  # all have issues: first one (caller will discard it)


def test_evaluate_word_ok_fail_and_unclear():
    phonemizer, catalog = FakePhonemizer(), load_catalog()
    words = make_words("We Sync, data")

    def attempt(said_sync):
        phones = timed_phones(words, ["w iː", said_sync, "d eɪ ɾ ə"])
        return evaluate_word("sync", words, phones, catalog, phonemizer)

    ok = attempt("s ɪ ŋ k")
    assert ok.verdict == "ok" and ok.issues == ()
    assert (ok.produced_ipa, ok.expected_ipa) == ("/sɪŋk/", "/sɪŋk/")
    assert (ok.start, ok.end) == pytest.approx((words[1].start, words[1].end))

    fail = attempt("z aɪ ŋ ɡ")
    assert fail.verdict == "fail"
    assert fail.issues[0].category == "short_i"
    assert fail.produced_ipa == "/zaɪŋɡ/"

    # Word is not in the transcript.
    other = make_words("We call data")
    missing = evaluate_word("sync", other, timed_phones(other, ["w iː", "s ɪ ŋ k", "d eɪ ɾ ə"]), catalog, phonemizer)
    assert missing.verdict == "unclear" and missing.produced_ipa == "" and missing.issues == ()

    # No phonemes.
    silent = evaluate_word("sync", words, [], catalog, phonemizer)
    assert silent.verdict == "unclear" and silent.produced_ipa == "" and (silent.start, silent.end) == (None, None)

    # No catalog issues, but 2 unexplained differences: the phonemes do not match the word.
    unrecognised = attempt("s ɛ m k")
    assert unrecognised.verdict == "unclear" and unrecognised.issues == ()
    assert unrecognised.produced_ipa == "/sɛmk/"

    # With a catalog issue (ɪ → aɪ) but 2 unexplained differences: alignment noise, not a fail.
    noisy = attempt("s aɪ m p")
    assert noisy.verdict == "unclear" and noisy.issues == ()
    assert noisy.produced_ipa == "/saɪmp/"


def test_evaluate_word_finds_a_target_whisper_rewrote_by_its_place_in_the_sentence():
    phonemizer = FakePhonemizer({"client": (("k", "l", "aɪ", "ə", "n", "t"),),
                                 "banana": (("b", "ə", "n", "æ", "n", "ə"),)})
    catalog = load_catalog()

    def attempt(target, sentence, heard, said):
        words = make_words(heard)
        return evaluate_word(target, words, timed_phones(words, said), catalog, phonemizer, sentence=sentence)

    # Whisper writes "street" where the sentence says "strict": "street" is evaluated as strict.
    strict = attempt("strict", "a JSON strict schema", "a JSON street schema",
                     ["ə", "dʒ eɪ s ɑː n", "s t ɹ iː t", "s k iː m ə"])
    assert strict.verdict == "fail"
    assert [i.category for i in strict.issues] == ["short_i", "final_consonant"]
    assert (strict.produced_ipa, strict.expected_ipa) == ("/stɹiːt/", "/stɹɪkt/")
    assert (strict.start, strict.end) == pytest.approx((1.0, 1.4))
    # Said it right and Whisper got it wrong (raw for row): ok.
    row = attempt("row", "the row data", "the raw data", ["ð ə", "ɹ oʊ", "d eɪ ɾ ə"])
    assert (row.verdict, row.issues, row.produced_ipa) == ("ok", (), "/ɹoʊ/")
    # Two Whisper words in place of one (call it for called).
    called = attempt("called", "I called the client", "I call it the client",
                     ["aɪ", "k ɑː l", "ɪ d", "ð ə", "k l aɪ ə n t"])
    assert called.verdict == "fail" and [i.category for i in called.issues] == ["ed_ending"]
    assert called.produced_ipa == "/kɑːlɪd/" and (called.start, called.end) == pytest.approx((0.5, 1.4))
    # What was said is not explained by the catalog: not the word (unclear, with what was heard).
    other = attempt("strict", "a JSON strict schema", "a JSON banana schema",
                    ["ə", "dʒ eɪ s ɑː n", "b ɑː n", "s k iː m ə"])
    assert (other.verdict, other.issues, other.produced_ipa) == ("unclear", (), "/bɑːn/")
    # Whisper wrote nothing in its place, or the span cannot be paired: unclear without phonemes.
    for heard, said in (("a JSON schema", ["ə", "dʒ eɪ s ɑː n", "s k iː m ə"]),
                        ("a street schema", ["ə", "s t ɹ iː t", "s k iː m ə"])):
        missing = attempt("strict", "a JSON strict schema", heard, said)
        assert (missing.verdict, missing.produced_ipa, missing.start) == ("unclear", "", None)
    # Without a sentence (or without the word in it), same as before.
    assert attempt("strict", "", "a JSON street schema", ["ə", "dʒ eɪ s ɑː n", "s t ɹ iː t", "s k iː m ə"]).verdict \
        == "unclear"


def test_a_later_variant_only_replaces_espeaks_if_it_is_better_in_everything():
    catalog = load_catalog()
    espeak, kokoro = ("k", "ɑː", "n", "t", "ɛ", "n", "t"), ("k", "ə", "n", "t", "ɛ", "n", "t")  # content: the adjective
    # Spanish /o/ in the noun: with espeak it is an unexplained difference (not flagged). Kokoro's form would
    # explain it as a schwa, but has more issues: it does not replace espeak's, so no new error appears.
    issues, unexplained, chosen = best_classification("content", (espeak, kokoro), split_ipa("/kontɛnt/"), catalog)
    assert (issues, unexplained, chosen) == ([], 1, espeak)
    # protagonist: with Kokoro's form there is one fewer issue (the false schwa on TAG) and nothing worse, so it replaces espeak's.
    espeak = ("p", "ɹ", "oʊ", "ɾ", "ə", "ɡ", "ə", "n", "ɪ", "s", "t")
    kokoro = ("p", "ɹ", "oʊ", "t", "æ", "ɡ", "ə", "n", "ɪ", "s", "t")
    issues, unexplained, chosen = best_classification("protagonist", (espeak, kokoro), split_ipa("/pɹotæɡoniːst/"),
                                                      catalog)
    assert ([i.category for i in issues], unexplained, chosen) == (["schwa", "short_i"], 0, kokoro)


def test_doubtful_word_is_confirmed_by_its_best_matching_variant():
    # The first variant has two different vowels inside a vowel sequence (they do not count as unexplained
    # differences, so best_classification prefers it on ties), but the second matches completely.
    phonemizer = FakePhonemizer({"react": (("ɹ", "ɪ", "æ", "k", "t"), ("ɹ", "iː", "ɛ", "k", "t"))})
    words = make_words("React", probs=[0.2])
    result = analyze_turn(words, timed_phones(words, ["ɹ iː ɛ k t"]), load_catalog(), phonemizer, doubtful=[0])
    assert result.words[0].similarity == 1.0
    assert result.confirmed == (0,)


def test_analyze_turn_gives_one_slot_per_word():
    words = make_words("think think zero think", probs=[0.7, 0.9, 0.99, 0.8])
    said = ["t ɪ ŋ k", "t ɪ ŋ k", "s iː ɹ oʊ", "t ɪ ŋ k"]
    result = analyze_turn(words, timed_phones(words, said), load_catalog(), FakePhonemizer(), doubtful=[])
    # think keeps the best-classified occurrence (highest confidence) and leaves the slot to zero.
    assert [i.indices for i in result.issues] == [(1,), (2,)]
    assert [i.categories for i in result.issues] == [("th",), ("z",)]


def test_chunk_bounds_cut_at_the_quietest_frame_near_the_boundary():
    rng = np.random.default_rng(0)
    samples = (0.1 * rng.standard_normal(640_000)).astype(np.float32)
    samples[233_600:236_800] = 0.0  # 0.2 s of silence at 14.6 s
    bounds = chunk_bounds(samples)
    assert bounds[0] == 0 and bounds[-1] == 640_000
    assert bounds[1] == pytest.approx(233_600, abs=320)
    assert len(bounds) == 4  # 40 s: two cuts, near 15 s and 30 s
    assert all(cut % 320 == 0 for cut in bounds[1:-1])
    assert all(b - a <= 17 * 16_000 + 320 for a, b in zip(bounds, bounds[1:]))


def test_chunk_bounds_of_short_audio_is_a_single_piece():
    assert chunk_bounds(np.zeros(160_000, dtype=np.float32)) == [0, 160_000]
    assert chunk_bounds(np.zeros(0, dtype=np.float32)) == [0, 0]


def test_pronouncer_delegates_to_the_recognizer_and_the_analysis():
    phones = [Phone("s", 0.0, 0.1)]
    pronouncer = fake_pronouncer([phones])
    assert pronouncer.phonemes(np.zeros(16_000, dtype=np.float32)) == phones
    assert pronouncer.phonemes(np.zeros(16_000, dtype=np.float32)) == []  # script exhausted
    words = [Word("street", 0.0, 0.6, 0.9)]
    produced = timed_phones(words, ["s t ɹ iː t"])
    analysis = pronouncer.analyze(produced, words, load_catalog(), [])
    assert [a.word for a in analysis.words] == ["street"]
    assert pronouncer.evaluate("street", words, produced, load_catalog()).verdict in {"ok", "fail", "unclear"}


def test_a_first_consonant_at_the_boundary_is_lost_by_the_old_alignment():
    # This is why re-alignment is needed: /b/ falls between "with" and "red" and is discarded.
    words = whisper(EGGS)
    analysis = analyze_turn(words, timed_phones(words, ["ɛ ɡ z", "w ɪ ð", "b ɹ ɛ d"]), load_catalog(),
                            FakePhonemizer(), ())
    assert analysis.words[2].produced == ("ɹ", "ɛ", "d")


def test_reanalyze_hears_the_first_consonant_of_the_corrected_word():
    heard = whisper(EGGS)
    words, _ = corrected_words(heard, "eggs with bread")
    _, [verdict] = reanalyze_turn(words, timed_phones(heard, ["ɛ ɡ z", "w ɪ ð", "b ɹ ɛ d"]), load_catalog(),
                                  FakePhonemizer(), [2])
    assert (verdict.index, verdict.word, verdict.verdict, verdict.issue) == (2, "bread", "whisper_error", None)
    assert (verdict.produced_ipa, verdict.expected_ipa) == ("/bɹɛd/", "/bɹɛd/")


def test_reanalyze_flags_a_missing_first_consonant_in_the_corrected_word():
    heard = whisper(EGGS)
    words, _ = corrected_words(heard, "eggs with bread")
    analysis, [verdict] = reanalyze_turn(words, timed_phones(heard, ["ɛ ɡ z", "w ɪ ð", "ɹ ɛ d"]), load_catalog(),
                                         FakePhonemizer(), [2])
    assert (verdict.verdict, verdict.categories) == ("pronunciation_error", ("initial_consonant",))
    issue = verdict.issue
    assert (issue.indices, issue.word, issue.meant, issue.expected_ipa, issue.produced_ipa) == (
        (2,), "bread", "bread", "/bɹɛd/", "/ɹɛd/")
    assert analysis.issues == ()  # the changed word does not also take a normal measurement slot


def test_changed_words_are_left_out_of_the_measured_issues():
    table = {"bury": (("b", "ɛ", "ɹ", "iː"),)}
    heard = whisper("the data is bury good")
    words, _ = corrected_words(heard, "the data is very good")
    phones = timed_phones(heard, ["ð ə", "d eɪ ɾ ə", "ɪ z", "b ɛ ɹ i", "ɡ ʊ d"])
    analysis, [verdict] = reanalyze_turn(words, phones, load_catalog(), FakePhonemizer(table), [3])
    assert analysis.issues == ()
    assert (verdict.verdict, verdict.categories) == ("pronunciation_error", ("v_b",))


def test_function_words_and_words_without_phones_are_unchecked():
    heard = whisper("eggs wit red")  # "with" was heard as "wit"; there are no phonemes for "red"
    words, _ = corrected_words(heard, "eggs with bread")
    phones = timed_phones(heard, ["ɛ ɡ z", "w ɪ ð", ""])
    _, verdicts = reanalyze_turn(words, phones, load_catalog(), FakePhonemizer(), [1, 2])
    assert [(v.word, v.verdict, v.produced_ipa) for v in verdicts] == [("with", "unchecked", "/wɪð/"),
                                                                      ("bread", "unchecked", "")]


def test_blocked_categories_turn_a_pronunciation_error_into_not_pronunciation():
    heard = whisper(EGGS)
    words, _ = corrected_words(heard, "eggs with bread")
    allowed = lambda word, categories: [c for c in categories if c != "initial_consonant"]
    _, [verdict] = reanalyze_turn(words, timed_phones(heard, ["ɛ ɡ z", "w ɪ ð", "ɹ ɛ d"]), load_catalog(),
                                  FakePhonemizer(), [2], allowed=allowed)
    assert (verdict.verdict, verdict.issue, verdict.categories) == ("not_pronunciation", None, ())
