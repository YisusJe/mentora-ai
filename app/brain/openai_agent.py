"""OpenAI-compatible agent session with an in-process tool-calling loop."""
from __future__ import annotations

import asyncio
import json
import logging
import math
import shutil
import time
import uuid
from collections.abc import Callable
from pathlib import Path

import httpx

from app.brain.agent_cli import NAME_RE, _SUFFIX_LEN, _clean_domains, successful_reads
from app.brain.base import AgentTools, BrainTimeout, BrainUnavailable, check_agent_tools
from app.brain.openai_api import chat_completion, extract_message_text
from app.brain.workspace_tools import WorkspaceTools
from app.classes.box import ClassBox
from app.classes.docker import DockerCli
from app.classes.docs import Fetch, http_fetch
from app.classes.tool_server import INSTALL_TOOL, SERVER_NAME, TOOLS, ToolServer, run_tool
from app.i18n import t

log = logging.getLogger(__name__)

MAX_TOOL_CALLS_PER_TURN = 20


def _to_openai_schema(mcp_tool: dict) -> tuple[str, str, dict]:
    """Convert an MCP tool definition into an OpenAI function schema with canonical `mcp__clase__` name."""
    bare = mcp_tool["name"]
    canonical = f"mcp__{SERVER_NAME}__{bare}"
    schema = {
        "type": "function",
        "function": {
            "name": canonical,
            "description": mcp_tool["description"],
            "parameters": mcp_tool["inputSchema"],
        },
    }
    return canonical, bare, schema


def _parse_tool_arguments(raw_name: str, raw_args_val: object) -> tuple[dict | None, str | None]:
    """Parse tool call arguments into a `dict`, or return an error string for model self-correction."""
    if isinstance(raw_args_val, dict):
        return raw_args_val, None
    if raw_args_val is None:
        return {}, None
    if isinstance(raw_args_val, str):
        try:
            loaded = json.loads(raw_args_val)
        except (json.JSONDecodeError, RecursionError) as exc:
            return None, f"Error: invalid JSON arguments for {raw_name}: {exc}"
        if not isinstance(loaded, dict):
            return None, f"Error: invalid JSON arguments for {raw_name}: expected a JSON object."
        return loaded, None
    return None, f"Error: invalid JSON arguments for {raw_name}: expected a JSON object."


def _normalize_tool_call(
    call: object,
    round_idx: int,
    idx: int,
    used_ids: set[str],
) -> tuple[dict, str, object]:
    """Normalize a raw OpenAI `tool_calls` entry into `(clean_call_dict, raw_name, raw_args_val)`."""
    raw_id = call.get("id") if isinstance(call, dict) else None
    candidate = raw_id.strip() if isinstance(raw_id, str) and raw_id.strip() else f"call_{round_idx}_{idx}"
    call_id = candidate
    suffix = 1
    while call_id in used_ids:
        call_id = f"{candidate}_{suffix}"
        suffix += 1
    used_ids.add(call_id)

    if not isinstance(call, dict):
        clean = {
            "id": call_id,
            "type": "function",
            "function": {"name": "", "arguments": "{}"},
        }
        return clean, "", {}

    fn = call.get("function")
    if isinstance(fn, dict):
        raw_name_val = fn.get("name")
        raw_name = raw_name_val if isinstance(raw_name_val, str) else ""
        raw_args_val = fn.get("arguments")
    else:
        raw_name = ""
        raw_args_val = "{}"

    if isinstance(raw_args_val, str):
        raw_args_str = raw_args_val
    elif raw_args_val is None:
        raw_args_str = "{}"
    else:
        raw_args_str = json.dumps(raw_args_val)

    clean = {
        "id": call_id,
        "type": "function",
        "function": {"name": raw_name, "arguments": raw_args_str},
    }
    return clean, raw_name, raw_args_val


class OpenAIAgentSession:
    """An OpenAI-compatible agent session scoped strictly to `AgentTools` via in-process `ToolServer` and `WorkspaceTools`."""

    def __init__(
        self,
        name: str,
        system_prompt: str,
        model: str,
        effort: str,
        tools: AgentTools,
        timeout_s: float,
        root: Path,
        *,
        base_url: str,
        api_key: str = "",
        max_tool_rounds: int = 40,
        transport: httpx.AsyncBaseTransport | None = None,
        fetch: Fetch | None = None,
        docker: DockerCli | None = None,
    ) -> None:
        if not isinstance(name, str) or not NAME_RE.match(name):
            raise ValueError(f"Invalid agent run name: {name!r}")
        if isinstance(timeout_s, bool) or not math.isfinite(timeout_s) or timeout_s <= 0:
            raise ValueError("timeout_s must be a finite positive number.")
        if isinstance(max_tool_rounds, bool) or not isinstance(max_tool_rounds, int) or max_tool_rounds < 1:
            raise ValueError("max_tool_rounds must be a positive integer.")

        check_agent_tools(tools)
        domains = _clean_domains(tools.doc_domains, allow_empty=tools.class_config is not None)
        box = ClassBox.read(Path(tools.class_config)) if tools.class_config is not None else None
        if docker is None and box is not None:
            docker = DockerCli(exe=box.docker_exe, app_id=box.app_id)

        self._name = name
        self._model = model
        self._effort = effort
        self._timeout_s = float(timeout_s)
        self._base_url = base_url
        self._api_key = api_key
        self._max_tool_rounds = max_tool_rounds

        self._run_dir = Path(root).absolute() / f"{name}-{uuid.uuid4().hex[:_SUFFIX_LEN]}"
        self._log_path = self._run_dir / "tools.jsonl"
        self._run_dir.mkdir(parents=True)
        try:
            self._log_path.touch()
            self._tool_server = ToolServer(
                domains,
                self._log_path,
                fetch=fetch or http_fetch,
                box=box,
                docker=docker,
            )
            self._workspace_tools = (
                WorkspaceTools(Path(tools.workdir), tools.files)
                if tools.files != "none"
                else None
            )

            mcp_defs: list[dict] = []
            if domains:
                mcp_defs.extend(TOOLS)
            if box is not None:
                mcp_defs.append(run_tool(box.run_timeout_s))
                if tools.install and box.install:
                    mcp_defs.append(INSTALL_TOOL)

            self._tool_schemas: list[dict] = []
            self._allowed_mcp: dict[str, str] = {}
            self._alias_map: dict[str, str] = {}
            for mcp_def in mcp_defs:
                canonical, bare, schema = _to_openai_schema(mcp_def)
                self._tool_schemas.append(schema)
                self._allowed_mcp[canonical] = bare
                self._alias_map[bare] = canonical

            if self._workspace_tools is not None:
                self._tool_schemas.extend(self._workspace_tools.openai_schemas())

            self._messages: list[dict] = [{"role": "system", "content": system_prompt}]
            self._used_tool_call_ids: set[str] = set()
            self._client = httpx.AsyncClient(follow_redirects=False, trust_env=False, transport=transport)
            self._lock = asyncio.Lock()
            self._closed = False
            self._failure: str | None = None
            self._init_emitted = False
            self._reads_at_close: frozenset[str] | None = None
            self._event_listener: Callable[[dict], None] | None = None
        except BaseException:
            shutil.rmtree(self._run_dir, ignore_errors=True)
            raise

    @property
    def log_path(self) -> Path:
        return self._log_path

    def set_event_listener(self, listener: Callable[[dict], None] | None) -> None:
        self._event_listener = listener

    def _emit_event(self, event: dict) -> None:
        listener = self._event_listener
        if listener is None:
            return
        try:
            listener(event)
        except Exception:
            log.debug("Could not record OpenAI agent event (%s)", self._name, exc_info=True)

    def _resolve_tool_name(self, raw_name: str) -> str | None:
        if raw_name in self._allowed_mcp:
            return raw_name
        if raw_name in self._alias_map:
            return self._alias_map[raw_name]
        if self._workspace_tools is not None and raw_name in self._workspace_tools.allowed_names:
            return raw_name
        return None

    def _dispatch_tool(self, canonical_name: str, arguments: dict) -> tuple[str, bool]:
        if canonical_name in self._allowed_mcp:
            return self._tool_server.call_tool(self._allowed_mcp[canonical_name], arguments)
        if self._workspace_tools is not None and canonical_name in self._workspace_tools.allowed_names:
            return self._workspace_tools.call(canonical_name, arguments)
        return f"Error: unknown or disallowed tool: {canonical_name}", True

    async def send(self, text: str, timeout_s: float | None = None) -> str:
        """Send a prompt and run the multi-round tool loop until the assistant gives a final reply."""
        if self._closed:
            raise BrainUnavailable(t("brain.openai_session_closed"))
        async with self._lock:
            if self._closed:
                raise BrainUnavailable(t("brain.openai_session_closed"))
            if self._failure is not None:
                raise BrainUnavailable(t("brain.openai_session_failed", reason=self._failure))

            timeout = self._timeout_s if timeout_s is None else float(timeout_s)
            if isinstance(timeout_s, bool) or not math.isfinite(timeout) or timeout <= 0:
                raise ValueError("timeout_s must be a finite positive number.")
            deadline = time.monotonic() + timeout

            if not self._init_emitted:
                self._emit_event({"event": "init"})
                self._init_emitted = True

            self._messages.append({"role": "user", "content": text})
            try:
                for round_idx in range(self._max_tool_rounds):
                    if self._closed:
                        raise BrainUnavailable(t("brain.openai_session_closed"))
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise BrainTimeout(t("brain.openai_timeout", timeout_s=f"{timeout:.0f}"))

                    message = await chat_completion(
                        self._client,
                        base_url=self._base_url,
                        api_key=self._api_key,
                        model=self._model,
                        messages=self._messages,
                        timeout_s=remaining,
                        effort=self._effort,
                        tools=self._tool_schemas,
                    )
                    if self._closed:
                        raise BrainUnavailable(t("brain.openai_session_closed"))

                    content = extract_message_text(message.get("content"))
                    raw_tool_calls = message.get("tool_calls")
                    has_tool_calls = isinstance(raw_tool_calls, list) and len(raw_tool_calls) > 0

                    if content.strip():
                        self._emit_event({"event": "assistant", "content": content})

                    if not has_tool_calls:
                        reply = content.strip()
                        if not reply:
                            raise BrainUnavailable(t("brain.openai_empty_reply"))
                        self._messages.append({"role": "assistant", "content": content})
                        return reply

                    if len(raw_tool_calls) > MAX_TOOL_CALLS_PER_TURN:
                        raise BrainUnavailable(
                            t("brain.openai_too_many_tool_calls", max_calls=MAX_TOOL_CALLS_PER_TURN)
                        )

                    normalized = [
                        _normalize_tool_call(call, round_idx, idx, self._used_tool_call_ids)
                        for idx, call in enumerate(raw_tool_calls)
                    ]
                    self._messages.append({
                        "role": "assistant",
                        "content": content,
                        "tool_calls": [clean for clean, _, _ in normalized],
                    })

                    for clean, raw_name, raw_args_val in normalized:
                        if self._closed:
                            raise BrainUnavailable(t("brain.openai_session_closed"))
                        call_id = clean["id"]
                        if deadline - time.monotonic() <= 0:
                            raise BrainTimeout(t("brain.openai_timeout", timeout_s=f"{timeout:.0f}"))

                        canonical_name = self._resolve_tool_name(raw_name)
                        if canonical_name is None:
                            result_text = f"Error: unknown or disallowed tool: {raw_name}"
                        else:
                            parsed_args, parse_error = _parse_tool_arguments(raw_name, raw_args_val)
                            if parse_error is not None or parsed_args is None:
                                result_text = parse_error or f"Error: invalid JSON arguments for {raw_name}"
                            else:
                                self._emit_event({
                                    "event": "tool_use",
                                    "name": canonical_name,
                                    "input": parsed_args,
                                })
                                result_text, _ = await asyncio.to_thread(
                                    self._dispatch_tool,
                                    canonical_name,
                                    parsed_args,
                                )

                        self._messages.append({
                            "role": "tool",
                            "tool_call_id": call_id,
                            "content": result_text,
                        })

                raise BrainUnavailable(t("brain.openai_max_tool_rounds", max_rounds=self._max_tool_rounds))
            except asyncio.CancelledError:
                if self._failure is None:
                    self._failure = t("brain.cancelled")
                raise
            except BaseException as exc:
                if self._failure is None:
                    self._failure = str(exc) or type(exc).__name__
                raise

    def docs_read(self) -> frozenset[str]:
        """Return normalized URLs of documentation pages successfully read in this session."""
        if self._reads_at_close is not None:
            return self._reads_at_close
        return successful_reads(self._log_path)

    async def close(self) -> None:
        """Close the HTTP client and remove the run folder unless the session failed."""
        if self._closed:
            return
        self._closed = True
        if self._lock.locked() and self._failure is None:
            self._failure = t("brain.closed_during_send")
        await self._client.aclose()
        if self._failure is not None:
            log.warning(
                "OpenAI agent (%s) failed (%s); keeping folder for diagnosis: %s",
                self._name,
                self._failure,
                self._run_dir,
            )
            return
        self._reads_at_close = successful_reads(self._log_path)
        try:
            await asyncio.to_thread(shutil.rmtree, self._run_dir)
        except OSError as exc:
            log.warning("Could not remove OpenAI agent folder %s: %s", self._run_dir, exc)
