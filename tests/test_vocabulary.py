import json

import pytest

from app.coach.vocabulary import (
    MAX_SUGGESTED_TERMS, PROFILE_VOCABULARY_MAX, VOCABULARY_TERM_MAX, VocabularyParseError, normalize_terms,
    parse_vocabulary,
)


def test_normalize_terms_trims_dedupes_drops_long_and_caps():
    terms = ["  Acme  Pay ", "acmepay", "acme pay", "", "   ", "Redis", "REDIS", "x" * (VOCABULARY_TERM_MAX + 1), "y" * VOCABULARY_TERM_MAX]
    assert normalize_terms(terms) == ("Acme Pay", "acmepay", "Redis", "y" * VOCABULARY_TERM_MAX)
    many = normalize_terms(f"Term{i}" for i in range(PROFILE_VOCABULARY_MAX + 10))
    assert many == tuple(f"Term{i}" for i in range(PROFILE_VOCABULARY_MAX))


def test_parse_vocabulary_accepts_code_fences_and_normalizes():
    text = 'Claro:\n```json\n{"vocabulary": ["  Type  Script ", "type script", "AcmePay", ""]}\n```'
    assert parse_vocabulary(text) == ("Type Script", "AcmePay")


def test_parse_vocabulary_caps_at_20():
    terms = [f"Term{i}" for i in range(25)]
    assert parse_vocabulary(json.dumps({"vocabulary": terms})) == tuple(terms[:MAX_SUGGESTED_TERMS]) and MAX_SUGGESTED_TERMS == 20


def test_parse_vocabulary_accepts_an_empty_list():
    assert parse_vocabulary('{"vocabulary": []}') == ()


@pytest.mark.parametrize("text", ['{"vocabulary": "React"}', '{"vocabulary": [1, 2]}', '{"words": []}', "no json"])
def test_parse_vocabulary_rejects_a_non_list(text):
    with pytest.raises(VocabularyParseError):
        parse_vocabulary(text)
