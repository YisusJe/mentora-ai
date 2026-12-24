import pytest

from app.brain.openai_api import OpenAIBrain
from app.config import load_settings

pytestmark = pytest.mark.openai


async def test_real_openai_chat_smoke(tmp_path):
    settings = load_settings()
    if not settings.openai_available():
        pytest.skip("OpenAI-compatible provider is not configured.")
    effective = settings.for_provider("openai")
    brain = OpenAIBrain(
        effective.openai_base_url,
        api_key=effective.openai_api_key,
        timeout_s=effective.openai_timeout_s,
        cwd=tmp_path,
        max_tool_rounds=effective.openai_max_tool_rounds,
        coach_effort=effective.openai_coach_effort,
    )
    session = await brain.open_session(
        "You are a test assistant. Reply briefly.",
        effective.interlocutor_model,
        effective.interlocutor_effort,
    )
    try:
        reply = await session.send("Say hello in two words.")
        assert isinstance(reply, str) and reply.strip()
    finally:
        await session.close()
