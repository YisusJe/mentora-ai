"""Claude with only the tools provided by the app (`AgentTools`) and nothing else: `claude -p` with the `clase` MCP
server (to read official documentation and, for the Preparer, `run` and `install` inside the class container) and, if
`AgentTools` grants it, Claude's file tools confined to its working directory.

This is a security boundary. The process is launched with `--tools` (`""` for the route writer;
`Read,Glob,Grep,Write,Edit` for the Preparer), `--restricted`, and `--strict-mcp-config`, and every `system/init` event
is checked before looking at anything else: if it started with a tool or server the app did not grant, without the
app's server, or with a credential other than the subscription, the process is killed immediately and the session is
never used. Never use `--safe-mode` (disconnects the MCP server), `--bare`, or any permission-bypassing mode.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import sys
import time
import uuid
from collections.abc import Callable, Sequence
from pathlib import Path

from app.brain.base import AgentTools, BrainUnavailable, check_agent_tools
from app.brain.claude_cli import _Process
from app.classes.docker import NO_CWD_LOOKUP
from app.classes.docs import normalize_url
from app.classes.tool_server import CLASS_CONFIG_ENV, SERVER_NAME, TOOL_SERVER_PATH
from app.coach.technologies import clean_domain
from app.i18n import t

log = logging.getLogger(__name__)

DOC_TOOLS = ("mcp__clase__read_doc", "mcp__clase__doc_links")
RUN_TOOL_NAME = "mcp__clase__run"
INSTALL_TOOL_NAME = "mcp__clase__install"
READ_TOOLS = ("Read", "Glob", "Grep")
WRITE_TOOLS = ("Write", "Edit")
WRITE_RULE = "Edit(./**)"  # write only inside the working directory
# Never, even with file access: no shell, no web, no spawning other agents.
NEVER_TOOLS = ("Bash", "PowerShell", "WebFetch", "WebSearch", "Task", "Agent")
AGENT_RUN_MAX_AGE_S = 3 * 24 * 3600
# Never on the command line: they bypass permissions, only accept an API key, or disconnect the MCP server.
FORBIDDEN_ARGS = ("--bare", "--safe-mode", "--dangerously-skip-permissions", "--allow-dangerously-skip-permissions",
                  "bypassPermissions")
# A run name is part of its folder path: lowercase letters, digits, and hyphens only.
_NAME_PATTERN = r"[a-z0-9][a-z0-9-]{0,62}"
_SUFFIX_LEN = 8
NAME_RE = re.compile(rf"^{_NAME_PATTERN}\Z")
# A run folder: `<name>-<8 hex>`; sweeping only touches folders matching this exact shape.
RUN_DIR_RE = re.compile(rf"^{_NAME_PATTERN}-[0-9a-f]{{{_SUFFIX_LEN}}}\Z")


def _forbidden(arg: str) -> bool:
    """A forbidden argument, including `--option=value` or embedded in another
    (`--permission-mode=bypassPermissions`)."""
    return any(arg == item or arg.startswith(f"{item}=") or (not item.startswith("-") and item in arg)
               for item in FORBIDDEN_ARGS)


def tool_names(tools: AgentTools) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(Claude's own tools, the app's tools) granted by `tools`."""
    own: tuple[str, ...] = ()
    if tools.files in ("read", "write"):
        own = READ_TOOLS + (WRITE_TOOLS if tools.files == "write" else ())
    ours = DOC_TOOLS if tools.doc_domains else ()
    if tools.class_config is not None:
        ours += (RUN_TOOL_NAME,) + ((INSTALL_TOOL_NAME,) if tools.install else ())
    return own, ours


def agent_argv(command: Sequence[str], model: str, effort: str, tools: AgentTools, mcp_config: Path,
               prompt_file: Path) -> list[str]:
    """Build the command line for Claude with the tools in `tools` and the server in `mcp_config`, or raise
    `BrainUnavailable` if it would include any forbidden argument or tool."""
    check_agent_tools(tools)
    own, ours = tool_names(tools)
    allowed = list(ours) + ([WRITE_RULE] if tools.files == "write" else [])
    values = [model, effort, *own, *allowed]
    if any(not value or value.startswith("-") for value in values):
        raise BrainUnavailable(t("brain.claude_bad_args"))
    never = [name for name in (*own, *allowed) if name.split("(")[0] in NEVER_TOOLS]
    if never:
        raise BrainUnavailable(t("brain.claude_never_tools", tools=", ".join(never)))
    argv = [
        *command, "-p",
        "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
        "--model", model, "--effort", effort, "--no-session-persistence",
        "--restricted", "--strict-mcp-config", "--permission-prompts", "none",
        "--tools", ",".join(own), "--allowedTools", *allowed,
        "--mcp-config", str(mcp_config), "--system-prompt-file", str(prompt_file),
    ]
    bad = [arg for arg in argv if _forbidden(arg)]
    if bad:
        raise BrainUnavailable(t("brain.claude_forbidden_args", args=", ".join(bad)))
    return argv


def sweep_agent_runs(root: Path, max_age_s: float = AGENT_RUN_MAX_AGE_S) -> int:
    """Delete run folders under `root` older than `max_age_s` (including those kept after a failure, which hold
    the user text in `prompt.md`). Loose files are left untouched. Returns the number removed."""
    root = Path(root)
    if not root.is_dir():
        return 0
    removed = 0
    now = time.time()
    for child in root.iterdir():
        try:
            if (not RUN_DIR_RE.match(child.name) or child.is_symlink() or not child.is_dir()
                    or now - child.stat().st_mtime <= max_age_s):
                continue
            shutil.rmtree(child)
            removed += 1
        except OSError as exc:
            log.warning("Could not remove old agent run folder %s: %s", child, exc)
    return removed


def check_init(event: dict, allowed: Sequence[str]) -> None:
    """Fail closed: `system/init` must report subscription auth (`apiKeySource: none`; the real CLI always emits it,
    so missing also fails), only tools from `allowed`, and the app's MCP server—and no others—connected. Otherwise
    raise `BrainUnavailable`."""
    source = event.get("apiKeySource", t("brain.missing_value"))
    if source != "none":
        raise BrainUnavailable(t("brain.claude_bad_api_source", source=source))
    tools = event.get("tools")
    if not isinstance(tools, list):
        raise BrainUnavailable(t("brain.claude_missing_tools_init"))
    extra = [str(tool) for tool in tools if tool not in allowed]
    if extra:
        raise BrainUnavailable(t("brain.claude_extra_tools", tools=", ".join(extra)))
    servers = event.get("mcp_servers")
    if not isinstance(servers, list) or not servers:
        raise BrainUnavailable(t("brain.claude_mcp_missing"))
    others = [str(server.get("name") if isinstance(server, dict) else server) for server in servers
              if not (isinstance(server, dict) and server.get("name") == SERVER_NAME)]
    if others:
        names = ", ".join(others)
        raise BrainUnavailable(t("brain.claude_extra_mcp", names=names))
    if any(server.get("status") != "connected" for server in servers):
        raise BrainUnavailable(t("brain.claude_mcp_missing"))


def successful_reads(log_path: Path) -> frozenset[str]:
    """Normalized URLs (both requested and final) from `read_doc` lines with `ok: true` in the tool server log.
    Blank, malformed, or unrelated lines are skipped."""
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return frozenset()
    except OSError as exc:  # without a log no reads are recorded: fail closed
        log.warning("Could not read tool log %s: %s", log_path, exc)
        return frozenset()
    found: set[str] = set()
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(entry, dict) or entry.get("tool") != "read_doc" or entry.get("ok") is not True:
            continue
        for key in ("url", "final_url"):
            value = entry.get(key)
            if isinstance(value, str) and value:
                try:
                    found.add(normalize_url(value))
                except ValueError:  # e.g. a malformed IPv6: that URL does not count
                    continue
    return frozenset(found)


def _clean_domains(domains: Sequence[str], *, allow_empty: bool = False) -> tuple[str, ...]:
    cleaned: list[str] = []
    for domain in domains:
        try:
            cleaned.append(clean_domain(domain))
        except ValueError as exc:
            raise BrainUnavailable(t("brain.claude_bad_doc_domain", error=exc)) from None
    if not cleaned and not allow_empty:
        raise BrainUnavailable(t("brain.claude_needs_doc_domain"))
    return tuple(dict.fromkeys(cleaned))


def _mcp_config(domains: Sequence[str], log_path: Path, class_config: Path | None = None) -> dict:
    """Only the `clase` server, launched with this Python by absolute path (independent of working directory) and
    without looking up programs in cwd (`NO_CWD_LOOKUP`): the Preparer's cwd is the class project."""
    env = {"COACH_DOC_DOMAINS": ",".join(domains), "COACH_TOOL_LOG": str(log_path), NO_CWD_LOOKUP: "1"}
    if class_config is not None:
        env[CLASS_CONFIG_ENV] = str(class_config)
    return {"mcpServers": {SERVER_NAME: {"command": sys.executable, "args": [str(TOOL_SERVER_PATH)], "env": env}}}


class ClaudeAgentSession:
    """A conversation with a Claude instance that only sees the app's tools and, if `tools` grants it, Claude's file
    tools within `tools.workdir`.

    Each run gets its own folder, `<root>/<name>-<8 hex>/`, containing `prompt.md`, `mcp.json`, `tools.jsonl` (the
    tool server log, fresh per session), and an empty `cwd/` (Claude's working directory when `tools.workdir` does
    not set one; the Preparer works in the class project).
    `close()` does not wait on the lock: if a send is in flight, the process is killed and that send fails with
    `BrainError`. On any failure or cancellation the process is killed and the session becomes unusable: there is no
    restart or retry—the caller decides."""

    def __init__(self, name: str, system_prompt: str, model: str, effort: str, tools: AgentTools, timeout_s: float,
                 root: Path, command: Sequence[str]) -> None:
        if not isinstance(name, str) or not NAME_RE.match(name):
            raise ValueError(f"Invalid agent run name: {name!r}")
        check_agent_tools(tools)  # before creating anything
        domains = _clean_domains(tools.doc_domains, allow_empty=tools.class_config is not None)
        self._name = name
        self._timeout_s = timeout_s
        self._lock = asyncio.Lock()
        self._closed = False
        self._failure: str | None = None
        self._init_checked = False
        self._reads_at_close: frozenset[str] | None = None
        self._event_listener: Callable[[dict], None] | None = None
        # Absolute: Claude and the tool server work in a different folder.
        self._run_dir = Path(root).absolute() / f"{name}-{uuid.uuid4().hex[:_SUFFIX_LEN]}"
        self._log_path = self._run_dir / "tools.jsonl"
        workdir = Path(tools.workdir) if tools.workdir is not None else self._run_dir / "cwd"
        self._allowed = sum(tool_names(tools), ())
        prompt_file = self._run_dir / "prompt.md"
        mcp_config = self._run_dir / "mcp.json"
        argv = agent_argv(command, model, effort, tools, mcp_config, prompt_file)
        (self._run_dir if tools.workdir is not None else workdir).mkdir(parents=True)
        try:
            prompt_file.write_text(system_prompt, encoding="utf-8")
            mcp_config.write_text(json.dumps(_mcp_config(domains, self._log_path, tools.class_config), indent=2), encoding="utf-8")
            self._log_path.touch()
            # Claude Code and its child processes do not look up programs in the working directory either, which may be a class folder.
            self._proc = _Process(argv, workdir, extra_env={NO_CWD_LOOKUP: "1"})
        except BaseException:  # no session will close it: do not leave the folder orphaned
            shutil.rmtree(self._run_dir, ignore_errors=True)
            raise

    @property
    def log_path(self) -> Path:
        return self._log_path

    def set_event_listener(self, listener: Callable[[dict], None] | None) -> None:
        self._event_listener = listener

    def _on_event(self, event: dict) -> None:
        """Runs on the `ask` thread and sees every event first. A bad `init` kills the process right here (without
        waiting for a free thread from the shared pool) and aborts the turn. Each `result` logs its token usage."""
        kind = event.get("type")
        if kind == "system" and event.get("subtype") == "init":
            try:
                check_init(event, self._allowed)
            except BaseException:
                self._proc.kill()
                raise
            self._init_checked = True
        elif kind == "result":
            usage = event.get("usage")
            if isinstance(usage, dict):
                log.info("Claude agent (%s): input tokens %s, cache creation %s, cache read %s, output %s",
                         self._name, usage.get("input_tokens"),
                         usage.get("cache_creation_input_tokens"), usage.get("cache_read_input_tokens"),
                         usage.get("output_tokens"))
        listener = self._event_listener
        if listener is not None:
            try:
                listener(event)
            except Exception:
                log.debug("Could not record Claude agent event (%s)", self._name, exc_info=True)

    async def send(self, text: str, timeout_s: float | None = None) -> str:
        timeout = self._timeout_s if timeout_s is None else timeout_s
        async with self._lock:
            if self._closed:
                raise BrainUnavailable(t("brain.claude_session_closed"))
            if self._failure is not None:
                raise BrainUnavailable(t("brain.claude_session_failed", reason=self._failure))
            try:
                reply = await asyncio.to_thread(self._proc.ask, text, timeout, self._on_event)
                if not self._init_checked:  # without a verified init we cannot know what it started with: fail closed
                    raise BrainUnavailable(t("brain.claude_no_init"))
                return reply
            except asyncio.CancelledError:
                self._failure = t("brain.cancelled")
                self._proc.kill()  # right here: the `ask` thread is still alive and the process cannot keep working
                raise
            except BaseException as exc:  # a BrainError or anything else: the process dies before propagating the error
                self._failure = str(exc) or type(exc).__name__
                await asyncio.to_thread(self._proc.kill)
                raise

    def docs_read(self) -> frozenset[str]:
        if self._reads_at_close is not None:  # after closing a clean run, its folder no longer exists
            return self._reads_at_close
        return successful_reads(self._log_path)

    async def close(self) -> None:
        """Close the process and delete the run folder; if a failure occurred, keep it for diagnostics."""
        if self._closed:
            return
        self._closed = True
        if self._lock.locked() and self._failure is None:  # a send in flight: fail and keep its folder
            self._failure = t("brain.closed_during_send")
        # Do not wait on the lock: an in-flight send fails with BrainError when the process dies.
        await asyncio.to_thread(self._proc.kill if self._lock.locked() else self._proc.close)
        if self._failure is not None:
            log.warning("Claude agent (%s) failed (%s); keeping folder for diagnosis: %s",
                        self._name, self._failure, self._run_dir)
            return
        self._reads_at_close = successful_reads(self._log_path)
        try:
            await asyncio.to_thread(shutil.rmtree, self._run_dir)
        except OSError as exc:
            log.warning("Could not remove Claude agent folder %s: %s", self._run_dir, exc)
