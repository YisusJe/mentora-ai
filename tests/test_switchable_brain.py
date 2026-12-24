import pytest

from app.brain.base import AgentTools
from app.brain.fake import FakeBrain
from app.brain.switchable import (
    PROVIDER_LABELS,
    ProviderSpec,
    SwitchableBrain,
    resolve_initial_provider,
)


def test_provider_labels_include_agy_claude_and_openai():
    assert PROVIDER_LABELS == {
        "agy": "Antigravity (agy)",
        "claude": "Claude Code",
        "openai": "OpenAI-compatible",
    }


@pytest.mark.parametrize(
    ("stored", "configured", "explicit", "availability", "expected"),
    [
        # Empty DB + explicit=False + both available -> "agy"
        (None, "agy", False, {"agy": True, "claude": True, "openai": True}, "agy"),
        # Empty DB + explicit=False + only "claude" available -> "claude"
        (None, "agy", False, {"agy": False, "claude": True, "openai": True}, "claude"),
        # Empty DB + explicit=False + only "openai" available -> "openai"
        (None, "agy", False, {"agy": False, "claude": False, "openai": True}, "openai"),
        # Empty DB + explicit=True (configured="claude") -> "claude"
        (None, "claude", True, {"agy": True, "claude": True, "openai": True}, "claude"),
        (None, "claude", True, {"agy": True, "claude": False, "openai": False}, "claude"),
        # explicit=True overrides the value saved in DB
        ("agy", "claude", True, {"agy": True, "claude": True, "openai": True}, "claude"),
        ("agy", "openai", True, {"agy": True, "claude": True, "openai": True}, "openai"),
        # DB with valid and available value -> respected
        ("claude", "agy", False, {"agy": True, "claude": True, "openai": True}, "claude"),
        ("openai", "agy", False, {"agy": True, "claude": True, "openai": True}, "openai"),
        # DB with "agy" saved + only "claude" available -> fallback to "claude"
        ("agy", "agy", False, {"agy": False, "claude": True, "openai": False}, "claude"),
        # DB with "agy" saved + only "openai" available -> fallback to "openai"
        ("agy", "agy", False, {"agy": False, "claude": False, "openai": True}, "openai"),
        # DB with corrupt value ("unknown") + "agy" available -> "agy"
        ("unknown", "agy", False, {"agy": True, "claude": True, "openai": True}, "agy"),
        # DB with corrupt value ("unknown") + only "claude" available -> "claude"
        ("unknown", "agy", False, {"agy": False, "claude": True, "openai": True}, "claude"),
        # DB with corrupt value ("unknown") + only "openai" available -> "openai"
        ("unknown", "agy", False, {"agy": False, "claude": False, "openai": True}, "openai"),
        # None available -> returns "agy" (or configured)
        (None, "agy", False, {"agy": False, "claude": False, "openai": False}, "agy"),
        (None, "claude", False, {"agy": False, "claude": False, "openai": False}, "claude"),
        (None, "openai", False, {"agy": False, "claude": False, "openai": False}, "openai"),
    ],
)
def test_resolve_initial_provider(stored, configured, explicit, availability, expected):
    assert resolve_initial_provider(stored, configured, explicit, availability) == expected


def _make_switchable(
    initial: str = "agy",
    *,
    agy_available: bool = True,
    claude_available: bool = True,
):
    agy_brain = FakeBrain(lambda sys, text: f"agy:{text}", agent_reads=["https://docs.example/agy"])
    claude_brain = FakeBrain(lambda sys, text: f"claude:{text}", agent_reads=["https://docs.example/claude"])
    specs = [
        ProviderSpec(id="agy", label=PROVIDER_LABELS["agy"], brain=agy_brain, is_available=lambda: agy_available),
        ProviderSpec(id="claude", label=PROVIDER_LABELS["claude"], brain=claude_brain, is_available=lambda: claude_available),
    ]
    return SwitchableBrain(specs, initial=initial), agy_brain, claude_brain


async def test_switchable_brain_delegates_session_and_agent_and_switches():
    switchable, agy_brain, claude_brain = _make_switchable("agy")
    assert switchable.active_provider == "agy"

    s1 = await switchable.open_session("sys", "gemini-4-hydrogen-low", "low")
    assert await s1.send("hello") == "agy:hello"
    assert len(agy_brain.sessions) == 1 and len(claude_brain.sessions) == 0

    tools = AgentTools(doc_domains=("docs.example",))
    a1 = await switchable.open_agent("prep", "sys", "gemini-4-carbon-medium", "medium", tools, 30.0)
    assert await a1.send("run") == "agy:run"
    assert a1.docs_read() == frozenset({"https://docs.example/agy"})
    assert len(agy_brain.agents) == 1 and len(claude_brain.agents) == 0

    switchable.set_provider("claude")
    assert switchable.active_provider == "claude"

    s2 = await switchable.open_session("sys", "claude-haiku-5-5", "low")
    assert await s2.send("hola") == "claude:hola"
    assert len(claude_brain.sessions) == 1 and len(agy_brain.sessions) == 1

    a2 = await switchable.open_agent("prep2", "sys", "sonnet", "low", tools, 20.0)
    assert await a2.send("check") == "claude:check"
    assert a2.docs_read() == frozenset({"https://docs.example/claude"})
    assert len(claude_brain.agents) == 1 and len(agy_brain.agents) == 1


def test_switchable_brain_rejects_unknown_provider_and_reports_status():
    switchable, _, _ = _make_switchable("agy", agy_available=True, claude_available=False)

    assert switchable.is_available("agy") is True
    assert switchable.is_available("claude") is False
    assert switchable.is_available("nope") is False

    assert switchable.status() == {
        "provider": "agy",
        "providers": [
            {"id": "agy", "label": "Antigravity (agy)", "available": True},
            {"id": "claude", "label": "Claude Code", "available": False},
        ],
    }

    with pytest.raises(ValueError):
        switchable.set_provider("nope")
    assert switchable.active_provider == "agy"

    switchable.set_provider("claude")
    assert switchable.status()["provider"] == "claude"


def test_switchable_brain_validates_constructor_inputs():
    agy_brain = FakeBrain(lambda s, t: t)
    with pytest.raises(ValueError):
        SwitchableBrain([], initial="agy")
    with pytest.raises(ValueError):
        SwitchableBrain(
            [ProviderSpec(id="agy", label="Agy", brain=agy_brain, is_available=lambda: True)],
            initial="claude",
        )
