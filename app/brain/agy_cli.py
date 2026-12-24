"""Real brain: persistent `agy` sessions (stream-json) using the user's subscription."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from app.brain.base import AgentTools, BrainTimeout, BrainUnavailable
from app.config import resolve_agy_model
from app.i18n import t

if TYPE_CHECKING:
    from app.brain.agy_agent_cli import AgyAgentSession

log = logging.getLogger(__name__)

HISTORY_TURNS_ON_RESTART = 10
# If any of these are set, `agy` could use that credential or Vertex instead of the user's subscription.
AGY_SCRUBBED_ENV_VARS = (
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "GOOGLE_GENAI_USE_VERTEXAI",
    "GOOGLE_CLOUD_PROJECT",
    "GOOGLE_CLOUD_LOCATION",
    "COACH_OPENAI_API_KEY",
)
_STRICT_CHAT_SETTINGS = {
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


class _ProcessEnded(BrainUnavailable):
    """The process exited without responding; can be retried with a new process."""


def default_agy_command() -> list[str]:
    """Return the path to the `agy` executable from `PATH` or `~/.gemini/bin`."""
    exe = shutil.which("agy")
    if exe is not None:
        return [exe]
    name = "agy.exe" if sys.platform == "win32" else "agy"
    fallback = Path.home() / ".gemini" / "bin" / name
    if fallback.is_file():
        return [str(fallback)]
    raise BrainUnavailable(t("brain.agy_missing"))


def agy_available() -> bool:
    """Return `True` if the `agy` CLI is available locally."""
    try:
        default_agy_command()
    except BrainUnavailable:
        return False
    return True


def _scrubbed_env(extra_env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Copy `os.environ` removing API key/Vertex variables case-insensitively and apply `extra_env`."""
    env = {k: v for k, v in os.environ.items() if k.upper() not in AGY_SCRUBBED_ENV_VARS}
    for key, value in (extra_env or {}).items():
        if key.upper() in AGY_SCRUBBED_ENV_VARS:
            continue
        # On Windows env var names are case-insensitive: never keep two versions of the same variable.
        env = {k: v for k, v in env.items() if k.upper() != key.upper()}
        env[key] = value
    return env


class _AgyProcess:
    """An `agy` process in `stream-json` mode with threads reading stdout (JSON events) and stderr."""

    def __init__(self, argv: list[str], cwd: Path, extra_env: Mapping[str, str] | None = None) -> None:
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        env = _scrubbed_env(extra_env)
        try:
            self.proc = subprocess.Popen(
                argv, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", bufsize=1, creationflags=flags,
            )
        except OSError as exc:
            raise BrainUnavailable(t("brain.agy_start_failed", error=exc)) from exc
        self.events: queue.Queue[dict | None] = queue.Queue()
        self.stderr_tail: list[str] = []
        threading.Thread(target=self._read_stdout, daemon=True).start()
        self._stderr_thread = threading.Thread(target=self._read_stderr, daemon=True)
        self._stderr_thread.start()

    def _read_stdout(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict):
                self.events.put(event)
        self.events.put(None)  # end of process

    def _read_stderr(self) -> None:
        assert self.proc.stderr is not None
        for line in self.proc.stderr:
            self.stderr_tail = (self.stderr_tail + [line.rstrip()])[-20:]

    def _stderr(self) -> str:
        if self.proc.poll() is not None:
            self._stderr_thread.join(timeout=0.5)  # let the thread collect the last line
        return " | ".join(self.stderr_tail[-5:]) or t("brain.no_details")

    def ask(self, text: str, timeout_s: float, on_event: Callable[[dict], None] | None = None) -> str:
        """Send a user message and wait for the `result` event for that turn.

        `on_event` sees every event first; if it raises an exception, the turn ends with it and the caller
        must kill the process so the rest of the turn does not remain in the queue."""
        message = {"event": "user", "message": {"content": text}}
        try:
            assert self.proc.stdin is not None
            self.proc.stdin.write(json.dumps(message) + "\n")  # ASCII with escapes: encoding-safe
            self.proc.stdin.flush()
        except (OSError, ValueError) as exc:
            raise _ProcessEnded(t("brain.agy_closed_pipe", detail=self._stderr())) from exc
        deadline = time.monotonic() + timeout_s
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise BrainTimeout(t("brain.agy_timeout", timeout_s=f"{timeout_s:.0f}"))
            try:
                event = self.events.get(timeout=remaining)
            except queue.Empty:
                raise BrainTimeout(t("brain.agy_timeout", timeout_s=f"{timeout_s:.0f}")) from None
            if event is None:
                raise _ProcessEnded(t("brain.agy_ended", detail=self._stderr()))
            if on_event is not None:
                on_event(event)
            if event.get("event") == "result":
                result = event.get("result")
                if not isinstance(result, dict):
                    raise BrainUnavailable(t("brain.agy_invalid_result", detail=self._stderr()))
                if result.get("status") != "SUCCESS":
                    detail = result.get("error") or result.get("response") or self._stderr()
                    raise BrainUnavailable(t("brain.agy_error", detail=detail))
                return str(result.get("response") or "").strip()

    def close(self) -> None:
        """Close `stdin` and wait for the process to exit; if it does not respond, kill it."""
        try:
            if self.proc.stdin is not None:
                self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.kill()

    def kill(self) -> None:
        """Immediately kill the process if still alive and wait for it to exit."""
        if self.proc.poll() is None:
            self.proc.kill()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass


class AgyCliSession:
    """A conversation with a role (Interlocutor or Coach) over `agy`. If the process hangs or dies,
    it is reopened with the recent history in `GEMINI.md` and retried once."""

    def __init__(self, system_prompt: str, model: str, effort: str, timeout_s: float, cwd: Path,
                 command: list[str]) -> None:
        self._system_prompt = system_prompt
        self._model = model
        self._effort = effort
        self._timeout_s = timeout_s
        self._cwd = cwd
        self._command = command
        self._history: list[tuple[str, str]] = []
        self._lock = asyncio.Lock()
        self._closed = False
        self._init_checked = False
        self._sessions_dir = cwd / "sessions"
        self._sessions_dir.mkdir(parents=True, exist_ok=True)
        self._dir_lock = threading.Lock()
        self._proc_dir: Path | None = None
        self._proc = self._spawn(system_prompt)

    def _cleanup_proc_dir(self) -> None:
        with self._dir_lock:
            proc_dir = self._proc_dir
            self._proc_dir = None
        if proc_dir is not None:
            shutil.rmtree(proc_dir, ignore_errors=True)

    def _kill_proc(self) -> None:
        self._proc.kill()
        self._cleanup_proc_dir()

    def _close_proc(self) -> None:
        self._proc.close()
        self._cleanup_proc_dir()

    def _spawn(self, system_prompt: str) -> _AgyProcess:
        self._init_checked = False
        resolved_model, resolved_effort = resolve_agy_model(self._model, self._effort)
        if not resolved_model or resolved_model.startswith("-") or (
            resolved_effort is not None and resolved_effort.startswith("-")
        ):
            raise BrainUnavailable(t("brain.agy_invalid_model"))
        proc_dir = self._sessions_dir / uuid.uuid4().hex
        proc_dir.mkdir(parents=True, exist_ok=True)
        try:
            (proc_dir / "GEMINI.md").write_text(system_prompt, encoding="utf-8")
            argv = [
                *self._command,
                "--input-format", "stream-json",
                "--output-format", "stream-json",
                "--disable-slash-commands",
                "--model", resolved_model,
                *(["--effort", resolved_effort] if resolved_effort else []),
                "--settings", json.dumps(_STRICT_CHAT_SETTINGS),
            ]
            proc = _AgyProcess(argv, proc_dir)
        except BaseException:
            shutil.rmtree(proc_dir, ignore_errors=True)
            raise
        with self._dir_lock:
            self._proc_dir = proc_dir
        return proc

    def _on_event(self, event: dict) -> None:
        """Runs on the `ask` thread: requires a safe `init` before accepting any result."""
        kind = event.get("event")
        if kind == "init":
            init = event.get("init")
            if not isinstance(init, dict) or str(init.get("permission_mode") or "").strip().lower() == "always-proceed":
                self._proc.kill()
                raise BrainUnavailable(t("brain.agy_always_proceed"))
            self._init_checked = True
        elif kind == "result" and not self._init_checked:
            self._proc.kill()
            raise BrainUnavailable(t("brain.agy_no_init"))

    def _restart_prompt(self, limit: int | None = HISTORY_TURNS_ON_RESTART) -> str:
        """System prompt with the previous conversation: the last `limit` turns, or all with `None`."""
        recent = self._history if limit is None else self._history[-limit:]
        lines = "\n\n".join(f"USER: {user}\nYOU: {reply}" for user, reply in recent)
        return f"{self._system_prompt}\n\n# Previous conversation (continue from here)\n\n{lines}"

    async def send(self, text: str, timeout_s: float | None = None) -> str:
        """Send a turn and return the reply; `timeout_s` allows waiting longer for long reports."""
        if self._closed:
            raise BrainUnavailable(t("brain.agy_session_closed"))
        timeout = self._timeout_s if timeout_s is None else timeout_s
        async with self._lock:
            if self._closed:
                raise BrainUnavailable(t("brain.agy_session_closed"))
            if self._proc.proc.poll() is not None:
                log.warning("Antigravity (%s): previous process exited; restarting before sending.", self._model)
                self._cleanup_proc_dir()
                self._proc = self._spawn(self._restart_prompt())
            reply = await self._ask_with_retry(text, timeout)
            self._history.append((text, reply))
            return reply

    async def _ask_with_retry(self, text: str, timeout: float, limit: int | None = HISTORY_TURNS_ON_RESTART) -> str:
        """Ask the current process; if it does not respond, restart it with history and retry once."""
        try:
            try:
                return await asyncio.to_thread(self._proc.ask, text, timeout, self._on_event)
            except (BrainTimeout, _ProcessEnded) as exc:
                log.warning("Antigravity (%s) did not respond (%s); restarting process and retrying.",
                            self._model, exc)
                await asyncio.to_thread(self._kill_proc)
                if self._closed:
                    raise
                self._proc = self._spawn(self._restart_prompt(limit))
                try:
                    return await asyncio.to_thread(self._proc.ask, text, timeout, self._on_event)
                except (BrainTimeout, _ProcessEnded) as exc:
                    log.warning("Antigravity (%s) failed again after restart (%s).", self._model, exc)
                    await asyncio.to_thread(self._kill_proc)
                    raise
        except asyncio.CancelledError:
            self._kill_proc()
            raise
        except BrainUnavailable as exc:
            if not isinstance(exc, _ProcessEnded):
                await asyncio.to_thread(self._kill_proc)
            raise

    async def redo_last(self, text: str, timeout_s: float | None = None) -> str:
        """Replace the last exchange with a new one using `text`, rebuilding the entire prior conversation."""
        if self._closed:
            raise BrainUnavailable(t("brain.agy_session_closed"))
        timeout = self._timeout_s if timeout_s is None else timeout_s
        async with self._lock:
            if self._closed:
                raise BrainUnavailable(t("brain.agy_session_closed"))
            if not self._history:
                raise BrainUnavailable(t("brain.nothing_to_redo"))
            old = self._history.pop()
            try:
                await asyncio.to_thread(self._kill_proc)
                if self._closed:
                    raise BrainUnavailable(t("brain.agy_session_closed"))
                self._proc = self._spawn(self._restart_prompt(None))
                reply = await self._ask_with_retry(text, timeout, limit=None)
            except BaseException:
                self._history.append(old)
                self._kill_proc()
                if not self._closed:
                    try:
                        self._proc = self._spawn(self._restart_prompt(None))
                    except Exception:
                        log.warning("Antigravity (%s): could not reopen process with previous context.",
                                    self._model, exc_info=True)
                raise
            self._history.append((text, reply))
            return reply

    async def close(self) -> None:
        """Close the current process and delete its temporary session folder."""
        self._closed = True
        await asyncio.to_thread(self._close_proc)


class AgyCliBrain:
    """`Brain` implementation backed by the local Antigravity CLI (`agy`)."""

    def __init__(self, cwd: Path, timeout_s: float = 30.0, command: list[str] | None = None) -> None:
        self._cwd = cwd
        self._timeout_s = timeout_s
        self._command = command

    async def open_session(self, system_prompt: str, model: str, effort: str) -> AgyCliSession:
        """Open a tool-free conversational session in Antigravity."""
        command = self._command or default_agy_command()
        return AgyCliSession(system_prompt, model, effort, self._timeout_s, self._cwd, command)

    async def open_agent(self, name: str, system_prompt: str, model: str, effort: str, tools: AgentTools,
                         timeout_s: float) -> AgyAgentSession:
        """Open an Antigravity session scoped to the MCP and file tools in `tools`."""
        from app.brain.agy_agent_cli import AgyAgentSession

        command = self._command if self._command is not None else default_agy_command()
        return AgyAgentSession(name, system_prompt, model, effort, tools, timeout_s, self._cwd / "agents", command)
