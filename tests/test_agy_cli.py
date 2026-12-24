import asyncio
import json
import os
import shutil
import sys
import threading
import time
from pathlib import Path

import pytest

from app.brain import agy_cli
from app.brain.agy_cli import AGY_SCRUBBED_ENV_VARS, AgyCliBrain, agy_available, default_agy_command
from app.brain.base import BrainTimeout, BrainUnavailable

FAKE = Path(__file__).parent / "fixtures" / "fake_agy.py"


@pytest.fixture
def brain_factory(tmp_path, monkeypatch):
    def make(mode: str, timeout_s: float = 10.0) -> AgyCliBrain:
        monkeypatch.setenv("FAKE_AGY_MODE", mode)
        monkeypatch.setenv("FAKE_AGY_STATE", str(tmp_path / "state"))
        return AgyCliBrain(tmp_path / "cwd", timeout_s, command=[sys.executable, str(FAKE)])

    return make


async def test_echo_over_several_turns(brain_factory):
    session = await brain_factory("echo").open_session("Eres un compañero.", "gemini-4-hydrogen", "low")
    try:
        assert await session.send("hola") == "eco: hola — ñ"
        assert await session.send("adiós") == "eco: adiós — ñ"
    finally:
        await session.close()


async def test_send_after_close_raises_without_respawning(brain_factory, tmp_path):
    session = await brain_factory("echo").open_session("x", "gemini-4-hydrogen", "low")
    sessions_dir = tmp_path / "cwd" / "sessions"
    assert len(list(sessions_dir.iterdir())) == 1
    await session.close()
    assert list(sessions_dir.iterdir()) == []
    with pytest.raises(BrainUnavailable, match="already closed"):
        await session.send("hola")
    assert list(sessions_dir.iterdir()) == []


async def test_unicode_survives_the_round_trip(brain_factory):
    session = await brain_factory("echo").open_session("x", "gemini-4-hydrogen", "low")
    try:
        assert await session.send("¿Qué tal? — café, niño") == "eco: ¿Qué tal? — café, niño — ñ"
    finally:
        await session.close()


async def test_error_result_raises_unavailable_without_retry(brain_factory):
    session = await brain_factory("error").open_session("x", "gemini-4-hydrogen", "low")
    try:
        with pytest.raises(BrainUnavailable, match="Usage limit reached"):
            await session.send("hola")
    finally:
        await session.close()


async def test_an_error_result_retires_the_process_so_its_context_never_leaks(brain_factory):
    session = await brain_factory("error_first").open_session("x", "gemini-4-hydrogen", "low")
    try:
        with pytest.raises(BrainUnavailable, match="Usage limit reached"):
            await session.send("uno")
        assert await session.send("dos") == "eco: dos — ñ [con historial]"
    finally:
        await session.close()


async def test_hang_restarts_with_history_and_retries_once(brain_factory):
    session = await brain_factory("hang_second", timeout_s=2.0).open_session("x", "gemini-4-hydrogen", "low")
    try:
        assert await session.send("uno") == "eco: uno — ñ"
        start = time.monotonic()
        assert await session.send("dos") == "eco: dos — ñ [con historial]"
        assert time.monotonic() - start < 6
    finally:
        await session.close()


async def test_process_exit_restarts_with_history(brain_factory):
    session = await brain_factory("exit_second").open_session("x", "gemini-4-hydrogen", "low")
    try:
        await session.send("uno")
        assert await session.send("dos") == "eco: dos — ñ [con historial]"
    finally:
        await session.close()


async def test_hang_twice_raises_timeout(brain_factory):
    session = await brain_factory("hang_always", timeout_s=1.0).open_session("x", "gemini-4-hydrogen", "low")
    try:
        with pytest.raises(BrainTimeout):
            await session.send("hola")
    finally:
        await session.close()


async def test_api_keys_are_scrubbed_case_insensitively(brain_factory, monkeypatch):
    monkeypatch.setenv("Gemini_Api_Key", "gk-test")
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "1")
    session = await brain_factory("env").open_session("x", "gemini-4-hydrogen", "low")
    try:
        assert await session.send("hola") == "env: NO"
    finally:
        await session.close()

    assert "COACH_OPENAI_API_KEY" in AGY_SCRUBBED_ENV_VARS

    # Also with an explicit mixed-case dict (on Windows os.environ normalizes keys to uppercase).
    with monkeypatch.context() as m:
        m.setattr(os, "environ", {
            "Gemini_Api_Key": "gk-test",
            "google_api_key": "gk-other",
            "Google_Genai_Use_Vertexai": "1",
            "google_cloud_project": "proj",
            "Google_Cloud_Location": "us-central1",
            "COACH_OPENAI_API_KEY": "sk-openai-upper",
            "coach_openai_api_key": "sk-openai-lower",
            "KEEP_VAR": "1",
        })
        cleaned = agy_cli._scrubbed_env({
            "Gemini_Api_Key": "gk-extra",
            "coach_openai_api_key": "sk-extra",
            "CUSTOM_VAR": "ok",
            "custom_var": "ok2",
        })
    assert all(k.upper() not in AGY_SCRUBBED_ENV_VARS for k in cleaned)
    assert cleaned["KEEP_VAR"] == "1"
    assert cleaned["custom_var"] == "ok2"
    assert "CUSTOM_VAR" not in cleaned


async def test_cancelled_send_does_not_leak_result_into_next_turn(brain_factory):
    session = await brain_factory("hang_second", timeout_s=10.0).open_session("x", "gemini-4-hydrogen", "low")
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
    session = await brain_factory("echo").open_session("x", "gemini-4-hydrogen", "low")
    try:
        assert await session.send("uno") == "eco: uno — ñ"
        dead = session._proc
        dead.kill()
        asked_on = []
        real_ask = agy_cli._AgyProcess.ask

        def spy(self, text, timeout_s, on_event=None):
            asked_on.append(self)
            return real_ask(self, text, timeout_s, on_event)

        monkeypatch.setattr(agy_cli._AgyProcess, "ask", spy)
        assert await session.send("dos") == "eco: dos — ñ [con historial]"
        assert asked_on and asked_on[0] is not dead
    finally:
        await session.close()


async def test_non_object_json_lines_are_ignored(brain_factory):
    session = await brain_factory("junk").open_session("x", "gemini-4-hydrogen", "low")
    try:
        assert await session.send("hola") == "eco: hola — ñ"
    finally:
        await session.close()


async def test_missing_command_raises_unavailable(tmp_path):
    brain = AgyCliBrain(tmp_path, 5.0, command=["comando-que-no-existe-xyz"])
    with pytest.raises(BrainUnavailable):
        await brain.open_session("x", "gemini-4-hydrogen", "low")
    sessions_dir = tmp_path / "sessions"
    if sessions_dir.exists():
        assert list(sessions_dir.iterdir()) == []


async def test_send_can_wait_longer_than_the_session_timeout(brain_factory, monkeypatch):
    monkeypatch.setenv("FAKE_AGY_DELAY", "1.5")
    session = await brain_factory("slow", timeout_s=0.5).open_session("x", "gemini-4-carbon", "medium")
    try:
        assert await session.send("informe", timeout_s=10.0) == "eco: informe — ñ"
    finally:
        await session.close()


async def test_restart_is_logged_as_a_warning(brain_factory, caplog):
    session = await brain_factory("hang_second", timeout_s=2.0).open_session("x", "gemini-4-hydrogen", "low")
    try:
        await session.send("uno")
        with caplog.at_level("WARNING", logger="app.brain.agy_cli"):
            await session.send("dos")
    finally:
        await session.close()
    assert any("restarting" in r.getMessage() for r in caplog.records)


async def test_redo_last_replaces_exchange_and_restores_on_failure(brain_factory, tmp_path, monkeypatch):
    session = await brain_factory("echo").open_session("Eres un compañero.", "gemini-4-hydrogen", "low")
    try:
        for i in range(12):  # more than HISTORY_TURNS_ON_RESTART: the beginning is not lost
            await session.send(f"m{i}")
        assert await session.redo_last("bread") == "eco: bread — ñ [con historial]"
        [prompt] = (tmp_path / "cwd" / "sessions").glob("*/GEMINI.md")
        text = prompt.read_text(encoding="utf-8")
        assert "USER: m0\nYOU:" in text and "USER: m10\nYOU:" in text and "m11" not in text
        assert await session.send("después") == "eco: después — ñ [con historial]"

        def broken(self, text, timeout_s, on_event=None):
            raise BrainUnavailable("Usage limit reached")

        with monkeypatch.context() as m:
            m.setattr(agy_cli._AgyProcess, "ask", broken)
            with pytest.raises(BrainUnavailable):
                await session.redo_last("butter")
        [prompt] = (tmp_path / "cwd" / "sessions").glob("*/GEMINI.md")
        restored = prompt.read_text(encoding="utf-8")
        assert "USER: después\nYOU:" in restored and "butter" not in restored
        assert await session.send("otra") == "eco: otra — ñ [con historial]"
    finally:
        await session.close()
    assert list((tmp_path / "cwd" / "sessions").iterdir()) == []


async def test_redo_retry_keeps_the_whole_context(brain_factory, tmp_path, monkeypatch):
    session = await brain_factory("echo").open_session("x", "gemini-4-hydrogen", "low")
    try:
        for i in range(12):
            await session.send(f"m{i}")
        real_ask = agy_cli._AgyProcess.ask
        calls = {"n": 0}

        def flaky(self, text, timeout_s, on_event=None):
            calls["n"] += 1
            if calls["n"] == 1:
                raise BrainTimeout("simulated cold-start timeout")
            return real_ask(self, text, timeout_s, on_event)

        with monkeypatch.context() as m:
            m.setattr(agy_cli._AgyProcess, "ask", flaky)
            assert await session.redo_last("bread") == "eco: bread — ñ [con historial]"
        assert calls["n"] == 2
        [prompt] = (tmp_path / "cwd" / "sessions").glob("*/GEMINI.md")
        text = prompt.read_text(encoding="utf-8")
        assert "USER: m0\nYOU:" in text and "m11" not in text
    finally:
        await session.close()


def test_on_event_rejects_uppercase_always_proceed():
    class FakeProc:
        def __init__(self):
            self.killed = False

        def kill(self):
            self.killed = True

    session = agy_cli.AgyCliSession.__new__(agy_cli.AgyCliSession)
    session._proc = FakeProc()
    session._init_checked = False
    with pytest.raises(BrainUnavailable):
        session._on_event({"event": "init", "init": {"permission_mode": "ALWAYS-PROCEED"}})
    assert session._proc.killed is True
    assert session._init_checked is False


async def test_a_redo_that_fails_after_close_does_not_respawn(brain_factory, monkeypatch):
    session = await brain_factory("echo").open_session("x", "gemini-4-hydrogen", "low")
    try:
        await session.send("m0")
        spawned = []
        real_spawn = agy_cli.AgyCliSession._spawn

        def spy_spawn(self, system_prompt):
            spawned.append(system_prompt)
            return real_spawn(self, system_prompt)

        def closed_meanwhile(self, text, timeout_s, on_event=None):
            session._closed = True
            raise BrainUnavailable("Usage limit reached")

        with monkeypatch.context() as m:
            m.setattr(agy_cli.AgyCliSession, "_spawn", spy_spawn)
            m.setattr(agy_cli._AgyProcess, "ask", closed_meanwhile)
            with pytest.raises(BrainUnavailable, match="Usage limit reached"):
                await session.redo_last("bread")
        assert len(spawned) == 1
    finally:
        await session.close()


async def test_a_failed_recovery_respawn_keeps_the_original_error(brain_factory, monkeypatch):
    session = await brain_factory("echo").open_session("x", "gemini-4-hydrogen", "low")
    try:
        await session.send("m0")
        real_spawn = agy_cli.AgyCliSession._spawn
        spawns = {"n": 0}

        def spawn_then_fail(self, system_prompt):
            spawns["n"] += 1
            if spawns["n"] > 1:
                raise OSError("disk full")
            return real_spawn(self, system_prompt)

        def broken(self, text, timeout_s, on_event=None):
            raise BrainUnavailable("Usage limit reached")

        with monkeypatch.context() as m:
            m.setattr(agy_cli.AgyCliSession, "_spawn", spawn_then_fail)
            m.setattr(agy_cli._AgyProcess, "ask", broken)
            with pytest.raises(BrainUnavailable, match="Usage limit reached"):
                await session.redo_last("bread")
        assert spawns["n"] == 2
        assert await session.send("m1") == "eco: m1 — ñ [con historial]"
    finally:
        await session.close()


@pytest.mark.parametrize("mode", ["no_init", "always_proceed"])
async def test_missing_init_or_always_proceed_fails_closed_and_kills_process(brain_factory, tmp_path, mode):
    session = await brain_factory(mode).open_session("x", "gemini-4-hydrogen", "low")
    proc = session._proc.proc
    try:
        with pytest.raises(BrainUnavailable):
            await session.send("hola")
        assert proc.poll() is not None
        assert list((tmp_path / "cwd" / "sessions").iterdir()) == []
    finally:
        await session.close()


def test_default_agy_command_falls_back_to_gemini_bin(tmp_path, monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))

    assert agy_available() is False
    with pytest.raises(BrainUnavailable, match="PATH or in ~/.gemini/bin"):
        default_agy_command()

    exe_name = "agy.exe" if sys.platform == "win32" else "agy"
    fallback = tmp_path / ".gemini" / "bin" / exe_name
    fallback.parent.mkdir(parents=True)
    fallback.write_text("", encoding="utf-8")

    assert default_agy_command() == [str(fallback)]
    assert agy_available() is True

    monkeypatch.setattr(shutil, "which", lambda _name: "/usr/local/bin/agy")
    assert default_agy_command() == ["/usr/local/bin/agy"]


async def test_argv_normalizes_model_and_effort_and_uses_strict_settings(brain_factory, monkeypatch):
    captured: list[list[str]] = []
    real_init = agy_cli._AgyProcess.__init__

    def spy_init(self, argv, cwd, extra_env=None):
        captured.append(list(argv))
        real_init(self, argv, cwd, extra_env)

    monkeypatch.setattr(agy_cli._AgyProcess, "__init__", spy_init)

    s1 = await brain_factory("echo").open_session("x", "gemini-4-carbon", "high")
    try:
        argv1 = captured[-1]
        assert "--input-format" in argv1 and argv1[argv1.index("--input-format") + 1] == "stream-json"
        assert "--output-format" in argv1 and argv1[argv1.index("--output-format") + 1] == "stream-json"
        assert "--disable-slash-commands" in argv1
        assert argv1[argv1.index("--model") + 1] == "gemini-4-carbon-high"
        assert "--effort" not in argv1
        settings = json.loads(argv1[argv1.index("--settings") + 1])
        assert settings == {
            "agentMode": "",
            "toolPermission": "strict",
            "allowNonWorkspaceAccess": False,
            "permissions": {
                "deny": [
                    "command(*)",
                    "read_file(*)",
                    "write_file(*)",
                    "read_url(*)",
                    "execute_url(*)",
                    "mcp(*)",
                ]
            },
        }
        assert "modelProvider" not in settings
    finally:
        await s1.close()

    s2 = await brain_factory("echo").open_session("x", "custom-model", "low")
    try:
        argv2 = captured[-1]
        assert argv2[argv2.index("--model") + 1] == "custom-model"
        assert argv2[argv2.index("--effort") + 1] == "low"
    finally:
        await s2.close()


async def test_cleanup_proc_dir_is_thread_safe_against_concurrent_calls(brain_factory, tmp_path, monkeypatch):
    session = await brain_factory("echo").open_session("x", "gemini-4-hydrogen", "low")
    try:
        session._proc.kill()
        entered_rmtree = threading.Event()
        release_rmtree = threading.Event()
        rmtree_args: list[object] = []
        real_rmtree = shutil.rmtree

        def slow_rmtree(path, *args, **kwargs):
            rmtree_args.append(path)
            if len(rmtree_args) == 1:
                entered_rmtree.set()
                release_rmtree.wait(timeout=5)
            return real_rmtree(path, *args, **kwargs)

        monkeypatch.setattr(agy_cli.shutil, "rmtree", slow_rmtree)

        errors: list[BaseException] = []

        def run_cleanup():
            try:
                session._cleanup_proc_dir()
            except BaseException as exc:
                errors.append(exc)

        t1 = threading.Thread(target=run_cleanup)
        t1.start()
        assert entered_rmtree.wait(timeout=5)

        t2 = threading.Thread(target=run_cleanup)
        t2.start()
        t2.join(timeout=5)
        release_rmtree.set()
        t1.join(timeout=5)

        assert not errors
        assert len(rmtree_args) == 1
        assert isinstance(rmtree_args[0], Path)
        assert session._proc_dir is None
        assert list((tmp_path / "cwd" / "sessions").iterdir()) == []
    finally:
        await session.close()


async def test_redo_last_does_not_respawn_when_closed_during_kill(brain_factory, tmp_path, monkeypatch):
    session = await brain_factory("echo").open_session("x", "gemini-4-hydrogen", "low")
    try:
        await session.send("m0")
        spawn_calls: list[str] = []
        real_spawn = agy_cli.AgyCliSession._spawn
        kill_started = threading.Event()
        allow_kill_finish = threading.Event()
        real_kill_proc = session._kill_proc

        def spy_spawn(self, system_prompt):
            spawn_calls.append(system_prompt)
            return real_spawn(self, system_prompt)

        def blocking_kill_proc():
            if not kill_started.is_set():
                kill_started.set()
                allow_kill_finish.wait(timeout=5)
            real_kill_proc()

        monkeypatch.setattr(agy_cli.AgyCliSession, "_spawn", spy_spawn)
        monkeypatch.setattr(session, "_kill_proc", blocking_kill_proc)

        redo_task = asyncio.create_task(session.redo_last("bread"))
        deadline = time.monotonic() + 5
        while not kill_started.is_set():
            assert time.monotonic() < deadline
            await asyncio.sleep(0.01)

        close_task = asyncio.create_task(session.close())
        await asyncio.sleep(0)  # lets close() set self._closed = True before releasing _kill_proc
        allow_kill_finish.set()

        await close_task
        with pytest.raises(BrainUnavailable, match="already closed"):
            await redo_task

        assert spawn_calls == []
        assert session._history == [("m0", "eco: m0 — ñ")]
        assert list((tmp_path / "cwd" / "sessions").iterdir()) == []
    finally:
        await session.close()
