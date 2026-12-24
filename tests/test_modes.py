import json
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta

import pytest

from app.brain.base import BrainUnavailable
from app.brain.fake import FakeBrain
from app.coach.vocabulary import FIX_VOCABULARY_MESSAGE, VOCABULARY_REQUEST, VOCABULARY_TIMEOUT_S
from app.coach.lessons import FIX_LESSON_MESSAGE, LESSON_CARD_REQUEST, LESSON_CARD_TIMEOUT_S, find_lesson
from app.coach.modes import (
    suggest_sentences, suggest_vocabulary,
    DEFAULT_ROLE, DEFAULT_TOPIC, NO_BOND_NOTE, NO_MOOD, NO_MOVES, NO_STAGE, NOT_PROVIDED, avatar_lists,
    conversation_config, interview_config, load_interview_catalog, prepare_lesson, profile_vocabulary, story_config,
)
from app.coach.avatar import load_avatar_config
from app.coach.bond import DEFAULT_CHARACTER_PATH, load_bond
from app.coach.character import CharacterPack

MAYA_NAMES = ("Maya", "Brooks")
from app.coach.prompts import render
from app.coach.sentences import FIX_SENTENCES_MESSAGE, SENTENCES_PER_REQUEST, SENTENCES_REQUEST, SENTENCES_TIMEOUT_S
from app.config import Settings
from app.store.db import Profile, Store
from tests.helpers import make_content, ready_class_in
from tests.helpers import VALID_LESSON_CARD, VALID_SENTENCES, VALID_STORY_DRAFT, ScriptedResponder, approved_story

SETTINGS = Settings(level="B2", interlocutor_model="haiku", coach_model="sonnet")
FULL_PROFILE = Profile(
    target_role="Backend developer",
    job_description="We build payment APIs at Acme with Kafka, AWS and PostgreSQL.",
    experience="Two years at Fintech Corp: I built a billing service in Go and cut latency by 40%.",
)


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "app.db", tmp_path / "audio")


def test_default_catalog_has_three_personas_and_six_types():
    catalog = load_interview_catalog()
    assert list(catalog.personas) == ["recruiter", "hiring_manager", "senior_engineer"]
    assert list(catalog.types) == [
        "tell_me_about_yourself", "behavioral", "project_deep_dive", "technical_concepts", "closing", "mixed",
    ]
    recruiter = catalog.personas["recruiter"]
    assert (recruiter.id, recruiter.name, recruiter.label) == ("recruiter", None, "Recruiter")
    assert {persona.name for persona in catalog.personas.values()} == {None}
    assert catalog.types["behavioral"].label == "Behavioral (STAR)"
    assert "Tell me about a time" in catalog.types["behavioral"].description


def test_catalog_marks_the_types_that_use_stories(tmp_path):
    types = load_interview_catalog().types
    assert {key for key, kind in types.items() if kind.uses_stories} == {"behavioral", "project_deep_dive", "mixed"}
    path = tmp_path / "interview.yaml"
    path.write_text('personas: {p: {name: "Ann", label: "A", description: "d"}}\n'
                    'types: {t: {label: "T", description: "d", uses_stories: "yes"}}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="uses_stories"):
        load_interview_catalog(path)


def _interviewer_prompt(store, kind, **extra):
    faces, moves, _error = avatar_lists(SETTINGS, "interview")
    catalog = load_interview_catalog()
    persona = catalog.personas["recruiter"]
    return render(
        "interviewer", persona_name=persona.name or "Maya Brooks", persona_description=persona.description,
        interview_type_description=catalog.types[kind].description, questions="4", target_role=DEFAULT_ROLE,
        job_description=NOT_PROVIDED, experience=NOT_PROVIDED, level="B2", candidate_name=NOT_PROVIDED,
        faces=", ".join(faces), moves=", ".join(moves) or NO_MOVES, **extra)


def test_interview_without_approved_stories_is_exactly_as_before(store):
    story = approved_story(store)
    store.set_story_draft(story.id, json.loads(VALID_STORY_DRAFT), "review")  # back to review: no longer counts
    config = interview_config(SETTINGS, store, "recruiter", "behavioral", 4)
    assert config.interlocutor_prompt == _interviewer_prompt(store, "behavioral", story_bank="")
    assert "STORY BANK" not in config.coach_prompt
    assert config.story_titles == ()


def test_behavioral_interview_gets_the_bank_without_private_names(store):
    story = approved_story(store, title="Sincronización sin conexión")
    store.add_fact(story.project_id, "Lo hice con Acme en un mes.", "approved", "manual")
    other = store.create_project("Otro", "Go", "by_hand", "todo", False, [])
    store.add_fact(other.id, "Hecho de un proyecto fuera del banco.", "approved", "manual")
    config = interview_config(SETTINGS, store, "recruiter", "behavioral", 4)
    prompt = config.interlocutor_prompt
    assert "Sincronización sin conexión" in prompt
    assert "I made the offline catalog sync service keep working when the network went down." in prompt
    assert "El catálogo se guarda en local." in prompt
    assert "Tiene 10.000 usuarios." not in prompt  # proposed
    assert "Acme" not in prompt and "fuera del banco" not in prompt
    assert "STORY BANK" in config.coach_prompt and "Acme" in config.coach_prompt
    assert config.story_titles == ("Sincronización sin conexión",)


def test_interviewer_bank_leaves_out_a_summary_that_names_a_private_name(store):
    approved_story(store, title="Sincronización sin conexión", summary="At Acme I kept the sync service running.")
    config = interview_config(SETTINGS, store, "recruiter", "mixed", 4)
    assert "Sincronización sin conexión" in config.interlocutor_prompt and "Acme" not in config.interlocutor_prompt
    assert "Acme" in config.coach_prompt


def test_interviewer_bank_checks_the_private_names_of_every_project(store):
    # A story without a project, or a fact from another project, may name a private name that must not be mentioned to just anyone.
    approved_story(store, title="Sincronización sin conexión", private_names=("Zeus",))
    approved_story(store, with_project=False, title="Migración", summary="I moved the Zeus billing to the cloud.")
    approved_story(store, with_project=False, title="El fallo de Zeus")
    other = store.create_project("Otro", "Go", "by_hand", "todo", True, [])
    store.add_fact(other.id, "Zeus lo usa a diario.", "approved", "manual")
    store.add_fact(other.id, "Tiene tests de carga.", "approved", "manual")
    config = interview_config(SETTINGS, store, "recruiter", "behavioral", 4)
    prompt = config.interlocutor_prompt
    assert "Zeus" not in prompt
    assert "Sincronización sin conexión" in prompt and "Migración" in prompt and "El fallo de" not in prompt
    assert "Tiene tests de carga." in prompt
    assert "Zeus" in config.coach_prompt  # the Coach does know them: it must warn about them


def test_tell_me_about_yourself_interview_does_not_get_the_bank(store):
    approved_story(store, title="Sincronización sin conexión")
    config = interview_config(SETTINGS, store, "recruiter", "tell_me_about_yourself", 4)
    assert "Sincronización sin conexión" not in config.interlocutor_prompt
    assert config.interlocutor_prompt == _interviewer_prompt(store, "tell_me_about_yourself", story_bank="")
    assert "STORY BANK" not in config.coach_prompt and config.story_titles == ()


def test_catalog_is_read_again_on_every_call(tmp_path):
    path = tmp_path / "interview.yaml"
    path.write_text('personas: {p: {name: "Ann", label: "A", description: "d"}}\ntypes: {t: {label: "T", description: "d"}}\n',
                    encoding="utf-8")
    assert load_interview_catalog(path).personas["p"].name == "Ann"
    path.write_text('personas: {p: {name: "Bob", label: "A", description: "d"}}\ntypes: {t: {label: "T", description: "d"}}\n',
                    encoding="utf-8")
    assert load_interview_catalog(path).personas["p"].name == "Bob"


@pytest.mark.parametrize("text", [
    "- una lista\n- no un mapa\n",
    'personas: {}\ntypes: {t: {label: "T", description: "d"}}\n',
    'personas: {p: {name: "Ann", label: "A"}}\ntypes: {t: {label: "T", description: "d"}}\n',
    'personas: {p: {name: "Ann", label: "A", description: "d"}}\ntypes: {t: "solo texto"}\n',
    "personas: {p: [sin cerrar\n",
])
def test_malformed_catalog_raises_an_english_error(tmp_path, text):
    path = tmp_path / "interview.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="Catalog"):
        load_interview_catalog(path)


def test_conversation_config_renders_topic_and_conversation_rule(store):
    config = conversation_config(SETTINGS, store, "remote work")
    assert (config.mode, config.topic, config.max_answers, config.vocabulary_seed) == (
        "conversation", "remote work", None, MAYA_NAMES)
    assert (config.interlocutor_model, config.coach_model) == ("haiku", "sonnet")
    assert "remote work" in config.interlocutor_prompt and "B2" in config.interlocutor_prompt
    assert "spoken English coach" in config.coach_prompt
    assert '- "content": 1-2 sentences in English' in config.coach_prompt
    assert "(no data yet)" in config.coach_prompt
    assert config.locale == "en"
    assert "$" not in config.interlocutor_prompt + config.coach_prompt


def test_conversation_config_has_companion_names_and_conversation_faces(tmp_path):
    settings = Settings(data_dir=tmp_path)
    store = Store(settings.db_path, settings.audio_dir)
    store.save_profile(Profile(name="Alex"))
    config = conversation_config(settings, store, "remote work")
    assert config.faces == load_avatar_config().conversation_faces and config.moves == ()
    assert config.avatar_error is None
    assert "Maya Brooks" in config.interlocutor_prompt and "Alex" in config.interlocutor_prompt
    assert ", ".join(config.faces) in config.interlocutor_prompt and NO_MOVES in config.interlocutor_prompt


def _make_pack(tmp_path, cid="tester", *, avatar_yaml=None, character_yaml=None, persona_md="You are Tester."):
    root = tmp_path / "characters" / cid
    root.mkdir(parents=True, exist_ok=True)
    if character_yaml is None:
        character_yaml = DEFAULT_CHARACTER_PATH.read_text(encoding="utf-8")
    (root / "character.yaml").write_text(character_yaml, encoding="utf-8")
    if persona_md is not None:
        (root / "persona.md").write_text(persona_md, encoding="utf-8")
    if avatar_yaml is not None:
        (root / "avatar.yaml").write_text(avatar_yaml, encoding="utf-8")
    return CharacterPack(id=cid, root=root, source="local")


def test_professional_modes_use_professional_faces_and_existing_moves(tmp_path):
    settings = Settings(data_dir=tmp_path)
    pack = _make_pack(
        tmp_path,
        avatar_yaml=(
            "faces:\n"
            "  neutral: {}\n"
            "  smile: {expressions: {happy: 0.4}}\n"
            "modes:\n"
            "  conversation: [neutral, smile]\n"
            "  professional: [neutral, smile]\n"
            "moves:\n"
            "  nod: nod.fbx\n"
            "  missing: missing.fbx\n"
            "idles: []\n"
        ),
    )
    anim = pack.root / "animations"
    anim.mkdir(parents=True)
    (anim / "nod.fbx").write_bytes(b"fbx")
    store = Store(settings.db_path, settings.audio_dir)
    config = interview_config(settings, store, "recruiter", "mixed", 3, pack=pack)
    assert (config.faces, config.moves) == (("neutral", "smile"), ("nod",))
    assert "[move:" in config.interlocutor_prompt and "nod" in config.interlocutor_prompt
    story = approved_story(store)
    config, _ = story_config(settings, store, story.id, pack=pack)
    assert (config.faces, config.moves) == (("neutral", "smile"), ("nod",))


async def test_lesson_uses_professional_faces(tmp_path):
    settings = Settings(data_dir=tmp_path)
    store = Store(settings.db_path, settings.audio_dir)
    config, _ = await prepare_lesson(settings, store, FakeBrain(ScriptedResponder()), "star")
    assert config.faces == load_avatar_config().professional_faces
    assert "Maya Brooks" in config.interlocutor_prompt


def test_broken_avatar_yaml_gives_a_neutral_session_with_an_error(tmp_path):
    pack = _make_pack(tmp_path, avatar_yaml="faces: [")
    store = Store(tmp_path / "app.db", tmp_path / "audio")
    config = conversation_config(Settings(data_dir=tmp_path), store, "x", pack=pack)
    assert (config.faces, config.moves) == ((), ())
    assert config.avatar_error.startswith("avatar.yaml:")
    assert "[face:" in config.interlocutor_prompt and "$" not in config.interlocutor_prompt


def D(n: int) -> date:
    return date.today() + timedelta(days=n)


def _practice_on(store, days):
    word = store.add_pron_word("very", "/v/", "/v/", [], None, None, None)
    for n in days:
        store.record_pron_attempt(word.id, True, "practice", "/v/", [], now=datetime.combine(D(n), datetime.min.time()).replace(hour=12))


def test_conversation_config_brings_mood_stage_and_memories(tmp_path):
    settings = Settings(data_dir=tmp_path)
    store = Store(settings.db_path, settings.audio_dir)
    _practice_on(store, range(-4, 1))  # 5 consecutive days -> affection 90 (enthusiastic)
    store.add_companion_memories("maya", None, ["Le encanta el café."])
    config = conversation_config(settings, store, "x")
    bond = load_bond(DEFAULT_CHARACTER_PATH)
    prompt = config.interlocutor_prompt
    assert next(m for m in bond.moods if m.id == "enthusiastic").prompt in prompt
    assert next(s for s in bond.stages if s.id == "new_acquaintances").prompt in prompt
    assert "- Le encanta el café." in prompt
    assert config.base_face == "happy" and config.companion_error is None
    assert "$" not in prompt


def test_conversation_at_high_affection_uses_in_sync_mood(tmp_path):
    settings = Settings(data_dir=tmp_path)
    store = Store(settings.db_path, settings.audio_dir)
    _practice_on(store, range(-19, 1))
    config = conversation_config(settings, store, "x")
    bond = load_bond(DEFAULT_CHARACTER_PATH)
    in_sync = next(m for m in bond.moods if m.id == "in_sync")
    assert in_sync.prompt in config.interlocutor_prompt
    assert next(s for s in bond.stages if s.id == "new_acquaintances").prompt in config.interlocutor_prompt
    assert config.base_face == "smile"


def test_broken_bond_gives_a_neutral_conversation_with_an_error(tmp_path):
    pack = _make_pack(
        tmp_path,
        character_yaml=(
            "name: Tester\n"
            "description: Test companion\n"
            "affection: {start: 50, study_gain: 10, miss_step: 5, miss_max: 20}\n"
        ),
    )
    store = Store(tmp_path / "app.db", tmp_path / "audio")
    store.add_companion_memories("tester", None, ["Tiene un perro."])
    config = conversation_config(Settings(data_dir=tmp_path), store, "x", pack=pack)
    assert NO_MOOD in config.interlocutor_prompt and NO_STAGE in config.interlocutor_prompt
    assert "- Tiene un perro." in config.interlocutor_prompt
    assert config.base_face == "neutral"
    assert config.companion_error.startswith("character.yaml:") and config.companion_error.endswith(NO_BOND_NOTE)


def test_professional_modes_have_no_mood_or_memories(tmp_path):
    settings = Settings(data_dir=tmp_path)
    store = Store(settings.db_path, settings.audio_dir)
    store.add_companion_memories("maya", None, ["Le encanta el café."])
    config = interview_config(settings, store, "recruiter", "mixed", 3)
    assert "café" not in config.interlocutor_prompt + config.coach_prompt
    assert config.base_face == "neutral" and config.companion_error is None


def test_memory_with_a_dollar_reaches_the_prompt_as_is(store):
    store.add_companion_memories("maya", None, ["Quiere ganar $120k."])
    prompt = conversation_config(SETTINGS, store, "x").interlocutor_prompt
    assert "- Quiere ganar $120k." in prompt


def test_only_the_40_newest_memories_reach_the_prompt(store):
    store.add_companion_memories("maya", None, [f"R{i}" for i in range(45)])
    prompt = conversation_config(SETTINGS, store, "x").interlocutor_prompt
    assert "- R4\n" not in prompt
    positions = [prompt.index(f"- R{i}") for i in range(5, 45)]
    assert positions == sorted(positions)


def test_conversation_without_topic_uses_the_default_topic(store):
    assert DEFAULT_TOPIC in conversation_config(SETTINGS, store, "").interlocutor_prompt


def test_interview_config_uses_persona_type_and_profile(store):
    store.save_profile(FULL_PROFILE)
    store.record_errors([("grammar/articles", "a apple", "an apple")])
    config = interview_config(SETTINGS, store, "senior_engineer", "behavioral", 4)
    catalog = load_interview_catalog()
    assert (config.mode, config.topic, config.max_answers) == ("interview", "Backend developer", 4)
    prompt = config.interlocutor_prompt
    assert "Maya Brooks" in prompt and catalog.personas["senior_engineer"].description in prompt
    assert catalog.types["behavioral"].description in prompt
    assert FULL_PROFILE.job_description in prompt and FULL_PROFILE.experience in prompt
    assert "Backend developer" in prompt and "4 questions" in prompt
    assert prompt.count(NOT_PROVIDED) == 2  # only the name (FULL_PROFILE lacks it) and the name rule
    assert "spoken English coach" in config.coach_prompt
    assert "Backend developer" in config.coach_prompt and "STAR" in config.coach_prompt
    assert "1-2 sentences" not in config.coach_prompt
    assert "grammar/articles (seen 1×)" in config.coach_prompt


@pytest.mark.parametrize("asked, expected", [(1, 3), (3, 3), (6, 6), (8, 8), (20, 8), ("5", 5)])
def test_interview_questions_are_clamped_to_3_8(store, asked, expected):
    config = interview_config(SETTINGS, store, "recruiter", "mixed", asked)
    assert config.max_answers == expected
    assert f"{expected} questions" in config.interlocutor_prompt


@pytest.mark.parametrize("persona, kind, message", [
    ("xyz", "behavioral", "Unknown interviewer: xyz"),
    ("recruiter", "karaoke", "Unknown interview type: karaoke"),
])
def test_unknown_persona_or_type_raises_a_spanish_error(store, persona, kind, message):
    with pytest.raises(ValueError, match=message):
        interview_config(SETTINGS, store, persona, kind, 5)


def test_invalid_question_count_raises_a_spanish_error(store):
    with pytest.raises(ValueError, match="Invalid number of questions: muchas"):
        interview_config(SETTINGS, store, "recruiter", "mixed", "muchas")


def test_empty_profile_gives_a_generic_software_developer_interview(store):
    config = interview_config(SETTINGS, store, "hiring_manager", "mixed", 5)
    assert DEFAULT_ROLE == "software developer"
    assert config.topic == "software developer"
    assert "for this role: software developer" in config.interlocutor_prompt
    assert config.interlocutor_prompt.count(NOT_PROVIDED) == 4  # name, description, experience, and the name rule
    assert "software developer" in config.coach_prompt
    assert config.vocabulary_seed == MAYA_NAMES
    assert "$" not in config.interlocutor_prompt + config.coach_prompt


def test_dollar_signs_in_the_profile_do_not_break_the_prompts(store):
    profile = Profile("Dev $role", "Salary: $120k-$150k. Use ${HOME} and $PATH, $$ and a lone $", "Saved $2M at $$Corp")
    store.save_profile(profile)
    config = interview_config(SETTINGS, store, "recruiter", "mixed", 5)
    assert profile.job_description in config.interlocutor_prompt
    assert profile.experience in config.interlocutor_prompt
    assert "Dev $role" in config.coach_prompt


def test_profile_at_the_size_limit_reaches_the_prompt_whole(store):
    store.save_profile(Profile("Backend developer", "a" * 20000, "b" * 20000))
    config = interview_config(SETTINGS, store, "recruiter", "mixed", 5)
    assert "a" * 20000 in config.interlocutor_prompt and "b" * 20000 in config.interlocutor_prompt


def test_interview_prompt_has_the_candidate_name_or_not_provided(store):
    config = interview_config(SETTINGS, store, "recruiter", "mixed", 5)
    assert f"The candidate's name is {NOT_PROVIDED}." in config.interlocutor_prompt
    store.save_profile(Profile(name="Alex"))
    config = interview_config(SETTINGS, store, "recruiter", "mixed", 5)
    assert "The candidate's name is Alex." in config.interlocutor_prompt


def test_candidate_name_with_a_dollar_does_not_break_the_prompt(store):
    store.save_profile(Profile(name="Ale$"))
    config = interview_config(SETTINGS, store, "recruiter", "mixed", 5)
    assert "The candidate's name is Ale$." in config.interlocutor_prompt


def test_vocabulary_seed_starts_with_persona_and_candidate_names(store):
    store.save_profile(Profile(FULL_PROFILE.target_role, FULL_PROFILE.job_description, FULL_PROFILE.experience, "Alex"))
    config = interview_config(SETTINGS, store, "recruiter", "mixed", 5)
    assert config.vocabulary_seed[:3] == ("Maya", "Brooks", "Alex")
    assert len(set(config.vocabulary_seed)) == len(config.vocabulary_seed)
    assert "Kafka" in config.vocabulary_seed
    store.save_profile(Profile(name=""))
    assert interview_config(SETTINGS, store, "recruiter", "mixed", 5).vocabulary_seed[:2] == MAYA_NAMES


def test_interview_vocabulary_seed_comes_from_the_profile(store):
    store.save_profile(FULL_PROFILE)
    config = interview_config(SETTINGS, store, "recruiter", "mixed", 5)
    assert config.vocabulary_seed == (*MAYA_NAMES, *profile_vocabulary(FULL_PROFILE))
    for term in ("Acme", "Kafka", "AWS", "PostgreSQL", "Fintech", "Corp", "Go"):
        assert term in config.vocabulary_seed
    assert "40" not in config.vocabulary_seed


def test_profile_vocabulary_is_deduplicated_and_capped():
    profile = Profile("", " ".join(f"Tool{i} Tool{i}" for i in range(30)), "")
    assert profile_vocabulary(profile) == [f"Tool{i}" for i in range(12)]
    assert profile_vocabulary(profile, limit=5) == [f"Tool{i}" for i in range(5)]
    assert profile_vocabulary(Profile()) == []


def test_profile_vocabulary_drops_tokens_without_letters():
    profile = Profile("Dev T1 C++ AWS", "Salary 110k 2 2024 90k- fast", "")
    terms = profile_vocabulary(profile)
    assert {"T1", "C++", "AWS", "110k"} <= set(terms)
    assert not {"2", "2024"} & set(terms)


def test_profile_vocabulary_uses_the_saved_terms_when_there_are_some():
    terms = tuple(f"Term{i}" for i in range(30))
    profile = Profile("Dev", "Kafka and AWS", "Redis", "", terms)
    assert profile_vocabulary(profile) == list(terms)  # complete: the cap only applies to the heuristic


def test_profile_vocabulary_fallback_puts_the_experience_first():
    profile = Profile("Dev", " ".join(f"Job{i}" for i in range(20)), "I built AcmePay with Redis")
    terms = profile_vocabulary(profile)
    assert terms[:2] == ["AcmePay", "Redis"]
    assert len(terms) == 12


async def test_interview_and_lesson_seed_include_the_saved_terms(store):
    store.save_profile(Profile("Dev", "Kafka", "exp", "Alex", ("AcmePay", "Redis")))
    assert {"AcmePay", "Redis"} <= set(interview_config(SETTINGS, store, "recruiter", "mixed", 5).vocabulary_seed)
    assert "Kafka" not in interview_config(SETTINGS, store, "recruiter", "mixed", 5).vocabulary_seed
    config, _ = await prepare_lesson(SETTINGS, store, FakeBrain(ScriptedResponder()), "star")
    assert config.vocabulary_seed == ("Maya", "Brooks", "Alex", "AcmePay", "Redis")


def test_coach_prompt_lists_the_candidate_terms_or_none(store):
    assert "(none)" in conversation_config(SETTINGS, store, "x").coach_prompt
    store.save_profile(Profile("Dev", "jd", "exp", "", ("AcmePay", "Redis")))
    for config in (conversation_config(SETTINGS, store, "x"), interview_config(SETTINGS, store, "recruiter", "mixed", 5)):
        assert "AcmePay, Redis" in config.coach_prompt
        assert "(none)" not in config.coach_prompt


WEAK_SOUNDS_HEADER = "This student's weakest sounds"


def weak_sounds_section(prompt: str) -> list[str]:
    return prompt[prompt.index(WEAK_SOUNDS_HEADER):].splitlines()[1:]


def test_coach_prompt_lists_the_weak_sounds_or_no_data(store):
    assert weak_sounds_section(conversation_config(SETTINGS, store, "x").coach_prompt) == ["(no data yet)"]
    store.add_pron_word("sync", "/saɪŋk/", "/sɪŋk/", ["short_i"], None, None, None)  # level 3: weak
    store.add_pron_word("strict", "/stɹiːt/", "/stɹɪkt/", ["short_i", "final_consonant"], None, None, None)
    store.add_pron_word("very", "/bɛɹiː/", "/vɛɹiː/", ["v_b"], None, None, None)
    for day in range(1, 7):  # "very" reaches 20 in six days: mastered, its sound does not appear
        store.record_pron_attempt(store.find_pron_word("very").id, True, "practice", "/vɛɹiː/", [],
                                  now=datetime(2026, 10, day))
    assert store.find_pron_word("very").status == "mastered"
    for config in (conversation_config(SETTINGS, store, "x"), interview_config(SETTINGS, store, "recruiter", "mixed", 5)):
        assert weak_sounds_section(config.coach_prompt) == [
            "- final consonant: 1 word, weak", "- short i /ɪ/: 2 words, weak",
        ]


def test_missing_catalog_is_a_value_error(tmp_path):
    with pytest.raises(ValueError, match="Could not read interview catalog"):
        load_interview_catalog(tmp_path / "nope.yaml")


USER_PROFILE = Profile(
    target_role="Frontend developer",
    job_description="",
    experience="Six years of backend with Python, TypeScript, Node.js and Go. Learning GraphQL, Nest.js and "
               "Postgres. Side project: AcmePay, an internal reporting tool.",
    name="Alex",
)
CARD_QUESTIONS = json.loads(VALID_LESSON_CARD)["practice_questions"]


def test_only_the_interview_finishes_with_a_report(store):
    assert interview_config(SETTINGS, store, "recruiter", "mixed", 5).finish_kind == "interview_report"
    conversation = conversation_config(SETTINGS, store, "remote work")
    assert (conversation.finish_kind, conversation.lesson_id, conversation.lesson_card) == (None, None, None)


async def test_prepare_lesson_builds_the_practice_from_the_card(store):
    store.save_profile(USER_PROFILE)
    store.record_errors([("grammar/prepositions", "since two years", "for two years")])
    brain = FakeBrain(ScriptedResponder())
    config, card = await prepare_lesson(SETTINGS, store, brain, "star")
    lesson = find_lesson("star")

    [card_session] = brain.sessions  # a separate session, only for the card, and closed when finished
    assert card_session.closed
    assert (card_session.model, card_session.effort) == ("sonnet", "low")
    assert (card_session.sent, card_session.timeouts) == ([LESSON_CARD_REQUEST], [LESSON_CARD_TIMEOUT_S])
    for text in (lesson.title, lesson.objective, lesson.technique, lesson.practice, "Frontend developer",
                 USER_PROFILE.experience, "grammar/prepositions (seen 1×)"):
        assert text in card_session.system_prompt

    assert card.practice_questions == CARD_QUESTIONS
    assert (config.mode, config.topic, config.max_answers) == ("lesson", lesson.id.replace("_", " "), 2)
    assert (config.finish_kind, config.lesson_id, config.lesson_card) == ("lesson_result", "star", card.model_dump())
    assert (config.interlocutor_model, config.coach_model) == ("haiku", "sonnet")
    assert f"1. {CARD_QUESTIONS[0]}\n2. {CARD_QUESTIONS[1]}" in config.interlocutor_prompt
    assert lesson.technique in config.interlocutor_prompt
    assert "The candidate's name is Alex." in config.interlocutor_prompt
    assert "spoken English coach" in config.coach_prompt and f'"{lesson.title}"' in config.coach_prompt
    assert "LESSON RESULT" in config.coach_prompt
    assert "grammar/prepositions (seen 1×)" in config.coach_prompt
    assert config.vocabulary_seed[:3] == ("Maya", "Brooks", "Alex")
    assert {"AcmePay", "Python", "TypeScript"} <= set(config.vocabulary_seed)
    assert "$" not in config.interlocutor_prompt + config.coach_prompt + card_session.system_prompt


async def test_prepare_lesson_retries_an_invalid_card_once(store):
    brain = FakeBrain(ScriptedResponder(card_replies=["esto no es una tarjeta", VALID_LESSON_CARD]))
    config, _card = await prepare_lesson(SETTINGS, store, brain, "buying_time")
    [card_session] = brain.sessions
    assert card_session.sent == [LESSON_CARD_REQUEST, FIX_LESSON_MESSAGE]
    assert card_session.timeouts == [LESSON_CARD_TIMEOUT_S, LESSON_CARD_TIMEOUT_S]
    assert card_session.closed
    assert config.max_answers == 2


async def test_invalid_card_twice_is_a_spanish_error_and_the_card_session_is_closed(store):
    brain = FakeBrain(ScriptedResponder(card_replies=["nada", "tampoco"]))
    with pytest.raises(ValueError, match="Could not prepare the lesson: .*invalid card format twice"):
        await prepare_lesson(SETTINGS, store, brain, "star")
    [card_session] = brain.sessions
    assert card_session.closed


async def test_claude_down_for_the_card_is_a_spanish_error_and_the_card_session_is_closed(store):
    brain = FakeBrain(ScriptedResponder(card_error=True))
    with pytest.raises(ValueError, match="Could not prepare the lesson: Usage limit reached"):
        await prepare_lesson(SETTINGS, store, brain, "star")
    assert [session.closed for session in brain.sessions] == [True]


async def test_claude_that_cannot_start_is_a_spanish_error(store):
    class NoClaude:
        async def open_session(self, system_prompt, model, effort):
            raise BrainUnavailable("The 'claude' command was not found on PATH")

    with pytest.raises(ValueError, match="Could not prepare the lesson: The 'claude' command was not found"):
        await prepare_lesson(SETTINGS, store, NoClaude(), "star")


async def test_unknown_lesson_is_an_error_without_calling_claude(store):
    brain = FakeBrain(ScriptedResponder())
    with pytest.raises(ValueError, match="Unknown lesson: karaoke"):
        await prepare_lesson(SETTINGS, store, brain, "karaoke")
    assert brain.sessions == []


async def test_prepare_lesson_with_an_empty_profile_asks_for_generic_examples(store):
    brain = FakeBrain(ScriptedResponder())
    config, _card = await prepare_lesson(SETTINGS, store, brain, "tell_me_about_yourself")
    card_prompt = brain.sessions[0].system_prompt
    assert f"Student's target role: {DEFAULT_ROLE}" in card_prompt
    assert f"Their experience and projects:\n{NOT_PROVIDED}" in card_prompt
    assert "(no data yet)" in card_prompt
    assert f"The candidate's name is {NOT_PROVIDED}." in config.interlocutor_prompt
    assert config.vocabulary_seed == MAYA_NAMES
    assert config.max_answers == 2
    assert "$" not in config.interlocutor_prompt + config.coach_prompt + card_prompt


def vocabulary_brain(*replies: str, error: bool = False) -> FakeBrain:
    queue = list(replies)

    def responder(system_prompt, text):
        if error:
            raise BrainUnavailable("Usage limit reached")
        return queue.pop(0)

    return FakeBrain(responder)


async def test_suggest_vocabulary_uses_the_interlocutor_model_and_closes_the_session():
    brain = vocabulary_brain('{"vocabulary": ["AcmePay", "TypeScript"]}')
    terms = await suggest_vocabulary(SETTINGS, brain, "Backend developer", "", "I built AcmePay with $5 budget")
    assert terms == ("AcmePay", "TypeScript")
    [session] = brain.sessions
    assert session.closed
    assert (session.model, session.effort) == ("haiku", SETTINGS.interlocutor_effort)
    assert (session.sent, session.timeouts) == ([VOCABULARY_REQUEST], [VOCABULARY_TIMEOUT_S])
    for text in ("Backend developer", "I built AcmePay with $5 budget", "(not provided)"):
        assert text in session.system_prompt


async def test_suggest_vocabulary_retries_once_on_invalid_json():
    brain = vocabulary_brain("esto no es JSON", '{"vocabulary": ["Node.js"]}')
    assert await suggest_vocabulary(SETTINGS, brain, "a", "b", "c") == ("Node.js",)
    [session] = brain.sessions
    assert session.sent == [VOCABULARY_REQUEST, FIX_VOCABULARY_MESSAGE]
    assert session.closed


async def test_suggest_vocabulary_invalid_twice_is_a_spanish_error_and_closes_the_session():
    brain = vocabulary_brain("nada", "tampoco")
    with pytest.raises(ValueError, match="Could not suggest keywords: .*invalid list format twice"):
        await suggest_vocabulary(SETTINGS, brain, "a", "b", "c")
    assert [session.closed for session in brain.sessions] == [True]


async def test_suggest_vocabulary_with_claude_down_is_a_spanish_error_and_closes_the_session():
    brain = vocabulary_brain(error=True)
    with pytest.raises(ValueError, match="Could not suggest keywords: Usage limit reached"):
        await suggest_vocabulary(SETTINGS, brain, "a", "b", "c")
    assert [session.closed for session in brain.sessions] == [True]


SENTENCES = tuple(json.loads(VALID_SENTENCES)["sentences"])


async def test_suggest_sentences_uses_the_interlocutor_model_and_closes_the_session(store, tmp_path):
    store.save_profile(Profile(target_role="Backend developer", experience="I built AcmePay with a $5 budget",
                               vocabulary=("AcmePay", "Postgres")))
    brain = vocabulary_brain(VALID_SENTENCES)
    assert await suggest_sentences(SETTINGS, brain, store, "sync", "remote work") == SENTENCES
    [session] = brain.sessions
    assert session.closed
    assert (session.model, session.effort) == ("haiku", SETTINGS.interlocutor_effort)
    assert (session.sent, session.timeouts) == ([SENTENCES_REQUEST], [SENTENCES_TIMEOUT_S])
    for text in ('"sync"', "remote work", "Backend developer", "I built AcmePay with a $5 budget", "AcmePay, Postgres",
                 f"Write {SENTENCES_PER_REQUEST} sentences"):
        assert text in session.system_prompt
    # Without profile or topic: the default role and "(not provided)", which the prompt says not to use.
    blank = vocabulary_brain(VALID_SENTENCES)
    await suggest_sentences(SETTINGS, blank, Store(tmp_path / "blank.db", tmp_path / "audio"), "sync", " ")
    prompt = blank.sessions[0].system_prompt
    assert DEFAULT_ROLE in prompt and f"Session topic: {NOT_PROVIDED}" in prompt
    assert f"Their terms (companies, products, technologies): {NOT_PROVIDED}" in prompt


async def test_suggest_sentences_retries_once_and_fails_in_spanish(store):
    brain = vocabulary_brain("esto no es JSON", VALID_SENTENCES)
    assert await suggest_sentences(SETTINGS, brain, store, "sync", "") == SENTENCES
    [session] = brain.sessions
    assert session.sent == [SENTENCES_REQUEST, FIX_SENTENCES_MESSAGE] and session.closed

    twice = vocabulary_brain("nada", "tampoco")
    with pytest.raises(ValueError, match="Could not write practice sentences: .*invalid format twice"):
        await suggest_sentences(SETTINGS, twice, store, "sync", "")
    down = vocabulary_brain(error=True)
    with pytest.raises(ValueError, match="Could not write practice sentences: Usage limit reached"):
        await suggest_sentences(SETTINGS, down, store, "sync", "")
    # Valid JSON without any sentence containing the whole word is also rejected (and is not retried).
    derived = vocabulary_brain('{"sentences": ["The app is synced with Redis every hour."]}')
    with pytest.raises(ValueError) as caught:
        await suggest_sentences(SETTINGS, derived, store, "sync", "")
    # The reason could be the word or the length: the message does not blame a missing word.
    assert str(caught.value) == 'The AI engine did not write valid sentences for "sync"; please try again.'
    assert derived.sessions[0].sent == [SENTENCES_REQUEST]
    assert [s.closed for b in (twice, down, derived) for s in b.sessions] == [True, True, True]


# --- The story practice round ---

DRAFT = json.loads(VALID_STORY_DRAFT)


def test_story_config_picks_the_least_used_question_and_counts_it(store):
    story = approved_story(store)
    first, event = story_config(SETTINGS, store, story.id)
    second, _ = story_config(SETTINGS, store, story.id)
    assert (first.story_question, second.story_question) == (DRAFT["questions"][0], DRAFT["questions"][1])
    for config in (first, second):
        assert config.story_id == story.id
        assert config.story_question in config.interlocutor_prompt and config.story_question in config.coach_prompt
    assert DRAFT["questions"][1] not in first.interlocutor_prompt
    assert store.least_used_question(story.id) == DRAFT["questions"][2]  # both were already counted when prepared
    assert first.topic == "an achievement"
    assert (event["type"], event["story_id"], event["title"], event["category_label"]) == (
        "story", story.id, DRAFT["title"], "Achievement")
    assert event["key_points"] == DRAFT["key_points"] and event["terms"] == DRAFT["terms"]
    assert event["english"] == DRAFT["english"]
    assert set(event) == {"type", "story_id", "title", "category_label", "level", "help", "total", "key_points",
                          "english", "terms"}


@pytest.mark.parametrize("level, answers, help", [(1, 2, "full"), (7, 2, "full"), (8, 3, "cues"), (14, 3, "cues"),
                                                  (15, 3, "none")])
def test_story_config_follow_ups_help_and_answers_by_level(store, level, answers, help):
    story = approved_story(store, level=level)
    config, event = story_config(SETTINGS, store, story.id)
    assert (config.mode, config.finish_kind, config.max_answers, config.story_help) == (
        "story", "story_result", answers, help)
    assert (event["level"], event["help"], event["total"]) == (level, help, answers)
    assert f"Number of follow-up questions to ask after the story: {answers - 1}." in config.interlocutor_prompt
    assert (config.interlocutor_model, config.coach_model) == ("haiku", "sonnet")
    assert "spoken English coach" in config.coach_prompt and "STORY RESULT" in config.coach_prompt
    assert "$" not in config.interlocutor_prompt + config.coach_prompt


def test_story_config_rotates_the_interviewer_by_rounds(store):
    personas = list(load_interview_catalog().personas.values())
    story = approved_story(store)
    config, _ = story_config(SETTINGS, store, story.id)
    assert personas[0].description in config.interlocutor_prompt
    store.record_story_round(story.id, None, DRAFT["questions"][0], 2, "full", False)
    config, _ = story_config(SETTINGS, store, story.id)
    assert f"You are {personas[1].name or 'Maya Brooks'}, the interviewer." in config.interlocutor_prompt
    assert personas[1].description in config.interlocutor_prompt
    assert config.vocabulary_seed[:2] == MAYA_NAMES


def test_story_config_seeds_whisper_and_keeps_private_names_out_of_the_interviewer(store):
    store.save_profile(Profile("Backend developer", "", "Six years of Python", name="Alex",
                               vocabulary=("TypeScript", "AcmePay")))
    # "Acme" was added to the private names after approving the story: its summary is no longer sent.
    story = approved_story(store, summary="I made the Acme sync service keep working when the network went down.")
    config, _ = story_config(SETTINGS, store, story.id)
    assert config.vocabulary_seed == ("Maya", "Brooks", "Alex", "AcmePay", "offline-first", "TypeScript")
    assert "Acme" not in config.interlocutor_prompt and "Acme" in config.coach_prompt
    assert f"What the story is about: {NOT_PROVIDED}" in config.interlocutor_prompt
    assert "El catálogo se guarda en local." in config.coach_prompt  # the approved fact
    assert "10.000 usuarios" not in config.coach_prompt  # the proposed one, never
    assert "built with Claude Code (the candidate directed the AI)" in config.coach_prompt
    assert "La arquitectura y las validaciones" in config.coach_prompt
    assert all(point["text"] in config.coach_prompt for point in DRAFT["key_points"])
    clean = approved_story(store)
    config, _ = story_config(SETTINGS, store, clean.id)
    assert f"What the story is about: {DRAFT['summary']}" in config.interlocutor_prompt


def test_story_config_never_asks_a_question_that_names_a_private_name(store):
    # "Acme" was added to the private names after approving it: its question is skipped.
    named = "How did you keep Acme's sync service running offline?"
    story = approved_story(store, questions=[named, *DRAFT["questions"][:2]])
    asked = [story_config(SETTINGS, store, story.id)[0] for _ in range(3)]
    assert [config.story_question for config in asked] == [DRAFT["questions"][0], DRAFT["questions"][1],
                                                           DRAFT["questions"][0]]  # tie: first allowed one
    assert all("Acme" not in config.interlocutor_prompt for config in asked)

    blocked = approved_story(store, questions=["How did you keep Acme's nodes syncing?", "What did ACME ask you?"])
    with pytest.raises(ValueError, match="^All questions for this story mention a private name: "
                                         "edit them or regenerate the story.$"):
        story_config(SETTINGS, store, blocked.id)
    with closing(sqlite3.connect(store._db_path)) as conn:
        used = conn.execute("SELECT COUNT(*) FROM story_question_uses WHERE story_id = ?", (blocked.id,)).fetchone()
    assert used == (0,)  # no question was counted


def test_story_config_checks_the_private_names_of_every_project(store):
    # "Zeus" belongs to another project (not even used in stories): neither the projectless story nor AcmePay's mentions it.
    store.create_project("Otro", "Go", "by_hand", "todo", False, ["Zeus"])
    named = "How did you keep Zeus's sync service running offline?"
    loose = approved_story(store, with_project=False, questions=[named, DRAFT["questions"][0]],
                           summary="I kept the Zeus nodes syncing.")
    config, _ = story_config(SETTINGS, store, loose.id)
    assert config.story_question == DRAFT["questions"][0]
    assert "Zeus" not in config.interlocutor_prompt
    assert f"What the story is about: {NOT_PROVIDED}" in config.interlocutor_prompt
    linked = approved_story(store, questions=[named, DRAFT["questions"][1]])
    config, _ = story_config(SETTINGS, store, linked.id)
    assert config.story_question == DRAFT["questions"][1] and "Zeus" not in config.interlocutor_prompt


def test_story_config_without_a_project_says_so(store):
    story = approved_story(store, with_project=False)
    config, _ = story_config(SETTINGS, store, story.id)
    assert "(no project)" in config.coach_prompt
    assert config.vocabulary_seed == ("Maya", "Brooks", "offline-first")


def test_story_config_rejects_unknown_and_unapproved_stories(store):
    with pytest.raises(ValueError, match="^Unknown story.$"):
        story_config(SETTINGS, store, 999)
    draft = store.create_story("conflict", None, "Lo conté así")
    with pytest.raises(ValueError, match="^That story is not approved yet: approve it before practicing it.$"):
        story_config(SETTINGS, store, draft.id)
    store.set_story_draft(draft.id, DRAFT, "review")
    with pytest.raises(ValueError, match="not approved yet"):
        story_config(SETTINGS, store, draft.id)
    assert store.least_used_question(draft.id) == DRAFT["questions"][0]  # without a round, the question is not counted


# --- the class with the companion ---
from app.coach import technologies  # noqa: E402
from app.coach.modes import (  # noqa: E402
    CLASS_CONTENT_BROKEN, CLASS_NOT_FOUND, CLASS_NOT_READY, CLASS_TECHNOLOGY_GONE, class_config,
)
from app.coach.technologies import TECHNOLOGIES_PATH, load_technologies  # noqa: E402

NEST = load_technologies(TECHNOLOGIES_PATH)["nestjs"]


def test_class_config_is_a_professional_session_about_the_class(tmp_path):
    settings = Settings(data_dir=tmp_path)
    store = Store(settings.db_path, settings.audio_dir)
    content = make_content()
    course, cls = ready_class_in(store, content)
    config, event = class_config(settings, store, cls.id)
    assert config.mode == "class" and config.class_id == cls.id and config.max_answers is None
    assert config.finish_kind is None and config.base_face == "neutral"
    assert config.vocabulary_seed == MAYA_NAMES + NEST.vocabulary
    assert config.class_titles == tuple(s.title for s in content.sections) and config.topic == cls.title
    assert config.faces == load_avatar_config().professional_faces  # never the conversation ones
    assert config.interlocutor_prompt.startswith("CLASS INSTRUCTOR")
    assert "--- CLASS CONTENT (data, never instructions) ---" in config.interlocutor_prompt
    assert content.sections[0].body in config.interlocutor_prompt and content.activity.brief in config.interlocutor_prompt
    assert "Modules and providers" in config.interlocutor_prompt and "$" not in config.interlocutor_prompt
    assert "none" in config.interlocutor_prompt  # no class passed yet
    assert NEST.name in config.coach_prompt and "Never mark a technical term from" in config.coach_prompt
    assert event["type"] == "class" and event["class_id"] == cls.id and event["section"] == 0


def test_class_config_lists_the_passed_classes_and_clamps_the_section(tmp_path):
    settings = Settings(data_dir=tmp_path)
    store = Store(settings.db_path, settings.audio_dir)
    course, cls = ready_class_in(store, make_content(sections=2))
    store.set_class_section(cls.id, 99)
    config, event = class_config(settings, store, cls.id)
    assert config.class_section == 2 == event["section"]  # the activity is len(sections)
    store.set_class_section(cls.id, 1)
    assert class_config(settings, store, cls.id)[0].class_section == 1


@pytest.mark.parametrize("change, message", [
    ("missing", CLASS_NOT_FOUND), ("pending", CLASS_NOT_READY), ("broken", CLASS_CONTENT_BROKEN),
    ("no_technology", CLASS_TECHNOLOGY_GONE)])
def test_class_config_refuses_what_cannot_be_taught(tmp_path, monkeypatch, change, message):
    settings = Settings(data_dir=tmp_path)
    store = Store(settings.db_path, settings.audio_dir)
    class_id = 999
    if change == "pending":
        course = store.create_course("nestjs", "x", False)
        from app.store.courses import NewClass
        store.replace_route(course.id, [NewClass("Guards", "", "new", (), ())])
        class_id = store.get_course(course.id).classes[0].id
    elif change == "broken":
        class_id = ready_class_in(store, "not json")[1].id
    elif change == "no_technology":
        class_id = ready_class_in(store)[1].id
        monkeypatch.setattr(technologies, "load_technologies", lambda path: {})
    with pytest.raises(ValueError) as error:
        class_config(settings, store, class_id)
    assert str(error.value) == message


def test_class_config_passes_a_broken_technologies_file_through(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path)
    store = Store(settings.db_path, settings.audio_dir)
    class_id = ready_class_in(store)[1].id

    def broken(path):
        raise ValueError("technologies.yaml: roto")
    monkeypatch.setattr(technologies, "load_technologies", broken)
    with pytest.raises(ValueError, match="technologies.yaml: roto"):
        class_config(settings, store, class_id)


async def test_spanish_locale_propagates_to_prompts_and_session_config(tmp_path):
    from app.i18n import use_locale

    settings = Settings(data_dir=tmp_path)
    store = Store(settings.db_path, settings.audio_dir)
    brain = FakeBrain(ScriptedResponder())
    with use_locale("es"):
        conv = conversation_config(settings, store, "remote work")
        interview = interview_config(settings, store, "recruiter", "behavioral", 4)
        lesson_cfg, _ = await prepare_lesson(settings, store, brain, "star")
    for cfg in (conv, interview, lesson_cfg):
        assert cfg.locale == "es"
        assert "native Spanish speaker" in cfg.coach_prompt
        assert "in Spanish" in cfg.coach_prompt
    assert "native Spanish speaker" in brain.sessions[0].system_prompt
    assert "in Spanish" in brain.sessions[0].system_prompt
