"""Real brain: persistent `claude -p` sessions (stream-json) using the user's subscription."""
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
from app.i18n import t

if TYPE_CHECKING:
    from app.brain.agent_cli import ClaudeAgentSession

log = logging.getLogger(__name__)

HISTORY_TURNS_ON_RESTART = 10
# If any of these are set, the CLI would use that credential/service instead of the user's subscription.
SCRUBBED_ENV_VARS = (
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
    "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY",
    "COACH_OPENAI_API_KEY",
)


class _ProcessEnded(BrainUnavailable):
    """The process exited without responding; can be retried with a new process."""


def default_command() -> list[str]:
    exe = shutil.which("claude")
    if exe is None:
        raise BrainUnavailable(t("brain.claude_missing"))
    return [exe]


def claude_available() -> bool:
    """Return `True` if the `claude` CLI is available on PATH."""
    return shutil.which("claude") is not None


class _Process:
    """A `claude -p` process with threads reading stdout (JSON events) and stderr."""

    def __init__(self, argv: list[str], cwd: Path, extra_env: Mapping[str, str] | None = None) -> None:
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        env = {k: v for k, v in os.environ.items() if k.upper() not in SCRUBBED_ENV_VARS}
        for key, value in (extra_env or {}).items():
            if key.upper() in SCRUBBED_ENV_VARS:
                continue
            # On Windows env var names are case-insensitive: never keep two versions of the same variable.
            env = {k: v for k, v in env.items() if k.upper() != key.upper()}
            env[key] = value
        try:
            self.proc = subprocess.Popen(
                argv, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", bufsize=1, creationflags=flags,
            )
        except OSError as exc:
            raise BrainUnavailable(t("brain.claude_start_failed", error=exc)) from exc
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
        must kill the process: the remainder of the aborted turn stays in the queue (and the next `ask` would read it)."""
        message = {"type": "user", "message": {"role": "user", "content": text}}
        try:
            assert self.proc.stdin is not None
            self.proc.stdin.write(json.dumps(message) + "\n")  # ASCII with escapes: encoding-safe
            self.proc.stdin.flush()
        except (OSError, ValueError) as exc:
            raise _ProcessEnded(t("brain.claude_closed_pipe", detail=self._stderr())) from exc
        deadline = time.monotonic() + timeout_s
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise BrainTimeout(t("brain.claude_timeout", timeout_s=f"{timeout_s:.0f}"))
            try:
                event = self.events.get(timeout=remaining)
            except queue.Empty:
                raise BrainTimeout(t("brain.claude_timeout", timeout_s=f"{timeout_s:.0f}")) from None
            if event is None:
                raise _ProcessEnded(t("brain.claude_ended", detail=self._stderr()))
            if on_event is not None:
                on_event(event)
            if event.get("type") == "result":
                result = str(event.get("result") or "")
                if event.get("is_error"):
                    raise BrainUnavailable(t("brain.claude_error", detail=result or self._stderr()))
                return result

    def close(self) -> None:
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
        if self.proc.poll() is None:
            self.proc.kill()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass


class ClaudeCliSession:
    """A conversation with a role (Interlocutor or Coach). If the process hangs or dies,
    it is reopened with the recent history in the system prompt and retried once."""

    def __init__(self, system_prompt: str, model: str, effort: str, timeout_s: float, cwd: Path, command: list[str]) -> None:
        self._system_prompt = system_prompt
        self._model = model
        self._effort = effort
        self._timeout_s = timeout_s
        self._cwd = cwd
        self._command = command
        self._history: list[tuple[str, str]] = []
        self._lock = asyncio.Lock()
        self._closed = False
        cwd.mkdir(parents=True, exist_ok=True)
        self._prompt_file = cwd / f"prompt-{uuid.uuid4().hex}.md"
        self._proc = self._spawn(system_prompt)

    def _spawn(self, system_prompt: str) -> _Process:
        self._prompt_file.write_text(system_prompt, encoding="utf-8")
        argv = [
            *self._command, "-p",
            "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
            "--model", self._model, "--effort", self._effort,
            "--tools", "", "--no-session-persistence", "--safe-mode",
            "--system-prompt-file", str(self._prompt_file),
        ]
        return _Process(argv, self._cwd)

    def _restart_prompt(self, limit: int | None = HISTORY_TURNS_ON_RESTART) -> str:
        """System prompt with the previous conversation: the last `limit` turns, or all with `None`."""
        recent = self._history if limit is None else self._history[-limit:]
        lines = "\n\n".join(f"USER: {user}\nYOU: {reply}" for user, reply in recent)
        return f"{self._system_prompt}\n\n# Previous conversation (continue from here)\n\n{lines}"

    async def send(self, text: str, timeout_s: float | None = None) -> str:
        """`timeout_s` allows a long message (e.g. the final report) to wait longer than a normal turn."""
        if self._closed:
            raise BrainUnavailable(t("brain.claude_session_closed"))
        timeout = self._timeout_s if timeout_s is None else timeout_s
        async with self._lock:  # one turn at a time per role: response order is preserved
            if self._proc.proc.poll() is not None:
                # A process that already exited (killed when cancelling a turn or after a failed retry) is not reused:
                # writing to it might not error and its EOF signal may have been consumed by the orphaned thread
                # of the cancelled turn, so this turn would block until timeout.
                log.warning("Claude (%s): previous process exited; restarting before sending.", self._model)
                self._proc = self._spawn(self._restart_prompt())
            reply = await self._ask_with_retry(text, timeout)
            self._history.append((text, reply))
            return reply

    async def _ask_with_retry(self, text: str, timeout: float, limit: int | None = HISTORY_TURNS_ON_RESTART) -> str:
        """Ask the current process; if it does not respond, restart it with history (the last `limit` turns, or
        all with `None`) and retry once. Must be called with the lock held."""
        try:
            try:
                return await asyncio.to_thread(self._proc.ask, text, timeout)
            except (BrainTimeout, _ProcessEnded) as exc:
                log.warning("Claude (%s) did not respond (%s); restarting process and retrying.", self._model, exc)
                await asyncio.to_thread(self._proc.kill)
                self._proc = self._spawn(self._restart_prompt(limit))
                try:
                    return await asyncio.to_thread(self._proc.ask, text, timeout)
                except (BrainTimeout, _ProcessEnded) as exc:
                    log.warning("Claude (%s) failed again after restart (%s).", self._model, exc)
                    await asyncio.to_thread(self._proc.kill)
                    raise
        except asyncio.CancelledError:
            # The `ask` thread is still reading the queue: killing the process prevents it from stealing the next turn's result.
            self._proc.kill()
            raise
        except BrainUnavailable as exc:
            if not isinstance(exc, _ProcessEnded):
                # A result with is_error (not retried): the process is still alive, but its context already has this
                # message and `_history` does not. Kill it so it is never reused (the next send reopens from
                # history): otherwise, when correcting a turn that failed, it would see both the misheard and corrected text.
                await asyncio.to_thread(self._proc.kill)
            raise

    async def redo_last(self, text: str, timeout_s: float | None = None) -> str:
        """Replace the last exchange with a new one using `text`: the process is reopened with ALL prior conversation
        without that exchange. If it fails (or is cancelled), the old exchange is restored in context."""
        if self._closed:
            raise BrainUnavailable(t("brain.claude_session_closed"))
        timeout = self._timeout_s if timeout_s is None else timeout_s
        async with self._lock:
            if not self._history:
                raise BrainUnavailable(t("brain.nothing_to_redo"))
            old = self._history.pop()
            try:
                await asyncio.to_thread(self._proc.kill)
                self._proc = self._spawn(self._restart_prompt(None))
                # The retry also carries the entire conversation; otherwise the interlocutor would forget the beginning.
                reply = await self._ask_with_retry(text, timeout, limit=None)
            except BaseException:  # including CancelledError: the old context is always recovered
                self._history.append(old)
                self._proc.kill()
                if not self._closed:  # closed in the meantime: nobody would close a new process
                    try:
                        self._proc = self._spawn(self._restart_prompt(None))
                    except Exception:  # e.g. an OSError writing the prompt: never mask the original error
                        log.warning("Claude (%s): could not reopen process with previous context.",
                                    self._model, exc_info=True)
                raise
            self._history.append((text, reply))
            return reply

    async def close(self) -> None:
        self._closed = True
        await asyncio.to_thread(self._proc.close)
        self._prompt_file.unlink(missing_ok=True)


class ClaudeCliBrain:
    def __init__(self, cwd: Path, timeout_s: float = 20.0, command: list[str] | None = None) -> None:
        self._cwd = cwd
        self._timeout_s = timeout_s
        self._command = command

    async def open_session(self, system_prompt: str, model: str, effort: str) -> ClaudeCliSession:
        command = self._command or default_command()
        return ClaudeCliSession(system_prompt, model, effort, self._timeout_s, self._cwd, command)

    async def open_agent(self, name: str, system_prompt: str, model: str, effort: str, tools: AgentTools,
                         timeout_s: float) -> ClaudeAgentSession:
        from app.brain.agent_cli import ClaudeAgentSession  # imported here: agent_cli imports this module

        command = self._command or default_command()
        return ClaudeAgentSession(name, system_prompt, model, effort, tools, timeout_s, self._cwd / "agents",
                                  command)
