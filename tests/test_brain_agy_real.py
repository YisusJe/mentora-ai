import re

import pytest

from app.brain.agy_cli import AgyCliBrain
from app.brain.base import AgentTools
from app.coach.avatar import load_avatar_config
from app.coach.feedback import parse_feedback
from app.coach.modes import conversation_config, interview_config
from app.coach.practice import START_TOKEN, build_coach_message, split_avatar_tags
from app.config import Settings
from app.store.db import Store
from app.voice.fluency import Fluency

pytestmark = pytest.mark.agy


async def _opening(config, tmp_path) -> str:
    session = await AgyCliBrain(tmp_path, timeout_s=60).open_session(
        config.interlocutor_prompt, config.interlocutor_model, config.interlocutor_effort)
    try:
        return await session.send(START_TOKEN)
    finally:
        await session.close()


@pytest.mark.parametrize("mode", ["conversation", "interview"])
async def test_real_agy_companion_starts_with_a_face_tag(tmp_path, mode):
    settings = Settings(data_dir=tmp_path).for_provider("agy")
    store = Store(settings.db_path, settings.audio_dir)
    if mode == "conversation":
        config = conversation_config(settings, store, "weekend plans")
        allowed = load_avatar_config().conversation_faces
    else:
        config = interview_config(settings, store, "recruiter", "mixed", 3)
        allowed = load_avatar_config().professional_faces
    reply = await _opening(config, tmp_path / "agy")
    assert "[face:" in reply.lower(), reply
    text, cue = split_avatar_tags(reply, config.faces, config.moves)
    assert cue.face in allowed and "[" not in text, reply


async def test_real_agy_remembers_previous_turn(tmp_path):
    settings = Settings(data_dir=tmp_path).for_provider("agy")
    session = await AgyCliBrain(tmp_path / "agy", timeout_s=60).open_session(
        "You are a test assistant. Answer with as few words as possible.",
        settings.interlocutor_model,
        settings.interlocutor_effort,
    )
    try:
        await session.send("My favourite colour is turquoise. Reply OK.")
        reply = await session.send("What is my favourite colour? One word.")
        assert "turquoise" in reply.lower(), reply
    finally:
        await session.close()


async def test_real_agy_companion_forgets_the_misheard_turn_after_a_redo(tmp_path):
    settings = Settings(data_dir=tmp_path).for_provider("agy")
    config = conversation_config(settings, Store(settings.db_path, settings.audio_dir), "breakfast")
    session = await AgyCliBrain(tmp_path / "agy", timeout_s=60).open_session(
        config.interlocutor_prompt, config.interlocutor_model, config.interlocutor_effort)
    try:
        await session.send(START_TOKEN)
        await session.send("I'm having eggs with red and a black coffee.")
        reply = (await session.redo_last("I'm having eggs with bread and a black coffee.")).lower()
        # \bred\b: "bread" also contains "red".
        assert not re.search(r"\bred\b", reply) and "tomato" not in reply and "pepper" not in reply, reply
        assert "misheard" not in reply, reply  # replies as if it had heard it right the first time
    finally:
        await session.close()


async def test_real_agy_agent_reads_official_doc_via_clase_mcp(tmp_path):
    settings = Settings(data_dir=tmp_path).for_provider("agy")
    doc_url = "https://docs.python.org/3/library/json.html"
    session = await AgyCliBrain(tmp_path / "agy", timeout_s=60).open_agent(
        "doc-probe",
        "You are a verification assistant. Use only the MCP tools provided to answer concisely.",
        settings.coach_model,
        settings.coach_effort,
        AgentTools(doc_domains=("docs.python.org",)),
        timeout_s=120,
    )
    try:
        reply = await session.send(
            f"Use the clase MCP tool `read_doc` to read {doc_url} and state in one short sentence what it documents."
        )
        assert doc_url in session.docs_read(), f"docs_read={session.docs_read()!r}, reply={reply!r}"
    finally:
        await session.close()


async def test_real_agy_coach_analyzes_a_turn_within_default_timeout(tmp_path):
    settings = Settings(data_dir=tmp_path).for_provider("agy")
    store = Store(settings.db_path, settings.audio_dir)
    config = conversation_config(settings, store, "")
    session = await AgyCliBrain(tmp_path / "agy", timeout_s=settings.agy_timeout_s).open_session(
        config.coach_prompt, config.coach_model, config.coach_effort
    )
    try:
        message = build_coach_message(
            "Today I stay with my girlfriend and we went to eat chicken at the lunch.",
            "How has your day been going so far?",
            Fluency(wpm=120.0, speaking_time=6.5, word_count=14, long_pauses=[], fillers={}),
            previous_attempt=None,
        )
        raw = await session.send(message)
        feedback = parse_feedback(raw, [])
        assert feedback.corrections or feedback.native_version
    finally:
        await session.close()
