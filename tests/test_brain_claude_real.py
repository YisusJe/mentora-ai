import re
from datetime import date, datetime, timedelta

import pytest

from app.brain.claude_cli import ClaudeCliBrain
from app.coach.avatar import load_avatar_config
from app.coach.modes import conversation_config, interview_config
from app.coach.practice import START_TOKEN, split_avatar_tags
from app.config import Settings
from app.store.db import Store

pytestmark = pytest.mark.claude


async def _opening(config, tmp_path) -> str:
    session = await ClaudeCliBrain(tmp_path, timeout_s=60).open_session(
        config.interlocutor_prompt, config.interlocutor_model, config.interlocutor_effort)
    try:
        return await session.send(START_TOKEN)
    finally:
        await session.close()


@pytest.mark.parametrize("mode", ["conversation", "interview"])
async def test_real_companion_starts_with_a_face_tag(tmp_path, mode):
    settings = Settings(data_dir=tmp_path)
    store = Store(settings.db_path, settings.audio_dir)
    if mode == "conversation":
        config = conversation_config(settings, store, "weekend plans")
        allowed = load_avatar_config().conversation_faces
    else:
        config = interview_config(settings, store, "recruiter", "mixed", 3)
        allowed = load_avatar_config().professional_faces
    reply = await _opening(config, tmp_path / "claude")
    assert "[face:" in reply.lower(), reply
    text, cue = split_avatar_tags(reply, config.faces, config.moves)
    assert cue.face in allowed and "[" not in text, reply


async def test_real_claude_remembers_previous_turn(tmp_path):
    session = await ClaudeCliBrain(tmp_path, timeout_s=60).open_session(
        "You are a test assistant. Answer with as few words as possible.", "haiku", "low"
    )
    try:
        await session.send("My favourite colour is turquoise. Reply OK.")
        reply = await session.send("What is my favourite colour? One word.")
        assert "turquoise" in reply.lower()
    finally:
        await session.close()


async def test_real_companion_forgets_the_misheard_turn_after_a_redo(tmp_path):
    settings = Settings(data_dir=tmp_path)
    config = conversation_config(settings, Store(settings.db_path, settings.audio_dir), "breakfast")
    session = await ClaudeCliBrain(tmp_path / "claude", timeout_s=60).open_session(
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


def _studied(store, days_ago):
    """One pronunciation attempt on each of those days (`n` days ago)."""
    word = store.add_pron_word("very", "/v/", "/v/", [], None, None, None)
    for n in days_ago:
        when = datetime.combine(date.today() - timedelta(days=n), datetime.min.time()).replace(hour=12)
        store.record_pron_attempt(word.id, True, "practice", "/v/", [], now=when)


def _conversations(store, count, answers=4):
    for _ in range(count):
        session_id = store.create_session("conversation", "x", "haiku", "sonnet")
        for _ in range(answers):
            store.add_turn(session_id, 1, "Hi", "I like coding.", None)


@pytest.mark.parametrize("case", ["icy_acquaintances", "icy_friends", "sweet_romance"])
async def test_real_companion_moods_and_stages(tmp_path, case):
    settings = Settings(data_dir=tmp_path)
    store = Store(settings.db_path, settings.audio_dir)
    if case == "sweet_romance":
        _studied(store, range(0, 6))
        _conversations(store, 90)
    else:
        _studied(store, range(25, 31))
        if case == "icy_friends":
            _conversations(store, 8)
    config = conversation_config(settings, store, "weekend plans")
    reply = await _opening(config, tmp_path / "claude")
    print(f"\n[{case}] base_face={config.base_face}\n{reply}")
    assert "[face:" in reply.lower(), reply
