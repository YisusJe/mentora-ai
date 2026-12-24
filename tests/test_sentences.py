import json

import pytest

from app.coach.sentences import SENTENCE_MAX_WORDS, SENTENCES_PER_REQUEST, SentencesParseError, parse_sentences


def test_parse_sentences_keeps_only_sentences_with_the_whole_word_and_caps_length():
    at_cap = " ".join(["sync"] + ["word"] * (SENTENCE_MAX_WORDS - 1))
    text = json.dumps({"sentences": [
        "We sync the reports with Postgres every night.",
        "The app is synced with Redis every hour.",  # a derivative does not count
        "Async jobs run in the background all day.",  # inside another word does not count either
        "Sync, then deploy the backend on Friday.",  # capitalized and with punctuation counts
        "  We   sync the reports with Postgres every night. ",  # duplicate (whitespace)
        "we sync the reports with postgres every night.",  # duplicate (case)
        at_cap,
        at_cap + " word",  # 19 words
        "I always sync my phone before a long trip.",
        "Our Python service has to sync events in real time.",
        "They sync the data before every release.",  # the sixth valid one: over the limit
    ]})
    assert parse_sentences(text, "Sync") == (
        "We sync the reports with Postgres every night.",
        "Sync, then deploy the backend on Friday.",
        at_cap,
        "I always sync my phone before a long trip.",
        "Our Python service has to sync events in real time.",
    )
    # The prompt asks for 6 to 14 words; the cap has margin because Claude tends to go over (E2E: 15 words).
    assert (SENTENCES_PER_REQUEST, SENTENCE_MAX_WORDS) == (5, 18)


def test_parse_sentences_keeps_a_fifteen_word_sentence():
    # The sentence from E2E that was discarded with the 14-word cap.
    sentence = "At shop.example.com, I built batch report exports and handled every webhook and data reconciliation today."
    assert len(sentence.split()) == 15
    assert parse_sentences(json.dumps({"sentences": [sentence]}), "reconciliation") == (sentence,)


def test_parse_sentences_accepts_code_fences_and_rejects_non_lists():
    text = 'Aquí las tienes:\n```json\n{"sentences": ["We sync the invoices every night."]}\n```'
    assert parse_sentences(text, "sync") == ("We sync the invoices every night.",)
    assert parse_sentences('{"sentences": []}', "sync") == ()
    for bad in ('{"sentences": "We sync the invoices."}', '{"sentences": [1, 2]}', '{"phrases": []}', "no json"):
        with pytest.raises(SentencesParseError):
            parse_sentences(bad, "sync")
