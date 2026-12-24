import json

import pytest

from app.coach.lessons import (
    LESSON_RESULT_HEADER, LessonParseError, build_lesson_result_message, find_lesson, load_curriculum,
    parse_lesson_card, parse_lesson_result,
)
from app.coach.report import AnsweredQuestion
from tests.helpers import VALID_FEEDBACK, VALID_LESSON_CARD, VALID_LESSON_RESULT

LESSON_IDS = [
    "star", "tell_me_about_yourself", "buying_time", "clarifying", "dont_know", "thinking_aloud",
    "questions_for_them", "strong_close",
]
ONE_LESSON = 'lessons:\n  - {id: star, title: "T", objective: "O", technique: "Te", practice: "P"}\n'


def card_with(**changes) -> str:
    data = json.loads(VALID_LESSON_CARD)
    data.update(changes)
    return json.dumps(data)


def test_default_curriculum_has_the_eight_lessons_in_order():
    lessons = load_curriculum()
    assert [lesson.id for lesson in lessons] == LESSON_IDS
    star = lessons[0]
    assert star.title == "Answer with STAR"
    assert star.technique.startswith("Answer behavioral questions with STAR")
    assert "Tell me about a time" in star.practice
    assert lessons[1].title == "Tell me about yourself: present → past → future"
    for lesson in lessons:
        assert lesson.title and lesson.objective and lesson.technique and lesson.practice
        assert "$" not in lesson.technique + lesson.practice


def test_curriculum_is_read_again_on_every_call(tmp_path):
    path = tmp_path / "curriculum.yaml"
    path.write_text(ONE_LESSON, encoding="utf-8")
    assert load_curriculum(path)[0].title == "T"
    path.write_text(ONE_LESSON.replace('title: "T"', 'title: "Nuevo"'), encoding="utf-8")
    assert load_curriculum(path)[0].title == "Nuevo"


@pytest.mark.parametrize("text", [
    "- una lista\n- sin la clave lessons\n",
    "lessons: []\n",
    "lessons: {star: {title: T}}\n",
    'lessons:\n  - {id: star, title: "T", objective: "O", technique: "Te"}\n',
    ONE_LESSON + '  - {id: star, title: "T2", objective: "O", technique: "Te", practice: "P"}\n',
    "lessons:\n  - {id: star, title: [sin cerrar\n",
])
def test_malformed_curriculum_raises_an_english_error(tmp_path, text):
    path = tmp_path / "curriculum.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="curriculum.yaml"):
        load_curriculum(path)


def test_missing_curriculum_is_a_value_error(tmp_path):
    with pytest.raises(ValueError, match="Could not read curriculum"):
        load_curriculum(tmp_path / "nope.yaml")


def test_find_lesson_returns_the_lesson_or_an_english_error():
    assert find_lesson("buying_time").title == "Buy time naturally"
    with pytest.raises(ValueError, match="Unknown lesson: karaoke"):
        find_lesson("karaoke")


def test_parses_valid_lesson_card():
    card = parse_lesson_card(VALID_LESSON_CARD)
    assert card.explanation.startswith("STAR ordena")
    assert len(card.steps) == 4
    assert card.key_phrases[0].phrase == "The situation was..."
    assert card.example_question == "Tell me about a time you fixed a difficult bug."
    assert card.practice_questions == [
        "Tell me about a time you had a tight deadline.", "Tell me about a time you disagreed with a teammate.",
    ]


def test_lesson_card_accepts_code_fences_and_trims_lists():
    text = card_with(
        steps=[f"paso {i}" for i in range(7)],
        key_phrases=[{"phrase": f"phrase {i}", "use": f"uso {i}"} for i in range(8)],
        practice_questions=["  ", "Question 1?", "Question 2?", "", "Question 3?", "Question 4?"],
    )
    card = parse_lesson_card("Aquí va la tarjeta:\n```json\n" + text + "\n```")
    assert card.steps == [f"paso {i}" for i in range(5)]
    assert [p.phrase for p in card.key_phrases] == [f"phrase {i}" for i in range(6)]
    assert card.practice_questions == ["Question 1?", "Question 2?", "Question 3?"]


@pytest.mark.parametrize("text", [
    "no hay json",
    card_with(steps=[]),
    card_with(practice_questions=[]),
    card_with(practice_questions=["  ", ""]),
    card_with(example_answer=None),
    VALID_FEEDBACK,  # per-turn feedback JSON is not a lesson card
])
def test_invalid_lesson_card_raises(text):
    with pytest.raises(LessonParseError):
        parse_lesson_card(text)


def test_parses_lesson_result_and_clamps_the_score():
    result = parse_lesson_result(VALID_LESSON_RESULT)
    assert (result.score, result.next_tip) == (4, "Termina cada historia con un número.")
    assert parse_lesson_result('{"score": 9, "summary": "s", "next_tip": "t"}').score == 5


@pytest.mark.parametrize("text", [
    "nada",
    VALID_FEEDBACK,
    '{"score": 3, "next_tip": "Falta el resumen."}',
    '{"score": "alta", "summary": "s", "next_tip": "t"}',
])
def test_invalid_lesson_result_raises(text):
    with pytest.raises(LessonParseError):
        parse_lesson_result(text)


def test_lesson_result_message_has_answers_rules_and_shows_clarification_requests():
    lesson = find_lesson("clarifying")
    message = build_lesson_result_message([
        AnsweredQuestion("How would you improve our app?", "Do you mean the web app or the mobile app?", 98.0, 1,
                         "Buena pregunta de aclaración.", []),
        AnsweredQuestion("Tell me about your stack.", "Sorry, could you repeat the question?", 120.0, 0, "", [],
                         excluded=True),
        AnsweredQuestion("Tell me about your stack.", "Mostly React and TypeScript on the frontend.", 110.0, 0, "", []),
    ], lesson, language="Spanish")
    assert message.startswith(LESSON_RESULT_HEADER)
    assert f'"{lesson.title}"' in message and lesson.technique in message
    assert 'QUESTION 1:\n"How would you improve our app?"' in message
    assert 'ANSWER:\n"Do you mean the web app or the mobile app?"' in message
    assert "98 words/min, 1 fillers" in message and "Buena pregunta de aclaración." in message
    assert 'QUESTION 2:\n"Tell me about your stack."' in message
    assert "Mostly React and TypeScript" in message and "(no note)" in message
    assert 'BEFORE QUESTION 2 THEY ASKED FOR CLARIFICATION: "Sorry, could you repeat the question?"' in message
    assert "QUESTION 3:" not in message and 'QUESTION 2:\n"Sorry' not in message
    assert message.index("QUESTION 1:") < message.index("BEFORE QUESTION 2") < message.index("QUESTION 2:")
    assert '"score"' in message and '"summary"' in message and '"next_tip"' in message
    assert "in Spanish" in message
    assert "Return ONLY the JSON object" in message


def test_lesson_result_message_without_repeat_requests_does_not_mention_them():
    message = build_lesson_result_message([AnsweredQuestion("Q?", "A.", 100.0, 0, "", [])], find_lesson("star"))
    assert "CLARIFICATION" not in message


def test_lesson_result_message_lists_doubtful_words_and_the_rule():
    lesson = load_curriculum()[0]
    message = build_lesson_result_message([
        AnsweredQuestion("Tell me about a time.", "I fixed environment.", 100.0, 0, "", [], doubtful=("environment",)),
        AnsweredQuestion("Tell me about another.", "Sorry, zzz?", 100.0, 0, "", [], excluded=True, doubtful=("zzz",)),
        AnsweredQuestion("Tell me about another.", "We shipped it.", 96.0, 0, "", []),
    ], lesson, language="English")
    line = "Doubtful recognition words (may be Whisper errors, not the candidate's): environment."
    assert message.count(line) == 1 and message.count("Doubtful recognition words") == 2
    # the excluded clarification request also carries its doubtful words: that is what is evaluated in this lesson
    assert ('ASKED FOR CLARIFICATION: "Sorry, zzz?"\nDoubtful recognition words '
            "(may be Whisper errors, not the candidate's): zzz.") in message
    assert ("- Doubtful speech-recognition words and words that make no sense in context are likely Whisper errors: "
            "never evaluate them or cite them as candidate mistakes.\n"
            "- Return ONLY") in message
    assert "Spanish" not in message
