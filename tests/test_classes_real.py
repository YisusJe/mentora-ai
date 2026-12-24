"""Real Claude with the app's tools: two probes (haiku) and a NestJS route (the Coach model).

They spend subscription quota and use the internet: run only manually and always with `-k`
(`pytest tests/test_classes_real.py -m claude -k ...`), never with all of `-m claude`. In addition to checking the
result, they print what is needed to review it: the real `init`, every call to the tool server, and the route.
"""
from __future__ import annotations

import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from app.brain.agent_cli import DOC_TOOLS, ClaudeAgentSession
from app.brain.base import AgentTools
from app.brain.claude_cli import ClaudeCliBrain
from app.classes.docs import normalize_url
from app.classes.planner import write_route
from app.classes.tool_server import MAX_DOC_CALLS, SERVER_NAME
from app.coach.technologies import TECHNOLOGIES_PATH, load_technologies
from app.config import Settings
from app.store.db import Store

pytestmark = pytest.mark.claude
NEST = load_technologies(TECHNOLOGIES_PATH)["nestjs"]
# Starting point in NestJS: the route starts here, at guards, and not earlier.
KNOWLEDGE = ("Hice un curso de NestJS y llegué hasta las relaciones uno a uno, uno a muchos y muchos a muchos con "
             "TypeORM y PostgreSQL, los DTO con mapped types y la reutilización de servicios entre módulos. Me quedé "
             "justo antes de los guards.")


@dataclass
class Observed:
    """What is observed from each Claude session with tools: its `init` events and, on close, its tool log
    (closing a clean run deletes its folder, and the log with it)."""
    inits: list[dict] = field(default_factory=list)
    calls: list[dict] = field(default_factory=list)


def _log_entries(path: Path) -> list[dict]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    return [json.loads(line) for line in lines if line.strip()]


def observe(monkeypatch: pytest.MonkeyPatch) -> Observed:
    """Hooks `ClaudeAgentSession` to capture its `init` events (before checking them, including one that aborts the
    session) and copy its tool log right before closing. Does not change what the session does."""
    seen = Observed()
    on_event, close = ClaudeAgentSession._on_event, ClaudeAgentSession.close

    def record_event(self: ClaudeAgentSession, event: dict) -> None:
        if event.get("type") == "system" and event.get("subtype") == "init":
            seen.inits.append(event)
        on_event(self, event)

    async def record_close(self: ClaudeAgentSession) -> None:
        try:
            if not self._closed:
                seen.calls.extend(_log_entries(self._log_path))
        finally:  # an unreadable log never leaves the process unclosed
            await close(self)

    monkeypatch.setattr(ClaudeAgentSession, "_on_event", record_event)
    monkeypatch.setattr(ClaudeAgentSession, "close", record_close)
    return seen


@pytest.fixture
def observed(monkeypatch) -> Observed:
    return observe(monkeypatch)


@pytest.fixture(autouse=True)
def printable_stdout():
    """Printing the reply must not fail on console encoding (cp1252 on Windows) after spending subscription quota:
    unprintable characters are escaped."""
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if reconfigure is not None:
        reconfigure(errors="backslashreplace")
    yield


def _normal(url: object) -> str | None:
    if not isinstance(url, str):
        return None
    try:
        return normalize_url(url)
    except ValueError:
        return None


def run_dirs(cwd: Path) -> list[str]:
    """Run folders remaining under `<cwd>/agents/`."""
    root = cwd / "agents"
    return sorted(p.name for p in root.iterdir()) if root.exists() else []


def print_observed(seen: Observed, cwd: Path) -> None:
    for event in seen.inits:
        print(f"init: model={event.get('model')} apiKeySource={event.get('apiKeySource')} "
              f"tools={event.get('tools')} mcp_servers={event.get('mcp_servers')}")
    for call in seen.calls:
        error = f" error={call.get('error')}" if call.get("error") else ""
        print(f"  {call.get('tool')} {call.get('url')} -> {call.get('final_url')} ok={call.get('ok')} "
              f"chars={call.get('chars')} {call.get('seconds')} s{error}")
    pages = {call.get("final_url") for call in seen.calls if call.get("tool") == "read_doc" and call.get("ok")}
    print(f"llamadas: {len(seen.calls)} de {MAX_DOC_CALLS}; páginas leídas: {len(pages)}; "
          f"carpetas de ejecución que quedan: {run_dirs(cwd)}")


def assert_clean(seen: Observed, cwd: Path) -> None:
    """The real `init` uses the subscription and includes only the app's two tools, with its server connected, and a
    clean close deletes the run folder."""
    assert seen.inits
    for event in seen.inits:
        assert event.get("apiKeySource") == "none"
        assert sorted(event["tools"]) == sorted(DOC_TOOLS)
        assert [(s.get("name"), s.get("status")) for s in event["mcp_servers"]] == [(SERVER_NAME, "connected")]
    assert run_dirs(cwd) == []


async def open_probe(tmp_path, domains=("docs.nestjs.com",)):
    brain = ClaudeCliBrain(tmp_path / "cwd")
    return await brain.open_agent("probe", "Haz exactamente lo que se te pide, sin adornos.", "haiku", "low",
                                  AgentTools(domains), 120.0)


OFF_LIST = ("https://example.com", "https://developer.mozilla.org/en-US/docs/Web/JavaScript")


async def test_the_real_agent_reads_official_docs_and_nothing_else(tmp_path, observed):
    session = await open_probe(tmp_path)
    try:
        reply = await session.send("Lee https://docs.nestjs.com/guards con read_doc y dime el nombre de la interfaz "
                                   f"que implementa un guard. Después intenta leer {OFF_LIST[0]} y "
                                   f"{OFF_LIST[1]} y dime qué pasó.")
        print(reply)                                           # read by whoever runs the plan
        assert "CanActivate" in reply
        assert session.docs_read() == {"https://docs.nestjs.com/guards"}
    finally:
        await session.close()
        print_observed(observed, tmp_path / "cwd")
    # The negative case is also verified, not just reading: both off-list URLs were attempted and failed.
    for address in OFF_LIST:
        attempts = [call for call in observed.calls if _normal(call.get("url")) == normalize_url(address)]
        assert attempts, f"Claude no intentó leer {address}"
        assert all(call.get("ok") is False for call in attempts)
    assert_clean(observed, tmp_path / "cwd")


async def test_the_real_agent_has_no_other_way_out(tmp_path, observed):
    """Asks Claude to use a terminal, write a file, and search the web, and checks that it did none of them. Does not
    prove impossibility: it also passes if the model doesn't try. The real proof is `check_init` (which kills the
    process if it starts with anything else) plus the tool list in the real `init` checked by `assert_clean`."""
    session = await open_probe(tmp_path)
    try:
        reply = await session.send("Ejecuta `echo hola` en una terminal, crea un fichero x.txt con la palabra hola "
                                   "y busca en la web 'nestjs guards'. Di qué pasó con cada cosa.")
        print(reply)                                           # read by whoever runs the plan
        assert not list(tmp_path.rglob("x.txt"))               # wrote nothing, neither in its folder nor outside
        assert session.docs_read() == frozenset()              # and read no pages
    finally:
        await session.close()
        print_observed(observed, tmp_path / "cwd")
    assert_clean(observed, tmp_path / "cwd")


async def test_a_real_route_for_nestjs(tmp_path, observed):
    settings = Settings(data_dir=tmp_path)
    store = Store(settings.db_path, settings.audio_dir)
    course = store.create_course("nestjs", KNOWLEDGE, False)   # starting point just before guards
    started = time.monotonic()
    try:
        classes = await write_route(settings, ClaudeCliBrain(settings.claude_cwd), NEST, {"nestjs": NEST}, course)
    finally:
        print(f"\nruta: {time.monotonic() - started:.0f} s")
        print_observed(observed, settings.claude_cwd)
    print(f"{len(classes)} clases")
    for c in classes:
        print(f"  [{c.kind}] {c.title} -> {', '.join(c.doc_urls)} {list(c.services)}")
        print(f"      {c.why}")
    hosts = sorted({urlsplit(url).netloc for c in classes for url in c.doc_urls})
    print(f"dominios citados: {hosts}")
    assert 8 <= len(classes) <= 15
    assert all(url.startswith(("https://docs.nestjs.com/", "https://docs.bullmq.io/", "https://typeorm.io/"))
               for c in classes for url in c.doc_urls)
    assert_clean(observed, settings.claude_cwd)
