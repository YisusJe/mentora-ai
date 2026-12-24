"""Antigravity (`agy`) with only the tools provided by the app (`AgentTools`) and nothing else: `clase` MCP server in
`.agents/mcp_config.json`, system prompt in `GEMINI.md`, and minimal permissions via `--settings`.

This is a security boundary. The process always starts in its own folder `<run_dir>/cwd/` (so `tools.workdir`,
the class project, never receives `GEMINI.md` or `.agents/`), and `tools.workdir` is exposed via `--add-dir`.
The `init` event is validated once on startup (`check_agy_init`): it requires `call_mcp_tool` and rejects
`always-proceed`, killing the process immediately on any violation.
"""
from __future__ import annotations

import asyncio
import json
import logging
import shutil
import uuid
from collections.abc import Callable, Sequence
from pathlib import Path

from app.brain.agent_cli import (
    NAME_RE,
    _SUFFIX_LEN,
    _clean_domains,
    _mcp_config,
    successful_reads,
)
from app.brain.agy_cli import _AgyProcess
from app.brain.base import FILE_ACCESS, AgentTools, BrainUnavailable, check_agent_tools
from app.classes.docker import NO_CWD_LOOKUP
from app.classes.tool_server import INSTALL_TOOL_NAME, RUN_TOOL_NAME, SERVER_NAME
from app.config import resolve_agy_model
from app.i18n import t

log = logging.getLogger(__name__)

AGY_FORBIDDEN_ARGS = ("--dangerously-skip-permissions", "--mode=auto", "always-proceed")
AGY_DOC_TOOLS = (f"mcp({SERVER_NAME}/read_doc)", f"mcp({SERVER_NAME}/doc_links)")
AGY_RUN_RULE = f"mcp({SERVER_NAME}/{RUN_TOOL_NAME})"
AGY_INSTALL_RULE = f"mcp({SERVER_NAME}/{INSTALL_TOOL_NAME})"
_BASE_DENY_RULES = ("command(*)", "read_url(*)", "execute_url(*)")


def normalize_agy_path(path: Path) -> str:
    """Normalize a path for `agy` permission rules without a drive letter and without a trailing slash."""
    posix = Path(path).resolve().as_posix()
    if len(posix) >= 2 and posix[1] == ":":
        posix = posix[2:]
    return posix.rstrip("/") or "/"


def agy_agent_settings(tools: AgentTools) -> dict:
    """Build the `agy` `--settings` object strictly scoped to what `tools` grants."""
    if tools.files not in FILE_ACCESS:
        raise BrainUnavailable(t("brain.invalid_file_access", files=repr(tools.files)))
    if tools.install and tools.class_config is None:
        raise BrainUnavailable(t("brain.install_requires_class"))
    if tools.files != "none" and tools.workdir is None:
        raise BrainUnavailable(t("brain.agy_needs_workdir"))

    allow = list(AGY_DOC_TOOLS) if tools.doc_domains else []
    if tools.class_config is not None:
        allow.append(AGY_RUN_RULE)
        if tools.install:
            allow.append(AGY_INSTALL_RULE)

    deny = list(_BASE_DENY_RULES)
    if tools.files == "none":
        deny.extend(("read_file(*)", "write_file(*)"))
    elif tools.files == "read":
        assert tools.workdir is not None
        allow.append(f"read_file({normalize_agy_path(tools.workdir)})")
        deny.append("write_file(*)")
    else:  # tools.files == "write": in `agy` this implies read access inside that directory
        assert tools.workdir is not None
        allow.append(f"write_file({normalize_agy_path(tools.workdir)})")

    return {
        "agentMode": "accept-edits" if tools.files == "write" else "",
        "toolPermission": "request-review",
        "allowNonWorkspaceAccess": False,
        "disableSlashCommands": True,
        "permissions": {
            "allow": allow,
            "deny": deny,
        },
    }


def _forbidden(arg: str) -> bool:
    """A forbidden argument, including `--option=value` or embedded in another."""
    return any(arg == item or arg.startswith(f"{item}=") or (not item.startswith("-") and item in arg)
               for item in AGY_FORBIDDEN_ARGS)


def _has_forbidden_pair(argv: Sequence[str]) -> bool:
    """Detect `--mode auto` passed as two consecutive arguments."""
    return any(prev == "--mode" and curr == "auto" for prev, curr in zip(argv, argv[1:]))


def agy_agent_argv(command: Sequence[str], model: str, effort: str, tools: AgentTools,
                   settings_file: Path) -> list[str]:
    """Build the `agy` command line for an agent with the `clase` MCP server, or raise `BrainUnavailable`."""
    check_agent_tools(tools)
    if not command:
        raise BrainUnavailable(t("brain.agy_empty_command"))
    if not model or model.startswith("-") or not effort or effort.startswith("-"):
        raise BrainUnavailable(t("brain.agy_bad_args"))
    resolved_model, resolved_effort = resolve_agy_model(model, effort)
    if not resolved_model or resolved_model.startswith("-") or (
        resolved_effort is not None and (not resolved_effort or resolved_effort.startswith("-"))
    ):
        raise BrainUnavailable(t("brain.agy_invalid_model"))

    argv = [
        *command,
        "--input-format", "stream-json",
        "--output-format", "stream-json",
        "--disable-slash-commands",
        "--model", resolved_model,
        *(["--effort", resolved_effort] if resolved_effort is not None else []),
        *(["--add-dir", str(tools.workdir)] if tools.workdir is not None else []),
        "--settings", str(settings_file),
    ]
    bad = [arg for arg in argv if _forbidden(arg)]
    if bad or _has_forbidden_pair(argv):
        detail = ", ".join(bad) if bad else "--mode auto"
        raise BrainUnavailable(t("brain.agy_forbidden_args", args=detail))
    return argv


def check_agy_init(event: dict) -> None:
    """Fail closed: require an `init` event with `call_mcp_tool` in `init['tools']` and without `always-proceed`."""
    if not isinstance(event, dict) or event.get("event") != "init":
        raise BrainUnavailable(t("brain.agy_no_init"))
    init = event.get("init")
    if not isinstance(init, dict):
        raise BrainUnavailable(t("brain.agy_init_missing_data"))
    tools = init.get("tools")
    if not isinstance(tools, list) or "call_mcp_tool" not in tools:
        raise BrainUnavailable(t("brain.agy_missing_mcp_tool"))
    if str(init.get("permission_mode") or "").strip().lower() == "always-proceed":
        raise BrainUnavailable(t("brain.agy_always_proceed"))


class AgyAgentSession:
    """A conversation with an `agy` instance that only sees the tools granted in `tools`.

    Each run gets its own folder, `<root>/<name>-<8 hex>/`, containing `tools.jsonl`, `settings.json`, and `cwd/`
    (`GEMINI.md` and `.agents/mcp_config.json`). `close()` does not wait on the lock: if a send is in flight, the
    process is killed and that send fails with `BrainError`. On any failure or cancellation the process is killed
    and the session is not reused.
    """

    def __init__(self, name: str, system_prompt: str, model: str, effort: str, tools: AgentTools, timeout_s: float,
                 root: Path, command: Sequence[str]) -> None:
        if not isinstance(name, str) or not NAME_RE.match(name):
            raise ValueError(f"Invalid agent run name: {name!r}")
        check_agent_tools(tools)
        domains = _clean_domains(tools.doc_domains, allow_empty=tools.class_config is not None)
        self._name = name
        self._timeout_s = timeout_s
        self._lock = asyncio.Lock()
        self._closed = False
        self._failure: str | None = None
        self._init_checked = False
        self._reads_at_close: frozenset[str] | None = None
        self._event_listener: Callable[[dict], None] | None = None
        # Absolute: `agy` and the tool server work in a different folder.
        self._run_dir = Path(root).absolute() / f"{name}-{uuid.uuid4().hex[:_SUFFIX_LEN]}"
        self._log_path = self._run_dir / "tools.jsonl"
        cwd_dir = self._run_dir / "cwd"
        settings_file = self._run_dir / "settings.json"
        settings_payload = agy_agent_settings(tools)
        argv = agy_agent_argv(command, model, effort, tools, settings_file)
        (cwd_dir / ".agents").mkdir(parents=True)
        try:
            settings_file.write_text(json.dumps(settings_payload, indent=2), encoding="utf-8")
            (cwd_dir / "GEMINI.md").write_text(system_prompt, encoding="utf-8")
            (cwd_dir / ".agents" / "mcp_config.json").write_text(
                json.dumps(_mcp_config(domains, self._log_path, tools.class_config), indent=2),
                encoding="utf-8",
            )
            self._log_path.touch()
            self._proc = _AgyProcess(argv, cwd_dir, extra_env={NO_CWD_LOOKUP: "1"})
        except BaseException:
            shutil.rmtree(self._run_dir, ignore_errors=True)
            raise

    @property
    def log_path(self) -> Path:
        return self._log_path

    def set_event_listener(self, listener: Callable[[dict], None] | None) -> None:
        self._event_listener = listener

    def _on_event(self, event: dict) -> None:
        """Runs on the `ask` thread: validates `init` on arrival and rejects replies without a valid `init`."""
        kind = event.get("event")
        if kind == "init":
            try:
                check_agy_init(event)
            except BaseException:
                self._proc.kill()
                raise
            self._init_checked = True
        elif kind == "result" and not self._init_checked:
            self._proc.kill()
            raise BrainUnavailable(t("brain.agy_no_init"))
        listener = self._event_listener
        if listener is not None:
            try:
                listener(event)
            except Exception:
                log.debug("Could not record Antigravity agent event (%s)", self._name, exc_info=True)

    async def send(self, text: str, timeout_s: float | None = None) -> str:
        if self._closed:
            raise BrainUnavailable(t("brain.agy_session_closed"))
        timeout = self._timeout_s if timeout_s is None else timeout_s
        async with self._lock:
            if self._closed:
                raise BrainUnavailable(t("brain.agy_session_closed"))
            if self._failure is not None:
                raise BrainUnavailable(t("brain.agy_session_failed", reason=self._failure))
            try:
                reply = await asyncio.to_thread(self._proc.ask, text, timeout, self._on_event)
                if not self._init_checked:
                    raise BrainUnavailable(t("brain.agy_no_init"))
                return reply
            except asyncio.CancelledError:
                self._failure = t("brain.cancelled")
                self._proc.kill()
                raise
            except BaseException as exc:
                self._failure = str(exc) or type(exc).__name__
                await asyncio.to_thread(self._proc.kill)
                raise

    def docs_read(self) -> frozenset[str]:
        if self._reads_at_close is not None:
            return self._reads_at_close
        return successful_reads(self._log_path)

    async def close(self) -> None:
        """Close the process and delete the run folder; if a failure occurred, keep it for diagnostics."""
        if self._closed:
            return
        self._closed = True
        if self._lock.locked() and self._failure is None:
            self._failure = t("brain.closed_during_send")
        await asyncio.to_thread(self._proc.kill if self._lock.locked() else self._proc.close)
        if self._failure is not None:
            log.warning(
                "Antigravity agent (%s) failed (%s); keeping folder for diagnosis: %s",
                self._name, self._failure, self._run_dir,
            )
            return
        self._reads_at_close = successful_reads(self._log_path)
        try:
            await asyncio.to_thread(shutil.rmtree, self._run_dir)
        except OSError as exc:
            log.warning("Could not remove Antigravity agent folder %s: %s", self._run_dir, exc)
