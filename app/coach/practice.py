"""A practice session: orchestrates each turn across voice, Interlocutor, Coach, and the database."""
from __future__ import annotations

import asyncio
import base64
import logging
import re
import time
from collections.abc import Awaitable, Callable, Collection, Coroutine, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime
from functools import partial
from typing import Any, Protocol, TypeVar

import numpy as np

from app.brain.base import Brain, BrainError, BrainSession
from app.classes.teaching import ASK_MAX, section_tag, speakable
from app.coach.catalog import Catalog, load_catalog
from app.coach.character import DEFAULT_CHARACTER_ID
from app.coach.correction import MAX_CORRECTION_CHARS, TranscriptChange, corrected_words
from app.coach.feedback import Feedback, FeedbackParseError, parse_feedback
from app.coach.lessons import (
    FIX_LESSON_MESSAGE, LESSON_RESULT_TIMEOUT_S, LessonParseError, LessonResult, build_lesson_result_message, find_lesson, parse_lesson_result,
)
from app.coach.report import (
    FIX_REPORT_MESSAGE, REPORT_TIMEOUT_S, AnsweredQuestion, InterviewReport, ReportParseError, build_report_message,
    parse_report,
)
from app.coach.stories import (
    FIX_STORY_RESULT_MESSAGE, STORY_RESULT_TIMEOUT_S, StoryDraft, StoryParseError, StoryResult,
    build_story_result_message, parse_story_result,
)
from app.i18n import DEFAULT_LOCALE, language_name, t
from app.store.db import ErrorStat, PronWord, SoundStat, Store
from app.voice.audio import SAMPLE_RATE, AudioError, decode_to_samples, is_silent_or_short, samples_to_wav
from app.voice.fluency import Fluency, compute_fluency, is_filler
from app.voice.phones import ipa, word_key
from app.voice.pronounce import (
    MAX_UNEXPLAINED, Issue, Phone, Pronouncer, PronunciationIssue, TurnPronunciation, WordAnalysis, WordVerdict,
)
from app.voice.style import VoiceStyle
from app.voice.types import TimedSpeech, Transcript, Word

log = logging.getLogger(__name__)

Emit = Callable[[dict], Awaitable[None]]
T = TypeVar("T")

START_TOKEN = "[START]"
WRAP_UP_TOKEN = "[WRAP_UP]"
REPEAT_TOKEN = "[REPEAT]"
INTERVIEW_OVER_MESSAGE = t("practice.interview_over", locale=DEFAULT_LOCALE)
LESSON_OVER_MESSAGE = t("practice.lesson_over", locale=DEFAULT_LOCALE)
STORY_OVER_MESSAGE = t("practice.story_over", locale=DEFAULT_LOCALE)
STORY_GONE_MESSAGE = t("practice.story_gone", locale=DEFAULT_LOCALE)
# Event notifying that closing is in progress, based on how the session ends (`finish_kind`).
PENDING_EVENTS = {"interview_report": "report_pending", "lesson_result": "lesson_result_pending",
                  "story_result": "story_result_pending"}
FIX_JSON_MESSAGE = (
    "Your previous reply was not valid JSON with the requested shape. "
    "Return ONLY the corrected JSON object, with no additional text."
)
COACH_DOWN_MESSAGE = t("practice.coach_down", locale=DEFAULT_LOCALE, error="{}")
ANALYSIS_FAILED_MESSAGE = t("practice.analysis_failed", locale=DEFAULT_LOCALE)
# Correcting the last turn's transcript: message to the Coach and why it cannot be corrected.
CORRECTION_HEADER = "CORRECTION OF PREVIOUS TURN"
CORRECTION_NOT_LAST = t("practice.correction_not_last", locale=DEFAULT_LOCALE)
CORRECTION_SESSION_OVER = t("practice.correction_session_over", locale=DEFAULT_LOCALE)
CORRECTION_TOO_EARLY = t("practice.correction_too_early", locale=DEFAULT_LOCALE)
CORRECTION_BUSY = t("practice.correction_busy", locale=DEFAULT_LOCALE)
CORRECTION_LENGTH = t("practice.correction_length", locale=DEFAULT_LOCALE, max_chars=MAX_CORRECTION_CHARS)
CORRECTION_NO_CHANGES = t("practice.correction_no_changes", locale=DEFAULT_LOCALE)
REDO_FAILED_PREFIX = t("practice.redo_failed_prefix", locale=DEFAULT_LOCALE)
# Class with the instructor: current section and written questions.
TYPED_TOKEN = "[TYPED]"
NOT_A_CLASS = t("practice.not_a_class", locale=DEFAULT_LOCALE)
ASK_BUSY = t("practice.ask_busy", locale=DEFAULT_LOCALE)
ASK_LENGTH = t("practice.ask_length", locale=DEFAULT_LOCALE, max_chars=ASK_MAX)
INVALID_MESSAGE = t("practice.invalid_message", locale=DEFAULT_LOCALE)
CLOSE_TIMEOUT_S = 30.0
MAX_TURN_S = 310.0  # longer turns are rejected (the UI caps recording at 300 s)
TURN_TOO_LONG_MESSAGE = t("practice.turn_too_long", locale=DEFAULT_LOCALE, max_s=f"{MAX_TURN_S:.0f}")
# faster-whisper only keeps the last ~223 tokens of initial_prompt: long lists truncate the front
# (the filler prefix and topic/question terms), never the profile keywords, which go at the end.
MAX_VOCABULARY = 41  # fits topic, question terms, the three names, and the 30 profile keywords
# Below this Whisper confidence, a non-filler word is doubtful: on real user audio
# it flags ~5% of words, including nearly all misrecognitions (environment 0.22, driver 0.10).
DOUBTFUL_PROB = 0.4
DOUBTFUL_CONTEXT_WORDS = 2  # context words on each side of a doubtful word in the message to the Coach
PRONUNCIATION_HEADER = "MEASURED PRONUNCIATION"
WEAK_SOUNDS_LIMIT = 3  # weak sounds sent to the Coach and used to break ties in turn issues
NO_PRONUNCIATION_NOTE = t("practice.no_pronunciation_note", locale=DEFAULT_LOCALE)
TOPIC_STOPWORDS = frozenset({"a", "an", "the", "of", "and", "or", "about", "my", "conversation", "chat", "talk"})
_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9'+-]*")
_PRONOUN_I = frozenset({"I", "I'm", "I've", "I'd", "I'll"})
_CONTROL_TAG_RE = re.compile(r"\[(?:REPEAT|ANSWER \d+/\d+)\]\s*")
# Interlocutor expression tags ([face:happy], [move:nod]): anywhere, case-insensitive, including
# malformed ones ([face:very-happy], [face:happy, move:nod], [face:]): stripped whole, and id is the first
# identifier-like token inside.
_AVATAR_TAG_RE = re.compile(r"\s*\[\s*(face|move)\s*:([^\]\n]*)\]\s*", re.IGNORECASE)
_AVATAR_ID_RE = re.compile(r"[A-Za-z_]+")
PRACTICE_WORDS_MAX = 5  # words in "Practice your words" when the session ends
PRACTICE_WORDS_PENDING = 2  # slots reserved for older pending words, if any


class Transcriber(Protocol):
    def transcribe(self, samples: np.ndarray, vocabulary: list[str] | None = None) -> Transcript: ...


class Synthesizer(Protocol):
    voice: str
    speed: float
    style: VoiceStyle

    def set_voice(self, voice: str, speed: float, style: VoiceStyle | None = None) -> None: ...
    def synthesize(self, text: str, voice: str | None = None, speed: float | None = None,
                   style: VoiceStyle | None = None) -> bytes: ...
    def synthesize_timed(
        self, text: str, speed: float | None = None, style: VoiceStyle | None = None, *, voice: str | None = None
    ) -> TimedSpeech: ...
    def synthesize_phones(self, phones: Sequence[str]) -> bytes: ...


@dataclass(frozen=True)
class SessionConfig:
    """Everything a session needs; built by app/coach/modes.py according to the mode."""
    mode: str
    topic: str
    level: str
    interlocutor_model: str
    interlocutor_effort: str
    coach_model: str
    coach_effort: str
    interlocutor_prompt: str = ""
    coach_prompt: str = ""
    vocabulary_seed: tuple[str, ...] = ()  # fixed mode terms (e.g. from profile) for Whisper's prompt
    max_answers: int | None = None  # None = unlimited; in interview and lesson, the question count
    # how it ends: "interview_report", "lesson_result", "story_result", or None (conversation)
    finish_kind: str | None = None
    lesson_id: str | None = None
    lesson_card: dict | None = None  # lesson card, saved alongside its result
    story_id: int | None = None  # story round: which story, with which help ("full", "cues", or "none"), and question
    story_help: str | None = None
    story_question: str | None = None
    story_titles: tuple[str, ...] = ()  # interview with bank: titles of approved stories
    # class with the companion: which class, its section titles (activity comes next), and starting section
    class_id: int | None = None
    class_titles: tuple[str, ...] = ()
    class_section: int = 0
    # Faces and gestures the Interlocutor may request (avatar.yaml); avatar_error: YAML was broken
    faces: tuple[str, ...] = ()
    moves: tuple[str, ...] = ()
    avatar_error: str | None = None
    base_face: str = "neutral"  # idle face in the session (mood's face in conversation)
    companion_error: str | None = None  # broken character.yaml: conversation continues without mood or stage
    character_id: str = DEFAULT_CHARACTER_ID
    companion_name: str = "Companion"
    locale: str = "en"  # active locale captured when the session starts (for closing LLM prompts)


@dataclass(frozen=True)
class AvatarCue:
    """Face and gesture requested by an Interlocutor reply."""
    face: str = "neutral"
    move: str | None = None


@dataclass
class _LastTurn:
    """Last turn with a transcript, the only one that can be corrected: state needed to redo analysis and undo
    side effects from the misheard text."""
    turn_id: int
    retry: bool
    attempt: int
    prompt_text: str  # line being answered (on a retry, the retried question)
    previous: str | None  # on a retry, the previous attempt
    question_index: int  # its entry in `_answered`
    before_turn: tuple[tuple[str, str] | None, int]  # (_last_turn, _attempt) from before the turn
    words: tuple[Word, ...]  # Whisper's words: changes are always computed against these
    text: str  # current transcript: Whisper's or the corrected one
    tag: str = ""  # in class, the section tag sent to the companion (correction preserves it)
    phones: list[Phone] | None = None  # turn phonemes, to re-align against corrected text
    feedback: Feedback | None = None  # latest feedback: its corrections are what is stored in error memory
    spoken: dict[str, int] = field(default_factory=dict)  # word_key -> spoken attempt id recorded by this turn
    corrected_spoken: set[str] = field(default_factory=set)  # `spoken` keys recorded by a correction
    analyzed: bool = False  # feedback has already been emitted
    replied: bool = False  # companion replied: the exchange is in context
    repeat: bool = False  # companion treated it as a repeat request (does not count)
    correcting: bool = False  # a correction is currently in progress


def proper_terms(text: str) -> list[str]:
    """Non-sentence-initial proper nouns, acronyms, and tokens with digits: what Whisper often misses."""
    found: list[str] = []
    for match in _TOKEN_RE.finditer(text):
        token = match.group()
        i = match.start() - 1
        while i >= 0 and text[i].isspace():
            i -= 1
        sentence_start = i < 0 or text[i] in ".!?"
        if (any(c.isdigit() for c in token)
                or (len(token) >= 2 and token.isupper())
                or (token[0].isupper() and not sentence_start and token not in _PRONOUN_I)):
            found.append(token)
    return found


def extract_vocabulary(topic: str, partner_line: str, seed: Sequence[str] = ()) -> list[str]:
    """Vocabulary for Whisper's prompt: terms from the topic, the partner line, and the mode seed."""
    found = [t for t in _TOKEN_RE.findall(topic) if t.lower() not in TOPIC_STOPWORDS]
    found += proper_terms(partner_line)
    found += list(seed)
    return list(dict.fromkeys(found))[:MAX_VOCABULARY]


def answer_tag(k: int, n: int) -> str:
    """Tag for each counted answer: the Interlocutor tracks the count without announcing it."""
    return f"[ANSWER {k}/{n}]"


def answer_message(text: str, k: int, total: int | None, last_answer: bool) -> str:
    """Message to the Interlocutor with the student's `k`-th answer: prefixed with [ANSWER k/N] if the mode counts
    answers, and suffixed with [WRAP_UP] on the final answer so they wrap up."""
    message = text if total is None else f"{answer_tag(k, total)} {text}"
    return f"{message}\n\n{WRAP_UP_TOKEN}" if last_answer else message


def tagged(tag: str, text: str) -> str:
    """In class, text prefixed with its section tag (`section_tag`); without a tag, unchanged."""
    return f"{tag} {text}" if tag else text


def split_avatar_tags(reply: str, faces: Sequence[str], moves: Sequence[str]) -> tuple[str, AvatarCue]:
    """Strips [face:...] and [move:...] tags from the reply wherever they appear: never spoken, shown, or saved.
    Face is the first allowed one (otherwise "neutral") and move is the first allowed one (otherwise None). Runs
    before strip_control_tags so a tag before [REPEAT] does not hide it."""
    face: str | None = None
    move: str | None = None
    for kind, inner in _AVATAR_TAG_RE.findall(reply):
        found = _AVATAR_ID_RE.search(inner)
        value = found.group().lower() if found else ""
        if kind.lower() == "face" and face is None and value in faces:
            face = value
        elif kind.lower() == "move" and move is None and value in moves:
            move = value
    text = _AVATAR_TAG_RE.sub(" ", reply).strip()
    return text, AvatarCue(face or "neutral", move)


def strip_control_tags(reply: str) -> tuple[str, bool]:
    """Strips control tags ([REPEAT], [ANSWER k/N]) from the Interlocutor reply: never spoken or shown.
    Returns the clean text and whether it started with [REPEAT] (the candidate asked to repeat the question)."""
    repeat = reply.lstrip().startswith(REPEAT_TOKEN)
    return _CONTROL_TAG_RE.sub("", reply).strip(), repeat


def format_recurrent_errors(stats: list[ErrorStat]) -> str:
    if not stats:
        return "(no data yet)"
    return "\n".join(
        f'- {s.category} (seen {s.count}×), last: "{s.last_example}" → "{s.last_correction}"' for s in stats
    )


def format_weak_sounds(stats: list[SoundStat], *, locale: str | None = None) -> str:
    """The student's weakest sounds for the Coach prompt, using catalog names."""
    if not stats:
        return "(no data yet)"
    try:
        names = load_catalog(locale=locale).names(s.category for s in stats)
    except ValueError:  # with a broken catalog, the session warns on start; ids suffice here
        names = [s.category for s in stats]
    return "\n".join(
        f"- {name}: {s.words} {'word' if s.words == 1 else 'words'}, {s.status}" for name, s in zip(names, stats)
    )


def format_pronunciation(analysis: TurnPronunciation, catalog: Catalog) -> str:
    """One line per measured issue in the turn, for the message to the Coach; "" if none."""
    return "\n".join(
        f'- "{issue.word}": said {issue.produced_ipa}, expected {issue.expected_ipa} — '
        f'{", ".join(catalog.names(issue.categories))}'
        for issue in analysis.issues
    )


def format_fluency(f: Fluency) -> str:
    fillers = ", ".join(f"{word}×{n}" for word, n in f.fillers.items()) or "none"
    return (f"{f.speaking_time:.0f} s speaking, {f.wpm:.0f} words/min, "
            f"{len(f.long_pauses)} long pauses, fillers: {fillers}")


def clean_word(text: str) -> str:
    """The word stripped of outer punctuation."""
    return text.strip().strip('.,!?;:"')


def doubtful_indices(words: Sequence[Word]) -> list[int]:
    """Indices of words Whisper is unsure about: low confidence, non-filler, and containing letters or digits."""
    return [
        i for i, word in enumerate(words)
        if word.prob < DOUBTFUL_PROB and not is_filler(word.text) and any(c.isalnum() for c in word.text)
    ]


def format_doubtful(words: Sequence[Word], indices: Sequence[int]) -> str:
    """One line per doubtful word with its context, for the message to the Coach."""
    lines = []
    for i in indices:
        context = " ".join(w.text for w in words[max(i - DOUBTFUL_CONTEXT_WORDS, 0):i + DOUBTFUL_CONTEXT_WORDS + 1])
        lines.append(f'- "{clean_word(words[i].text)}" in "…{context}…"')
    return "\n".join(lines)


def build_coach_message(transcript: str, prompt_text: str, fluency: Fluency, previous_attempt: str | None,
                        doubtful: str = "", pronunciation: str = "") -> str:
    parts = [
        f'USER TURN:\n"{transcript}"',
        f'PREVIOUS INTERLOCUTOR TURN:\n"{prompt_text}"',
        f"FLUENCY: {format_fluency(fluency)}",
    ]
    if doubtful:
        parts.append("DOUBTFUL WORDS (speech recognition is unsure about these; they may be Whisper errors, "
                     f"not the student's):\n{doubtful}")
    if pronunciation:
        parts.append(f'{PRONUNCIATION_HEADER} (phonemes, approximate; explain ONLY these words in "pronunciation"):\n'
                     f"{pronunciation}")
    if previous_attempt is not None:
        parts.append(f'RETRY. Their previous attempt was:\n"{previous_attempt}"')
    return "\n\n".join(parts)


def build_correction_message(text: str, whisper_text: str, changes: Sequence[TranscriptChange], prompt_text: str,
                             fluency: Fluency, previous: str | None, pronunciation: str) -> str:
    """Message to the Coach when the student corrects their last turn's transcript: what Whisper wrote, what changed,
    and then the corrected turn as a normal one without doubtful words (the student reviewed the entire text)."""
    def quoted(words: str, empty: str) -> str:
        return f'"{words}"' if words else empty

    changed = "; ".join(f"{quoted(c.heard, '(added)')} → {quoted(c.meant, '(removed)')}" for c in changes)
    return "\n\n".join([
        f"{CORRECTION_HEADER}: the student corrected what speech recognition misheard in the turn you just "
        "reviewed. Disregard the feedback you gave for that turn and provide full feedback for the corrected text, "
        "using the same JSON shape. What changed is what they actually said: never treat it as a recognition error. "
        'Leave "misheard" empty: [].',
        f'WHAT WHISPER WROTE:\n"{whisper_text}"',
        f"CHANGES: {changed}",
        build_coach_message(text, prompt_text, fluency, previous, "", pronunciation),
    ])


def _unconfirmed(indices: Sequence[int], analysis: TurnPronunciation | None) -> list[int]:
    """Doubtful words that remain doubtful: those not confirmed by phonemes (all of them if pronunciation was not measured)."""
    confirmed = set(analysis.confirmed) if analysis is not None else set()
    return [i for i in indices if i not in confirmed]


def _recognised(word: WordAnalysis) -> bool:
    """The word was genuinely heard: it has matching phonemes and either Whisper is sure or phonemes confirm it."""
    return (bool(word.expected) and bool(word.produced) and word.unexplained <= MAX_UNEXPLAINED
            and (not word.doubtful or word.confirmed))


def _category_items(ids: Sequence[str], catalog: Catalog) -> list[dict]:
    """Categories with their catalog name and explanation; categories no longer in the catalog are omitted."""
    return [{"id": c.id, "name": c.name, "explanation": c.explanation}
            for c in (catalog.categories[i] for i in ids if i in catalog.categories)]


def _issue_event(issue: PronunciationIssue, catalog: Catalog, tip: str | None) -> dict:
    """An issue as received by the browser and database: categories with catalog name and explanation,
    and the Coach's tip if provided."""
    return {**issue.to_dict(), "categories": _category_items(issue.categories, catalog), "tip": tip}


def _feedback_event(turn_id: int, fluency: Fluency, feedback: dict | None, pronunciation: dict | None,
                    error: str | None, raw: str | None) -> dict:
    """Turn `feedback` event: with `error` if analysis failed, or raw response (`raw`) if the Coach did not return valid JSON."""
    event: dict = {"type": "feedback", "turn_id": turn_id, "fluency": fluency.to_dict(), "feedback": feedback,
                   "pronunciation": pronunciation}
    if error:
        event["error"] = error
    elif feedback is None:
        event["raw"] = raw
    return event


def _unchecked(words: Sequence[Word], changes: Sequence[TranscriptChange]) -> list[WordVerdict]:
    """Without re-measuring pronunciation, each new word with letters in the correction stays unchecked."""
    return [WordVerdict(i, clean_word(words[i].text), "unchecked", "", "", (), None)
            for change in changes for i in change.meant_indices if any(c.isalpha() for c in words[i].text)]


def _change_items(changes: Sequence[TranscriptChange], verdicts: Sequence[WordVerdict],
                  catalog: Catalog | None) -> list[dict]:
    """Correction changes as received by the browser: heard, meant, time window, and each new word's verdict
    with catalog categories."""
    by_index = {verdict.index: verdict for verdict in verdicts}

    def item(verdict: WordVerdict) -> dict:
        return {"index": verdict.index, "word": verdict.word, "verdict": verdict.verdict,
                "expected_ipa": verdict.expected_ipa, "produced_ipa": verdict.produced_ipa,
                "categories": _category_items(verdict.categories, catalog) if catalog is not None else []}

    return [{"heard": change.heard, "meant": change.meant, "start": change.start, "end": change.end,
             "words": [item(by_index[i]) for i in change.meant_indices if i in by_index]} for change in changes]


def _history_view(analysis: TurnPronunciation, verdicts: Sequence[WordVerdict]) -> TurnPronunciation:
    """Corrected turn measurement as recorded in word history: each changed word counts according to its verdict.
    Whisper errors count as-is (no issues). Pronunciation errors use the verdict's sounds: normal measurement misses
    some (omitted initial consonant only counts in corrections) and would record a pass. Unexplained or unchecked
    words are not recorded."""
    by_index = {verdict.index: verdict for verdict in verdicts}
    words: list[WordAnalysis] = []
    for word in analysis.words:
        verdict = by_index.get(word.index)
        if verdict is None or verdict.verdict == "whisper_error":
            words.append(word)
        elif verdict.verdict == "pronunciation_error":
            words.append(replace(word, issues=tuple(Issue(c, "", "") for c in verdict.categories), unexplained=0))
    return replace(analysis, words=tuple(words))


def _allowed_issue(issue: PronunciationIssue, store: Store) -> PronunciationIssue | None:
    """Issue without categories blocked as false alarms on its word; None if none remain."""
    categories = store.allowed_categories(issue.word, issue.categories)
    return replace(issue, categories=categories) if categories else None


def _ranked_words(issues: Sequence[PronunciationIssue]) -> list[tuple[PronunciationIssue, tuple[str, ...]]]:
    """Session words (`word_key`), ordered from most to least important. Verified `misheard` words first
    (any occurrence with `meant`): they said another word, the motivating case; within those, more occurrences,
    then earlier appearance. Then measured words: more occurrences, more categories across all occurrences,
    then earlier appearance. Each entry is (occurrence with most categories, union of categories across all
    occurrences starting with that occurrence's categories)."""
    groups: dict[str, list[PronunciationIssue]] = {}
    for issue in issues:
        groups.setdefault(word_key(issue.word), []).append(issue)
    ranked = []
    for first_seen, group in enumerate(groups.values()):
        best = max(group, key=lambda i: len(i.categories))  # max: first among ties
        union = tuple(dict.fromkeys([*best.categories, *(c for i in group for c in i.categories)]))
        misheard = any(i.meant is not None for i in group)
        key = (0, -len(group), 0, first_seen) if misheard else (1, -len(group), -len(union), first_seen)
        ranked.append((key, best, union))
    return [(best, union) for _, best, union in sorted(ranked, key=lambda item: item[0])]


def rank_session_words(issues: Sequence[PronunciationIssue]) -> list[PronunciationIssue]:
    """One issue per word (`word_key`), from most to least important (see `_ranked_words`: verified `misheard` first).
    The word is represented by its occurrence with the most categories, carrying all categories failed in the session
    (if different sounds failed in different turns, all of them)."""
    return [replace(best, categories=union) for best, union in _ranked_words(issues)]


def _before_today(timestamp: str, today: date) -> bool:
    """Whether a timestamp stored by Store (UTC ISO) falls before today in the user's local day."""
    try:
        return datetime.fromisoformat(timestamp).astimezone().date() < today
    except ValueError:
        return False


def _allowed_pending(store: Store, exclude: Sequence[str], today: date | None = None) -> list[PronWord]:
    """Up to PRACTICE_WORDS_PENDING older pending words, keeping only categories not blocked as false alarms.
    A fully blocked word (two "I said it right" after an attempt leave it in history) takes no slot.

    Words that entered history before today come first (local day; since `last_seen` is never earlier than
    `added_at`, these are also those added or last seen before today), in history order; if fewer, any pending."""
    today = today or datetime.now().date()
    pending = sorted(store.pending_pron_words(None, exclude=exclude),
                     key=lambda saved: not _before_today(saved.added_at, today))  # stable: preserves order
    kept: list[PronWord] = []
    for saved in pending:
        categories = store.allowed_categories(saved.word, saved.categories)
        if categories:
            kept.append(replace(saved, categories=categories))
            if len(kept) == PRACTICE_WORDS_PENDING:
                break
    return kept


def build_practice_words(session_issues: Sequence[tuple[int, PronunciationIssue]], store: Store,
                         catalog: Catalog) -> list[dict]:
    """Items for the `practice_words` event: up to PRACTICE_WORDS_MAX words, with PRACTICE_WORDS_PENDING slots
    reserved for older pending words from history if any. False-alarm-blocked categories are removed before
    allocating slots, including on pending words. Only displayed words enter history (those that do not fit are
    dropped)."""
    allowed = [(turn_id, kept) for turn_id, issue in session_issues
               if (kept := _allowed_issue(issue, store)) is not None]
    turn_of = {id(issue): turn_id for turn_id, issue in allowed}  # _ranked_words returns these same objects
    ranked = _ranked_words([issue for _, issue in allowed])
    pending = _allowed_pending(store, exclude=[issue.word for _, issue in allowed])

    def has_clip(turn_id: int | None, start: float | None, end: float | None) -> bool:
        turn = store.get_turn(turn_id) if turn_id is not None else None
        return turn is not None and turn["audio_path"] is not None and start is not None and end is not None

    items: list[dict] = []
    for issue, categories in ranked[:PRACTICE_WORDS_MAX - len(pending)]:
        turn_id = turn_of[id(issue)]  # the clip and "what it sounded like" come from the occurrence with most categories
        saved = store.add_pron_word(issue.word, issue.produced_ipa, issue.expected_ipa, categories, turn_id,
                                    issue.start, issue.end)
        items.append({"id": saved.id, "word": saved.word, "display": saved.display, "level": saved.level,
                      "produced_ipa": issue.produced_ipa, "expected_ipa": issue.expected_ipa,
                      "categories": _category_items(categories, catalog), "source": "session",
                      "has_clip": has_clip(turn_id, issue.start, issue.end)})
    for saved in pending:
        items.append({"id": saved.id, "word": saved.word, "display": saved.display, "level": saved.level,
                      "produced_ipa": saved.produced_ipa, "expected_ipa": saved.expected_ipa,
                      "categories": _category_items(saved.categories, catalog), "source": "pending",
                      "has_clip": has_clip(saved.turn_id, saved.clip_start, saved.clip_end)})
    return items


def _answered_question(question: str, answer: str, fluency: Fluency, feedback: Feedback | None,
                       excluded: bool = False, doubtful: tuple[str, ...] = ()) -> AnsweredQuestion:
    return AnsweredQuestion(
        question=question, answer=answer, wpm=fluency.wpm, fillers=sum(fluency.fillers.values()),
        content_note=feedback.content if feedback else "",
        corrections=[f"{c.yours} → {c.correct}" for c in feedback.corrections] if feedback else [],
        excluded=excluded, doubtful=doubtful, long_pauses=len(fluency.long_pauses),
    )


class PracticeSession:
    def __init__(self, session_id: int, config: SessionConfig, interlocutor: BrainSession, coach: BrainSession,
                 stt: Transcriber, tts: Synthesizer, store: Store, emit: Emit, pronouncer: Pronouncer | None = None,
                 catalog: Catalog | None = None) -> None:
        self.session_id = session_id
        self.config = config
        self.last_partner_line = ""
        self.answers = 0  # counted answers: turns with transcripts that are not retries or repeat requests
        self.done = False  # interview, lesson, or round ended: no further turns accepted
        self.help_opened = False  # in story round, whether "show points" was opened (halves level gain)
        self.section = config.class_section  # in class, viewed section (len(class_titles) is the activity)
        self._interlocutor = interlocutor
        self._coach = coach
        self._stt = stt
        self._tts = tts
        self._store = store
        self._emit = emit
        self._last_turn: tuple[str, str] | None = None  # (interlocutor line, student's last attempt)
        self._last_record: _LastTurn | None = None  # last turn with transcript: the one that can be corrected
        self._attempt = 1
        # One entry per counted turn, for the report or result. A repeat request is marked excluded and never
        # deleted: _analyze writes by index.
        self._answered: list[AnsweredQuestion] = []
        self._finished = False
        self._pending: set[asyncio.Task] = set()
        self._coach_lock = asyncio.Lock()  # a Coach exchange (turn + possible JSON fix) is atomic
        # Pronunciation: without a phoneme model or valid catalog, the session still works without measuring it.
        self._pronouncer = pronouncer if catalog is not None else None
        self._catalog = catalog
        # (turn_id, issue) across the whole session, including verified `misheard`: final list comes from here.
        self._session_issues: list[tuple[int, PronunciationIssue]] = []

    @classmethod
    async def start(cls, config: SessionConfig, brain: Brain, stt: Transcriber, tts: Synthesizer,
                    store: Store, emit: Emit, pronouncer: Pronouncer | None = None) -> PracticeSession:
        # Prompts are already rendered by app/coach/modes.py (with profile and error memory).
        catalog: Catalog | None = None
        catalog_error: str | None = None
        if pronouncer is not None:
            try:
                catalog = load_catalog(locale=config.locale)  # editable: read at the start of each session
            except ValueError as exc:
                log.warning("Invalid pronunciation catalog; session continues without pronunciation scoring: %s", exc)
                catalog_error = f"{exc} {t('practice.no_pronunciation_note', locale=config.locale)}"
        opened: list[BrainSession] = []
        session_id: int | None = None
        try:
            interlocutor = await brain.open_session(config.interlocutor_prompt, config.interlocutor_model, config.interlocutor_effort)
            opened.append(interlocutor)
            coach = await brain.open_session(config.coach_prompt, config.coach_model, config.coach_effort)
            opened.append(coach)
            session_id = store.create_session(config.mode, config.topic, config.interlocutor_model, config.coach_model)
            session = cls(session_id, config, interlocutor, coach, stt, tts, store, emit, pronouncer, catalog)
            await emit({"type": "session", "session_id": session_id, "base_face": config.base_face})
            opening, cue = split_avatar_tags(await interlocutor.send(START_TOKEN), config.faces, config.moves)
            await session._speak(strip_control_tags(opening)[0], cue)
            # After `session`: an earlier error would make the UI treat startup as failed.
            for error in (catalog_error, config.avatar_error, config.companion_error):
                if error:
                    await emit({"type": "error", "message": error})
        except BaseException:
            await asyncio.gather(*(b.close() for b in opened), return_exceptions=True)
            if session_id is not None:
                store.end_session(session_id)
            raise
        return session

    async def _speak(self, text: str, cue: AvatarCue = AvatarCue(), replaces: bool = False) -> None:
        """Speaks a reply from the companion; with `replaces`, replaces the last reply (on turn correction). In class,
        the chat receives the full text and voice never reads code or markdown markers (`speakable`): if nothing
        remains to speak, `reply_audio` is sent without audio."""
        self.last_partner_line = text
        event = {"type": "reply_text", "text": text, "face": cue.face, "move": cue.move}
        if replaces:
            event["replaces"] = True
        await self._emit(event)
        spoken = speakable(text) if self._in_class else text
        if self._in_class and not spoken:  # code only: nothing to say
            await self._emit({"type": "reply_audio", "mime": "audio/wav", "audio_b64": None, "visemes": []})
            return
        speech = await asyncio.to_thread(self._tts.synthesize_timed, spoken)
        await self._emit({"type": "reply_audio", "mime": "audio/wav",
                          "audio_b64": base64.b64encode(speech.wav).decode("ascii"),
                          "visemes": [list(segment) for segment in speech.visemes]})

    @property
    def _in_class(self) -> bool:
        """Class with the companion: the only session with sections, written questions, and a voice that skips code."""
        return self.config.class_id is not None

    def _section_tag(self) -> str:
        """Tag of the currently viewed section, prefixed to what reaches the companion (spoken or typed); "" outside class."""
        return section_tag(self.config.class_titles, self.section) if self._in_class else ""

    async def set_section(self, index: int) -> None:
        """Class: switches to section `index` (activity is `len(class_titles)`) and persists it in the DB.
        Does not reply; emits an `error` outside class or with an invalid index."""
        if not self._in_class:
            await self._emit({"type": "error", "message": t("practice.not_a_class", locale=self.config.locale)})
            return
        if not 0 <= index <= len(self.config.class_titles):
            await self._emit({"type": "error", "message": t("practice.invalid_message", locale=self.config.locale)})
            return
        self.section = index
        self._store.set_class_section(self.config.class_id, index)

    async def ask_typed(self, text: str) -> None:
        """Class: a written question sent only to the companion with its section tag. Not a turn: not saved to the DB (does
        not count as a studied day), does not go to Coach or measure pronunciation, and never emits `transcript`,
        `feedback`, or `progress`. Emits `error` if disallowed."""
        text = text.strip()
        record = self._last_record
        if not self._in_class:
            error: str | None = t("practice.not_a_class", locale=self.config.locale)
        elif self.done or self._finished:
            error = self._over_message()
        elif record is not None and record.correcting:
            error = t("practice.ask_busy", locale=self.config.locale)
        elif not 1 <= len(text) <= ASK_MAX:
            error = t("practice.ask_length", locale=self.config.locale, max_chars=ASK_MAX)
        else:
            error = None
        if error is not None:
            await self._emit({"type": "error", "message": error})
            return
        # The prior spoken turn stops being the last one and can no longer be corrected: redo_last redoes the companion's
        # latest exchange, which is now this question.
        self._last_record = None
        try:
            reply = await self._interlocutor.send(f"{TYPED_TOKEN} {tagged(self._section_tag(), text)}")
        except BrainError as exc:
            await self._emit({"type": "error", "message": t("practice.interlocutor_no_reply", locale=self.config.locale, error=exc)})
            return
        reply, cue = split_avatar_tags(reply, self.config.faces, self.config.moves)
        await self._speak(strip_control_tags(reply)[0], cue)

    def _over_message(self) -> str:
        if self.config.finish_kind == "lesson_result":
            return t("practice.lesson_over", locale=self.config.locale)
        if self.config.finish_kind == "story_result":
            return t("practice.story_over", locale=self.config.locale)
        return t("practice.interview_over", locale=self.config.locale)

    def mark_help_opened(self) -> None:
        """Opened "show points" in the round: only counts if help was not full (with full help there is nothing to
        open) and while the round is still active; how many times it is opened does not matter."""
        if self.config.story_help in ("cues", "none") and not (self.done or self._finished):
            self.help_opened = True

    def _last_counted_index(self) -> int:
        """Last counted entry: a retry replaces it (repeat requests are excluded)."""
        return max(i for i, item in enumerate(self._answered) if not item.excluded)

    async def handle_turn(self, audio: bytes, retry: bool = False) -> None:
        if self.done:
            await self._emit({"type": "error", "message": self._over_message()})
            return
        started = time.perf_counter()
        try:
            samples = await asyncio.to_thread(decode_to_samples, audio)
        except AudioError as exc:
            await self._emit({"type": "error", "message": t("practice.audio_unreadable", locale=self.config.locale, error=exc)})
            return
        if len(samples) > MAX_TURN_S * SAMPLE_RATE:  # neither transcribed nor counted as a turn
            await self._emit({"type": "error", "message": t("practice.turn_too_long", locale=self.config.locale, max_s=f"{MAX_TURN_S:.0f}")})
            return
        if is_silent_or_short(samples):
            await self._emit({"type": "no_speech"})
            return
        # Line the student is answering: on a retry, the retried question.
        answering = self._last_turn[0] if retry and self._last_turn is not None else self.last_partner_line
        vocabulary = extract_vocabulary(self.config.topic, answering, self.config.vocabulary_seed)
        transcript = await asyncio.to_thread(partial(self._stt.transcribe, samples, vocabulary=vocabulary))
        if not transcript.text.strip():
            await self._emit({"type": "no_speech"})
            return

        fluency = compute_fluency(transcript.words)
        indices = doubtful_indices(transcript.words)
        doubtful_words = tuple(clean_word(transcript.words[i].text) for i in indices)
        before_turn = (self._last_turn, self._attempt)  # to undo the turn if it turns out to be a repeat request
        if retry and self._last_turn is not None:
            prompt_text, previous = self._last_turn
            self._attempt += 1
            question_index = self._last_counted_index()  # retry does not consume a question: replaces the last one
        else:
            retry = False
            prompt_text, previous = self.last_partner_line, None
            self._attempt = 1
            self.answers += 1
            question_index = len(self._answered)
            self._answered.append(_answered_question(prompt_text, transcript.text, fluency, None,
                                                          doubtful=doubtful_words))
        self._last_turn = (prompt_text, transcript.text)

        turn_id = self._store.add_turn(self.session_id, self._attempt, prompt_text, transcript.text,
                                       samples_to_wav(samples, SAMPLE_RATE))
        record = _LastTurn(turn_id, retry, self._attempt, prompt_text, previous, question_index, before_turn,
                           tuple(transcript.words), transcript.text, tag=self._section_tag())
        self._last_record = record
        await self._emit({"type": "transcript", "turn_id": turn_id, "retry": retry, "attempt": self._attempt,
                          **transcript.to_dict(), "doubtful": indices})

        # Path B: pronunciation and Coach run in the background; Interlocutor reply does not wait for them.
        self._in_background(self._analyze(record, fluency, samples, indices))

        if retry:
            return  # on a retry the conversation does not advance
        total = self.config.max_answers
        last_answer = total is not None and self.answers >= total
        if total is not None:
            await self._emit({"type": "progress", "answered": self.answers, "total": total})
        if last_answer:
            self.done = True  # from here on any new turn is rejected
        message = answer_message(tagged(record.tag, transcript.text), self.answers, total, last_answer)
        try:
            try:
                reply = await self._interlocutor.send(message)
            except BrainError as exc:
                await self._emit({"type": "error", "message": t("practice.interlocutor_no_reply", locale=self.config.locale, error=exc)})
            else:
                reply, cue, last_answer = await self._take_reply(record, reply, last_answer)
                self._store.set_turn_reply(turn_id, reply)
                await self._speak(reply, cue)
                latency = time.perf_counter() - started
                self._store.set_turn_latency(turn_id, latency)
                log.info("Turn %s: interlocutor voice ready %.1f s after receiving audio", turn_id, latency)
        finally:
            if last_answer:
                await self.finish()  # auto-close: result arrives even if voice or database fails

    async def _undo_answer(self, question_index: int, before_turn: tuple[tuple[str, str] | None, int]) -> None:
        """The candidate asked to repeat the question: the turn does not count and its entry is excluded;
        a later retry returns to the last counted answer."""
        self.answers -= 1
        self._answered[question_index] = replace(self._answered[question_index], excluded=True)
        self._last_turn, self._attempt = before_turn
        if self.config.max_answers is not None:
            await self._emit({"type": "progress", "answered": self.answers, "total": self.config.max_answers})

    async def _take_reply(self, record: _LastTurn, reply: str, last_answer: bool) -> tuple[str, AvatarCue, bool]:
        """Interlocutor reply to a turn (new or redone) stripped of its tags, with face and move. If they ask to
        repeat the question in a mode that counts answers, the turn stops counting and, if it would have been the final
        answer, the session does not close. Also returns whether the session closes with it."""
        reply, cue = split_avatar_tags(reply, self.config.faces, self.config.moves)
        reply, repeat = strip_control_tags(reply)
        record.replied, record.repeat = True, repeat and self.config.max_answers is not None
        if record.repeat:  # in conversation the tag is just stripped
            await self._undo_answer(record.question_index, record.before_turn)
            if last_answer:
                self.done = False  # did not close: clarifies last question and next answer will be the final one
        return reply, cue, last_answer and not record.repeat

    def _in_background(self, analysis: Coroutine[Any, Any, None]) -> None:
        """Launches a background analysis: finish() and close() await it."""
        task = asyncio.create_task(analysis)
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)

    async def _analyze(self, record: _LastTurn, fluency: Fluency, samples: np.ndarray, indices: Sequence[int]) -> None:
        turn_id, words = record.turn_id, record.words
        # Phonemes are computed while the previous turn is still with the Coach; the lock keeps turn ordering.
        measuring = asyncio.create_task(self._measure_pronunciation(turn_id, samples, words, indices))
        analysis: TurnPronunciation | None = None
        feedback: Feedback | None = None
        verified: list[PronunciationIssue] = []
        raw: str | None = None
        error: str | None = None
        try:
            async with self._coach_lock:
                measurement = await measuring
                if measurement is not None:
                    analysis, record.phones = measurement
                # A doubtful word confirmed by phonemes is no longer doubtful: the Coach can correct it.
                doubtful = format_doubtful(words, _unconfirmed(indices, analysis))
                measured = format_pronunciation(analysis, self._catalog) if analysis is not None and self._catalog else ""
                detected = [issue.word for issue in analysis.issues] if analysis is not None else []
                feedback, raw = await self._ask_feedback(
                    build_coach_message(record.text, record.prompt_text, fluency, record.previous, doubtful, measured),
                    detected, turn_id)
                # Under the lock: turns record their issues in order (the final list breaks ties by order).
                verified = await self._check_misheard(analysis, feedback)
        except BrainError as exc:
            error = t("practice.coach_down", locale=self.config.locale, error=exc)
        except Exception:  # a background task must not die silently
            log.exception("Unexpected error analyzing turn %s", turn_id)
            error = t("practice.analysis_failed", locale=self.config.locale)

        pronunciation: dict | None = None
        if analysis is not None:
            try:
                pronunciation = self._finish_pronunciation(record, analysis, feedback, verified)
            except Exception:  # pronunciation never takes down Coach feedback
                log.exception("Failed finishing pronunciation for turn %s", turn_id)
        doubtful_words = tuple(clean_word(words[i].text) for i in _unconfirmed(indices, analysis))
        feedback_dict = self._save_analysis(record, fluency, feedback, doubtful_words)
        record.analyzed = True  # from here on it can be corrected
        await self._emit(_feedback_event(turn_id, fluency, feedback_dict, pronunciation, error, raw))

    async def _ask_feedback(self, message: str, detected: Sequence[str], turn_id: int) -> tuple[Feedback | None, str]:
        """Coach feedback on a turn, with its lock already held: if the response is not valid JSON, requests a fix
        once. Also returns the last raw response; after two invalid ones, feedback is None."""
        raw = await self._coach.send(message)
        try:
            return parse_feedback(raw, detected), raw
        except FeedbackParseError:
            raw = await self._coach.send(FIX_JSON_MESSAGE)
            try:
                return parse_feedback(raw, detected), raw
            except FeedbackParseError:
                log.warning("Coach returned invalid JSON twice on turn %s", turn_id)
                return None, raw

    def _save_analysis(self, record: _LastTurn, fluency: Fluency, feedback: Feedback | None,
                       doubtful: tuple[str, ...]) -> dict | None:
        """Saves turn analysis, replacing the previous one if corrected: feedback in the DB, its corrections in error
        memory (replacing the previous feedback's corrections), and its question entry for the report. Returns feedback
        as received by the browser."""
        feedback_dict = feedback.model_dump() if feedback else None
        self._store.set_turn_analysis(record.turn_id, fluency.to_dict(), feedback_dict)
        if record.feedback is not None:
            self._store.unrecord_errors([c.category for c in record.feedback.corrections])
        if feedback is not None:
            self._store.record_errors([(c.category, c.yours, c.correct) for c in feedback.corrections])
        record.feedback = feedback
        # The report uses each question's last attempt: this analysis replaces its question entry without losing the
        # excluded flag (a repeat request may be detected before or after analysis).
        excluded = self._answered[record.question_index].excluded
        self._answered[record.question_index] = _answered_question(record.prompt_text, record.text, fluency, feedback,
                                                                     excluded, doubtful)
        return feedback_dict

    async def _measure_pronunciation(self, turn_id: int, samples: np.ndarray, words: Sequence[Word],
                                     indices: Sequence[int]) -> tuple[TurnPronunciation, list[Phone]] | None:
        """Catalog issues in the turn and its phonemes (to re-align if the student corrects it). The student's false
        alarms are removed before picking the turn's issues, so a blocked word does not take a slot. None if the
        session does not measure pronunciation or if anything fails: the turn proceeds with regular feedback."""
        if self._pronouncer is None or self._catalog is None:
            return None
        pronouncer, catalog = self._pronouncer, self._catalog

        def measure() -> tuple[TurnPronunciation, list[Phone]]:
            # Phonemes and alignment on a worker thread: alignment is pure Python (up to ~0.3 s on a long turn)
            # and must not block the event loop carrying the Interlocutor's voice.
            phones = pronouncer.phonemes(samples)
            priority = [s.category for s in self._store.weak_sounds(WEAK_SOUNDS_LIMIT)]
            return pronouncer.analyze(phones, words, catalog, indices, priority=priority,
                                      allowed=self._store.allowed_categories), phones

        try:
            return await asyncio.to_thread(measure)
        except Exception:
            log.exception("Failed measuring pronunciation for turn %s", turn_id)
            return None

    async def _check_misheard(self, analysis: TurnPronunciation | None,
                              feedback: Feedback | None) -> list[PronunciationIssue]:
        """Coach `misheard` hypotheses confirmed by phonemes, verified on a worker thread; [] if none or on failure
        (never takes down the rest of the turn)."""
        if analysis is None or feedback is None or not feedback.misheard:
            return []
        try:
            return await asyncio.to_thread(self._verified_misheard, analysis, feedback, analysis.issues)
        except Exception:
            log.exception("Failed verifying misheard hypotheses")
            return []

    def _finish_pronunciation(self, record: _LastTurn, analysis: TurnPronunciation, feedback: Feedback | None,
                              verified: Sequence[PronunciationIssue] = ()) -> dict:
        """After the Coach: adds phoneme-verified `misheard` issues, records spoken history words from the turn
        (remembering their attempts in case it is corrected), and stores pronunciation as received by the browser."""
        issues = [*analysis.issues, *verified]
        record.spoken = self._record_spoken_words(analysis)
        data = self._pronunciation_data(issues, feedback, analysis.confirmed)
        self._store.set_turn_pronunciation(record.turn_id, data)
        self._session_issues.extend((record.turn_id, issue) for issue in issues)
        return data

    def _pronunciation_data(self, issues: Sequence[PronunciationIssue], feedback: Feedback | None,
                            confirmed: Sequence[int]) -> dict:
        """Turn pronunciation as received by the browser and DB, each issue paired with the Coach's tip if given
        (matched case-insensitively)."""
        tips = {note.word.lower(): note.tip for note in feedback.pronunciation} if feedback else {}
        return {"issues": [_issue_event(issue, self._catalog, tips.get(issue.word.lower())) for issue in issues],
                "confirmed": list(confirmed)}

    def _verified_misheard(self, analysis: TurnPronunciation, feedback: Feedback,
                           measured: Sequence[PronunciationIssue]) -> list[PronunciationIssue]:
        """Coach `misheard` hypotheses that phonemes confirm as pronunciation errors (the Coach only proposes),
        excluding the student's false alarms. A word that already has an issue does not receive another."""
        covered = {i for issue in measured for i in issue.indices}
        verified: list[PronunciationIssue] = []
        for guess in feedback.misheard:
            try:
                check = self._pronouncer.verify(analysis, guess.heard, guess.meant, self._catalog, covered=covered)
            except Exception:  # an odd Coach hypothesis never breaks the rest of the turn
                log.exception("Failed verifying misheard %r -> %r", guess.heard, guess.meant)
                continue
            if check.verdict != "pronunciation_error" or check.issue is None:
                continue
            issue = _allowed_issue(check.issue, self._store)
            if issue is not None and covered.isdisjoint(issue.indices):
                verified.append(issue)
                covered.update(issue.indices)
        return verified

    def _record_spoken_words(self, analysis: TurnPronunciation, skip: Collection[str] = ()) -> dict[str, int]:
        """History words spoken in the turn, at most one attempt per word and using only recognized occurrences;
        `skip` words (by `word_key`) are not recorded. A pending word advances if clean and drops if it has an issue;
        a mastered word can only drop (returning to pending). Returns each recorded word's attempt id
        (`word_key` -> id) so it can be undone if the student corrects the turn."""
        history = {saved.word: saved for saved in self._store.list_pron_words()}
        recognised: dict[str, list[WordAnalysis]] = {}
        for word in analysis.words:
            key = word_key(word.word)
            if key in history and key not in skip and _recognised(word):
                recognised.setdefault(key, []).append(word)
        recorded: dict[str, int] = {}
        for key, occurrences in recognised.items():
            failed = [(word, self._store.allowed_categories(key, [issue.category for issue in word.issues]))
                      for word in occurrences if word.issues]
            failed = [(word, categories) for word, categories in failed if categories]
            saved = history[key]
            if not failed and saved.status != "pending":
                continue  # mastered and spoken cleanly: nothing to change
            sample = failed[0][0] if failed else occurrences[0]
            categories = list(dict.fromkeys(c for _, found in failed for c in found))
            recorded[key] = self._store.record_spoken_attempt(saved.id, not failed, ipa(sample.produced), categories)
        return recorded

    async def correct_turn(self, turn_id: int, text: str) -> None:
        """The student corrects their last turn's transcript: stores the corrected text (the DB keeps Whisper's) and
        in the background redoes pronunciation and Coach feedback (`_reanalyze`). If disallowed, emits an `error` and
        touches nothing."""
        text = text.strip()
        record = self._last_record
        words: list[Word] = []
        changes: list[TranscriptChange] = []
        if record is None or record.turn_id != turn_id:
            error: str | None = t("practice.correction_not_last", locale=self.config.locale)
        elif self.done or self._finished:
            error = t("practice.correction_session_over", locale=self.config.locale)
        elif not record.analyzed:
            error = t("practice.correction_too_early", locale=self.config.locale)
        elif record.correcting:
            error = t("practice.correction_busy", locale=self.config.locale)
        elif not 1 <= len(text) <= MAX_CORRECTION_CHARS:
            error = t("practice.correction_length", locale=self.config.locale, max_chars=MAX_CORRECTION_CHARS)
        else:
            # Always against what Whisper wrote, which is aligned to the audio (even when correcting again).
            words, changes = corrected_words(record.words, text)
            error = None if changes else t("practice.correction_no_changes", locale=self.config.locale)
        if error is not None:
            await self._emit({"type": "error", "message": error})
            return
        self._store.correct_turn_transcript(turn_id, text)
        record.correcting = True
        record.text = text
        if self._last_turn is not None and not record.repeat:
            self._last_turn = (record.prompt_text, text)  # a subsequent retry starts from the corrected text
        await self._emit({"type": "transcript_corrected", "turn_id": turn_id, "text": text,
                          "words": [asdict(word) for word in words], "retry": record.retry, "attempt": record.attempt})
        self._in_background(self._reanalyze(record, words, changes))
        if not record.retry:  # companion did not reply to a retry: only analysis is redone
            await self._redo_reply(record)

    async def _redo_reply(self, record: _LastTurn) -> None:
        """The companion replies again to the corrected turn as if heard right the first time: the last exchange is
        redone with the corrected text (if never replied to, it is sent) and the same [ANSWER k/N] tag (in
        class, with the section tag the turn was sent with, even if the student already moved to another section).
        The answer count adjusts if the new reply asks to repeat or stops doing so, and if the turn becomes the final
        answer, the session closes. If the companion fails, the old reply remains and the turn stays correctable."""
        total = self.config.max_answers
        # If her old reply asked to repeat the question, the turn did not count: it becomes the next answer again.
        k = self.answers + (1 if record.repeat else 0)
        last_answer = total is not None and k >= total
        redo = record.replied
        message = answer_message(tagged(record.tag, record.text), k, total, last_answer)
        try:
            reply = await (self._interlocutor.redo_last(message) if redo else self._interlocutor.send(message))
        except BrainError as exc:
            reason = str(exc).rstrip(".")  # avoid "..": some reasons already end with a period
            prefix = t("practice.redo_failed_prefix", locale=self.config.locale)
            await self._emit({"type": "error", "message": t("practice.redo_failed", locale=self.config.locale, prefix=prefix, reason=reason)})
            return
        try:
            if record.repeat:  # counts again (if the new reply also asks to repeat, it is undone again)
                self.answers += 1
                self._answered[record.question_index] = replace(self._answered[record.question_index], excluded=False)
                self._last_turn, self._attempt = (record.prompt_text, record.text), 1
            if last_answer:
                self.done = True
            reply, cue, last_answer = await self._take_reply(record, reply, last_answer)
            if total is not None and not record.repeat:
                await self._emit({"type": "progress", "answered": self.answers, "total": total})
            self._store.set_turn_reply(record.turn_id, reply)
            # With no old reply (interlocutor failed to answer the turn), the new one replaces nothing: it follows after.
            await self._speak(reply, cue, replaces=redo)
        finally:
            if last_answer:
                await self.finish()  # corrected turn was the final answer: report or result arrives

    async def _reanalyze(self, record: _LastTurn, words: list[Word], changes: list[TranscriptChange]) -> None:
        """Corrected turn analysis, in the background like `_analyze`: pronunciation with the turn's phonemes re-aligned
        to the corrected text (with a verdict per changed word) and full Coach feedback. Replaces everything left by
        the misheard text and emits the new feedback with changes."""
        try:
            fluency = compute_fluency(words)
            analysis: TurnPronunciation | None = None
            verdicts: list[WordVerdict] = []
            feedback: Feedback | None = None
            raw: str | None = None
            error: str | None = None
            try:
                async with self._coach_lock:
                    measurement = await self._remeasure(record, words, changes)
                    if measurement is not None:
                        analysis, verdicts = measurement
                        # Changed words with a pronunciation error are added to the turn's issues like a verified
                        # `misheard`: without competing for measurement slots.
                        extra = tuple(v.issue for v in verdicts if v.issue is not None)
                        analysis = replace(analysis, issues=(*analysis.issues, *extra))
                    measured = (format_pronunciation(analysis, self._catalog)
                                if analysis is not None and self._catalog else "")
                    detected = [issue.word for issue in analysis.issues] if analysis is not None else []
                    whisper_text = " ".join(word.text for word in record.words)
                    feedback, raw = await self._ask_feedback(
                        build_correction_message(record.text, whisper_text, changes, record.prompt_text, fluency,
                                                 record.previous, measured),
                        detected, record.turn_id)
                    if feedback is not None:  # what they said was already decided by the student: nothing to verify
                        feedback = feedback.model_copy(update={"misheard": []})
            except BrainError as exc:
                error = t("practice.coach_down", locale=self.config.locale, error=exc)
            except Exception:  # a background task must not die silently
                log.exception("Unexpected error analyzing correction for turn %s", record.turn_id)
                error = t("practice.analysis_failed", locale=self.config.locale)

            pronunciation: dict | None = None
            try:
                pronunciation = self._correct_pronunciation(record, changes, analysis, verdicts, feedback)
            except Exception:  # pronunciation never takes down Coach feedback
                log.exception("Failed correcting pronunciation for turn %s", record.turn_id)
            # No word is doubtful: the student reviewed the text, and anything left unchanged is accepted too.
            feedback_dict = self._save_analysis(record, fluency, feedback, doubtful=())
            event = _feedback_event(record.turn_id, fluency, feedback_dict, pronunciation, error, raw)
            shown = verdicts if analysis is not None else _unchecked(words, changes)
            await self._emit({**event, "corrected": True, "changes": _change_items(changes, shown, self._catalog)})
        finally:
            record.correcting = False

    async def _remeasure(self, record: _LastTurn, words: Sequence[Word],
                         changes: Sequence[TranscriptChange]) -> tuple[TurnPronunciation, list[WordVerdict]] | None:
        """Corrected turn pronunciation: its phonemes re-aligned to the corrected text, on a worker thread, and a
        verdict per changed word. None if the session does not measure it, has no turn phonemes, or anything fails."""
        if self._pronouncer is None or self._catalog is None or record.phones is None:
            return None
        pronouncer, catalog, phones = self._pronouncer, self._catalog, record.phones
        changed = [i for change in changes for i in change.meant_indices]

        def measure() -> tuple[TurnPronunciation, list[WordVerdict]]:
            priority = [s.category for s in self._store.weak_sounds(WEAK_SOUNDS_LIMIT)]
            return pronouncer.reanalyze(phones, words, catalog, changed, priority=priority,
                                        allowed=self._store.allowed_categories)

        try:
            return await asyncio.to_thread(measure)
        except Exception:
            log.exception("Failed re-measuring pronunciation for turn %s", record.turn_id)
            return None

    def _correct_pronunciation(self, record: _LastTurn, changes: Sequence[TranscriptChange],
                               analysis: TurnPronunciation | None, verdicts: Sequence[WordVerdict],
                               feedback: Feedback | None) -> dict | None:
        """After the Coach, corrected turn pronunciation replaces that of the misheard text: its issues in the session
        list and DB, and in word history. In history, what was recorded for words the student did not say (the Whisper
        words changed) and what an earlier correction recorded are undone, and the rest is recorded with the new
        measurement: unchanged words keep their attempt. None if not re-measured."""
        issues = analysis.issues if analysis is not None else ()
        self._session_issues = [entry for entry in self._session_issues if entry[0] != record.turn_id]
        self._session_issues.extend((record.turn_id, issue) for issue in issues)
        unsaid = {word_key(record.words[i].text) for change in changes for i in change.heard_indices}
        for key in unsaid | record.corrected_spoken:
            attempt_id = record.spoken.pop(key, None)
            if attempt_id is not None:
                self._store.undo_pron_attempt(attempt_id)
        record.corrected_spoken = set()
        if analysis is None:
            return None
        recorded = self._record_spoken_words(_history_view(analysis, verdicts), skip=record.spoken)
        record.spoken.update(recorded)
        record.corrected_spoken = set(recorded)
        data = self._pronunciation_data(issues, feedback, confirmed=())
        self._store.set_turn_pronunciation(record.turn_id, data)
        return data

    async def finish(self) -> None:
        """Closes the session, at most once: the interview report, lesson result, or story round result (per
        `finish_kind`, if any answer counts) and, in all modes, "Practice your words" (`practice_words`)."""
        if self._finished:
            return
        self._finished = True
        kind = self.config.finish_kind
        reports = kind is not None and not all(item.excluded for item in self._answered)
        try:
            if reports:
                self.done = True
                await self._emit({"type": PENDING_EVENTS.get(kind, "report_pending")})
            # Without a report/result and without pronunciation measurement, pending analyses cannot change the list:
            # nothing to wait for (close() still waits for them, to save their feedback).
            if self._pending and (reports or self._pronouncer is not None):
                # Do not cancel: the result needs every answer's feedback; the Coach lock orders the rest.
                await asyncio.wait(set(self._pending), timeout=CLOSE_TIMEOUT_S)
            if reports:
                if kind == "lesson_result":
                    await self._finish_lesson()
                elif kind == "story_result":
                    await self._finish_story()
                else:
                    await self._finish_interview()
        finally:  # list is emitted once even if report or result fails unexpectedly
            await self._emit({"type": "practice_words", "words": self._practice_words()})

    def _practice_words(self) -> list[dict]:
        """Items for "Practice your words"; [] if there is no catalog or anything fails (does not block closing)."""
        if self._catalog is None:
            return []
        try:
            return build_practice_words(self._session_issues, self._store, self._catalog)
        except Exception:
            log.exception("Could not build practice words for session %s", self.session_id)
            return []

    async def _finish_interview(self) -> None:
        report, error = await self._generate_report()
        if report is None:
            await self._emit({"type": "report", "report": None, "error": error})
            return
        data = report.model_dump()
        event: dict = {"type": "report", "report": data}
        try:
            self._store.set_session_report(self.session_id, data)
        except Exception:  # report already exists: show it to the user even if saving fails
            log.exception("Could not save report for session %s", self.session_id)
            event["warning"] = t("practice.report_save_warning", locale=self.config.locale)
        await self._emit(event)

    async def _ask_coach_json(self, build_message: Callable[[], str], parse: Callable[[str], T],
                              parse_error: type[Exception], fix_message: str, timeout_s: float) -> T:
        """A closing exchange with the Coach, under its lock: sends the message and parses the response; if not in the
        requested shape, sends `fix_message` and parses again. After two invalid responses, re-raises `parse_error`.

        The message is built inside the lock: this picks up the latest analysis feedback even if finish()'s wait timed
        out (the analysis updates its answer as soon as it releases the lock, before this exchange proceeds)."""
        async with self._coach_lock:
            raw = await self._coach.send(build_message(), timeout_s=timeout_s)
            try:
                return parse(raw)
            except parse_error:
                raw = await self._coach.send(fix_message, timeout_s=timeout_s)
                return parse(raw)

    async def _generate_report(self) -> tuple[InterviewReport | None, str | None]:
        try:
            titles = self.config.story_titles
            lang = language_name(self.config.locale)
            report = await self._ask_coach_json(
                lambda: build_report_message(list(self._answered), titles, language=lang),
                lambda text: parse_report(text, titles),
                ReportParseError, FIX_REPORT_MESSAGE, REPORT_TIMEOUT_S)
            return report, None
        except ReportParseError:
            log.warning("Coach returned invalid report twice in session %s", self.session_id)
            return None, t("practice.report_invalid_twice", locale=self.config.locale)
        except BrainError as exc:
            return None, t("practice.report_unavailable", locale=self.config.locale, error=exc)
        except Exception:  # browser expects the `report` event no matter what
            log.exception("Unexpected error generating report for session %s", self.session_id)
            return None, t("practice.report_unexpected", locale=self.config.locale)

    async def _finish_lesson(self) -> None:
        result, error = await self._generate_lesson_result()
        if result is None:
            await self._emit({"type": "lesson_result", "result": None, "error": error})
            return
        data = result.model_dump()
        event: dict = {"type": "lesson_result", "result": data}
        try:
            self._store.record_lesson_result(self.config.lesson_id, result.score)
            self._store.set_session_report(
                self.session_id, {"lesson_id": self.config.lesson_id, "card": self.config.lesson_card, "result": data},
            )
        except Exception:  # result already exists: show it to the user even if saving fails
            log.exception("Could not save lesson result for session %s", self.session_id)
            event["warning"] = t("practice.lesson_save_warning", locale=self.config.locale)
        await self._emit(event)

    async def _generate_lesson_result(self) -> tuple[LessonResult | None, str | None]:
        try:
            lesson = find_lesson(str(self.config.lesson_id), locale=self.config.locale)  # curriculum is read on every use
            lang = language_name(self.config.locale)
            result = await self._ask_coach_json(
                lambda: build_lesson_result_message(list(self._answered), lesson, language=lang),
                parse_lesson_result, LessonParseError, FIX_LESSON_MESSAGE,
                LESSON_RESULT_TIMEOUT_S)
            return result, None
        except LessonParseError:  # before ValueError, from which it inherits
            log.warning("Coach returned invalid lesson result twice in session %s", self.session_id)
            return None, t("practice.lesson_invalid_twice", locale=self.config.locale)
        except BrainError as exc:
            return None, t("practice.lesson_unavailable", locale=self.config.locale, error=exc)
        except ValueError as exc:  # curriculum broke or lesson no longer exists
            return None, t("practice.lesson_failed", locale=self.config.locale, error=exc)
        except Exception:  # browser expects the `lesson_result` event no matter what
            log.exception("Unexpected error evaluating lesson for session %s", self.session_id)
            return None, t("practice.lesson_unexpected", locale=self.config.locale)

    async def _finish_story(self) -> None:
        result, error = await self._generate_story_result()
        if result is None:
            await self._emit({"type": "story_result", "result": None, "error": error})
            return
        data = result.model_dump()
        event: dict = {"type": "story_result", "result": data}
        try:
            saved = self._store.record_story_round(
                self.config.story_id, self.session_id, question=self.config.story_question, score=result.score,
                help=self.config.story_help, help_opened=self.help_opened,
            )
            level = {"before": saved.level_before, "after": saved.level_after, "delta": saved.delta,
                     "help_opened": self.help_opened}
            self._store.set_session_report(self.session_id, {
                "story_id": self.config.story_id, "question": self.config.story_question,
                "help": self.config.story_help, "help_opened": self.help_opened, "result": data, "level": level,
            })
            event["level"] = level
        except Exception:  # result already exists: show it to the user even if saving fails (e.g. if deleted)
            log.exception("Could not save story result for session %s", self.session_id)
            event["warning"] = t("practice.story_save_warning", locale=self.config.locale)
        await self._emit(event)

    async def _generate_story_result(self) -> tuple[StoryResult | None, str | None]:
        try:
            # Read on every use: it may have been deleted or tweaked during the round.
            story = self._store.get_story(self.config.story_id) if self.config.story_id is not None else None
            if story is None or story.draft is None:
                return None, t("practice.story_gone", locale=self.config.locale)
            draft = StoryDraft.model_validate(story.draft)
            lang = language_name(self.config.locale)
            result = await self._ask_coach_json(
                lambda: build_story_result_message(list(self._answered), draft, str(self.config.story_help),
                                                   self.help_opened, language=lang),
                parse_story_result, StoryParseError, FIX_STORY_RESULT_MESSAGE, STORY_RESULT_TIMEOUT_S,
            )
            return result, None
        except StoryParseError:
            log.warning("Coach returned invalid story result twice in session %s", self.session_id)
            return None, t("practice.story_invalid_twice", locale=self.config.locale)
        except BrainError as exc:
            return None, t("practice.story_unavailable", locale=self.config.locale, error=exc)
        except Exception:  # browser expects the `story_result` event no matter what
            log.exception("Unexpected error evaluating story round for session %s", self.session_id)
            return None, t("practice.story_unexpected", locale=self.config.locale)

    async def close(self) -> None:
        if self._pending:
            _done, still_running = await asyncio.wait(set(self._pending), timeout=CLOSE_TIMEOUT_S)
            for task in still_running:
                task.cancel()
        await asyncio.gather(self._interlocutor.close(), self._coach.close(), return_exceptions=True)
        self._store.end_session(self.session_id)
