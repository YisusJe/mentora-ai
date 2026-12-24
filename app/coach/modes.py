"""Session modes: build the SessionConfig for each mode (rendered prompts, vocabulary, question limit, and how it
ends). Lesson mode also prepares its card with the Coach, and story round prepares the visible cues."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

import yaml

from app.brain.base import Brain, BrainError
from app.classes.content import ClassContent
from app.classes.courses import format_knowledge
from app.classes.teaching import class_event, prompt_activity, prompt_sections
from app.coach import avatar, technologies
from app.coach.bond import days_away_of, load_bond, standing_of
from app.coach.character import (
    DEFAULT_CHARACTER_ID, CharacterPack, find_character, load_character_meta,
)
from app.coach.lessons import (
    FIX_LESSON_MESSAGE, LESSON_CARD_REQUEST, LESSON_CARD_TIMEOUT_S, LessonCard, LessonParseError, find_lesson,
    parse_lesson_card,
)
from app.coach.memories import MEMORIES_IN_PROMPT, format_memories_for_prompt
from app.coach.practice import (
    WEAK_SOUNDS_LIMIT, SessionConfig, format_recurrent_errors, format_weak_sounds, proper_terms,
)
from app.coach.prompts import render
from app.coach.sentences import (
    FIX_SENTENCES_MESSAGE, SENTENCES_PER_REQUEST, SENTENCES_REQUEST, SENTENCES_TIMEOUT_S, SentencesParseError,
    parse_sentences,
)
from app.coach.stories import (
    BUILT_WITH, NO_PROJECT_TEXT, NONE_TEXT, STORY_CATEGORIES, StoryDraft, all_private_names, follow_ups_for,
    format_bank_for_coach, format_bank_for_interviewer, help_tier, mentions_private, story_category_label, story_title,
)
from app.coach.vocabulary import (
    FIX_VOCABULARY_MESSAGE, VOCABULARY_REQUEST, VOCABULARY_TIMEOUT_S, VocabularyParseError, parse_vocabulary,
)
from app.config import Settings
from app.i18n import DEFAULT_LOCALE, current_locale, language_name, localized_text, native_coach_notes, t
from app.prepare_api import OPENABLE_STATUSES
from app.store.db import Profile, Project, Store

CATALOG_PATH = Path(__file__).parent / "interview.yaml"
DEFAULT_TOPIC = "anything they'd like to talk about (suggest a light everyday topic)"
DEFAULT_ROLE = "software developer"
NOT_PROVIDED = "(not provided)"
MIN_QUESTIONS = 3
MAX_QUESTIONS = 8
DEFAULT_QUESTIONS = 5
PROFILE_VOCABULARY_LIMIT = 12
CLASS_MODE = "class"
CLASS_NOT_FOUND = t("modes.class_not_found", locale=DEFAULT_LOCALE)
CLASS_NOT_READY = t("modes.class_not_ready", locale=DEFAULT_LOCALE)
CLASS_CONTENT_BROKEN = t("modes.class_content_broken", locale=DEFAULT_LOCALE)
CLASS_TECHNOLOGY_GONE = t("modes.class_technology_gone", locale=DEFAULT_LOCALE)
DEFAULT_COMPANION_NAME = "Companion"
NO_MOVES = "(none: never use [move:...] tags)"
NO_MOOD = "(not available today: be your usual self, friendly and relaxed)"
NO_STAGE = "(not available: treat them as a friendly acquaintance)"
NO_BOND_NOTE = t("companion.no_bond_note", locale=DEFAULT_LOCALE)


@dataclass(frozen=True)
class Persona:
    id: str
    label: str
    description: str
    name: str | None = None


@dataclass(frozen=True)
class _PackContext:
    companion_name: str
    whisper_names: tuple[str, ...]
    conversation_rules: str
    meta_error: str | None = None


def _is_link(path: Path) -> bool:
    """Return True if path is a symlink, Windows junction, or cannot be inspected safely."""
    try:
        return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())
    except (OSError, ValueError):
        return True


def _resolve_pack(settings: Settings, pack: CharacterPack | None) -> CharacterPack:
    if pack is not None:
        return pack
    found = find_character(DEFAULT_CHARACTER_ID, settings.characters_dir, settings.local_characters_dir)
    if found is not None:
        return found
    return CharacterPack(DEFAULT_CHARACTER_ID, settings.characters_dir / DEFAULT_CHARACTER_ID, "builtin")


def _active_pack_context(pack: CharacterPack) -> _PackContext:
    """Read character metadata safely via `pack.safe_path('character.yaml')`, degrading gracefully if broken."""
    char_yaml = pack.safe_path("character.yaml")
    if char_yaml is None or not char_yaml.is_file():
        return _PackContext(
            pack.id,
            (DEFAULT_COMPANION_NAME,),
            "",
            f"character.yaml: missing or unsafe for character '{pack.id}'.",
        )
    try:
        meta = load_character_meta(char_yaml)
    except ValueError as exc:
        return _PackContext(pack.id, (DEFAULT_COMPANION_NAME,), "", str(exc))
    names = meta.whisper_names or (meta.short_name,)
    return _PackContext(meta.name, names, meta.conversation_rules, None)


@dataclass(frozen=True)
class InterviewType:
    id: str
    label: str
    description: str
    uses_stories: bool = False  # interview asks about approved stories from the bank


@dataclass(frozen=True)
class InterviewCatalog:
    personas: dict[str, Persona]
    types: dict[str, InterviewType]


def _section(data: dict, key: str, path: Path) -> dict:
    section = data.get(key)
    if not isinstance(section, dict) or not section:
        raise ValueError(f"Catalog {path.name} must have a non-empty '{key}' section.")
    return section


def _texts(
    entry: object,
    fields: tuple[str, ...],
    where: str,
    *,
    localized_fields: tuple[str, ...] = (),
    locale: str | None = None,
) -> dict[str, str]:
    if not isinstance(entry, dict):
        raise ValueError(f"Catalog entry {where} must contain fields: {', '.join(fields)}.")
    values: dict[str, str] = {}
    for name in fields:
        if name in localized_fields:
            values[name] = localized_text(entry.get(name), locale=locale, field=name, where=f"Catalog {where}")
        else:
            value = entry.get(name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"Catalog entry {where} is missing '{name}' text.")
            values[name] = value.strip()
    return values


def _uses_stories(entry: object, where: str) -> bool:
    value = entry.get("uses_stories", False) if isinstance(entry, dict) else False
    if not isinstance(value, bool):
        raise ValueError(f"Catalog entry {where}: 'uses_stories' must be true or false.")
    return value


def load_interview_catalog(path: Path = CATALOG_PATH, *, locale: str | None = None) -> InterviewCatalog:
    """Read the catalog on every call so the user can edit it without restarting. Raises ValueError if malformed."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError(f"Could not read interview catalog ({path}): {exc}") from exc
    except yaml.YAMLError as exc:
        raise ValueError(f"Catalog {path.name} is not valid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Catalog {path.name} must contain 'personas' and 'types' sections.")
    personas: dict[str, Persona] = {}
    for key, entry in _section(data, "personas", path).items():
        fields = _texts(
            entry, ("label", "description"), f"personas.{key}",
            localized_fields=("label",), locale=locale,
        )
        raw_name = entry.get("name")
        if raw_name is None:
            name = None
        elif isinstance(raw_name, str) and raw_name.strip():
            name = raw_name.strip()
        else:
            raise ValueError(f"Catalog entry personas.{key}: 'name' must be a non-empty string if provided.")
        personas[str(key)] = Persona(id=str(key), name=name, **fields)
    types = {
        str(key): InterviewType(
            id=str(key),
            uses_stories=_uses_stories(entry, f"types.{key}"),
            **_texts(entry, ("label", "description"), f"types.{key}",
                     localized_fields=("label",), locale=locale),
        )
        for key, entry in _section(data, "types", path).items()
    }
    return InterviewCatalog(personas, types)


def profile_vocabulary(profile: Profile, limit: int = PROFILE_VOCABULARY_LIMIT) -> list[str]:
    """Terms Whisper often misses (companies, technologies, acronyms). If the student saved keywords, returns them in
    full; otherwise infers them from the profile using the partner-line rule, up to `limit`."""
    if profile.vocabulary:
        return list(profile.vocabulary)
    # Experience first: that is what the candidate talks about, and a long job description would fill all slots.
    text = f"{profile.experience}. {profile.target_role}. {profile.job_description}"
    terms = (t for t in proper_terms(text) if any(c.isalpha() for c in t))  # skip "2" or "2024": not helpful to Whisper
    return list(dict.fromkeys(terms))[:limit]


def _or_not_provided(text: str) -> str:
    return text.strip() or NOT_PROVIDED


def interviewer_names(persona_name: str, whisper_names: tuple[str, ...] = ()) -> tuple[str, ...]:
    """Names for Whisper: the character's whisper names and the words of the interviewer's name."""
    names = tuple(dict.fromkeys([*whisper_names, *persona_name.split()]))
    return names or (DEFAULT_COMPANION_NAME,)


def avatar_lists(
    settings: Settings, mode: str, *, pack: CharacterPack | None = None
) -> tuple[tuple[str, ...], tuple[str, ...], str | None]:
    """Faces and gestures the Interlocutor can request in this mode (gestures only if their clip exists safely) and
    the avatar.yaml error if broken or unsafe. Missing avatar.yaml is optional (neutral face, no error)."""
    active_pack = _resolve_pack(settings, pack)
    if _is_link(active_pack.root):
        return (), (), "avatar.yaml: unsafe character directory."
    avatar_path = active_pack.safe_path("avatar.yaml")
    if avatar_path is None:
        if _is_link(active_pack.avatar_yaml):
            return (), (), "avatar.yaml: cannot read symlink or junction."
        return (avatar.NEUTRAL_FACE,), (), None
    if not avatar_path.is_file():
        return (), (), "avatar.yaml: must be a regular file."
    try:
        config = avatar.load_avatar_config(avatar_path)
    except ValueError as exc:
        return (), (), str(exc)
    moves = tuple(move for move, name in config.moves.items() if active_pack.safe_animation_path(name) is not None)
    return config.faces_for(mode), moves, None


def _tag_values(faces: tuple[str, ...], moves: tuple[str, ...]) -> dict[str, str]:
    """$faces and $moves for the Interlocutor prompts."""
    return {"faces": ", ".join(faces) or avatar.NEUTRAL_FACE, "moves": ", ".join(moves) or NO_MOVES}


def _coach_prompt(settings: Settings, store: Store, mode_instructions: str, *, locale: str | None = None) -> str:
    # Cross-session memory (most recurrent errors and weakest sounds) and profile keywords, so the Coach does not
    # flag what Whisper misheard as the student's mistake.
    candidate_terms = ", ".join(profile_vocabulary(store.get_profile())) or "(none)"
    return render("coach", level=settings.level, language=language_name(locale),
                  native_notes=native_coach_notes(locale),
                  recurrent_errors=format_recurrent_errors(store.top_errors(5)),
                  candidate_terms=candidate_terms,
                  weak_sounds=format_weak_sounds(store.weak_sounds(WEAK_SOUNDS_LIMIT), locale=locale),
                  mode_instructions=mode_instructions.strip())


def companion_values(
    store: Store, pack: CharacterPack, today: date | None = None
) -> tuple[dict[str, str], str, str | None]:
    """Mood, stage, and memories for the conversation prompt, the tier's face, and any character.yaml bond error."""
    memories = format_memories_for_prompt(store.list_companion_memories(pack.id, MEMORIES_IN_PROMPT))
    char_yaml = pack.safe_path("character.yaml")
    if char_yaml is None or not char_yaml.is_file():
        away = days_away_of(store.studied_days(), today or date.today())
        values = {"mood": NO_MOOD, "stage": NO_STAGE, "days_away": str(away), "memories": memories}
        err = f"character.yaml: missing or unsafe for character '{pack.id}'."
        return values, avatar.NEUTRAL_FACE, f"{err} {t('companion.no_bond_note')}"
    try:
        standing = standing_of(store, load_bond(char_yaml), today)
    except ValueError as exc:
        away = days_away_of(store.studied_days(), today or date.today())
        values = {"mood": NO_MOOD, "stage": NO_STAGE, "days_away": str(away), "memories": memories}
        return values, avatar.NEUTRAL_FACE, f"{exc} {t('companion.no_bond_note')}"
    values = {"mood": standing.mood.prompt, "stage": standing.stage.prompt,
              "days_away": str(standing.days_away), "memories": memories}
    return values, standing.mood.face, None


def conversation_config(
    settings: Settings, store: Store, topic: str, *, pack: CharacterPack | None = None
) -> SessionConfig:
    locale = current_locale()
    active_pack = _resolve_pack(settings, pack)
    try:
        persona_text = active_pack.read_persona()
    except ValueError as exc:
        raise ValueError(t("companion.character_broken", reason=str(exc))) from exc
    ctx = _active_pack_context(active_pack)
    faces, moves, avatar_error = avatar_lists(settings, "conversation", pack=active_pack)
    prompt_values, base_face, companion_error = companion_values(store, active_pack)
    interlocutor_prompt = render(
        "interlocutor_conversation",
        persona=persona_text,
        character_rules=ctx.conversation_rules,
        level=settings.level,
        topic=topic or DEFAULT_TOPIC,
        candidate_name=store.get_profile().name.strip() or NOT_PROVIDED,
        **_tag_values(faces, moves),
        **prompt_values,
    )
    mode_instructions = render("coach_mode_conversation", language=language_name(locale))
    return SessionConfig(
        mode="conversation", topic=topic, level=settings.level,
        interlocutor_model=settings.interlocutor_model, interlocutor_effort=settings.interlocutor_effort,
        coach_model=settings.coach_model, coach_effort=settings.coach_effort,
        interlocutor_prompt=interlocutor_prompt,
        coach_prompt=_coach_prompt(settings, store, mode_instructions, locale=locale),
        vocabulary_seed=ctx.whisper_names, max_answers=None, faces=faces, moves=moves, avatar_error=avatar_error,
        base_face=base_face, companion_error=companion_error, locale=locale,
        character_id=active_pack.id, companion_name=ctx.companion_name,
    )


def interview_config(
    settings: Settings, store: Store, persona_id: str, type_id: str, questions: int, *, pack: CharacterPack | None = None
) -> SessionConfig:
    catalog = load_interview_catalog()
    persona = catalog.personas.get(persona_id)
    if persona is None:
        raise ValueError(t("modes.unknown_persona", persona_id=persona_id))
    kind = catalog.types.get(type_id)
    if kind is None:
        raise ValueError(t("modes.unknown_interview_type", type_id=type_id))
    try:
        count = max(MIN_QUESTIONS, min(MAX_QUESTIONS, int(questions)))
    except (TypeError, ValueError, OverflowError):
        raise ValueError(t("modes.invalid_question_count", questions=questions)) from None
    active_pack = _resolve_pack(settings, pack)
    ctx = _active_pack_context(active_pack)
    persona_name = persona.name or ctx.companion_name
    profile = store.get_profile()
    role = profile.target_role.strip() or DEFAULT_ROLE
    # With the bank (only in types that use stories and when any are approved), the interviewer gets a summary
    # without private names and the Coach gets those names too, to warn about them.
    stories = [s for s in store.approved_stories() if s.draft is not None] if kind.uses_stories else []
    interviewer_bank = coach_bank = ""
    if stories:
        projects = store.list_projects()
        story_text, fact_text = format_bank_for_interviewer(stories, projects)
        interviewer_bank = render("interviewer_story_bank", stories=story_text, facts=fact_text).strip()
        story_text, project_text = format_bank_for_coach(stories, projects)
        coach_bank = render("coach_story_bank", stories=story_text, projects=project_text).strip()
    faces, moves, avatar_error = avatar_lists(settings, "interview", pack=active_pack)
    # Template.substitute does not re-parse values: a "$120k" in the profile reaches the prompt literally.
    interlocutor_prompt = render(
        "interviewer",
        persona_name=persona_name, persona_description=persona.description,
        interview_type_description=kind.description, questions=str(count), target_role=role,
        job_description=_or_not_provided(profile.job_description), experience=_or_not_provided(profile.experience),
        level=settings.level, candidate_name=profile.name.strip() or NOT_PROVIDED,
        story_bank=interviewer_bank, **_tag_values(faces, moves),
    )
    # Names first: Whisper confused short names; deduplicated while preserving order.
    seed = tuple(dict.fromkeys([
        *interviewer_names(persona_name, ctx.whisper_names),
        *([profile.name.strip()] if profile.name.strip() else []),
        *profile_vocabulary(profile),
    ]))
    locale = current_locale()
    mode_instructions = render("coach_mode_interview", interview_type_description=kind.description, target_role=role,
                               story_bank=coach_bank, language=language_name(locale))
    return SessionConfig(
        mode="interview", topic=role, level=settings.level,
        interlocutor_model=settings.interlocutor_model, interlocutor_effort=settings.interlocutor_effort,
        coach_model=settings.coach_model, coach_effort=settings.coach_effort,
        interlocutor_prompt=interlocutor_prompt,
        coach_prompt=_coach_prompt(settings, store, mode_instructions, locale=locale),
        vocabulary_seed=seed, max_answers=count, finish_kind="interview_report",
        story_titles=tuple(story_title(s) for s in stories), faces=faces, moves=moves, avatar_error=avatar_error,
        locale=locale, character_id=active_pack.id, companion_name=ctx.companion_name,
    )


async def _request_lesson_card(settings: Settings, brain: Brain, system_prompt: str) -> LessonCard:
    """Requests the lesson card in a separate Claude session using the Coach model, always closing it (no orphan processes)."""
    try:
        session = await brain.open_session(system_prompt, settings.coach_model, settings.coach_effort)
    except BrainError as exc:
        raise ValueError(t("modes.lesson_prepare_failed", error=exc)) from exc
    try:
        raw = await session.send(LESSON_CARD_REQUEST, timeout_s=LESSON_CARD_TIMEOUT_S)
        try:
            return parse_lesson_card(raw)
        except LessonParseError:
            raw = await session.send(FIX_LESSON_MESSAGE, timeout_s=LESSON_CARD_TIMEOUT_S)
            try:
                return parse_lesson_card(raw)
            except LessonParseError as exc:
                raise ValueError(t("modes.lesson_invalid_twice")) from exc
    except BrainError as exc:
        raise ValueError(t("modes.lesson_prepare_failed", error=exc)) from exc
    finally:
        await session.close()


async def suggest_vocabulary(settings: Settings, brain: Brain, target_role: str, job_description: str,
                             experience: str) -> tuple[str, ...]:
    """Ask the AI engine for profile keywords in a separate session that always closes."""
    prompt = render("profile_vocabulary", target_role=_or_not_provided(target_role),
                    job_description=_or_not_provided(job_description), experience=_or_not_provided(experience))
    try:
        session = await brain.open_session(prompt, settings.interlocutor_model, settings.interlocutor_effort)
    except BrainError as exc:
        raise ValueError(t("modes.vocabulary_failed", error=exc)) from exc
    try:
        raw = await session.send(VOCABULARY_REQUEST, timeout_s=VOCABULARY_TIMEOUT_S)
        try:
            return parse_vocabulary(raw)
        except VocabularyParseError:
            raw = await session.send(FIX_VOCABULARY_MESSAGE, timeout_s=VOCABULARY_TIMEOUT_S)
            try:
                return parse_vocabulary(raw)
            except VocabularyParseError as exc:
                raise ValueError(t("modes.vocabulary_invalid_twice")) from exc
    except BrainError as exc:
        raise ValueError(t("modes.vocabulary_failed", error=exc)) from exc
    finally:
        await session.close()


async def suggest_sentences(settings: Settings, brain: Brain, store: Store, word: str, topic: str) -> tuple[str, ...]:
    """Ask the AI engine for sentences to practice `word`, tailored to the student's work and session topic."""
    profile = store.get_profile()
    prompt = render(
        "practice_sentence", word=word, topic=_or_not_provided(topic),
        target_role=profile.target_role.strip() or DEFAULT_ROLE, experience=_or_not_provided(profile.experience),
        vocabulary=", ".join(profile_vocabulary(profile)) or NOT_PROVIDED, count=str(SENTENCES_PER_REQUEST),
    )
    try:
        session = await brain.open_session(prompt, settings.interlocutor_model, settings.interlocutor_effort)
    except BrainError as exc:
        raise ValueError(t("modes.sentences_failed", error=exc)) from exc
    try:
        raw = await session.send(SENTENCES_REQUEST, timeout_s=SENTENCES_TIMEOUT_S)
        try:
            sentences = parse_sentences(raw, word)
        except SentencesParseError:
            raw = await session.send(FIX_SENTENCES_MESSAGE, timeout_s=SENTENCES_TIMEOUT_S)
            try:
                sentences = parse_sentences(raw, word)
            except SentencesParseError as exc:
                raise ValueError(t("modes.sentences_invalid_twice")) from exc
    except BrainError as exc:
        raise ValueError(t("modes.sentences_failed", error=exc)) from exc
    finally:
        await session.close()
    if not sentences:  # none contained the word as-is or all were too long
        raise ValueError(t("modes.sentences_no_valid", word=word))
    return sentences


async def prepare_lesson(
    settings: Settings, store: Store, brain: Brain, lesson_id: str, *, pack: CharacterPack | None = None
) -> tuple[SessionConfig, LessonCard]:
    """Generates the lesson card and builds the practice session with its questions. Raises ValueError in the active locale on failure."""
    locale = current_locale()
    lang = language_name(locale)
    lesson = find_lesson(lesson_id, locale=locale)
    active_pack = _resolve_pack(settings, pack)
    ctx = _active_pack_context(active_pack)
    profile = store.get_profile()
    card_prompt = render(
        "lesson_card", level=settings.level, language=lang, native_notes=native_coach_notes(locale),
        lesson_title=lesson.title, objective=lesson.objective,
        technique=lesson.technique, practice=lesson.practice, target_role=profile.target_role.strip() or DEFAULT_ROLE,
        experience=_or_not_provided(profile.experience), recurrent_errors=format_recurrent_errors(store.top_errors(5)),
    )
    card = await _request_lesson_card(settings, brain, card_prompt)
    name = profile.name.strip()
    questions = "\n".join(f"{number}. {question}" for number, question in enumerate(card.practice_questions, start=1))
    faces, moves, avatar_error = avatar_lists(settings, "lesson", pack=active_pack)
    interlocutor_prompt = render(
        "lesson_interviewer", companion_name=ctx.companion_name,
        lesson_title=lesson.title, technique=lesson.technique, practice_questions=questions,
        level=settings.level, candidate_name=name or NOT_PROVIDED, **_tag_values(faces, moves),
    )
    mode_instructions = render("coach_mode_lesson", lesson_title=lesson.title, technique=lesson.technique,
                               language=lang)
    config = SessionConfig(
        # Topic is in English (the id with spaces): it enters Whisper's prompt and a non-English title would confuse it.
        mode="lesson", topic=lesson.id.replace("_", " "), level=settings.level,
        interlocutor_model=settings.interlocutor_model, interlocutor_effort=settings.interlocutor_effort,
        coach_model=settings.coach_model, coach_effort=settings.coach_effort,
        interlocutor_prompt=interlocutor_prompt,
        coach_prompt=_coach_prompt(settings, store, mode_instructions, locale=locale),
        vocabulary_seed=tuple(dict.fromkeys([*ctx.whisper_names, *([name] if name else []), *profile_vocabulary(profile)])),
        max_answers=len(card.practice_questions),
        finish_kind="lesson_result", lesson_id=lesson.id, lesson_card=card.model_dump(),
        faces=faces, moves=moves, avatar_error=avatar_error, locale=locale,
        character_id=active_pack.id, companion_name=ctx.companion_name,
    )
    return config, card


def _story_project_values(project: Project | None) -> dict[str, str]:
    """What the Coach knows about the story's project, to warn about private names and AI overclaims:
    approved facts only (never proposed ones)."""
    if project is None:
        return {"facts": f"    {NO_PROJECT_TEXT}", "built_with": NO_PROJECT_TEXT, "contribution": NO_PROJECT_TEXT,
                "private_names": NONE_TEXT}
    built = BUILT_WITH.get(project.built_with)
    facts = "\n".join(f"    - {fact.text}" for fact in project.facts if fact.status == "approved")
    return {"facts": facts or f"    {NONE_TEXT}", "built_with": built.prompt if built else project.built_with,
            "contribution": project.contribution.strip() or NONE_TEXT,
            "private_names": ", ".join(project.private_names) or NONE_TEXT}


def story_config(
    settings: Settings, store: Store, story_id: int, *, pack: CharacterPack | None = None
) -> tuple[SessionConfig, dict]:
    """Practice round for an approved story: a short interview with its least-used question (counted here), the telling,
    and 1 or 2 follow-ups depending on level, with the interviewer selected by round count. Returns the config and the
    `story` event (the visible help). Raises ValueError in the active locale if missing or not approved."""
    story = store.get_story(story_id)
    if story is None:
        raise ValueError(t("modes.story_unknown"))
    if story.status != "approved" or story.draft is None:
        raise ValueError(t("modes.story_not_approved"))
    draft = StoryDraft.model_validate(story.draft)
    project = store.get_project(story.project_id) if story.project_id is not None else None
    # Private names may have been added after approval, or the story moved to another project or unlinked:
    # neither a question nor a summary mentioning any project's private name reaches the interviewer, who would speak
    # it aloud. The Coach receives only the story's project names (_story_project_values).
    private = all_private_names(store.list_projects())
    question = store.least_used_question(story.id, allowed=lambda q: not mentions_private(q, private))
    if question is None:
        if draft.questions:
            raise ValueError(t("modes.story_questions_private"))
        # an approved draft always has questions (validate_draft); guard in case the DB was edited by hand
        raise ValueError(t("modes.story_no_questions"))
    active_pack = _resolve_pack(settings, pack)
    ctx = _active_pack_context(active_pack)
    personas = list(load_interview_catalog().personas.values())
    persona = personas[story.rounds % len(personas)]  # rotates through the catalog, in order
    persona_name = persona.name or ctx.companion_name
    summary = draft.summary if draft.summary.strip() and not mentions_private(draft.summary, private) else NOT_PROVIDED
    profile = store.get_profile()
    name = profile.name.strip()
    follow_ups = follow_ups_for(story.level)
    tier = help_tier(story.level)
    title = story.title or draft.title
    category = STORY_CATEGORIES.get(story.category)
    faces, moves, avatar_error = avatar_lists(settings, "story", pack=active_pack)
    interlocutor_prompt = render(
        "story_interviewer", persona_name=persona_name, persona_description=persona.description, question=question,
        story_summary=summary, follow_ups=str(follow_ups), level=settings.level, candidate_name=name or NOT_PROVIDED,
        **_tag_values(faces, moves),
    )
    locale = current_locale()
    mode_instructions = render(
        "coach_mode_story", story_title=title, question=question,
        key_points="\n".join(f"    - {point.text}" for point in draft.key_points),
        language=language_name(locale), **_story_project_values(project),
    )
    # Names first, as in the interview; then project, story terms, and profile terms.
    seed = tuple(dict.fromkeys([*interviewer_names(persona_name, ctx.whisper_names), *([name] if name else []),
                                *([project.name] if project else []),
                                *(term.term for term in draft.terms), *profile_vocabulary(profile)]))
    config = SessionConfig(
        mode="story", topic=category.english if category else story.category, level=settings.level,
        interlocutor_model=settings.interlocutor_model, interlocutor_effort=settings.interlocutor_effort,
        coach_model=settings.coach_model, coach_effort=settings.coach_effort,
        interlocutor_prompt=interlocutor_prompt,
        coach_prompt=_coach_prompt(settings, store, mode_instructions, locale=locale),
        vocabulary_seed=seed, max_answers=1 + follow_ups, finish_kind="story_result",
        story_id=story.id, story_help=tier, story_question=question,
        faces=faces, moves=moves, avatar_error=avatar_error, locale=locale,
        character_id=active_pack.id, companion_name=ctx.companion_name,
    )
    store.use_story_question(story.id, question)  # last: if anything above fails, the question is not counted
    event = {
        "type": "story", "story_id": story.id, "title": title,
        "category_label": story_category_label(story.category, locale=locale), "level": story.level, "help": tier,
        "total": config.max_answers,
        "key_points": [{"text": point.text, "cue": point.cue} for point in draft.key_points],
        "english": draft.english, "terms": [{"term": term.term, "meaning": term.meaning} for term in draft.terms],
    }
    return config, event


def class_config(
    settings: Settings, store: Store, class_id: int, *, pack: CharacterPack | None = None
) -> tuple[SessionConfig, dict]:
    """Technology class with the active companion as instructor (no built-in ending or answer limit). Returns the
    config and `class` event. Raises a localized ValueError if missing, not ready, its content is broken, or its
    technology is no longer in technologies.yaml (a broken technologies.yaml passes its own ValueError through)."""
    cls = store.get_class(class_id)
    if cls is None:
        raise ValueError(t("modes.class_not_found"))
    if cls.status not in OPENABLE_STATUSES:
        raise ValueError(t("modes.class_not_ready"))
    try:
        content = ClassContent.from_json(cls.content_json)
    except ValueError as exc:
        raise ValueError(t("modes.class_content_broken")) from exc
    course = store.get_course(cls.course_id)
    technology = technologies.load_technologies(technologies.TECHNOLOGIES_PATH).get(course.technology) if course else None
    if course is None or technology is None:
        raise ValueError(t("modes.class_technology_gone"))
    active_pack = _resolve_pack(settings, pack)
    ctx = _active_pack_context(active_pack)
    faces, moves, avatar_error = avatar_lists(settings, CLASS_MODE, pack=active_pack)
    passed = ", ".join(c.title for c in course.classes if c.status == "passed")
    interlocutor_prompt = render(
        "class_instructor", companion_name=ctx.companion_name,
        technology=technology.name, class_title=cls.title, knowledge=format_knowledge(course),
        passed=passed or "none", sections=prompt_sections(content), activity=prompt_activity(content.activity),
        level=settings.level, candidate_name=store.get_profile().name.strip() or NOT_PROVIDED,
        **_tag_values(faces, moves),
    )
    locale = current_locale()
    mode_instructions = render("coach_mode_class", technology=technology.name,
                               terms=", ".join(technology.vocabulary) or "none",
                               language=language_name(locale))
    event = class_event(cls, technology, content)
    config = SessionConfig(
        mode=CLASS_MODE, topic=cls.title, level=settings.level,
        interlocutor_model=settings.interlocutor_model, interlocutor_effort=settings.interlocutor_effort,
        coach_model=settings.coach_model, coach_effort=settings.coach_effort,
        interlocutor_prompt=interlocutor_prompt,
        coach_prompt=_coach_prompt(settings, store, mode_instructions, locale=locale),
        vocabulary_seed=tuple(dict.fromkeys([*ctx.whisper_names, *technology.vocabulary])),
        max_answers=None, finish_kind=None,
        faces=faces, moves=moves, avatar_error=avatar_error, class_id=cls.id,
        class_titles=tuple(s.title for s in content.sections), class_section=event["section"], locale=locale,
        character_id=active_pack.id, companion_name=ctx.companion_name,
    )
    return config, event
