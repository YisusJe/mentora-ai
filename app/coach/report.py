"""Final report of the mock interview: the message sent to the Coach and validation of the returned JSON."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from pydantic import BaseModel, ValidationError

from app.coach.feedback import FeedbackParseError, Score, StoryWarnings, extract_json_object, keep_warnings
from app.i18n import language_name

REPORT_HEADER = "FINAL REPORT"
# The report is much longer than turn feedback: needs more margin than Claude's normal timeout.
REPORT_TIMEOUT_S = 90.0
MAX_STRENGTHS = 3
MAX_IMPROVEMENTS = 3
MAX_NATIVE_PHRASES = 5
MAX_NEXT_STEPS = 3
FIX_REPORT_MESSAGE = (
    "Your previous reply was not valid JSON matching the final report shape. "
    "Return ONLY the corrected report JSON object, with no additional text."
)
REPORT_SCHEMA = """{"overall": "...",
 "scores": {"content": 1, "structure": 1, "english": 1, "fluency": 1},
 "strengths": ["..."],
 "improvements": ["..."],
 "questions": [{"question": "...", "summary": "...", "verdict": "...", "model_answer": "..."}],
 "native_phrases": [{"yours": "...", "native": "..."}],
 "next_steps": ["..."]}"""
REPORT_RULES = """Report rules:
- For this message, do not use the per-turn feedback shape: use ONLY the shape above.
- "overall": 2-3 sentences in {language} giving an overall assessment of the interview.
- "scores": from 1 to 5. "content": whether they answered what was asked, with concrete examples; "structure": the order of each answer for its type (STAR, present → past → future...); "english": grammar and vocabulary; "fluency": pace, pauses, and fillers.
- "strengths" and "improvements": at most 3 each, concrete and in {language}.
- "questions": one entry per question, in the same order. "question": the question as asked. "summary": 1 sentence in {language} summarizing what they answered. "verdict": 1-2 sentences in {language} on what worked and what was missing. "model_answer": a model answer in English, 60 to 120 words, as a strong native candidate would give it, using the candidate's real experience if known from their answers; no placeholders or brackets like [X]: if you do not know a number or detail, omit it or describe it qualitatively.
- "native_phrases": at most 5, taken from actual sentences the candidate said. "yours": the sentence as they said it; "native": how a native speaker would say it.
- "next_steps": 1 to 3 concrete actions for their next practice session, in {language}.
- Doubtful speech-recognition words and words that make no sense in context are likely Whisper errors: never evaluate them or cite them as candidate mistakes.
- All explanatory text goes in {language}; only "model_answer" and "native" go in English.
- Return ONLY the JSON object, with no text before or after and no code blocks."""
REPORT_SCHEMA_WITH_STORIES = REPORT_SCHEMA.replace(
    '"model_answer": "..."}],',
    '"model_answer": "...", "story": "..." | null, "better_story": "..." | null,'
    '\n   "warnings": [{"kind": "blame" | "private_name" | "ai_overclaim", "quote": "...", "suggestion": "..."}]}],')
STORY_REPORT_RULES = """Story bank rules (for each item in "questions"):
- Exact story bank titles: {titles}.
- "story": the exact title of the bank story they used in that answer, or null if they used none.
- "better_story": if they used none, the exact title of the bank story that would have fit best, or null if none fit. If "story" is not null, "better_story" is null.
- "warnings": warnings for that answer, just like per-turn feedback (blaming others, saying a private name aloud, overclaiming AI work); "quote" is what they said and "suggestion" is how to say it in English. If there are none, [].
- Never invent a title: use only titles from the list."""


class ReportParseError(ValueError):
    """The Coach's response is not valid report JSON."""


class QuestionReview(BaseModel):
    question: str
    summary: str
    verdict: str
    model_answer: str
    story: str | None = None  # title of the bank story they used
    better_story: str | None = None  # the one that would have fit, if they used none
    warnings: StoryWarnings = []


class NativePhrase(BaseModel):
    yours: str
    native: str


class ReportScores(BaseModel):
    content: Score
    structure: Score
    english: Score
    fluency: Score


class InterviewReport(BaseModel):
    overall: str
    scores: ReportScores
    strengths: list[str] = []
    improvements: list[str] = []
    questions: list[QuestionReview] = []
    native_phrases: list[NativePhrase] = []
    next_steps: list[str] = []


@dataclass(frozen=True)
class AnsweredQuestion:
    question: str
    answer: str
    wpm: float
    fillers: int
    content_note: str
    corrections: list[str]  # each as "yours -> correct"
    excluded: bool = False  # the candidate asked to repeat the question: not an answer
    doubtful: tuple[str, ...] = ()  # low-confidence recognition words, stripped of outer punctuation
    long_pauses: int = 0  # at the end: earlier constructors still work


def doubtful_line(item: AnsweredQuestion) -> str:
    """Line listing the doubtful words in an answer, or "" if none; shared by the report and lesson result."""
    if not item.doubtful:
        return ""
    return ("\nDoubtful recognition words (may be Whisper errors, not the candidate's): "
            f"{', '.join(item.doubtful)}.")


def build_report_message(answers: list[AnsweredQuestion], stories: Sequence[str] = (),
                         *, language: str | None = None) -> str:
    lang = language_name() if language is None else language
    counted = [item for item in answers if not item.excluded]
    parts = [
        f"{REPORT_HEADER}. The interview has ended. Evaluate the full interview based on their "
        f"{len(counted)} answers (if there were retries, count only the latest attempt for each question)."
    ]
    for number, item in enumerate(counted, start=1):
        corrections = "; ".join(item.corrections) or "none"
        parts.append(
            f'QUESTION {number}:\n"{item.question}"\n'
            f'ANSWER:\n"{item.answer}"\n'
            f"DATA: {item.wpm:.0f} words/min, {item.fillers} fillers. "
            f"Per-turn corrections: {corrections}. "
            f"Per-turn content note: {item.content_note or '(no note)'}"
            f"{doubtful_line(item)}"
        )
    parts.append("Return a JSON object in this exact shape:\n\n"
                 + (REPORT_SCHEMA_WITH_STORIES if stories else REPORT_SCHEMA))
    parts.append(REPORT_RULES.format(language=lang))
    if stories:
        parts.append(STORY_REPORT_RULES.format(titles="; ".join(f'"{title}"' for title in stories)))
    return "\n\n".join(parts)


def parse_report(text: str, story_titles: Sequence[str] = ()) -> InterviewReport:
    try:
        report = InterviewReport.model_validate(extract_json_object(text))
    except (FeedbackParseError, ValidationError) as exc:
        raise ReportParseError(str(exc)) from exc
    # Limits live in the prompt, but are enforced here too: the UI should not receive endless lists.
    known = {title.strip().casefold(): title for title in story_titles}

    def known_title(value: str | None) -> str | None:
        return known.get(value.strip().casefold()) if value else None

    questions = []
    for question in report.questions:
        story = known_title(question.story)
        better = None if story else known_title(question.better_story)
        questions.append(question.model_copy(update={
            "story": story, "better_story": better, "warnings": keep_warnings(question.warnings)}))
    return report.model_copy(update={
        "questions": questions,
        "strengths": report.strengths[:MAX_STRENGTHS],
        "improvements": report.improvements[:MAX_IMPROVEMENTS],
        "native_phrases": report.native_phrases[:MAX_NATIVE_PHRASES],
        "next_steps": report.next_steps[:MAX_NEXT_STEPS],
    })
