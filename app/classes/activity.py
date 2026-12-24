"""Live activity log (routes, questions, and class preparation) for the UI status bar and console."""
from __future__ import annotations

import asyncio
import json
import re
import threading
import time
from collections import deque
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from app.i18n import t

if TYPE_CHECKING:
    from app.store.courses import CommandEntry

MAX_LINES = 150
LINE_MAX = 240
CMD_OUTPUT_TAIL_LINES = 8
AGENT_TEXT_MAX = 160
ANSI_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])")
CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def clean_line(text: str, limit: int = LINE_MAX) -> str:
    """Strip ANSI codes and control characters, trim trailing whitespace, and truncate to `limit` characters."""
    stripped = CONTROL_RE.sub("", ANSI_RE.sub("", str(text))).rstrip()
    if len(stripped) <= limit:
        return stripped
    return f"{stripped[: limit - 1]}…"


def _primary_arg(inputs: object) -> str:
    if not isinstance(inputs, Mapping):
        return ""
    for key in ("command", "path", "file_path", "target_file", "pattern", "url"):
        val = inputs.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    pkgs = inputs.get("packages")
    if isinstance(pkgs, list) and pkgs:
        return " ".join(str(p) for p in pkgs[:5])
    return ""


def _short_agent_text(text: str) -> str:
    for raw in text.splitlines():
        line = clean_line(raw.strip(), AGENT_TEXT_MAX)
        if not line:
            continue
        if line.startswith(("{", "[", "```")):
            return ""
        return line
    return ""


def _format_tool_use(name: str, inputs: object) -> str | None:
    short = name.strip()
    if short in ("mcp__clase__read_doc", "mcp__clase__doc_links") or short.endswith(("/read_doc", "/doc_links")):
        return None
    agent_tag = t("classes.activity_agent_tag")
    if short == "mcp__clase__run" or short.endswith("/run"):
        cmd = _primary_arg(inputs)
        return f"{agent_tag} run: {cmd}" if cmd else f"{agent_tag} run"
    if short == "mcp__clase__install" or short.endswith("/install"):
        pkgs = _primary_arg(inputs)
        return f"{agent_tag} install: {pkgs}" if pkgs else f"{agent_tag} install"
    arg = _primary_arg(inputs)
    return f"{agent_tag} {short} {arg}".rstrip() if arg else f"{agent_tag} {short}"


class ActivityLog:
    """Thread-safe ring buffer holding the current stage, pages read, and cleaned lines for the UI."""

    def __init__(self, kind: str, stage: str = "init") -> None:
        self.kind = kind
        self.stage = stage
        self.docs_read = 0
        self.started_at = time.monotonic()
        self.finished = False
        self._lines: deque[str] = deque(maxlen=MAX_LINES)
        self._lock = threading.Lock()

    def _append_locked(self, line: str) -> None:
        if not line:
            return
        if self._lines and self._lines[-1] == line:
            return
        self._lines.append(line)

    def add(self, text: str) -> None:
        if not text:
            return
        parts = str(text).replace("\r", "\n").split("\n")
        with self._lock:
            for part in parts:
                cleaned = clean_line(part.strip())
                self._append_locked(cleaned)

    def add_indented(self, text: str) -> None:
        cleaned = clean_line(text)
        with self._lock:
            self._append_locked(cleaned)

    def set_stage(self, stage: str) -> None:
        with self._lock:
            self.stage = stage

    def finish(self) -> None:
        with self._lock:
            self.finished = True

    def record_doc(self, tool: str, url: str, ok: bool, seconds: float, error: str | None = None) -> None:
        line = (
            clean_line(f"✓ {tool} {url} ({seconds:.1f} s)")
            if ok
            else clean_line(f"✗ {tool} {url} ({error or 'error'})")
        )
        with self._lock:
            if tool == "read_doc" and ok:
                self.docs_read += 1
            if self.stage == "init":
                self.stage = "docs"
            self._append_locked(line)

    def record_agent_event(self, event: dict) -> None:
        if not isinstance(event, Mapping):
            return
        lines: list[str] = []
        promote_stage: str | None = None

        kind = event.get("event")
        ctype = event.get("type")
        instructor_tag = t("classes.activity_instructor_tag")
        if kind == "init" or (ctype == "system" and event.get("subtype") == "init"):
            lines.append(t("classes.activity_session_started"))
        elif ctype == "assistant":
            message = event.get("message")
            content = message.get("content") if isinstance(message, Mapping) else None
            if isinstance(content, list):
                for item in content:
                    if not isinstance(item, Mapping):
                        continue
                    item_type = item.get("type")
                    if item_type == "tool_use":
                        msg = _format_tool_use(str(item.get("name") or ""), item.get("input"))
                        if msg:
                            lines.append(msg)
                    elif item_type == "text":
                        text = _short_agent_text(str(item.get("text") or ""))
                        if text:
                            lines.append(f"{instructor_tag} {text}")
                            if self.kind in ("route", "questions", "single_class"):
                                promote_stage = "writing"
        elif kind is not None:
            tool_name = event.get("tool") or event.get("name")
            if isinstance(tool_name, str) and tool_name:
                tool_input = event.get("input") or event.get("arguments") or event.get("args")
                msg = _format_tool_use(tool_name, tool_input)
                if msg:
                    lines.append(msg)
            elif kind in ("tool_call", "tool_use", "action") and isinstance(event.get("action"), Mapping):
                action = event["action"]
                msg = _format_tool_use(str(action.get("tool") or action.get("name") or "tool"), action.get("input"))
                if msg:
                    lines.append(msg)
            elif kind in ("assistant", "message", "delta"):
                raw = event.get("content") or event.get("text")
                if not isinstance(raw, str) and isinstance(event.get("message"), Mapping):
                    raw = event["message"].get("content")
                if isinstance(raw, str):
                    text = _short_agent_text(raw)
                    if text:
                        lines.append(f"{instructor_tag} {text}")
                        if self.kind in ("route", "questions", "single_class"):
                            promote_stage = "writing"

        if not lines and not promote_stage:
            return
        with self._lock:
            if promote_stage and self.stage in ("init", "docs"):
                self.stage = promote_stage
            for line in lines:
                self._append_locked(clean_line(line))

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "active": not self.finished,
                "kind": self.kind,
                "stage": self.stage,
                "docs_read": self.docs_read,
                "elapsed_s": round(time.monotonic() - self.started_at, 1),
                "lines": list(self._lines),
            }


def tail_tools_jsonl(log_path: Path, offset: int, activity: ActivityLog) -> int:
    """Read new complete lines from `tools.jsonl` starting at `offset` and record them in `activity`."""
    try:
        with open(log_path, "rb") as handle:
            handle.seek(offset)
            chunk = handle.read()
    except OSError:
        return offset
    last_nl = chunk.rfind(b"\n")
    if last_nl < 0:
        return offset
    complete = chunk[: last_nl + 1].decode("utf-8", errors="replace")
    new_offset = offset + last_nl + 1
    for raw in complete.splitlines():
        raw = raw.strip()
        if not raw:
            continue
        try:
            entry = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(entry, dict):
            continue
        tool = str(entry.get("tool") or "")
        url = str(entry.get("url") or "")
        if not tool or not url:
            continue
        ok = entry.get("ok") is True
        try:
            seconds = float(entry.get("seconds") or 0.0)
        except (TypeError, ValueError):
            seconds = 0.0
        error = str(entry["error"]) if entry.get("error") else None
        activity.record_doc(tool, url, ok, seconds, error)
    return new_offset


async def watch_tools_log(log_path: Path | None, activity: ActivityLog, interval_s: float = 0.8) -> None:
    """Tail `tools.jsonl` in the background while the agent consults documentation."""
    if log_path is None:
        return
    offset = 0
    try:
        while True:
            await asyncio.sleep(interval_s)
            offset = await asyncio.to_thread(tail_tools_jsonl, log_path, offset, activity)
    finally:
        await asyncio.to_thread(tail_tools_jsonl, log_path, offset, activity)


def format_command_output(entry: CommandEntry) -> list[str]:
    """Format an executed command and the last cleaned lines of its output for the live console."""
    if entry.refused:
        mark = t("classes.activity_cmd_refused")
    elif entry.timed_out:
        mark = "timeout"
    elif entry.exit_code == 0:
        mark = "ok"
    elif entry.exit_code is None:
        mark = "error"
    else:
        mark = f"exit {entry.exit_code}"
    secs = round(float(entry.seconds or 0.0), 1)
    header = clean_line(f"$ {entry.detail} · {secs:g} s ({mark})")
    tail = [
        clean_line(line)
        for line in str(entry.output or "").replace("\r", "\n").splitlines()
        if clean_line(line.strip())
    ][-CMD_OUTPUT_TAIL_LINES:]
    return [header, *(f"  {line}" for line in tail)]
