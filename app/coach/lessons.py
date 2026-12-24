"""Interview Coach lessons: the editable curriculum, each lesson's card, and its final result."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml
from pydantic import BaseModel, ValidationError

from app.coach.feedback import FeedbackParseError, Score, extract_json_object
from app.coach.report import AnsweredQuestion, doubtful_line
from app.i18n import language_name, localized_text, t

CURRICULUM_PATH = Path(__file__).parent / "curriculum.yaml"
LESSON_FIELDS = ("title", "objective", "technique", "practice")
# The card is a long JSON payload (explanation, phrases, example answer): needs more margin than a turn.
LESSON_CARD_TIMEOUT_S = 60.0
# The result carries all answers with their metrics: in real E2E it took 18 s, nearly a turn timeout.
LESSON_RESULT_TIMEOUT_S = 60.0
MAX_STEPS = 5
MAX_KEY_PHRASES = 6
MAX_PRACTICE_QUESTIONS = 3
LESSON_CARD_REQUEST = "Prepare the lesson card now. Return ONLY the JSON object."
FIX_LESSON_MESSAGE = (
    "Your previous reply was not valid JSON matching the requested lesson shape. "
    "Return ONLY the corrected JSON object, with no additional text."
)
LESSON_RESULT_HEADER = "LESSON RESULT"
LESSON_RESULT_SCHEMA = '{"score": 1, "summary": "...", "next_tip": "..."}'
LESSON_RESULT_RULES = """Result rules:
- For this message, do not use the per-turn feedback shape: use ONLY the shape above.
- "score": from 1 to 5, how well they applied the technique in their answers (not grammar): 1 = did not apply it; 3 = applied it partially; 5 = applied it end-to-end and naturally.
- "summary": 2-3 sentences in {language} on how they applied the technique: what went well and what was missing, with examples from their answers.
- "next_tip": a single sentence in {language} with the most important thing for next time.
- Doubtful speech-recognition words and words that make no sense in context are likely Whisper errors: never evaluate them or cite them as candidate mistakes.
- Return ONLY the JSON object, with no text before or after and no code blocks."""


class LessonParseError(ValueError):
    """Claude's response is not valid lesson JSON (card or result)."""


@dataclass(frozen=True)
class Lesson:
    id: str
    title: str
    objective: str
    technique: str
    practice: str


class KeyPhrase(BaseModel):
    phrase: str  # in English
    use: str  # when to use it, in Spanish


class LessonCard(BaseModel):
    explanation: str
    steps: list[str]
    key_phrases: list[KeyPhrase] = []
    example_question: str
    example_answer: str
    practice_questions: list[str]


class LessonResult(BaseModel):
    score: Score
    summary: str
    next_tip: str


def load_curriculum(path: Path = CURRICULUM_PATH, *, locale: str | None = None) -> list[Lesson]:
    """Read the curriculum on every call so the user can edit it without restarting. Raises ValueError if malformed."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError(f"Could not read curriculum ({path}): {exc}") from exc
    except yaml.YAMLError as exc:
        raise ValueError(f"Curriculum {path.name} is not valid YAML: {exc}") from exc
    entries = data.get("lessons") if isinstance(data, dict) else None
    if not isinstance(entries, list) or not entries:
        raise ValueError(f"Curriculum {path.name} must contain a non-empty 'lessons' list.")
    lessons: list[Lesson] = []
    seen: set[str] = set()
    for number, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict):
            raise ValueError(
                f"Curriculum {path.name}: lesson {number} must contain fields id, {', '.join(LESSON_FIELDS)}."
            )
        lesson_id = entry.get("id")
        if not isinstance(lesson_id, str) or not lesson_id.strip():
            raise ValueError(f"Curriculum {path.name}: lesson {number} is missing 'id'.")
        lesson_id = lesson_id.strip()
        if lesson_id in seen:
            raise ValueError(f"Curriculum {path.name} duplicates lesson id '{lesson_id}'.")
        seen.add(lesson_id)
        where = f"Curriculum {path.name}: lesson '{lesson_id}'"
        values: dict[str, str] = {
            "title": localized_text(entry.get("title"), locale=locale, field="title", where=where),
            "objective": localized_text(entry.get("objective"), locale=locale, field="objective", where=where),
        }
        for name in ("technique", "practice"):
            value = entry.get(name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{where} is missing '{name}' text.")
            values[name] = value.strip()
        lessons.append(Lesson(id=lesson_id, **values))
    return lessons


def find_lesson(lesson_id: str, path: Path = CURRICULUM_PATH, *, locale: str | None = None) -> Lesson:
    """Return the curriculum lesson with that id; raise ValueError if missing."""
    for lesson in load_curriculum(path, locale=locale):
        if lesson.id == lesson_id:
            return lesson
    raise ValueError(t("lessons.unknown", locale=locale, id=lesson_id))


def parse_lesson_card(text: str) -> LessonCard:
    try:
        card = LessonCard.model_validate(extract_json_object(text))
    except (FeedbackParseError, ValidationError) as exc:
        raise LessonParseError(str(exc)) from exc
    # Limits live in the prompt, but are enforced here too; a blank question cannot be practiced.
    steps = [step.strip() for step in card.steps if step.strip()][:MAX_STEPS]
    questions = [q.strip() for q in card.practice_questions if q.strip()][:MAX_PRACTICE_QUESTIONS]
    if not steps or not questions:
        raise LessonParseError(t("lessons.card_missing_fields"))
    return card.model_copy(update={
        "steps": steps, "key_phrases": card.key_phrases[:MAX_KEY_PHRASES], "practice_questions": questions,
    })


def parse_lesson_result(text: str) -> LessonResult:
    try:
        return LessonResult.model_validate(extract_json_object(text))
    except (FeedbackParseError, ValidationError) as exc:
        raise LessonParseError(str(exc)) from exc


def build_lesson_result_message(answers: list[AnsweredQuestion], lesson: Lesson,
                                *, language: str | None = None) -> str:
    lang = language_name() if language is None else language
    counted = [item for item in answers if not item.excluded]  # clarification requests are not answers
    parts = [
        f'{LESSON_RESULT_HEADER}. The lesson "{lesson.title}" has ended. Evaluate how they applied the technique '
        f"in their {len(counted)} answers (if there were retries, count only the latest attempt for each question).",
        f"TECHNIQUE: {lesson.technique}",
    ]
    number = 0
    for item in answers:
        if item.excluded:
            # In the clarification lesson, how they ask IS the technique: the Coach needs to see it.
            parts.append(f'BEFORE QUESTION {number + 1} THEY ASKED FOR CLARIFICATION: "{item.answer}"'
                         f"{doubtful_line(item)}")
            continue
        number += 1
        parts.append(
            f'QUESTION {number}:\n"{item.question}"\n'
            f'ANSWER:\n"{item.answer}"\n'
            f"DATA: {item.wpm:.0f} words/min, {item.fillers} fillers. "
            f"Per-turn content note: {item.content_note or '(no note)'}"
            f"{doubtful_line(item)}"
        )
    parts.append("Return a JSON object in this exact shape:\n\n" + LESSON_RESULT_SCHEMA)
    parts.append(LESSON_RESULT_RULES.format(language=lang))
    return "\n\n".join(parts)
