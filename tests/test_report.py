import json

import pytest

from app.coach.report import (
    REPORT_HEADER, AnsweredQuestion, ReportParseError, build_report_message, parse_report,
)
from tests.helpers import VALID_FEEDBACK, VALID_REPORT


def report_with(**changes) -> str:
    data = json.loads(VALID_REPORT)
    data.update(changes)
    return json.dumps(data)


def test_parses_valid_report():
    report = parse_report(VALID_REPORT)
    assert report.overall.startswith("Respondiste a todo")
    assert (report.scores.content, report.scores.structure, report.scores.english, report.scores.fluency) == (3, 2, 3, 4)
    assert report.questions[0].model_answer.startswith("I'm a backend developer")
    assert report.native_phrases[0].native == "I've been there for a couple of years"
    assert report.next_steps == ["Prepara dos historias STAR con números concretos."]


def test_report_accepts_code_fences_and_prose_with_braces():
    text = "Aquí va el informe {resumen}:\n```json\n" + VALID_REPORT + "\n```\nSuerte :}"
    assert parse_report(text).scores.fluency == 4


def test_report_scores_are_clamped_to_1_5():
    report = parse_report(report_with(scores={"content": 0, "structure": 9, "english": "4", "fluency": 2.6}))
    assert (report.scores.content, report.scores.structure, report.scores.english, report.scores.fluency) == (1, 5, 4, 3)


def test_long_lists_are_trimmed():
    report = parse_report(report_with(
        strengths=[f"fortaleza {i}" for i in range(5)],
        improvements=[f"mejora {i}" for i in range(4)],
        native_phrases=[{"yours": f"frase {i}", "native": f"native {i}"} for i in range(7)],
        next_steps=[f"paso {i}" for i in range(6)],
    ))
    assert report.strengths == ["fortaleza 0", "fortaleza 1", "fortaleza 2"]
    assert report.improvements == ["mejora 0", "mejora 1", "mejora 2"]
    assert [p.yours for p in report.native_phrases] == [f"frase {i}" for i in range(5)]
    assert report.next_steps == ["paso 0", "paso 1", "paso 2"]


def test_missing_optional_lists_default_to_empty():
    report = parse_report('{"overall": "Bien.", "scores": {"content": 3, "structure": 3, "english": 3, "fluency": 3}}')
    assert (report.strengths, report.improvements, report.questions, report.native_phrases, report.next_steps) == ([], [], [], [], [])


@pytest.mark.parametrize("text", [
    "no hay json",
    "{roto}",
    '{"overall": "Falta la nota."}',
    VALID_FEEDBACK,  # per-turn feedback JSON is not a report
    '{"overall": "x", "scores": {"content": "alta", "structure": 3, "english": 3, "fluency": 3}}',
])
def test_invalid_report_raises(text):
    with pytest.raises(ReportParseError):
        parse_report(text)


def test_report_message_has_header_questions_answers_and_rules():
    message = build_report_message([
        AnsweredQuestion("Tell me about yourself.", "I am backend developer since two years.", 118.4, 3,
                         "Clara, pero sin futuro.", ["I am backend developer → I'm a backend developer"]),
        AnsweredQuestion("Tell me about a conflict.", "We had a discussion about the API.", 96.0, 0, "", []),
    ], language="Spanish")
    assert message.startswith(REPORT_HEADER)
    assert 'QUESTION 1:\n"Tell me about yourself."' in message
    assert 'ANSWER:\n"I am backend developer since two years."' in message
    assert "118 words/min, 3 fillers" in message
    assert "I am backend developer → I'm a backend developer" in message
    assert "Clara, pero sin futuro." in message
    assert 'QUESTION 2:\n"Tell me about a conflict."' in message
    assert "Per-turn corrections: none" in message
    assert "(no note)" in message
    assert "no placeholders" in message
    assert '"model_answer"' in message and '"native_phrases"' in message and '"next_steps"' in message
    assert "60 to 120 words" in message
    assert "at most 5" in message
    assert "in Spanish" in message
    assert "Return ONLY the JSON object" in message


def test_report_message_defaults_to_active_locale_language():
    from app.i18n import use_locale

    answers = [AnsweredQuestion("Q?", "A.", 100.0, 0, "", [])]
    with use_locale("en"):
        en_msg = build_report_message(answers)
    assert "2-3 sentences in English" in en_msg and "Spanish" not in en_msg
    with use_locale("es"):
        es_msg = build_report_message(answers)
    assert "2-3 sentences in Spanish" in es_msg


def test_report_message_skips_excluded_entries():
    message = build_report_message([
        AnsweredQuestion("Tell me about a conflict.", "Sorry, could you repeat the question?", 120.0, 0, "", [], excluded=True),
        AnsweredQuestion("Tell me about a conflict.", "We disagreed about the API design.", 96.0, 0, "", []),
    ])
    assert "based on their 1 answers" in message
    assert 'QUESTION 1:\n"Tell me about a conflict."' in message and "We disagreed" in message
    assert "could you repeat" not in message and "QUESTION 2:" not in message


def test_report_message_lists_doubtful_words_and_the_rule():
    message = build_report_message([
        AnsweredQuestion("Tell me about yourself.", "I led back environment and TatsMine.", 100.0, 0, "", [],
                         doubtful=("environment", "TatsMine")),
        AnsweredQuestion("Tell me about a conflict.", "We had a discussion.", 96.0, 0, "", []),
    ], language="English")
    line = "Doubtful recognition words (may be Whisper errors, not the candidate's): environment, TatsMine."
    assert message.count(line) == 1
    assert message.index("Per-turn content note") < message.index(line) < message.index("QUESTION 2:")
    assert ("- Doubtful speech-recognition words and words that make no sense in context are likely Whisper errors: "
            "never evaluate them or cite them as candidate mistakes.\n"
            "- All explanatory text") in message


ANSWERS = [AnsweredQuestion("Tell me about a time you failed.", "We lost the sync events.", 100.0, 0, "", [])]


def test_report_message_without_stories_is_unchanged():
    assert build_report_message(ANSWERS) == build_report_message(ANSWERS, ())
    assert "story" not in build_report_message(ANSWERS)


def test_report_message_with_the_bank_lists_titles_and_asks_for_story_fields():
    message = build_report_message(ANSWERS, ("Sincronización sin conexión", "Migración"))
    assert '"story"' in message and '"better_story"' in message and '"warnings"' in message
    assert '"Sincronización sin conexión"' in message and '"Migración"' in message


def test_parse_report_keeps_known_story_titles_only():
    data = json.loads(VALID_REPORT)
    base = data["questions"][0]
    data["questions"] = [
        {**base, "story": " sincronización SIN conexión ", "better_story": "Migración"},
        {**base, "story": "Inventada", "better_story": "migración"},
        {**base, "story": None, "better_story": "Otra inventada",
         "warnings": [{"kind": " Blame", "quote": "q", "suggestion": "s"}, {"kind": "raro", "quote": "q"}]},
    ]
    report = parse_report(json.dumps(data), ("Sincronización sin conexión", "Migración"))
    first, second, third = report.questions
    assert (first.story, first.better_story) == ("Sincronización sin conexión", None)
    assert (second.story, second.better_story) == (None, "Migración")
    assert (third.story, third.better_story) == (None, None)
    assert [w.kind for w in third.warnings] == ["blame"]
    plain = parse_report(VALID_REPORT).questions[0]
    assert (plain.story, plain.better_story, plain.warnings) == (None, None, [])


def test_a_warning_without_a_quote_never_loses_the_report():
    data = json.loads(VALID_REPORT)
    base = data["questions"][0]
    data["questions"] = [
        {**base, "warnings": [{"kind": "blame", "quote": None}, {"kind": "blame"},
                              {"kind": "ai_overclaim", "quote": "I wrote it all", "suggestion": None}]},
        {**base, "warnings": None},
    ]
    report = parse_report(json.dumps(data), ("Sincronización sin conexión",))
    first, second = report.questions
    assert [(w.kind, w.quote, w.suggestion) for w in first.warnings] == [("ai_overclaim", "I wrote it all", "")]
    assert second.warnings == [] and report.overall.startswith("Respondiste a todo")
