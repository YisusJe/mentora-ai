"""FastAPI server: serves the web UI, the practice WebSocket, and the profile, interview, and lessons API."""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import math
from collections.abc import Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, field
from functools import partial
from pathlib import Path
from typing import Annotated, Literal

import soundfile as sf
from fastapi import FastAPI, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.access import (
    KEY_COOKIE, KEY_FILE, KEY_HOST, KEY_MAX_AGE_S, KeyMiddleware, cookie_key, key_matches, key_page,
    listening_problem, load_or_create_key, locale_from_scope, problem_page,
)
from app.brain.base import Brain, BrainError
from app.brain.switchable import PROVIDER_LABELS, ProviderSpec, SwitchableBrain, resolve_initial_provider
from app.coach import lessons, modes
from app.coach.catalog import Catalog, load_catalog
from app.coach.character import (
    DEFAULT_CHARACTER_ID, CharacterPack, discover_characters, find_character, is_valid_character_id,
    load_character_voices, resolve_initial_character, resolve_voice_choice,
)
from app.coach.memories import MEMORY_MIN_ANSWERS, remember_conversation
from app.coach.vocabulary import PROFILE_VOCABULARY_MAX, VOCABULARY_TERM_MAX, normalize_terms
from app.classes.activity import ActivityLog
from app.classes.docker import DockerCli, app_id_for, docker_problem
from app.classes.evaluation import recover_evaluations, stop_evaluations
from app.classes.preparation import recover_preparations, stop_preparations
from app.classes_api import router as classes_router
from app.classroom_api import router as classroom_router
from app.evaluate_api import router as evaluate_router
from app.model_errors import ANALYSIS_FAILED, AUDIO_FAILED, model_failure
from app.prepare_api import router as prepare_router
from app.coach.practice import Emit, PracticeSession, SessionConfig, Synthesizer, Transcriber, proper_terms
from app.coach.sentences import SENTENCE_REFILL_BELOW
from app.config import VALID_BRAIN_PROVIDERS, Settings, load_settings
from app.i18n import LocaleMiddleware, WarningSpec, render_warning, t
from app.locales import available_locales
from app.companion_api import companion_line, companion_voices, requested_knobs, router as companion_router
from app.origin import require_origin, same_origin as _same_origin
from app.projects.reader import Gh, GhCli
from app.stories_api import router as stories_router
from app.store.db import LessonStat, Profile, PronWord, Store
from app.voice.audio import (
    SAMPLE_RATE, AudioError, clip_samples, cut_wav, decode_to_samples, is_silent_or_short, samples_to_wav,
)
from app.voice.phones import split_ipa
from app.voice.pronounce import Pronouncer, load_pronouncer
from app.voice.style import VoiceStyle

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger(__name__)
WEB_DIR = Path(__file__).resolve().parent.parent / "web"
# The browser caches its copies, but revalidates them on every use (304 if unchanged): an update never
# mixes old and new files.
REVALIDATE = {"Cache-Control": "no-cache"}
NO_STORE = {"Cache-Control": "no-store"}


class RevalidatedStaticFiles(StaticFiles):
    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


PROFILE_FIELD_MAX = 20000
# Hosts accepted by the server (TrustedHostMiddleware): only the local PC. Stops DNS rebinding, where an external site
# resolves its domain to 127.0.0.1 to talk to the local server with its own Host (and matching Origin).
ALLOWED_HOSTS = ("localhost", "127.0.0.1", "[::1]", KEY_HOST)

ProfileText = Annotated[str, Field(max_length=PROFILE_FIELD_MAX)]


class BrainIn(BaseModel):
    """Brain provider chosen from the UI."""
    provider: str


class ProfileIn(BaseModel):
    """Profile sent by the UI; any field over 20,000 characters is rejected with 422."""
    name: Annotated[str, Field(max_length=200)] = ""  # optional: older clients do not send it
    target_role: ProfileText
    job_description: ProfileText
    experience: ProfileText
    # None = client did not send it: stored words are preserved
    vocabulary: list[Annotated[str, Field(max_length=VOCABULARY_TERM_MAX)]] | None = Field(
        default=None, max_length=PROFILE_VOCABULARY_MAX)
    # key missing = keep the stored language; null = clear it
    language: Annotated[str, Field(max_length=20)] | None = None


class VocabularyRequest(BaseModel):
    target_role: ProfileText = ""
    job_description: ProfileText = ""
    experience: ProfileText = ""


TTS_TEXT_MAX = 200


SAID_WELL_CATEGORIES_MAX = 14  # the catalog categories


class SaidWellIn(BaseModel):
    """"I said it well": from the list (the word is removed) or after a failed attempt (the word stays and the failure
    is cleared). `categories`: the sounds shown to the user, the only ones that count as false alarms. `category`
    (single) is the legacy form kept for one version; without either, all categories on the word count."""
    context: Literal["list", "attempt"]
    categories: list[str] | None = Field(default=None, max_length=SAID_WELL_CATEGORIES_MAX)
    category: str | None = None


class SentenceIn(BaseModel):
    """Request a sentence to practice the word; `topic` is the session topic ("" on the Pronunciation tab)."""
    word_id: int
    topic: ProfileText = ""


ATTEMPT_SENTENCE_MAX = 300  # characters of the attempt sentence (Claude's have at most 18 words)
ATTEMPT_AUDIO_B64_MAX = 16 * 1024 * 1024  # 16 MiB of base64 audio
MAX_ATTEMPT_S = 40.0  # a longer attempt is rejected (the UI caps a sentence recording at 30 s)


class AttemptIn(BaseModel):
    """A recorded attempt of the practice sentence; a sentence or audio over the limit is rejected with 422."""
    word_id: int
    sentence: Annotated[str, Field(max_length=ATTEMPT_SENTENCE_MAX)]
    audio_b64: Annotated[str, Field(max_length=ATTEMPT_AUDIO_B64_MAX)]
    # Where the user is practicing from: "free" (Pronunciation tab, companion with mood) or "professional" (inside an interview)
    context: Literal["free", "professional"] = "free"


class WordRemovedError(LookupError):
    """The word left the history while the AI engine was writing its sentences."""


def _word_json(word: PronWord, catalog: Catalog | None) -> dict:
    """History word formatted for the browser: its categories with the catalog name and explanation (the id and ""
    if there is no catalog or the category is no longer in it)."""
    data = asdict(word)
    known = catalog.categories if catalog else {}
    data["categories"] = [{"id": i, "name": known[i].name if i in known else i,
                           "explanation": known[i].explanation if i in known else ""} for i in word.categories]
    return data


@dataclass
class Services:
    settings: Settings
    stt: Transcriber
    tts: Synthesizer
    brain: Brain
    store: Store
    warnings: list[WarningSpec | str] = field(default_factory=list)
    pronouncer: Pronouncer | None = None
    # Background sentence refills, at most one per word; keeping the reference prevents premature GC.
    sentence_refills: dict[int, asyncio.Task] = field(default_factory=dict)
    gh: Gh = field(default_factory=GhCli)  # read-only GitHub access (`gh api --method GET`)
    # Long-running tasks in progress, one per key ("project:<id>" reading sources, "story:<id>"): prevents duplicate triggers.
    busy: set[str] = field(default_factory=set)
    last_companion_line: str | None = None  # Companion's last reaction to an attempt: the next one won't repeat it
    character_id: str = DEFAULT_CHARACTER_ID
    # Conversation memories being saved in background; keeping the reference prevents premature GC.
    background: set[asyncio.Task] = field(default_factory=set)
    # One memory request at a time: if two conversations close together, the second sees the memories from the first.
    memories_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # Serializes character switching and voice updates so voice saves never leak across characters.
    companion_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # Docker client for classes; `load_services` sets this app copy's `app_id`, and tests pass a fake.
    docker: DockerCli = field(default_factory=DockerCli)
    # Class preparations in progress, per class (one at a time: "prepare" in `busy`); keeping the reference prevents
    # premature GC and allows cancelling them on shutdown.
    preparations: dict[int, asyncio.Task] = field(default_factory=dict)
    evaluations: dict[int, asyncio.Task] = field(default_factory=dict)
    eval_stages: dict[int, str] = field(default_factory=dict)
    course_activities: dict[int, ActivityLog] = field(default_factory=dict)
    prep_activities: dict[int, ActivityLog] = field(default_factory=dict)
    # Last Docker status response (monotonic timestamp, WarningSpec | str | None): see `docker_problem`.
    docker_status: tuple[float, WarningSpec | str | None] | None = None

    def active_character(self) -> CharacterPack:
        """Return the active character pack, or a degraded placeholder preserving `self.character_id` if missing."""
        found = find_character(self.character_id, self.settings.characters_dir, self.settings.local_characters_dir)
        if found is not None:
            return found
        root = (
            self.settings.local_characters_dir / self.character_id
            if is_valid_character_id(self.character_id)
            else self.settings.local_characters_dir / ".missing"
        )
        return CharacterPack(self.character_id, root, "local")

    def brain_settings(self) -> Settings:
        """Return settings with the effective models and efforts for the active brain provider."""
        provider = self.brain.active_provider if isinstance(self.brain, SwitchableBrain) else getattr(
            self.brain, "active_provider", None)
        if provider in VALID_BRAIN_PROVIDERS:
            return self.settings.for_provider(provider)
        return self.settings


def initial_voice(store: Store, settings: Settings, pack: CharacterPack) -> tuple[str, float, VoiceStyle]:
    """Resolve the active companion's startup voice, speed, and style. Degrades to neutral style if broken/unsafe."""
    char_yaml = pack.safe_path("character.yaml")
    voices = None
    if char_yaml is not None and char_yaml.is_file():
        try:
            voices = load_character_voices(char_yaml)
        except ValueError as exc:
            log.warning("%s Companion speaks without voice adjustments.", exc)
    else:
        log.warning("character.yaml missing or unsafe for '%s'. Companion speaks without voice adjustments.", pack.id)
    return resolve_voice_choice(
        store.get_companion_voice(pack.id),
        store.get_companion_knobs(pack.id),
        voices,
        settings,
    )


def load_services(settings: Settings) -> Services:
    from app.brain import agy_cli, claude_cli, openai_api
    from app.voice.stt import WhisperTranscriber
    from app.voice.tts import KokoroSynthesizer

    store = Store(settings.db_path, settings.audio_dir)
    discovered = discover_characters(settings.characters_dir, settings.local_characters_dir)
    character_id = resolve_initial_character(
        store.get_character_id(), settings.character, settings.character_explicit, discovered
    )
    pack = next(p for p in discovered if p.id == character_id)
    stt = WhisperTranscriber(settings.whisper_model, settings.whisper_device)
    voice, speed, style = initial_voice(store, settings, pack)
    tts = KokoroSynthesizer(voice, speed=speed, style=style)
    warnings = [stt.warning] if stt.warning else []
    pronouncer, pronounce_warnings = load_pronouncer(settings, reference=tts.pronunciations)
    availability = {
        "agy": agy_cli.agy_available(),
        "claude": claude_cli.claude_available(),
        "openai": settings.openai_available(),
    }
    initial = resolve_initial_provider(
        store.get_brain_provider(),
        settings.brain_provider,
        settings.brain_provider_explicit,
        availability,
    )
    brain = SwitchableBrain(
        [
            ProviderSpec(
                id="agy",
                label=PROVIDER_LABELS["agy"],
                brain=agy_cli.AgyCliBrain(settings.agy_cwd, settings.agy_timeout_s),
                is_available=lambda: agy_cli.agy_available(),
            ),
            ProviderSpec(
                id="claude",
                label=PROVIDER_LABELS["claude"],
                brain=claude_cli.ClaudeCliBrain(settings.claude_cwd, settings.claude_timeout_s),
                is_available=lambda: claude_cli.claude_available(),
            ),
            ProviderSpec(
                id="openai",
                label=PROVIDER_LABELS["openai"],
                brain=openai_api.OpenAIBrain(
                    settings.openai_base_url,
                    api_key=settings.openai_api_key,
                    timeout_s=settings.openai_timeout_s,
                    cwd=settings.openai_cwd,
                    max_tool_rounds=settings.openai_max_tool_rounds,
                    coach_effort=settings.openai_coach_effort,
                ),
                is_available=settings.openai_available,
            ),
        ],
        initial=initial,
    )
    # Tagged with this app copy's id: its sweeps never touch containers from another copy sharing Docker.
    return Services(settings, stt, tts, brain, store, warnings + pronounce_warnings, pronouncer,
                    character_id=character_id, docker=DockerCli(app_id=app_id_for(settings.data_dir)))


def _store_sentences(services: Services, word_id: int, sentences: Sequence[str]) -> bool:
    """Store sentences in the cache if the word is still in history: the user could have removed it (or clicked
    "I said it well" from the list) while Claude was writing. If gone, saves nothing and returns False."""
    if services.store.get_pron_word(word_id) is None:
        return False
    services.store.add_pron_sentences(word_id, sentences)
    return True


async def _refill_sentences(services: Services, word: PronWord, topic: str) -> None:
    """Refill the sentence cache for the word; errors are logged and never reach a request."""
    try:
        sentences = await modes.suggest_sentences(services.brain_settings(), services.brain, services.store,
                                                  word.display, topic)
        _store_sentences(services, word.id, sentences)
    except Exception:
        log.exception("Could not refill practice sentences for '%s'", word.display)


def _start_sentence_refill(services: Services, word: PronWord, topic: str) -> None:
    if word.id in services.sentence_refills:  # one is already running for this word
        return
    task = asyncio.create_task(_refill_sentences(services, word, topic))
    services.sentence_refills[word.id] = task
    task.add_done_callback(lambda _done: services.sentence_refills.pop(word.id, None))


async def _remember(
    services: Services,
    session_id: int,
    *,
    character_id: str = DEFAULT_CHARACTER_ID,
    companion_name: str = "Companion",
    locale: str | None = None,
) -> None:
    """Ask the AI engine for companion memories from the conversation; on failure, log and do nothing else."""
    try:
        async with services.memories_lock:
            await remember_conversation(
                services.brain_settings(),
                services.brain,
                services.store,
                session_id,
                character_id=character_id,
                companion_name=companion_name,
                locale=locale,
            )
    except Exception:
        log.exception("Could not save memories for session %s", session_id)


async def close_session(services: Services, session: PracticeSession) -> None:
    """Close the session and, if it was a conversation with enough answers, request memories in the background
    (after closing, which finishes saving the turns). Each session closes once, so memories are requested once."""
    await session.close()
    if session.config.mode == "conversation" and session.answers >= MEMORY_MIN_ANSWERS:
        task = asyncio.create_task(
            _remember(
                services,
                session.session_id,
                character_id=session.config.character_id,
                companion_name=session.config.companion_name,
                locale=session.config.locale,
            )
        )
        services.background.add(task)
        task.add_done_callback(services.background.discard)


async def next_sentence(services: Services, word: PronWord, topic: str) -> str:
    """Next practice sentence for the word: from the cache if available; otherwise asks Claude and stores the rest. If
    fewer than SENTENCE_REFILL_BELOW remain, refills the cache in the background so "Another sentence" is instant.
    ValueError in Spanish if Claude fails with an empty cache; WordRemovedError if the word left history while
    Claude was writing (nothing is saved)."""
    store = services.store
    sentence = store.pop_pron_sentence(word.id)
    running = services.sentence_refills.get(word.id)
    if sentence is None and running is not None:
        await asyncio.wait({running})  # that refill is already requesting sentences: wait instead of requesting twice
        sentence = store.pop_pron_sentence(word.id)
    if sentence is None:
        sentences = await modes.suggest_sentences(services.brain_settings(), services.brain, store, word.display, topic)
        if not _store_sentences(services, word.id, sentences):
            raise WordRemovedError(word.id)
        sentence = store.pop_pron_sentence(word.id)
    if store.count_pron_sentences(word.id) < SENTENCE_REFILL_BELOW:
        _start_sentence_refill(services, word, topic)
    return sentence


async def _prepare_lesson(services: Services, message: dict, emit: Emit) -> SessionConfig:
    """Prepare the requested lesson: notify with `lesson_pending`, generate the card with the Coach (5-20 s), and
    send it in the `lesson` event with audio for the example answer. ValueError with Spanish text if not possible."""
    options = message.get("lesson")
    if not isinstance(options, dict):
        raise ValueError(t("main.missing_lesson"))
    await emit({"type": "lesson_pending"})
    config, card = await modes.prepare_lesson(services.brain_settings(), services.store, services.brain,
                                              str(options.get("id") or ""), pack=services.active_character())
    example_audio: str | None = None
    example_visemes: list[list] | None = None
    try:
        speech = await asyncio.to_thread(services.tts.synthesize_timed, card.example_answer)
        example_audio = base64.b64encode(speech.wav).decode("ascii")
        example_visemes = [list(segment) for segment in speech.visemes]
    except Exception:  # without the example audio the lesson still continues: the card is still readable
        log.exception("Could not synthesize example answer for lesson %s", config.lesson_id)
    await emit({"type": "lesson", "lesson_id": config.lesson_id,
                "title": lessons.find_lesson(config.lesson_id, locale=config.locale).title,
                "card": card.model_dump(),
                "example_audio_b64": example_audio, "example_visemes": example_visemes, "mime": "audio/wav"})
    return config


async def _prepare_story(services: Services, message: dict, emit: Emit) -> SessionConfig:
    """Prepare the requested story round and send the `story` event (the displayed help) before the session.
    ValueError with Spanish text if the story is missing, does not exist, or is not approved."""
    options = message.get("story")
    story_id = options.get("id") if isinstance(options, dict) else None
    if not isinstance(story_id, int) or isinstance(story_id, bool):
        raise ValueError(t("main.missing_story"))
    config, event = modes.story_config(services.brain_settings(), services.store, story_id,
                                       pack=services.active_character())
    await emit(event)
    return config


async def _prepare_class(services: Services, message: dict, emit: Emit) -> SessionConfig:
    """Prepare the requested class and send the `class` event (what the panel shows) before the session. ValueError with
    Spanish text if the class is missing or cannot be held."""
    options = message.get("class")
    class_id = options.get("id") if isinstance(options, dict) else None
    if not isinstance(class_id, int) or isinstance(class_id, bool):
        raise ValueError(t("main.missing_class"))
    config, event = modes.class_config(services.brain_settings(), services.store, class_id,
                                       pack=services.active_character())
    event["eval_stage"] = services.eval_stages.get(class_id)
    await emit(event)
    return config


async def _config_from_start(services: Services, message: dict, emit: Emit) -> SessionConfig:
    """Translate the browser's `start` message into the requested mode config; ValueError with Spanish text."""
    mode = message.get("mode", "conversation")
    brain_settings = services.brain_settings()
    if mode == "conversation":
        return modes.conversation_config(
            brain_settings, services.store, str(message.get("topic") or "").strip(), pack=services.active_character()
        )
    if mode == "interview":
        options = message.get("interview")
        if not isinstance(options, dict):
            raise ValueError(t("main.missing_interview_options"))
        return modes.interview_config(
            brain_settings, services.store, str(options.get("persona") or ""), str(options.get("kind") or ""),
            options.get("questions", modes.DEFAULT_QUESTIONS), pack=services.active_character(),
        )
    if mode == "lesson":
        return await _prepare_lesson(services, message, emit)
    if mode == "story":
        return await _prepare_story(services, message, emit)
    if mode == modes.CLASS_MODE:
        return await _prepare_class(services, message, emit)
    raise ValueError(t("main.unknown_mode", mode=mode))


def key_host_redirect(request: Request) -> Response:
    """Redirect the same path to the key host, on the same port (see KEY_HOST)."""
    port = f":{request.url.port}" if request.url.port else ""
    path = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    return RedirectResponse(f"http://{KEY_HOST}{port}{path}", status_code=303, headers=NO_STORE)


def create_app(services_factory: Callable[[], Services] | None = None,
               allowed_hosts: Sequence[str] | None = None, require_key: bool = True) -> FastAPI:
    """`allowed_hosts` overrides ALLOWED_HOSTS: only for tests, whose client uses Host "testserver".

    `require_key=False` removes the API key (see `app/access.py`): only for tests and the demo, which have no
    real data or Claude."""
    factory = services_factory or (lambda: load_services(load_settings()))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.services = await asyncio.to_thread(factory)  # load voice models only once
        await recover_preparations(app.state.services)  # preparations left mid-flight by a previous shutdown
        await recover_evaluations(app.state.services)  # evaluations left mid-flight by a previous shutdown
        if require_key:
            app.state.api_key = load_or_create_key(app.state.services.settings.data_dir / KEY_FILE)
            log.info("Open the app with this link (once per browser): http://coach.localhost:8000/key/%s",
                     app.state.api_key)
            log.info("The app must start with `--host ::1`: Docker does not forward containers to ::1.")
        yield
        await stop_preparations(app.state.services)
        await stop_evaluations(app.state.services)

    app = FastAPI(title="Mentora AI", lifespan=lifespan)
    # Starlette wraps middleware LIFO: add innermost first so runtime order is
    # TrustedHostMiddleware -> KeyMiddleware -> LocaleMiddleware -> routes.
    app.add_middleware(LocaleMiddleware)
    if require_key:
        app.add_middleware(KeyMiddleware)
    # An unrecognized Host receives 400 on everything, including WebSocket.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(allowed_hosts or ALLOWED_HOSTS))
    app.include_router(stories_router)
    app.include_router(classes_router)
    app.include_router(prepare_router)
    app.include_router(evaluate_router)
    app.include_router(classroom_router)
    app.include_router(companion_router)
    app.mount("/static", RevalidatedStaticFiles(directory=WEB_DIR, check_dir=False), name="static")

    @app.get("/")
    async def index(request: Request) -> Response:
        locale = locale_from_scope(request.scope)
        if require_key and (problem := listening_problem(request.scope, locale=locale)):
            return HTMLResponse(problem_page(problem, locale=locale), status_code=503, headers=NO_STORE)
        if require_key and request.url.hostname != KEY_HOST:
            return key_host_redirect(request)
        if require_key and not key_matches(cookie_key(request.headers.get("cookie")), app.state.api_key):
            return HTMLResponse(key_page(locale=locale), status_code=401, headers=NO_STORE)
        return FileResponse(WEB_DIR / "index.html", headers=REVALIDATE)

    if require_key:
        @app.get("/key/{key}")
        async def accept_key(key: str, request: Request) -> Response:
            locale = locale_from_scope(request.scope)
            if problem := listening_problem(request.scope, locale=locale):
                return HTMLResponse(problem_page(problem, locale=locale), status_code=503, headers=NO_STORE)
            if request.url.hostname != KEY_HOST:  # never set the cookie on another host
                return key_host_redirect(request)
            if not key_matches(key, app.state.api_key):
                return HTMLResponse(key_page(wrong=True, locale=locale), status_code=403, headers=NO_STORE)
            response = RedirectResponse("/", status_code=303, headers=NO_STORE)
            response.set_cookie(KEY_COOKIE, key, max_age=KEY_MAX_AGE_S, path="/", httponly=True, samesite="lax")
            return response

    @app.get("/api/health")
    async def health() -> dict:
        services: Services = app.state.services
        phoneme_device = getattr(services.pronouncer.recognizer, "device", "unknown") if services.pronouncer else "off"
        docker = await docker_problem(services)
        return {"ok": True, "stt_device": getattr(services.stt, "device", "unknown"),
                "phoneme_device": phoneme_device, "docker": docker,
                "warnings": [*(render_warning(w) for w in services.warnings), *([docker] if docker else [])]}

    @app.get("/api/brain")
    async def get_brain() -> dict:
        services: Services = app.state.services
        if isinstance(services.brain, SwitchableBrain):
            return services.brain.status()
        return {
            "provider": services.settings.brain_provider,
            "providers": [
                {"id": p, "label": PROVIDER_LABELS[p], "available": False}
                for p in VALID_BRAIN_PROVIDERS
            ],
        }

    @app.put("/api/brain")
    async def put_brain(body: BrainIn, request: Request) -> dict:
        require_origin(request)
        if body.provider not in VALID_BRAIN_PROVIDERS:
            raise HTTPException(
                status_code=422,
                detail=t("main.brain_invalid", provider=body.provider),
            )
        services: Services = app.state.services
        if not isinstance(services.brain, SwitchableBrain):
            raise HTTPException(
                status_code=503,
                detail=t("main.brain_selector_unavailable"),
            )
        if not services.brain.is_available(body.provider):
            raise HTTPException(
                status_code=503,
                detail=t("main.brain_provider_unavailable", label=PROVIDER_LABELS[body.provider]),
            )
        services.store.set_brain_provider(body.provider)
        services.brain.set_provider(body.provider)
        return services.brain.status()

    @app.get("/api/profile")
    async def get_profile() -> dict:
        services: Services = app.state.services
        return asdict(services.store.get_profile())

    @app.put("/api/profile")
    async def put_profile(profile: ProfileIn) -> dict:
        services: Services = app.state.services
        stored = services.store.get_profile()
        vocabulary = stored.vocabulary if profile.vocabulary is None else normalize_terms(profile.vocabulary)
        # Only validate the incoming language: a stored one whose file no longer exists is kept without returning 422.
        language = stored.language
        if "language" in profile.model_fields_set:
            language = profile.language
            if language is not None and language not in available_locales(WEB_DIR):
                raise HTTPException(status_code=422, detail=t("main.language_unavailable"))
        services.store.save_profile(
            Profile(profile.target_role, profile.job_description, profile.experience, profile.name, vocabulary,
                    language))
        return asdict(services.store.get_profile())

    @app.post("/api/profile/vocabulary")
    async def suggest_profile_vocabulary(body: VocabularyRequest, request: Request) -> dict:
        """Suggest keywords from the submitted texts; neither reads nor saves the profile."""
        require_origin(request)
        if not any(text.strip() for text in (body.target_role, body.job_description, body.experience)):
            raise HTTPException(
                status_code=400,
                detail=t("main.vocabulary_empty"))
        services: Services = app.state.services
        try:
            terms = await modes.suggest_vocabulary(
                services.brain_settings(), services.brain, body.target_role, body.job_description, body.experience)
        except ValueError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {"vocabulary": list(terms)}

    @app.get("/api/interview-options")
    async def interview_options() -> dict:
        try:
            catalog = modes.load_interview_catalog()
        except ValueError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        return {
            "personas": [{"id": p.id, "label": p.label} for p in catalog.personas.values()],
            "types": [{"id": t.id, "label": t.label} for t in catalog.types.values()],
        }

    @app.get("/api/lessons")
    async def list_lessons() -> list[dict]:
        services: Services = app.state.services
        try:
            curriculum = lessons.load_curriculum()
        except ValueError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        stats = services.store.lesson_stats()
        items = []
        for lesson in curriculum:  # in curriculum order
            stat = stats.get(lesson.id) or LessonStat(lesson.id, 0, None, None)
            items.append({"id": lesson.id, "title": lesson.title, "objective": lesson.objective,
                          "times_practiced": stat.times_practiced, "last_score": stat.last_score,
                          "last_practiced": stat.last_practiced})
        return items

    def _pron_word_or_404(word_id: int) -> PronWord:
        word = app.state.services.store.get_pron_word(word_id)
        if word is None:
            raise HTTPException(status_code=404, detail=t("main.word_not_found"))
        return word

    @app.get("/api/pronunciation/words")
    async def pronunciation_words() -> dict:
        services: Services = app.state.services
        try:
            catalog = load_catalog()
        except ValueError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        sounds = [{**asdict(s), "name": catalog.names([s.category])[0]} for s in services.store.sound_stats()]
        return {"words": [_word_json(w, catalog) for w in services.store.list_pron_words()], "sounds": sounds}

    @app.delete("/api/pronunciation/words/{word_id}", status_code=204)
    async def remove_pronunciation_word(word_id: int, request: Request) -> Response:
        require_origin(request)
        _pron_word_or_404(word_id)
        app.state.services.store.remove_pron_word(word_id)
        return Response(status_code=204)

    @app.post("/api/pronunciation/words/{word_id}/said-well")
    async def pronunciation_said_well(word_id: int, body: SaidWellIn, request: Request) -> dict:
        require_origin(request)
        store: Store = app.state.services.store
        word = _pron_word_or_404(word_id)
        if body.categories is not None or body.category:
            shown = list(dict.fromkeys(body.categories if body.categories is not None else [body.category]))
            try:
                known = load_catalog().categories
            except ValueError as exc:
                raise HTTPException(status_code=500, detail=str(exc)) from exc
            unknown = [c for c in shown if c not in known]
            if unknown:
                raise HTTPException(status_code=422, detail=t("main.unknown_sounds", sounds=", ".join(unknown)))
        else:
            shown = list(word.categories)
        for category in shown:
            store.record_false_alarm(word.word, category)
        if body.context == "list":
            store.remove_pron_word(word_id)
            return {"removed": True, "word": None}
        # After a fail mark during practice: that failure is cleared and counts as a pass (nothing failed).
        updated = store.record_pron_attempt(word_id, True, "said_well", word.produced_ipa, (), undo_last_fail=True)
        try:
            catalog: Catalog | None = load_catalog()
        except ValueError:  # the word already changed in the DB: a broken catalog must not return 500 now
            catalog = None
        return {"removed": False, "word": _word_json(updated, catalog)}

    @app.get("/api/pronunciation/words/{word_id}/clip")
    async def pronunciation_clip(word_id: int) -> Response:
        word = _pron_word_or_404(word_id)
        turn = app.state.services.store.get_turn(word.turn_id) if word.turn_id is not None else None
        path = Path(turn["audio_path"]) if turn and turn["audio_path"] else None
        if path is None or word.clip_start is None or word.clip_end is None or not path.is_file():
            raise HTTPException(status_code=404, detail=t("main.word_clip_missing"))
        wav = await asyncio.to_thread(cut_wav, path, word.clip_start, word.clip_end)
        return Response(wav, media_type="audio/wav")

    @app.get("/api/turns/{turn_id}/clip")
    async def turn_clip(turn_id: int, start: float, end: float) -> Response:
        """The [start, end] slice of a turn recording, with the standard padding: what the user hears when correcting
        what they said. Like a word clip, it is local audio: no origin check needed."""
        turn = app.state.services.store.get_turn(turn_id)
        path = Path(turn["audio_path"]) if turn and turn["audio_path"] else None
        if path is None or not path.is_file():
            raise HTTPException(status_code=404, detail=t("main.turn_clip_missing"))
        # Written positively so NaN and infinity are also rejected; an end beyond the audio is clamped.
        if not (0 <= start <= sf.info(str(path)).duration and start <= end < math.inf):
            raise HTTPException(status_code=422, detail=t("main.turn_clip_range"))
        wav = await asyncio.to_thread(cut_wav, path, start, end)
        return Response(wav, media_type="audio/wav")

    @app.get("/api/pronunciation/words/{word_id}/sound")
    async def pronunciation_sound(word_id: int) -> Response:
        """What it sounded like: Kokoro speaks the phonemes produced by the student."""
        word = _pron_word_or_404(word_id)
        phones = split_ipa(word.produced_ipa)
        if not phones:
            raise HTTPException(status_code=404, detail=t("main.word_phones_missing"))
        wav = await asyncio.to_thread(app.state.services.tts.synthesize_phones, phones)
        return Response(wav, media_type="audio/wav")

    @app.post("/api/pronunciation/sentence")
    async def pronunciation_sentence(body: SentenceIn, request: Request) -> dict:
        """A sentence to practice the word, with its Kokoro audio (may consume subscription quota: origin is checked)."""
        require_origin(request)
        services: Services = app.state.services
        word = _pron_word_or_404(body.word_id)
        try:
            sentence = await next_sentence(services, word, body.topic.strip())
        except WordRemovedError:
            raise HTTPException(status_code=404, detail=t("main.word_not_found")) from None
        except ValueError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        try:
            speech = await asyncio.to_thread(services.tts.synthesize_timed, sentence)
        except Exception as exc:
            raise model_failure(AUDIO_FAILED, exc) from exc
        return {"sentence": sentence, "audio_b64": base64.b64encode(speech.wav).decode("ascii"), "mime": "audio/wav",
                "visemes": [list(segment) for segment in speech.visemes]}

    @app.post("/api/pronunciation/attempt")
    async def pronunciation_attempt(body: AttemptIn, request: Request) -> dict:
        """Evaluate the target word in a recording of the practice sentence and adjust its level if the verdict is clear
        ("unclear" leaves it unchanged and does not count as an attempt)."""
        require_origin(request)
        services: Services = app.state.services
        word = _pron_word_or_404(body.word_id)
        if services.pronouncer is None:
            raise HTTPException(status_code=503,
                                detail=t("main.pronunciation_unavailable"))
        try:
            catalog = load_catalog()
        except ValueError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        try:
            audio = base64.b64decode(body.audio_b64, validate=True)
        except (binascii.Error, ValueError):
            raise HTTPException(status_code=400, detail=t("main.audio_corrupted")) from None
        try:
            samples = await asyncio.to_thread(decode_to_samples, audio)
        except AudioError as exc:
            raise HTTPException(status_code=400, detail=t("main.audio_unreadable", error=exc)) from exc
        if len(samples) > MAX_ATTEMPT_S * SAMPLE_RATE:
            raise HTTPException(status_code=400, detail=t("main.attempt_too_long", max_s=f"{MAX_ATTEMPT_S:.0f}"))
        if is_silent_or_short(samples):
            raise HTTPException(status_code=400, detail=t("main.no_speech"))
        # With its original spelling (PHP, NestJS): Whisper recognizes it better and espeak reads it as spoken, not as "php".
        vocabulary = list(dict.fromkeys([word.display, *proper_terms(body.sentence)]))
        try:
            transcript = await asyncio.to_thread(partial(services.stt.transcribe, samples, vocabulary=vocabulary))
        except Exception as exc:
            raise model_failure(ANALYSIS_FAILED, exc) from exc
        if not transcript.text.strip():
            raise HTTPException(status_code=400, detail=t("main.no_speech"))
        pronouncer = services.pronouncer

        def measure():  # phonemes and alignment in a worker thread: do not block the event loop
            phones = pronouncer.phonemes(samples)
            return pronouncer.evaluate(word.display, transcript.words, phones, catalog, sentence=body.sentence)

        try:
            result = await asyncio.to_thread(measure)
        except Exception as exc:
            raise model_failure(ANALYSIS_FAILED, exc) from exc
        verdict, issues = result.verdict, list(result.issues)
        if verdict == "fail":
            # Sounds the user marked as false alarms on this word do not count: if only those failed, it is a pass.
            allowed = set(services.store.allowed_categories(word.word, [issue.category for issue in issues]))
            issues = [issue for issue in issues if issue.category in allowed]
            verdict = "fail" if issues else "ok"
        level = word.level
        if verdict in ("ok", "fail"):
            failed = list(dict.fromkeys(issue.category for issue in issues))
            level = services.store.record_pron_attempt(
                word.id, verdict == "ok", "practice", result.produced_ipa, failed).level
        clip = None
        if result.start is not None and result.end is not None:
            wav = samples_to_wav(clip_samples(samples, result.start, result.end), SAMPLE_RATE)
            clip = base64.b64encode(wav).decode("ascii")
        issue_items = [{"category": issue.category, "name": catalog.categories[issue.category].name,
                        "explanation": catalog.categories[issue.category].explanation,
                        "expected": issue.expected, "produced": issue.produced} for issue in issues]
        return {"verdict": verdict, "produced_ipa": result.produced_ipa, "expected_ipa": result.expected_ipa,
                "issues": issue_items, "level": level, "delta": level - word.level, "clip_b64": clip,
                "mime": "audio/wav", "companion_line": companion_line(services, verdict, body.context == "professional")}

    @app.get("/api/tts")
    async def tts(text: Annotated[str, Query(max_length=TTS_TEXT_MAX)] = "",
                  voice: Annotated[str | None, Query(max_length=100)] = None, speed: float | None = None,
                  pitch: float | None = None, timbre: float | None = None, expressiveness: float | None = None,
                  pauses: float | None = None) -> Response:
        """Speak a short text in the companion's voice (no origin check needed). With `voice`, `speed`, or any knob
        (voice preview sample), only candidates from the active character's character.yaml and their ranges; omitted
        knobs use the current values."""
        if not text.strip():
            raise HTTPException(status_code=422, detail=t("main.missing_text"))
        services = app.state.services
        synthesizer = services.tts
        given = {"pitch": pitch, "timbre": timbre, "expressiveness": expressiveness, "pauses": pauses}
        async with services.companion_lock:
            if voice is not None or speed is not None or any(value is not None for value in given.values()):
                options = companion_voices(services)
                effective_voice = voice or synthesizer.voice
                effective_speed = synthesizer.speed if speed is None else speed
                if not options.allows(effective_voice, effective_speed):
                    raise HTTPException(status_code=422, detail=t("companion.voice_not_allowed"))
                if any(value is not None for value in given.values()):
                    effective_style = options.style(requested_knobs(synthesizer.style.knobs(), given, options))
                else:
                    effective_style = synthesizer.style
            else:
                effective_voice = synthesizer.voice
                effective_speed = synthesizer.speed
                effective_style = synthesizer.style
        try:
            wav = await asyncio.to_thread(
                synthesizer.synthesize, text, effective_voice, effective_speed, effective_style
            )
        except Exception as exc:  # e.g., a voice Kokoro cannot download: 503 with reason, just like when saving it
            raise model_failure(AUDIO_FAILED, exc) from exc
        return Response(wav, media_type="audio/wav")

    @app.websocket("/ws/session")
    async def ws_session(websocket: WebSocket) -> None:
        if not _same_origin(websocket.headers):
            log.warning("WebSocket rejected: origin %s does not match server", websocket.headers.get("origin"))
            await websocket.close(code=1008)
            return
        await websocket.accept()
        services: Services = app.state.services
        send_lock = asyncio.Lock()  # feedback arrives from another task: sends must not overlap

        async def emit(event: dict) -> None:
            async with send_lock:
                try:
                    await websocket.send_json(event)
                except (WebSocketDisconnect, RuntimeError):
                    log.debug("Could not send %s: browser disconnected", event.get("type"))

        session: PracticeSession | None = None
        try:
            while True:
                frame = await websocket.receive()
                if frame["type"] == "websocket.disconnect":
                    raise WebSocketDisconnect(frame.get("code", 1000))
                raw = frame.get("text")
                kind = None
                try:
                    try:
                        message = json.loads(raw)
                    except (TypeError, ValueError):
                        message = None
                    if not isinstance(message, dict):
                        await emit({"type": "error", "message": t("main.ws_invalid_message")})
                        continue
                    kind = message.get("type")
                    if kind == "start":
                        if session is not None:
                            await close_session(services, session)
                            session = None
                        try:
                            config = await _config_from_start(services, message, emit)  # lesson takes a while: prepares its card
                        except ValueError as exc:
                            await emit({"type": "error", "message": str(exc)})
                            continue
                        try:
                            session = await PracticeSession.start(config, services.brain, services.stt, services.tts,
                                                                  services.store, emit, pronouncer=services.pronouncer)
                        except BrainError as exc:
                            await emit({"type": "error", "message": t("main.ws_session_start_failed", error=exc)})
                    elif kind == "turn":
                        if session is None:
                            await emit({"type": "error", "message": t("main.ws_start_session_first")})
                            continue
                        try:
                            audio = base64.b64decode(str(message.get("audio_b64") or ""), validate=True)
                        except (binascii.Error, ValueError):
                            await emit({"type": "error", "message": t("main.audio_corrupted")})
                            continue
                        await session.handle_turn(audio, retry=bool(message.get("retry")))
                    elif kind == "correct":  # corrects the transcription of their last turn
                        if session is None:
                            await emit({"type": "error", "message": t("main.ws_start_session_first")})
                            continue
                        turn_id, text = message.get("turn_id"), message.get("text")
                        if not isinstance(turn_id, int) or isinstance(turn_id, bool) or not isinstance(text, str):
                            await emit({"type": "error", "message": t("main.ws_invalid_message")})
                            continue
                        await session.correct_turn(turn_id, text)
                    elif kind == "section":  # class: move to another section (or to the activity); no reply
                        if session is None:
                            await emit({"type": "error", "message": t("main.ws_start_session_first")})
                            continue
                        index = message.get("index")
                        if not isinstance(index, int) or isinstance(index, bool):
                            await emit({"type": "error", "message": t("main.ws_invalid_message")})
                            continue
                        await session.set_section(index)
                    elif kind == "ask":  # class: a written question, which goes only to the companion
                        if session is None:
                            await emit({"type": "error", "message": t("main.ws_start_session_first")})
                            continue
                        text = message.get("text")
                        if not isinstance(text, str):
                            await emit({"type": "error", "message": t("main.ws_invalid_message")})
                            continue
                        await session.ask_typed(text)
                    elif kind == "help_opened":  # opened "view points" in a story round; no reply
                        if session is not None:
                            session.mark_help_opened()
                    elif kind == "end":
                        if session is not None:
                            try:
                                await session.finish()  # report or lesson result arrives before `ended`
                            except Exception as exc:
                                log.exception("Failed generating report on finish")
                                await emit({"type": "error", "message": t("main.ws_report_failed", error=exc)})
                            finally:
                                await close_session(services, session)
                                session = None
                        await emit({"type": "ended"})
                    else:
                        await emit({"type": "error", "message": t("main.ws_unknown_message", kind=kind)})
                except WebSocketDisconnect:
                    raise
                except Exception as exc:
                    log.exception("Error processing WebSocket message %s", kind)
                    await emit({"type": "error", "message": t("main.ws_internal_error", error=exc)})
        except WebSocketDisconnect:
            pass
        finally:
            if session is not None:
                await close_session(services, session)  # a disconnect closes without a report

    return app


app = create_app()
