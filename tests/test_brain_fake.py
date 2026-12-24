import pytest

from app.brain.base import AgentTools, BrainUnavailable
from app.brain.fake import FakeBrain


async def test_fake_brain_records_sessions_and_messages():
    brain = FakeBrain(lambda system, text: f"{system}:{text}")
    session = await brain.open_session("sys", "haiku", "low")
    assert await session.send("hola") == "sys:hola"
    assert session.sent == ["hola"]
    assert (session.model, session.effort) == ("haiku", "low")
    await session.close()
    assert session.closed
    assert brain.sessions == [session]


async def test_fake_session_records_the_requested_timeout():
    session = await FakeBrain(lambda system, text: "ok").open_session("sys", "sonnet", "low")
    await session.send("turno")
    await session.send("informe", timeout_s=90.0)
    assert session.timeouts == [None, 90.0]


async def test_redo_last_replaces_the_last_exchange():
    session = await FakeBrain(lambda system, text: f"eco: {text}").open_session("x", "haiku", "low")
    await session.send("uno")
    await session.send("red")
    assert await session.redo_last("bread") == "eco: bread"
    assert session.history == [("uno", "eco: uno"), ("bread", "eco: bread")]
    assert (session.sent, session.redone) == (["uno", "red", "bread"], ["bread"])


async def test_failed_redo_keeps_the_old_exchange():
    def responder(system, text):
        if text == "bread":
            raise BrainUnavailable("Usage limit reached")
        return f"eco: {text}"
    session = await FakeBrain(responder).open_session("x", "haiku", "low")
    await session.send("red")
    with pytest.raises(BrainUnavailable):
        await session.redo_last("bread")
    assert session.history == [("red", "eco: red")]


async def test_redo_without_history_raises():
    session = await FakeBrain(lambda s, t: t).open_session("x", "haiku", "low")
    with pytest.raises(BrainUnavailable, match="no exchange to redo"):
        await session.redo_last("bread")


async def test_fake_agent_answers_with_the_responder_and_reports_its_reads():
    brain = FakeBrain(lambda system, text: f"{system}:{text}", agent_reads=["https://docs.nestjs.com/guards"])
    tools = AgentTools(doc_domains=("docs.nestjs.com",))
    agent = await brain.open_agent("route-1", "sys", "sonnet", "low", tools, 300.0)
    assert await agent.send("hola") == "sys:hola"
    assert agent.sent == ["hola"]
    assert (agent.name, agent.tools, agent.timeout_s) == ("route-1", tools, 300.0)
    assert (agent.system_prompt, agent.model, agent.effort) == ("sys", "sonnet", "low")
    assert agent.docs_read() == frozenset({"https://docs.nestjs.com/guards"})
    await agent.close()
    assert agent.closed
    assert brain.agents == [agent] and brain.sessions == []


async def test_fake_agent_reads_nothing_by_default():
    agent = await FakeBrain(lambda s, t: t).open_agent(
        "probe", "x", "haiku", "low", AgentTools(("docs.nestjs.com",)), 10.0
    )
    assert agent.docs_read() == frozenset()


async def test_fake_agent_rejects_empty_agent_tools_without_class_config():
    with pytest.raises(BrainUnavailable):
        await FakeBrain(lambda s, t: t).open_agent("probe", "x", "haiku", "low", AgentTools(), 10.0)
