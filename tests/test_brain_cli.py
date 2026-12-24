import asyncio
import sys
import time
from pathlib import Path

import pytest

from app.brain.base import BrainTimeout, BrainUnavailable
from app.brain import claude_cli
from app.brain.claude_cli import ClaudeCliBrain

FAKE = Path(__file__).parent / "fixtures" / "fake_claude.py"


@pytest.fixture
def brain_factory(tmp_path, monkeypatch):
    def make(mode: str, timeout_s: float = 10.0) -> ClaudeCliBrain:
        monkeypatch.setenv("FAKE_CLAUDE_MODE", mode)
        monkeypatch.setenv("FAKE_CLAUDE_STATE", str(tmp_path / "state"))
        return ClaudeCliBrain(tmp_path / "cwd", timeout_s, command=[sys.executable, str(FAKE)])

    return make


async def test_echo_over_several_turns(brain_factory):
    session = await brain_factory("echo").open_session("Eres un compañero.", "haiku", "low")
    try:
        assert await session.send("hola") == "eco: hola — ñ"
        assert await session.send("adiós") == "eco: adiós — ñ"
    finally:
        await session.close()


async def test_send_after_close_raises_without_respawning(brain_factory, tmp_path):
    session = await brain_factory("echo").open_session("x", "haiku", "low")
    await session.close()
    with pytest.raises(BrainUnavailable, match="already closed"):
        await session.send("hola")
    assert not list((tmp_path / "cwd").glob("prompt-*.md"))


async def test_unicode_survives_the_round_trip(brain_factory):
    session = await brain_factory("echo").open_session("x", "haiku", "low")
    try:
        assert await session.send("¿Qué tal? — café, niño") == "eco: ¿Qué tal? — café, niño — ñ"
    finally:
        await session.close()


async def test_error_result_raises_unavailable_without_retry(brain_factory):
    session = await brain_factory("error").open_session("x", "haiku", "low")
    try:
        with pytest.raises(BrainUnavailable, match="Usage limit reached"):
            await session.send("hola")
    finally:
        await session.close()


async def test_an_error_result_retires_the_process_so_its_context_never_leaks(brain_factory):
    # With is_error the process stays alive and "uno" remains in its context, but not in history: the next send goes
    # to a new process (proved by the echo with history), never to the one that saw "uno". Otherwise, when redoing a
    # turn where the companion failed, it would see both the misheard text and the corrected one.
    session = await brain_factory("error_first").open_session("x", "haiku", "low")
    try:
        with pytest.raises(BrainUnavailable, match="Usage limit reached"):
            await session.send("uno")
        assert await session.send("dos") == "eco: dos — ñ [con historial]"
    finally:
        await session.close()


async def test_hang_restarts_with_history_and_retries_once(brain_factory):
    session = await brain_factory("hang_second", timeout_s=2.0).open_session("x", "haiku", "low")
    try:
        assert await session.send("uno") == "eco: uno — ñ"
        start = time.monotonic()
        assert await session.send("dos") == "eco: dos — ñ [con historial]"
        assert time.monotonic() - start < 6
    finally:
        await session.close()


async def test_process_exit_restarts_with_history(brain_factory):
    session = await brain_factory("exit_second").open_session("x", "haiku", "low")
    try:
        await session.send("uno")
        assert await session.send("dos") == "eco: dos — ñ [con historial]"
    finally:
        await session.close()


async def test_hang_twice_raises_timeout(brain_factory):
    session = await brain_factory("hang_always", timeout_s=1.0).open_session("x", "haiku", "low")
    try:
        with pytest.raises(BrainTimeout):
            await session.send("hola")
    finally:
        await session.close()


async def test_api_key_is_not_passed_to_claude(brain_factory, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    session = await brain_factory("env").open_session("x", "haiku", "low")
    try:
        assert await session.send("hola") == "env: NO"
    finally:
        await session.close()


def test_openai_api_key_is_scrubbed_case_insensitively_in_claude_process(tmp_path, monkeypatch):
    import os
    import subprocess

    assert "COACH_OPENAI_API_KEY" in claude_cli.SCRUBBED_ENV_VARS
    captured_envs: list[dict[str, str]] = []

    class DummyProc:
        def __init__(self, argv, **kwargs):
            captured_envs.append(dict(kwargs["env"]))
            self.stdin = None
            self.stdout = iter([])
            self.stderr = iter([])

        def poll(self):
            return 0

    with monkeypatch.context() as m:
        m.setattr(os, "environ", {
            "COACH_OPENAI_API_KEY": "sk-openai-upper",
            "coach_openai_api_key": "sk-openai-lower",
            "anthropic_api_key": "sk-anthropic-lower",
            "KEEP_VAR": "ok",
        })
        m.setattr(subprocess, "Popen", DummyProc)
        claude_cli._Process(
            ["claude"],
            tmp_path,
            extra_env={"coach_openai_api_key": "sk-extra", "CUSTOM": "1"},
        )

    assert len(captured_envs) == 1
    env = captured_envs[0]
    assert all(k.upper() not in claude_cli.SCRUBBED_ENV_VARS for k in env)
    assert env["KEEP_VAR"] == "ok"
    assert env["CUSTOM"] == "1"


async def test_cancelled_send_does_not_leak_result_into_next_turn(brain_factory):
    session = await brain_factory("hang_second", timeout_s=10.0).open_session("x", "haiku", "low")
    try:
        assert await session.send("uno") == "eco: uno — ñ"
        task = asyncio.create_task(session.send("dos"))
        await asyncio.sleep(0.5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        start = time.monotonic()
        assert await session.send("tres") == "eco: tres — ñ [con historial]"
        assert time.monotonic() - start < 5
    finally:
        await session.close()


async def test_a_dead_process_is_never_reused(brain_factory, monkeypatch):
    # After killing the process (when cancelling a turn or when the retry fails), writing to it might not raise an error
    # and its EOF signal may have been consumed by the orphaned thread of the cancelled turn: the next turn
    # would wait until the timeout. That is why the next send must go straight to a new process.
    from app.brain import claude_cli

    session = await brain_factory("echo").open_session("x", "haiku", "low")
    try:
        assert await session.send("uno") == "eco: uno — ñ"
        dead = session._proc
        dead.kill()
        asked_on = []
        real_ask = claude_cli._Process.ask

        def spy(self, text, timeout_s):
            asked_on.append(self)
            return real_ask(self, text, timeout_s)

        monkeypatch.setattr(claude_cli._Process, "ask", spy)
        assert await session.send("dos") == "eco: dos — ñ [con historial]"
        assert asked_on and asked_on[0] is not dead
    finally:
        await session.close()


async def test_non_object_json_lines_are_ignored(brain_factory):
    session = await brain_factory("junk").open_session("x", "haiku", "low")
    try:
        assert await session.send("hola") == "eco: hola — ñ"
    finally:
        await session.close()


async def test_missing_command_raises_unavailable(tmp_path):
    brain = ClaudeCliBrain(tmp_path, 5.0, command=["comando-que-no-existe-xyz"])
    with pytest.raises(BrainUnavailable):
        await brain.open_session("x", "haiku", "low")


async def test_send_can_wait_longer_than_the_session_timeout(brain_factory, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_DELAY", "1.5")
    session = await brain_factory("slow", timeout_s=0.5).open_session("x", "sonnet", "low")
    try:
        assert await session.send("informe", timeout_s=10.0) == "eco: informe — ñ"
    finally:
        await session.close()


async def test_restart_is_logged_as_a_warning(brain_factory, caplog):
    session = await brain_factory("hang_second", timeout_s=2.0).open_session("x", "haiku", "low")
    try:
        await session.send("uno")
        with caplog.at_level("WARNING", logger="app.brain.claude_cli"):
            await session.send("dos")
    finally:
        await session.close()
    assert any("restarting" in r.getMessage() for r in caplog.records)


async def test_redo_last_rebuilds_the_whole_context_without_the_last_exchange(brain_factory, tmp_path):
    session = await brain_factory("echo").open_session("Eres un compañero.", "haiku", "low")
    try:
        for i in range(12):  # more than HISTORY_TURNS_ON_RESTART: the beginning is not lost
            await session.send(f"m{i}")
        assert await session.redo_last("bread") == "eco: bread — ñ [con historial]"
        [prompt] = (tmp_path / "cwd").glob("prompt-*.md")
        text = prompt.read_text(encoding="utf-8")
        assert "USER: m0\nYOU:" in text and "USER: m10\nYOU:" in text and "m11" not in text
        assert await session.send("después") == "eco: después — ñ [con historial]"
    finally:
        await session.close()


async def test_failed_redo_restores_the_old_exchange(brain_factory, tmp_path, monkeypatch):
    session = await brain_factory("echo").open_session("x", "haiku", "low")
    try:
        await session.send("m0")
        await session.send("m1")

        def broken(self, text, timeout_s):
            raise BrainUnavailable("Usage limit reached")

        with monkeypatch.context() as m:  # only undoes this patch, not brain_factory's setenv calls
            m.setattr(claude_cli._Process, "ask", broken)
            with pytest.raises(BrainUnavailable):
                await session.redo_last("bread")
        [prompt] = (tmp_path / "cwd").glob("prompt-*.md")
        assert "USER: m1\nYOU:" in prompt.read_text(encoding="utf-8")
        assert await session.send("m2") == "eco: m2 — ñ [con historial]"
    finally:
        await session.close()


async def test_redo_retry_keeps_the_whole_context(brain_factory, tmp_path, monkeypatch):
    # If the first attempt of the redo does not respond, the retry also carries the ENTIRE conversation: with only the
    # last HISTORY_TURNS_ON_RESTART, the companion would forget the beginning for the rest of the session.
    session = await brain_factory("echo").open_session("x", "haiku", "low")
    try:
        for i in range(12):
            await session.send(f"m{i}")
        real_ask = claude_cli._Process.ask
        calls = {"n": 0}

        def flaky(self, text, timeout_s):
            calls["n"] += 1
            if calls["n"] == 1:
                raise BrainTimeout("simulated cold-start timeout")
            return real_ask(self, text, timeout_s)

        with monkeypatch.context() as m:
            m.setattr(claude_cli._Process, "ask", flaky)
            assert await session.redo_last("bread") == "eco: bread — ñ [con historial]"
        assert calls["n"] == 2
        [prompt] = (tmp_path / "cwd").glob("prompt-*.md")
        text = prompt.read_text(encoding="utf-8")
        assert "USER: m0\nYOU:" in text and "m11" not in text
    finally:
        await session.close()


async def test_a_redo_that_fails_after_close_does_not_respawn(brain_factory, monkeypatch):
    # If the session closed while the redo was waiting, no other process is opened that nobody would close.
    session = await brain_factory("echo").open_session("x", "haiku", "low")
    try:
        await session.send("m0")
        spawned = []
        real_spawn = claude_cli.ClaudeCliSession._spawn

        def spy_spawn(self, system_prompt):
            spawned.append(system_prompt)
            return real_spawn(self, system_prompt)

        def closed_meanwhile(self, text, timeout_s):
            session._closed = True
            raise BrainUnavailable("Usage limit reached")

        with monkeypatch.context() as m:
            m.setattr(claude_cli.ClaudeCliSession, "_spawn", spy_spawn)
            m.setattr(claude_cli._Process, "ask", closed_meanwhile)
            with pytest.raises(BrainUnavailable, match="Usage limit reached"):
                await session.redo_last("bread")
        assert len(spawned) == 1  # only the redo one; none after failing
    finally:
        await session.close()


async def test_a_failed_recovery_respawn_keeps_the_original_error(brain_factory, monkeypatch):
    session = await brain_factory("echo").open_session("x", "haiku", "low")
    try:
        await session.send("m0")
        real_spawn = claude_cli.ClaudeCliSession._spawn
        spawns = {"n": 0}

        def spawn_then_fail(self, system_prompt):
            spawns["n"] += 1
            if spawns["n"] > 1:  # respawning after the failure cannot write the prompt
                raise OSError("disk full")
            return real_spawn(self, system_prompt)

        def broken(self, text, timeout_s):
            raise BrainUnavailable("Usage limit reached")

        with monkeypatch.context() as m:
            m.setattr(claude_cli.ClaudeCliSession, "_spawn", spawn_then_fail)
            m.setattr(claude_cli._Process, "ask", broken)
            with pytest.raises(BrainUnavailable, match="Usage limit reached"):
                await session.redo_last("bread")
        assert spawns["n"] == 2
        assert await session.send("m1") == "eco: m1 — ñ [con historial]"  # the next send reopens the process
    finally:
        await session.close()
