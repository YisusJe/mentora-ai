"""Fake brain for tests: does not consume the subscription."""
from __future__ import annotations

from collections.abc import Callable, Sequence

from app.brain.base import AgentTools, BrainUnavailable, check_agent_tools
from app.i18n import t

Responder = Callable[[str, str], str]  # (system prompt, message) -> reply


class FakeSession:
    def __init__(self, system_prompt: str, model: str, effort: str, responder: Responder) -> None:
        self.system_prompt = system_prompt
        self.model = model
        self.effort = effort
        self.sent: list[str] = []
        self.timeouts: list[float | None] = []  # timeout requested on each send (None = session default)
        self.history: list[tuple[str, str]] = []  # exchanges kept by the session
        self.redone: list[str] = []  # texts passed to redo_last
        self.closed = False
        self._responder = responder

    async def send(self, text: str, timeout_s: float | None = None) -> str:
        self.sent.append(text)
        self.timeouts.append(timeout_s)
        reply = self._responder(self.system_prompt, text)
        self.history.append((text, reply))
        return reply

    async def redo_last(self, text: str, timeout_s: float | None = None) -> str:
        if not self.history:
            raise BrainUnavailable(t("brain.nothing_to_redo"))
        self.sent.append(text)
        self.timeouts.append(timeout_s)
        self.redone.append(text)
        old = self.history.pop()
        try:
            reply = self._responder(self.system_prompt, text)
        except BaseException:
            self.history.append(old)
            raise
        self.history.append((text, reply))
        return reply

    async def close(self) -> None:
        self.closed = True


class FakeAgentSession(FakeSession):
    """A fake tool-enabled Claude: responds like a fake session and reports having read `reads`."""

    def __init__(self, name: str, system_prompt: str, model: str, effort: str, tools: AgentTools, timeout_s: float,
                 responder: Responder, reads: Sequence[str]) -> None:
        super().__init__(system_prompt, model, effort, responder)
        self.name = name
        self.tools = tools
        self.timeout_s = timeout_s
        self._reads = frozenset(reads)

    def docs_read(self) -> frozenset[str]:
        return self._reads


class FakeBrain:
    def __init__(self, responder: Responder, agent_reads: Sequence[str] = ()) -> None:
        self._responder = responder
        self._agent_reads = tuple(agent_reads)
        self.sessions: list[FakeSession] = []
        self.agents: list[FakeAgentSession] = []

    async def open_session(self, system_prompt: str, model: str, effort: str) -> FakeSession:
        session = FakeSession(system_prompt, model, effort, self._responder)
        self.sessions.append(session)
        return session

    async def open_agent(self, name: str, system_prompt: str, model: str, effort: str, tools: AgentTools,
                         timeout_s: float) -> FakeAgentSession:
        check_agent_tools(tools)
        agent = FakeAgentSession(name, system_prompt, model, effort, tools, timeout_s, self._responder,
                                 self._agent_reads)
        self.agents.append(agent)
        return agent
