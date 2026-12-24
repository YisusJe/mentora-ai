"""Shared test doubles for session and server tests."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path

import numpy as np

from app.brain.base import BrainUnavailable
from app.brain.fake import FakeBrain
from app.classes.content import Activity, ClassContent, Section, Source
from app.classes.docker import CONTAINER_NET_PREFIX, RunResult, StartedServices
from app.classes.service_recipes import get_recipe, normalize_arch
from app.coach.lessons import FIX_LESSON_MESSAGE, LESSON_RESULT_HEADER
from app.coach.memories import MEMORIES_HEADER
from app.coach.practice import SessionConfig
from app.coach.prompts import render
from app.coach.stories import FIX_STORY_RESULT_MESSAGE, STORY_RESULT_HEADER
from app.config import Settings
from app.main import ALLOWED_HOSTS, Services, create_app
from app.coach.report import FIX_REPORT_MESSAGE, REPORT_HEADER
from app.store.courses import NewClass
from app.store.db import Story, Store
from app.voice.style import VoiceStyle
from app.voice.audio import SAMPLE_RATE, samples_to_wav
from app.voice.phones import WEAK_FORMS, word_key
from app.voice.pronounce import Phone, Pronouncer
from app.voice.types import TimedSpeech, Transcript, Word

VALID_FEEDBACK = json.dumps({
    "corrections": [{"yours": "since two years", "correct": "for two years", "natural": "for a couple of years",
                     "why": "for + duración", "category": "Grammar/ Prepositions"}],
    "pronunciation": [],
    "misheard": [],
    "variety": [],
    "content": "Se entiende bien.",
    "native_version": "I've been there for a couple of years.",
    "scores": {"grammar": 3, "naturalness": 3, "clarity": 4},
})


def feedback_with(**fields) -> str:
    """VALID_FEEDBACK with some fields overridden (e.g. `misheard` or `pronunciation`), for `coach_replies`."""
    return json.dumps({**json.loads(VALID_FEEDBACK), **fields})

VALID_REPORT = json.dumps({
    "overall": "Respondiste a todo con buen ritmo, pero a tus historias les falta el resultado.",
    "scores": {"content": 3, "structure": 2, "english": 3, "fluency": 4},
    "strengths": ["Hablas con seguridad y sin pausas largas."],
    "improvements": ["Cierra cada historia con un resultado medible."],
    "questions": [{"question": "Tell me about yourself.", "summary": "Habló de su trabajo actual.",
                   "verdict": "Clara, pero le faltó decir qué busca ahora.",
                   "model_answer": "I'm a backend developer with two years of experience building payment APIs."}],
    "native_phrases": [{"yours": "I have worked there since two years", "native": "I've been there for a couple of years"}],
    "next_steps": ["Prepara dos historias STAR con números concretos."],
})


VALID_LESSON_CARD = json.dumps({
    "explanation": "STAR ordena una experiencia en cuatro partes. Funciona porque el entrevistador sigue la historia "
                   "sin perderse. El error típico es alargar el contexto y olvidar el resultado.",
    "steps": ["Situación: el contexto en una o dos frases.", "Tarea: cuál era tu responsabilidad.",
              "Acción: lo que hiciste tú, con detalle.", "Resultado: cómo terminó, mejor con un número."],
    "key_phrases": [{"phrase": "The situation was...", "use": "Para abrir la historia con el contexto."},
                    {"phrase": "What I did was...", "use": "Para pasar a tus acciones."}],
    "example_question": "Tell me about a time you fixed a difficult bug.",
    "example_answer": "Last year our checkout page started failing for some users. I owned the frontend, so I "
                      "reproduced the bug, found a race condition and fixed it. Errors dropped to zero.",
    "practice_questions": ["Tell me about a time you had a tight deadline.",
                           "Tell me about a time you disagreed with a teammate."],
})

VALID_LESSON_RESULT = json.dumps({
    "score": 4,
    "summary": "Contaste bien la situación y lo que hiciste tú. Te faltó cerrar con un resultado medible.",
    "next_tip": "Termina cada historia con un número.",
})

# Practice sentences for the word "sync": 4 from work and 1 everyday, all valid for parse_sentences.
VALID_SENTENCES = json.dumps({"sentences": [
    "We sync the reports with Postgres every night.",
    "I had to sync the mobile app with our Node.js backend.",
    "Our Python service needs to sync events in real time.",
    "The team asked me to sync the data before the release.",
    "I always sync my phone before a long trip.",
]})

# Facts that Claude proposes when reading a project's sources.
VALID_FACTS = json.dumps({"facts": [
    "La app genera reportes por lotes y corre en un contenedor Docker.",
    "El catálogo se guarda en local para funcionar sin conexión.",
]})

# Memories that Claude notes from a conversation.
VALID_MEMORIES = '{"memories": ["Le gusta el senderismo."]}'

# Claude's questions about what is missing from a story.
VALID_STORY_QUESTIONS = json.dumps({"questions": [
    "¿Qué hiciste tú y qué hizo el resto del equipo?",
    "¿Cuántos nodos lo usaban, más o menos?",
    "¿Qué harías hoy distinto?",
]}, ensure_ascii=False)

# Draft of the sync story: 4 points with cue words, English in STAR order with a "what next" closing,
# one term, 2 next steps, and 6 questions.
VALID_STORY_DRAFT = json.dumps({
    "title": "Sincronización sin conexión",
    "summary": "I made the offline catalog sync service keep working when the network went down.",
    "key_points": [
        {"text": "Los nodos dejaban de sincronizar cuando se caía la red.", "cue": "sin red"},
        {"text": "Yo hacía el servicio de sincronización.", "cue": "mi servicio"},
        {"text": "Guardé el catálogo en local para seguir operando sin conexión.", "cue": "catálogo local"},
        {"text": "Los eventos se enviaban al volver la conexión.", "cue": "enviar después"},
    ],
    "english": "In production, the worker nodes stopped syncing every time the network went down. I was the developer "
               "of the sync service, so this problem was mine. I cached the catalog locally, and I queued the events "
               "on disk and sent them when the connection came back. After that, the nodes kept operating without a "
               "connection. Next, I would like to refresh the catalog in the background, so the nodes get updates "
               "without a restart.",
    "terms": [{"term": "offline-first", "meaning": "La app funciona primero sin conexión y sincroniza después."}],
    "next_steps": ["Actualizar el catálogo en segundo plano.", "Avisar al equipo si un evento tarda en enviarse."],
    "questions": [
        "Tell me about a project you're proud of.",
        "Tell me about a time you worked with tight constraints.",
        "Tell me about a technical decision you made.",
        "Tell me about a time you solved a problem for your users.",
        "How do you build apps that work with a bad connection?",
        "Tell me about a time you made a system more reliable.",
    ],
}, ensure_ascii=False)

# Result of a story round: score 4 (up 2), missing "what next", and with a blame warning.
VALID_STORY_RESULT = json.dumps({
    "score": 4,
    "summary": "Contaste la situación, tu papel y lo que hiciste. Te faltó decir hacia dónde podría ir.",
    "structure": {"situation": True, "role": True, "action": True, "result": True, "next": False},
    "warnings": [{"kind": "blame", "quote": "the manager never listened",
                  "suggestion": "I noticed the team needed a clearer plan, so I suggested one."}],
    "next_tip": "Cierra con una frase de hacia dónde llevarías el proyecto.",
}, ensure_ascii=False)


# NestJS pages that the fake Claude with tools "read" (already normalized).
_DOCS = "https://docs.nestjs.com/"
ROUTE_READS = tuple(_DOCS + page for page in (
    "guards", "pipes", "interceptors", "middleware", "providers", "controllers", "modules", "exception-filters",
    "techniques/validation", "techniques/database"))


def route_item(title: str, url: str = ROUTE_READS[0], **fields) -> dict:
    """A route class with a page from ROUTE_READS."""
    return {"title": title, "why": "Para que solo un admin borre.", "kind": "new", "doc_urls": [url], "services": [],
            **fields}


def route_reply(count: int = 8) -> str:
    """A valid route of `count` classes, each with a page from ROUTE_READS (only the first uses `guards`)."""
    return json.dumps({"classes": [route_item(f"Solve problem {i}", ROUTE_READS[i % len(ROUTE_READS)])
                                   for i in range(count)]})


# Initial course questions and the single class returned by the fake Claude.
VALID_COURSE_QUESTIONS = json.dumps({"questions": [
    "How would you validate a DTO?", "How would you protect a route by role?",
    "How would you share a service between two modules?", "How would you handle errors in one place?"]})
VALID_SINGLE_CLASS = json.dumps({"class": route_item("Upload large files", ROUTE_READS[2])})
VALID_CLASS_REVIEW = json.dumps({
    "score": 4,
    "summary": "Clean solution with proper NestJS error mapping and clear separation.",
    "strengths": ["Throws semantic HTTP exceptions instead of generic errors."],
    "improvements": [{
        "file": "src/books/books.controller.ts",
        "lines": "12-18",
        "change": "Use ParseIntPipe on route parameters instead of manual parsing.",
        "why": "Built-in validation pipes return consistent 400 errors automatically.",
        "doc_url": "https://docs.nestjs.com/pipes",
    }],
    "technique": {"appropriate": True, "note": "Uses HTTP exceptions and filters as intended.", "better": None},
    "next_step": "Practice binding a scoped exception filter in the next class.",
    "spoken_summary": "Great job! All checks passed and your error handling is clean.",
})


def make_content(sections=2, narration=("One.", "Two."), bodies=None):
    """A small valid `ClassContent` for class tests."""
    bodies = bodies or tuple(f"Body {i}" for i in range(sections))
    secs = tuple(Section(f"Section {i}", f"Intro {i}.", body, tuple(narration),
                         (Source("Guards", f"https://docs.nestjs.com/s{i}"),), None)
                 for i, body in enumerate(bodies))
    activity = Activity("Build it", "Do the thing.", ("Req one", "Req two"), "Spoken brief.")
    return ClassContent(secs, activity, ())


def ready_class_in(store: Store, content: ClassContent | str | None = None, title: str = "Protect routes by role",
                   technology: str = "nestjs"):
    """A `ready` class in the `technology` course with that content (a str is stored as-is, for broken-content tests).
    Returns (course, class)."""
    course = store.course_for(technology) or store.create_course(technology, "Modules and providers", False)
    store.replace_route(course.id, [NewClass(title, "", "new", (), ())])
    class_id = store.get_course(course.id).classes[-1].id
    store.begin_preparation(class_id, f"{class_id}-prep", "prep", "setup")
    raw = content if isinstance(content, str) else (content or make_content()).to_json()
    store.finish_preparation(class_id, f"{class_id}-prep", folder="folder", deps_volume="", test_count=1,
                             content_json=raw)
    return store.get_course(course.id), store.get_class(class_id)


def approved_story(store: Store, level: int = 1, private_names: Sequence[str] = ("Acme",),
                   with_project: bool = True, **draft_changes) -> Story:
    """An approved story with the VALID_STORY_DRAFT draft (updated by `draft_changes`), from a project built with
    Claude Code with one approved fact, one proposed fact, and its private names. The level is set directly in the
    database (via UPDATE), as if it had already completed rounds."""
    project_id = None
    if with_project:
        project = store.create_project("AcmePay", "TypeScript, Postgres", "claude_code",
                                       "La arquitectura y las validaciones", True, list(private_names))
        store.add_fact(project.id, "El catálogo se guarda en local.", "approved", "manual")
        store.add_fact(project.id, "Tiene 10.000 usuarios.", "proposed", "sources")
        project_id = project.id
    story = store.create_story("achievement", project_id, "En el servicio, cuando se caía la red, se perdían los cambios.")
    store.set_story_draft(story.id, {**json.loads(VALID_STORY_DRAFT), **draft_changes}, "review")
    store.approve_story(story.id)
    if level != 1:
        with closing(sqlite3.connect(store._db_path)) as conn, conn:
            conn.execute("UPDATE stories SET level = ? WHERE id = ?", (level, story.id))
    return store.get_story(story.id)


def make_config(**overrides) -> SessionConfig:
    """Conversation SessionConfig about "remote work" with the real rendered prompts; arguments override them."""
    values: dict = {
        "mode": "conversation", "topic": "remote work", "level": "B2",
        "interlocutor_model": "haiku", "interlocutor_effort": "low",
        "coach_model": "sonnet", "coach_effort": "low",
        "interlocutor_prompt": render("interlocutor_conversation", persona="You are Maya Brooks.",
                                      character_rules="- Keep the tone friendly and supportive.",
                                      level="B2",
                                      topic="remote work", candidate_name="(not provided)", faces="neutral",
                                      moves="(none: never use [move:...] tags)", mood="calm", stage="friendly",
                                      days_away="0", memories="(nothing yet)"),
        "coach_prompt": render("coach", level="B2", language="English", native_notes="",
                               recurrent_errors="(no data yet)", candidate_terms="(none)",
                               weak_sounds="(no data yet)",
                               mode_instructions=render("coach_mode_conversation", language="English").strip()),
    }
    values.update(overrides)
    return SessionConfig(**values)


def speech_wav(seconds: float = 1.0) -> bytes:
    t = np.arange(int(seconds * SAMPLE_RATE)) / SAMPLE_RATE
    return samples_to_wav((0.3 * np.sin(2 * np.pi * 220 * t)).astype(np.float32), SAMPLE_RATE)


def silence_wav(seconds: float = 1.0) -> bytes:
    return samples_to_wav(np.zeros(int(seconds * SAMPLE_RATE), dtype=np.float32), SAMPLE_RATE)


class FakeSTT:
    def __init__(self, text: str = "I have worked there since two years", probs: list[float] | None = None) -> None:
        self.text = text
        self.probs = probs  # confidence of each word, in order; defaults to 0.9 for all
        self.vocabulary_seen: list[list[str] | None] = []

    def transcribe(self, samples, vocabulary: list[str] | None = None) -> Transcript:
        self.vocabulary_seen.append(vocabulary)
        words = [Word(token, i * 0.5, i * 0.5 + 0.4, self.probs[i] if self.probs else 0.9)
                 for i, token in enumerate(self.text.split())]
        return Transcript(self.text, words)


class SequenceSTT(FakeSTT):
    """Returns a different transcript on each turn, in the given order."""

    def __init__(self, texts: list[str], probs: list[list[float]] | None = None) -> None:
        super().__init__(texts[0])
        self._texts = list(texts)
        self._probs = list(probs) if probs else []  # a list of confidences per transcript, if provided

    def transcribe(self, samples, vocabulary: list[str] | None = None) -> Transcript:
        self.text = self._texts.pop(0)
        self.probs = self._probs.pop(0) if self._probs else None
        return super().transcribe(samples, vocabulary)


FAKE_VISEMES = [(0.0, 0.1, "aa")]


class FakeTTS:
    """Fake Kokoro: voice, speed, and style can be changed (and made to fail with `fail_voices`); `calls` records
    the voice and speed requested on each `synthesize`, and `styles` its style (None = default)."""

    def __init__(self, fail_voices: Sequence[str] = ()) -> None:
        self.voice = "af_heart"
        self.speed = 1.0
        self.style = VoiceStyle()
        self.fail_voices = set(fail_voices)
        self.calls: list[tuple[str | None, float | None]] = []
        self.styles: list[VoiceStyle | None] = []
        self.timed_calls: list[tuple[float | None, VoiceStyle | None]] = []  # speed and style of synthesize_timed
        self.timed_voices: list[str | None] = []  # voice keyword passed to synthesize_timed
        self.texts: list[str] = []  # text of each synthesize_timed: what the companion says aloud
        self.fail_timed = False

    def set_voice(self, voice: str, speed: float, style: VoiceStyle | None = None) -> None:
        if voice in self.fail_voices:
            raise RuntimeError("descarga fallida")
        self.voice, self.speed = voice, speed
        if style is not None:
            self.style = style

    def synthesize(self, text: str, voice: str | None = None, speed: float | None = None,
                   style: VoiceStyle | None = None) -> bytes:
        self.calls.append((voice, speed))
        self.styles.append(style)
        if voice in self.fail_voices:
            raise RuntimeError("descarga fallida")
        return b"WAV:" + text.encode("utf-8")

    def synthesize_timed(
        self, text: str, speed: float | None = None, style: VoiceStyle | None = None, *, voice: str | None = None
    ) -> TimedSpeech:
        self.timed_calls.append((speed, style))
        self.timed_voices.append(voice)
        self.texts.append(text)
        if self.fail_timed:
            raise RuntimeError("Kokoro falló")
        return TimedSpeech(b"WAV:" + text.encode("utf-8"), list(FAKE_VISEMES))

    def synthesize_phones(self, phones: Sequence[str]) -> bytes:
        return b"WAV-PH:" + "".join(phones).encode("utf-8")


class ScriptedResponder:
    """Replies as Interlocutor, Coach, or lesson card generator depending on the system prompt; can be made to fail.

    The Coach replies to the final report (`REPORT_HEADER` and `FIX_REPORT_MESSAGE`) with `report_replies` or, if
    exhausted, VALID_REPORT; `report_error` fails only the report. Same for the lesson result (`LESSON_RESULT_HEADER`
    and `FIX_LESSON_MESSAGE`, `result_replies`, VALID_LESSON_RESULT, and `result_error`) and for a story round
    (`STORY_RESULT_HEADER` and `FIX_STORY_RESULT_MESSAGE`, `story_result_replies`, VALID_STORY_RESULT, and
    `story_result_error`). The card session replies with `card_replies` or VALID_LESSON_CARD; `card_error` makes it
    fail. The practice-sentences session replies with VALID_SENTENCES. The project-facts session replies with
    `facts_replies` or VALID_FACTS; `facts_error` makes it fail. Story sessions reply the same way: questions with
    `questions_replies` or VALID_STORY_QUESTIONS (`questions_error`) and the draft with `draft_replies` or
    VALID_STORY_DRAFT (`draft_error`). Course sessions reply the same way: questions with `course_questions_replies` or
    VALID_COURSE_QUESTIONS (`course_questions_error`), the route with `route_replies` or `route_reply()`
    (`route_error`), and the single class with `single_class_replies` or VALID_SINGLE_CLASS (`single_class_error`).
    Companion memories session (`MEMORIES_HEADER`, matched before the Coach) replies with `memories_replies` or
    VALID_MEMORIES (`memories_error`). If the user asks to repeat the question, the Interlocutor replies with [REPEAT].
    Feedback with `misheard` or `pronunciation` notes is passed in `coach_replies` via `feedback_with`."""

    def __init__(self, coach_replies: list[str] | None = None, coach_error: bool = False, interlocutor_error: bool = False,
                 report_replies: list[str] | None = None, report_error: bool = False,
                 card_replies: list[str] | None = None, card_error: bool = False,
                 result_replies: list[str] | None = None, result_error: bool = False,
                 facts_replies: list[str] | None = None, facts_error: bool = False,
                 questions_replies: list[str] | None = None, questions_error: bool = False,
                 draft_replies: list[str] | None = None, draft_error: bool = False,
                 story_result_replies: list[str] | None = None, story_result_error: bool = False,
                 memories_replies: list[str] | None = None, memories_error: bool = False,
                 course_questions_replies: list[str] | None = None, course_questions_error: bool = False,
                 route_replies: list[str] | None = None, route_error: bool = False,
                 single_class_replies: list[str] | None = None, single_class_error: bool = False,
                 interlocutor_prefix: str = "") -> None:
        self.interlocutor_prefix = interlocutor_prefix  # e.g. "[face:happy] ": prepended to everything it says
        self.memories_replies = list(memories_replies or [])
        self.memories_error = memories_error
        self.coach_replies = list(coach_replies or [])
        self.coach_error = coach_error
        self.interlocutor_error = interlocutor_error
        self.report_replies = list(report_replies or [])
        self.report_error = report_error
        self.card_replies = list(card_replies or [])
        self.card_error = card_error
        self.result_replies = list(result_replies or [])
        self.result_error = result_error
        self.facts_replies = list(facts_replies or [])
        self.facts_error = facts_error
        self.questions_replies = list(questions_replies or [])
        self.questions_error = questions_error
        self.draft_replies = list(draft_replies or [])
        self.draft_error = draft_error
        self.story_result_replies = list(story_result_replies or [])
        self.story_result_error = story_result_error
        self.course_questions_replies = list(course_questions_replies or [])
        self.course_questions_error = course_questions_error
        self.route_replies = list(route_replies or [])
        self.route_error = route_error
        self.single_class_replies = list(single_class_replies or [])
        self.single_class_error = single_class_error

    def __call__(self, system_prompt: str, text: str) -> str:
        if "LESSON CARD" in system_prompt:
            if self.card_error:
                raise BrainUnavailable("Usage limit reached")
            return self.card_replies.pop(0) if self.card_replies else VALID_LESSON_CARD
        if "COURSE QUESTIONS" in system_prompt:
            if self.course_questions_error:
                raise BrainUnavailable("Usage limit reached")
            return self.course_questions_replies.pop(0) if self.course_questions_replies else VALID_COURSE_QUESTIONS
        if "COURSE ROUTE" in system_prompt:
            if self.route_error:
                raise BrainUnavailable("Usage limit reached")
            return self.route_replies.pop(0) if self.route_replies else route_reply()
        if "SINGLE CLASS" in system_prompt:
            if self.single_class_error:
                raise BrainUnavailable("Usage limit reached")
            return self.single_class_replies.pop(0) if self.single_class_replies else VALID_SINGLE_CLASS
        if "CLASS REVIEWER" in system_prompt:
            return VALID_CLASS_REVIEW
        if MEMORIES_HEADER in system_prompt:
            if self.memories_error:
                raise BrainUnavailable("Usage limit reached")
            return self.memories_replies.pop(0) if self.memories_replies else VALID_MEMORIES
        if "PROJECT FACTS" in system_prompt:
            if self.facts_error:
                raise BrainUnavailable("Usage limit reached")
            return self.facts_replies.pop(0) if self.facts_replies else VALID_FACTS
        if "STORY QUESTIONS" in system_prompt:
            if self.questions_error:
                raise BrainUnavailable("Usage limit reached")
            return self.questions_replies.pop(0) if self.questions_replies else VALID_STORY_QUESTIONS
        if "STORY DRAFT" in system_prompt:
            if self.draft_error:
                raise BrainUnavailable("Usage limit reached")
            return self.draft_replies.pop(0) if self.draft_replies else VALID_STORY_DRAFT
        if "PRACTICE SENTENCES" in system_prompt:
            return VALID_SENTENCES
        if "spoken English coach" in system_prompt:
            if self.coach_error:
                raise BrainUnavailable("Usage limit reached")
            if text.startswith(REPORT_HEADER) or text == FIX_REPORT_MESSAGE:
                if self.report_error:
                    raise BrainUnavailable("Usage limit reached")
                return self.report_replies.pop(0) if self.report_replies else VALID_REPORT
            if text.startswith(LESSON_RESULT_HEADER) or text == FIX_LESSON_MESSAGE:
                if self.result_error:
                    raise BrainUnavailable("Usage limit reached")
                return self.result_replies.pop(0) if self.result_replies else VALID_LESSON_RESULT
            if text.startswith(STORY_RESULT_HEADER) or text == FIX_STORY_RESULT_MESSAGE:
                if self.story_result_error:
                    raise BrainUnavailable("Usage limit reached")
                return self.story_result_replies.pop(0) if self.story_result_replies else VALID_STORY_RESULT
            return self.coach_replies.pop(0) if self.coach_replies else VALID_FEEDBACK
        if "CLASS INSTRUCTOR" in system_prompt:  # before the default Interlocutor branch
            return self.interlocutor_prefix + self._instructor_reply(text)
        return self.interlocutor_prefix + self._interlocutor_reply(text)

    def _instructor_reply(self, text: str) -> str:
        if text == "[START]":
            return "Hi, I'm Maya! Today we learn guards. Press Listen, or ask me anything."
        if self.interlocutor_error:
            raise BrainUnavailable("Usage limit reached")
        return "Good question. Here is a tiny example:\n```ts\n@UseGuards(AuthGuard)\n```\nTry it in your project."

    def _interlocutor_reply(self, text: str) -> str:
        if text == "[START]":
            return "Hi! How's your day going?"
        if self.interlocutor_error:
            raise BrainUnavailable("Usage limit reached")
        if "repeat the question" in text:  # also on the closing turn: do not close without an answer
            return "[REPEAT] Sure! What was the hardest bug you fixed last year?"
        if text.endswith("[WRAP_UP]"):
            return "Thanks, that's all from me. We'll be in touch soon."
        return "Nice! Tell me more."


class SlowSession:
    """Like FakeSession, but yields control: send is serialized by a lock and takes time."""

    def __init__(self, system_prompt: str, model: str, effort: str, responder, delay: float) -> None:
        self.system_prompt = system_prompt
        self.model = model
        self.effort = effort
        self.sent: list[str] = []
        self.history: list[tuple[str, str]] = []
        self.redone: list[str] = []
        self.closed = False
        self._responder = responder
        self._delay = delay
        self._lock = asyncio.Lock()

    async def send(self, text: str, timeout_s: float | None = None) -> str:
        async with self._lock:
            self.sent.append(text)
            await asyncio.sleep(self._delay)
            reply = self._responder(self.system_prompt, text)
            self.history.append((text, reply))
            return reply

    async def redo_last(self, text: str, timeout_s: float | None = None) -> str:
        async with self._lock:
            if not self.history:
                raise BrainUnavailable("No hay ningún intercambio que rehacer.")
            self.sent.append(text)
            self.redone.append(text)
            old = self.history.pop()
            try:
                await asyncio.sleep(self._delay)
                reply = self._responder(self.system_prompt, text)
            except BaseException:
                self.history.append(old)
                raise
            self.history.append((text, reply))
            return reply

    async def close(self) -> None:
        self.closed = True


class SlowBrain:
    def __init__(self, responder, coach_delay: float = 0.2, other_delay: float = 0.01) -> None:
        self._responder = responder
        self._coach_delay = coach_delay
        self._other_delay = other_delay
        self.sessions: list[SlowSession] = []

    async def open_session(self, system_prompt: str, model: str, effort: str) -> SlowSession:
        delay = self._coach_delay if "spoken English coach" in system_prompt else self._other_delay
        session = SlowSession(system_prompt, model, effort, self._responder, delay)
        self.sessions.append(session)
        return session


# Real espeak-ng (en-us) output, already normalized, for the words used in tests.
ESPEAK_PHONES: dict[str, str] = {
    "a": "eɪ", "bare": "b ɛ ɹ", "bearer": "b ɛ ɹ ɚ", "both": "b oʊ θ", "bread": "b ɹ ɛ d", "call": "k ɔː l", "called": "k ɔː l d",
    "data": "d eɪ ɾ ə", "e": "iː", "eggs": "ɛ ɡ z", "good": "ɡ ʊ d", "had": "h æ d", "have": "h æ v", "her": "h ɜː", "him": "h ɪ m",
    "his": "h ɪ z", "i": "aɪ", "is": "ɪ z", "it": "ɪ t",
    "json": "dʒ eɪ s ɑː n", "method": "m ɛ θ ə d", "other": "ʌ ð ɚ", "raw": "ɹ ɔː", "red": "ɹ ɛ d", "reads": "ɹ iː d z", "row": "ɹ oʊ",
    "schema": "s k iː m ə", "science": "s aɪ ə n s", "since": "s ɪ n s", "street": "s t ɹ iː t",
    "strict": "s t ɹ ɪ k t", "stripe": "s t ɹ aɪ p", "sync": "s ɪ ŋ k", "that": "ð æ t", "the": "ð ə",
    "there": "ð ɛ ɹ", "think": "θ ɪ ŋ k", "three": "θ ɹ iː", "two": "t uː", "uh": "ʌ", "very": "v ɛ ɹ iː",
    "we": "w iː", "will": "w ɪ l", "wit": "w ɪ t", "with": "w ɪ ð", "worked": "w ɜː k t", "writing": "ɹ aɪ ɾ ɪ ŋ", "written": "ɹ ɪ t ə n",
    "years": "j ɪ ɹ z", "zero": "z iː ɹ oʊ",
}


def _espeak_variants(word: str, phones: str) -> tuple[tuple[str, ...], ...]:
    """Like EspeakPhonemizer: espeak's form followed by weak forms that do not duplicate it."""
    variants = [tuple(phones.split())]
    for weak in WEAK_FORMS.get(word, ()):
        if tuple(weak.split()) not in variants:
            variants.append(tuple(weak.split()))
    return tuple(variants)


class FakePhonemizer:
    """Table-based Phonemizer: words from ESPEAK_PHONES with their weak forms. `table` adds or replaces words
    (with all their variants); a word missing from the table is a test bug."""

    def __init__(self, table: dict[str, tuple[tuple[str, ...], ...]] | None = None) -> None:
        self.table = {word: _espeak_variants(word, phones) for word, phones in ESPEAK_PHONES.items()}
        self.table.update({word_key(word): variants for word, variants in (table or {}).items()})

    def expected(self, word: str) -> tuple[tuple[str, ...], ...]:
        if not any(c.isalpha() for c in word):
            return ()
        key = word_key(word)
        if key not in self.table:
            raise KeyError(f"FakePhonemizer no conoce «{word}»: añádela a ESPEAK_PHONES o pásala en `table`.")
        return self.table[key]


def timed_phones(words: Sequence[Word], produced: Sequence[Sequence[str]]) -> list[Phone]:
    """Distributes each word's phonemes evenly across its Whisper window.

    A word's phonemes may be given as a list or as space-separated text ("s t ɹ iː t")."""
    phones: list[Phone] = []
    for word, symbols in zip(words, produced, strict=True):
        symbols = symbols.split() if isinstance(symbols, str) else list(symbols)
        step = (word.end - word.start) / len(symbols) if symbols else 0.0
        phones += [Phone(s, word.start + k * step, word.start + (k + 1) * step) for k, s in enumerate(symbols)]
    return phones


class FakePhonemes:
    """Scripted PhonemeRecognizer: each call returns the next list of Phone from the script, or [] when exhausted."""

    device = "fake"

    def __init__(self, script: list[list[Phone]] | None = None) -> None:
        self._script = list(script or [])

    def phonemes(self, samples) -> list[Phone]:
        return self._script.pop(0) if self._script else []


def fake_pronouncer(script: list[list[Phone]] | None = None,
                    table: dict[str, tuple[tuple[str, ...], ...]] | None = None) -> Pronouncer:
    return Pronouncer(FakePhonemes(script), FakePhonemizer(table))


class FakeGh:
    """Fake `Gh`: fixed responses per path (or raises the stored exception) and records what was requested."""

    def __init__(self, responses: dict) -> None:
        self.responses = responses
        self.requested: list[str] = []

    def get(self, path: str, raw: bool = False) -> str:
        self.requested.append(path)
        if path not in self.responses:
            raise AssertionError(f"FakeGh: ruta no prevista {path!r}")
        value = self.responses[path]
        if isinstance(value, Exception):
            raise value
        return value


def make_services(tmp_path, responder: "ScriptedResponder | None" = None, tts=None, pronouncer=None, gh=None) -> Services:
    # Class folders inside tmp_path (never on Desktop), and a fake Docker: no fast test reaches real Docker, where
    # sweeping preparations would delete the user's own app preparations.
    settings = Settings(data_dir=tmp_path, classes_dir=tmp_path / "clases")
    return Services(settings, FakeSTT(), tts or FakeTTS(), FakeBrain(responder or ScriptedResponder(), agent_reads=ROUTE_READS),
                    Store(settings.db_path, settings.audio_dir), pronouncer=pronouncer, gh=gh or FakeGh({}),
                    docker=FakeDocker())


TEST_HOSTS = (*ALLOWED_HOSTS, "testserver")  # "testserver" is TestClient's Host; never accepted in production


def make_app(factory):
    """The test app: local hosts plus TestClient's host."""
    return create_app(factory, allowed_hosts=TEST_HOSTS, require_key=False)


class FakeDocker:
    """Fake `DockerCli`: records calls (`calls`, a tuple per call starting with the method name) and lets a test decide
    what `run` does via `on_run(folder, command, options)`. Tracks existing volumes (`volumes`, each with its prep
    label or `None`; all also carry `coach.class=1`), and `clean_labeled` and `labeled_volumes` filter by label like
    the real one (`coach.prep` alone matches all preps). With `app_id`, what it creates belongs to that copy of the app
    (`owners`) and only sweeps or lists its own; `shared` is another `FakeDocker` sharing the daemon (another copy of
    the app on the same Docker).
    User's compose: `running` is the running `(compose, service)` pairs; `logs` is what `compose_logs` returns;
    `up_error` is the `DockerError` for `compose_up`; `compose_error` is the error for any compose call; and
    `others_stopped` is what `stop_other_apps` returns."""

    # An absolute .exe that exists, as `ClassBox.read` requires for `docker_exe` written by the prep; never executed
    # (this fake Docker never launches anything).
    exe = str(Path(sys.executable).resolve())

    def __init__(self, problem: str | None = None, on_run=None, app_id: str | None = None,
                 shared: "FakeDocker | None" = None) -> None:
        self.problem = problem
        self.on_run = on_run
        self.app_id = app_id
        self.calls: list[tuple] = []
        self.volumes: dict[str, str | None] = shared.volumes if shared is not None else {}
        self.owners: dict[str, str | None] = shared.owners if shared is not None else {}
        self.running: set[tuple[Path, str]] = set()
        self.logs = ""
        self.up_error: Exception | None = None
        self.compose_error: Exception | None = None
        self.others_stopped = 0

    def status(self) -> str | None:
        self.calls.append(("status",))
        return self.problem

    def dockerfile(self, technology) -> str:
        return f"FROM {technology.image}\n"

    def image_tag(self, technology) -> str:
        return f"coach-class-{technology.id}:fake"

    def ensure_image(self, technology) -> str:
        self.calls.append(("ensure_image", technology))
        return self.image_tag(technology)

    def host_arch(self) -> str:
        return "x86_64"

    def service_dockerfile(self, service) -> str:
        return get_recipe(service.recipe).dockerfile(normalize_arch(self.host_arch()))

    def service_image_tag(self, service) -> str:
        return f"coach-class-svc-{service.recipe}:fake"

    def ensure_service_image(self, service) -> str:
        self.calls.append(("ensure_service_image", service))
        return self.service_image_tag(service)

    def create_network(self, name: str, label: str) -> None:
        self.calls.append(("create_network", name, label))

    def remove_network(self, name: str) -> None:
        self.calls.append(("remove_network", name))

    def start_services(self, network: str, services, label: str, prefix: str, *,
                       service_images=None, check_image: str | None = None) -> StartedServices:
        self.calls.append(("start_services", network, tuple(services), label, prefix))
        out_network = network
        extra_mounts: list[tuple[str, str, bool]] = []
        extra_env: list[tuple[str, str]] = []
        for service in services:
            recipe_name = getattr(service, "recipe", "")
            if not recipe_name:
                continue
            recipe = get_recipe(recipe_name)
            cfg_vol: str | None = None
            if recipe.config_dir:
                cfg_vol = f"{prefix}-{service.id}-cfg"
                self.volumes[cfg_vol], self.owners[cfg_vol] = label, self.app_id
            if recipe.share_network:
                out_network = f"{CONTAINER_NET_PREFIX}{prefix}-{service.id}"
            if cfg_vol and recipe.client_mount:
                extra_mounts.append((cfg_vol, recipe.client_mount, True))
            extra_env.extend(recipe.client_env)
        return StartedServices(network=out_network, extra_mounts=tuple(extra_mounts), env=tuple(extra_env))

    def create_volume(self, name: str, image: str, label: str | None = None) -> None:
        self.calls.append(("create_volume", name, image, label))
        self.volumes[name], self.owners[name] = label, self.app_id

    def clone_volume(self, source: str, target: str, image: str, label: str | None = None) -> None:
        call = ("clone_volume", source, target, image) if label is None else ("clone_volume", source, target, image, label)
        self.calls.append(call)
        self.volumes[target], self.owners[target] = label, self.app_id

    def remove_volume(self, name: str) -> None:
        self.calls.append(("remove_volume", name))
        self.volumes.pop(name, None)
        self.owners.pop(name, None)

    def run(self, folder, command: str, *, image: str, network: str, label: str | None,
            deps_volume: str | None = None, read_only: bool = False, extra_mounts=(), env=(),
            timeout_s: float):
        options = {"image": image, "network": network, "label": label, "deps_volume": deps_volume,
                   "read_only": read_only, "extra_mounts": tuple(extra_mounts), "env": tuple(env),
                   "timeout_s": timeout_s}
        self.calls.append(("run", folder, command, options))
        if self.on_run is not None:
            return self.on_run(folder, command, options)
        return RunResult(0, "", 0.1)

    def _labeled(self, label: str) -> list[str]:
        mine = [name for name in self.volumes if self.app_id is None or self.owners.get(name) == self.app_id]
        if label == "coach.class=1":
            return mine
        return [name for name in mine if (mark := self.volumes[name]) is not None
                and (mark == label or mark.startswith(f"{label}="))]

    def labeled_volumes(self, label: str) -> list[str]:
        self.calls.append(("labeled_volumes", label))
        return self._labeled(label)

    def clean_labeled(self, label: str) -> int:
        self.calls.append(("clean_labeled", label))
        gone = self._labeled(label)
        for name in gone:
            del self.volumes[name]
            self.owners.pop(name, None)
        return len(gone)

    def export_types(self, folder, deps_volume: str, image: str) -> int:
        self.calls.append(("export_types", folder, deps_volume, image))
        return 3

    def _compose_call(self, *call) -> None:
        self.calls.append(call)
        if self.compose_error is not None:
            raise self.compose_error

    def compose_up(self, compose, service: str) -> None:
        self._compose_call("compose_up", compose, service)
        if self.up_error is not None:
            raise self.up_error
        self.running.add((Path(compose), service))

    def compose_stop(self, compose, service: str) -> None:
        self._compose_call("compose_stop", compose, service)
        self.running.discard((Path(compose), service))

    def compose_down(self, compose) -> None:
        self._compose_call("compose_down", compose)
        self.running = {item for item in self.running if item[0] != Path(compose)}

    def compose_logs(self, compose, service: str, tail: int) -> str:
        self._compose_call("compose_logs", compose, service, tail)
        return self.logs

    def compose_running(self, compose, service: str) -> bool:
        self._compose_call("compose_running", compose, service)
        return (Path(compose), service) in self.running

    def stop_other_apps(self, keep_project: str) -> int:
        self._compose_call("stop_other_apps", keep_project)
        return self.others_stopped


def vitest_on_run(starter=(5, 2), solution=(5, 0), *, report=True, install_exit=0, hook_fails=(), skipped=None):
    """`on_run` for `FakeDocker`: `npm ci` exits with `install_exit` and test execution leaves the Vitest report in
    the copy. `starter` and `solution` are `(total, failing[, suites that fail to load])`; the copy is identified by
    its folder name (`check-starter` or `check-solution`). With `report=False`, no report is written.
    `hook_fails`: copies (`"starter"`, `"solution"`) where a `describe`'s `beforeAll` fails and Vitest skips all its
    tests; `skipped`: per copy, how many of its tests are skipped (an `it.skip`)."""
    from pathlib import Path

    from app.classes.testrun import REPORT_FILE

    def on_run(folder, command, options):
        if REPORT_FILE in command:
            if report:
                copy = "solution" if Path(folder).name == "check-solution" else "starter"
                total, failed, *suites = solution if copy == "solution" else starter
                broken = suites[0] if suites else 0
                # Matches Vitest 4's shape (measured in `test_real_vitest_reports_are_read_as_the_checks_need`):
                # one file with the tests that ran and one per file that failed to load; `numFailedTestSuites`
                # counts every failed file (does not say which failed to load).
                if copy in hook_fails:  # the file fails, with empty `message` and all its tests skipped
                    failed, skip, status = 0, total, "failed"
                else:
                    skip = (skipped or {}).get(copy, 0)
                    status = "failed" if failed else "passed"
                passed = total - failed - skip
                ran = [{"status": "failed"}] * failed + [{"status": "passed"}] * passed + [{"status": "skipped"}] * skip
                files = [{"status": status, "message": "", "assertionResults": ran}]
                files += [{"status": "failed", "message": "Cannot find module '../src/missing'", "assertionResults": []}
                          for _ in range(broken)]
                data = {"numTotalTests": total, "numPassedTests": passed, "numFailedTests": failed,
                        "numFailedTestSuites": broken + (status == "failed"), "testResults": files}
                (Path(folder) / REPORT_FILE).write_text(json.dumps(data), encoding="utf-8")
            return RunResult(0, "", 0.2)
        if command.startswith("npm ci"):
            return RunResult(install_exit, "" if install_exit == 0 else "npm ERR!", 0.3)
        return RunResult(0, "", 0.1)

    return on_run
