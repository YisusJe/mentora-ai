import json

import pytest

from app.coach.feedback import (
    WARNING_KINDS, FeedbackParseError, StoryWarning, extract_json_object, keep_warnings, normalize_category,
    parse_feedback,
)

VALID = """{"corrections": [{"yours": "since two years", "correct": "for two years",
  "natural": "for a couple of years", "why": "for + duración", "category": "Grammar/ Prepositions"}],
 "pronunciation": [{"word": "very", "issue": "/v/ → /b/", "tip": "labio"}],
 "variety": [{"overused": "good", "alternatives": ["solid"]}],
 "content": "Claro.", "native_version": "I've been there for a couple of years.",
 "scores": {"grammar": 4, "naturalness": 3, "clarity": 5}}"""


def test_parses_valid_json_and_normalizes_category():
    fb = parse_feedback(VALID)
    assert fb.corrections[0].category == "grammar/prepositions"
    assert fb.scores.naturalness == 3
    assert fb.variety[0].alternatives == ["solid"]


def test_pronunciation_notes_keep_only_detected_words():
    notes = [{"word": "very", "issue": "/v/ → /b/", "tip": "labio"}, {"word": "good", "issue": "?", "tip": "no medida"}]
    text = json.dumps({**json.loads(VALID), "pronunciation": notes})
    assert parse_feedback(text).pronunciation == []
    assert [p.word for p in parse_feedback(text, detected_pron_words={"Very"}).pronunciation] == ["very"]


def test_misheard_is_parsed_and_defaults_to_empty():
    assert parse_feedback(VALID).misheard == []
    text = json.dumps({**json.loads(VALID), "misheard": [{"heard": "street", "meant": "strict"},
                                                         {"heard": "data science", "meant": "data sync"}]})
    fb = parse_feedback(text)
    assert [(m.heard, m.meant) for m in fb.misheard] == [("street", "strict"), ("data science", "data sync")]
    assert fb.model_dump()["misheard"] == [{"heard": "street", "meant": "strict"},
                                           {"heard": "data science", "meant": "data sync"}]


def test_feedback_keeps_known_warnings_only():
    assert parse_feedback(VALID).warnings == []
    warnings = [{"kind": "Blame ", "quote": "the PM didn't plan it", "suggestion": "I noticed the plan was unclear."},
                {"kind": "rude", "quote": "whatever"},
                {"kind": "private_name", "quote": "at Acme"},
                {"kind": "AI_OVERCLAIM", "quote": "I wrote all the code", "suggestion": "I built it with Claude Code."}]
    fb = parse_feedback(json.dumps({**json.loads(VALID), "warnings": warnings}))
    assert [(w.kind, w.quote, w.suggestion) for w in fb.warnings] == [
        ("blame", "the PM didn't plan it", "I noticed the plan was unclear."), ("private_name", "at Acme", ""),
        ("ai_overclaim", "I wrote all the code", "I built it with Claude Code.")]
    assert WARNING_KINDS == ("blame", "private_name", "ai_overclaim")
    assert keep_warnings([StoryWarning(kind=" BLAME", quote="x"), StoryWarning(kind="", quote="y")]) == [
        StoryWarning(kind="blame", quote="x")]
    assert fb.model_dump()["warnings"][0] == {"kind": "blame", "quote": "the PM didn't plan it",
                                              "suggestion": "I noticed the plan was unclear."}


def test_a_warning_without_a_quote_is_dropped_and_never_breaks_the_feedback():
    warnings = [{"kind": "blame", "quote": None}, {"kind": "blame"}, {"kind": "blame", "quote": "  "},
                {"kind": None, "quote": "x"},
                {"kind": "private_name", "quote": "at Acme", "suggestion": None}]
    fb = parse_feedback(json.dumps({**json.loads(VALID), "warnings": warnings}))
    assert fb.content == "Claro." and fb.scores.grammar == 4
    assert [(w.kind, w.quote, w.suggestion) for w in fb.warnings] == [("private_name", "at Acme", "")]
    assert parse_feedback(json.dumps({**json.loads(VALID), "warnings": None})).warnings == []


def test_accepts_code_fences_and_surrounding_text():
    assert parse_feedback("Aquí tienes:\n```json\n" + VALID + "\n```").content == "Claro."


def test_ignores_braces_in_surrounding_prose():
    assert parse_feedback("Te dejo el feedback {ver abajo}:\n" + VALID + "\nSaludos :}").content == "Claro."


def test_missing_optional_fields_default_to_empty():
    fb = parse_feedback('{"scores": {"grammar": 5, "naturalness": 5, "clarity": 5}}')
    assert fb.corrections == [] and fb.variety == [] and fb.native_version == ""


def test_scores_are_clamped_to_1_5():
    fb = parse_feedback('{"scores": {"grammar": 0, "naturalness": 7, "clarity": "4"}}')
    assert (fb.scores.grammar, fb.scores.naturalness, fb.scores.clarity) == (1, 5, 4)


@pytest.mark.parametrize("text", [
    "no hay json",
    "{not json}",
    '{"corrections": []}',
    '{"scores": {"grammar": "x", "naturalness": 1, "clarity": 1}}',
    '{"scores": {"grammar": null, "naturalness": 1, "clarity": 1}}',
    '{"scores": {"grammar": [1], "naturalness": 1, "clarity": 1}}',
    '{"scores": {"grammar": 1e999, "naturalness": 1, "clarity": 1}}',
    '{"scores": {"grammar": true, "naturalness": 1, "clarity": 1}}',
])
def test_invalid_feedback_raises(text):
    with pytest.raises(FeedbackParseError):
        parse_feedback(text)


@pytest.mark.parametrize("raw, expected", [
    ("grammar/prepositions", "grammar/prepositions"),
    ("Vocab/ Word Choice", "vocab/word-choice"),
    ("literal-translation/calque", "literal-translation/calque"),
    ("grammar/since-vs-for", "grammar/other"),
    ("vocab/", "vocab/other"),
    ("pron/th", "pron/other"),
    ("tense", "other/other"),
    ("", "other/other"),
])
def test_normalize_category(raw, expected):
    assert normalize_category(raw) == expected


def _feedback_with(corrections: list[dict]) -> str:
    return json.dumps({"corrections": corrections, "scores": {"grammar": 3, "naturalness": 3, "clarity": 3}})


def _corr(yours: str, correct: str) -> dict:
    return {"yours": yours, "correct": correct, "natural": "x", "why": "y", "category": "grammar/articles"}


def test_identity_correction_is_dropped_but_others_stay():
    fb = parse_feedback(_feedback_with([
        _corr("I like it.", "i  like it"),
        _corr("a apple", "an apple"),
        _corr("It's fine!", "its fine"),
    ]))
    assert [c.yours for c in fb.corrections] == ["a apple"]


def test_extract_json_object_returns_the_first_object_and_fails_without_one():
    assert extract_json_object('Mira {esto no} y [1, 2] y luego {"a": {"b": 1}} {"c": 2}') == {"a": {"b": 1}}
    with pytest.raises(FeedbackParseError):
        extract_json_object("[1, 2] sin objetos")
