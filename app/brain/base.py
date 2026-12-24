"""Brain interface: all access to Claude goes through here."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from app.i18n import t


class BrainError(Exception):
    """Failure communicating with Claude."""


class BrainUnavailable(BrainError):
    """Claude is not responding: missing CLI, not logged in, usage limit, or crashed process."""


class BrainTimeout(BrainError):
    """Claude took longer than the configured limit."""


class BrainSession(Protocol):
    async def send(self, text: str, timeout_s: float | None = None) -> str: ...

    async def redo_last(self, text: str, timeout_s: float | None = None) -> str:
        """Replace the last exchange (message and reply) with a new one using `text`. On failure, the old one is kept."""
        ...

    async def close(self) -> None: ...


FILE_ACCESS = ("none", "read", "write")
# Files that configure Claude or Antigravity on startup in a folder (and anything inside `.claude/`,
# `.agents/`, or `.agent/`).
CONFIG_FILES = ("CLAUDE.md", "CLAUDE.local.md", ".mcp.json", "GEMINI.md", "AGENTS.md")


@dataclass(frozen=True)
class AgentTools:
    """The only tools a tool-enabled Claude can use: the app's tools (read documentation for these domains and,
    with `class_config`, run and install in the class) and, with `files`, Claude's file tools confined to
    `workdir`."""
    doc_domains: tuple[str, ...] = ()
    workdir: Path | None = None  # None: an empty folder created by the app; for the Preparer, <class>/project
    files: str = "none"  # "read": Read, Glob, and Grep; "write": also Write and Edit in ./**
    class_config: Path | None = None  # the ClassBox for run (and install); None: no commands
    install: bool = False


def config_files_in(folder: Path) -> list[str]:
    """Files in `folder` that would configure Claude or Antigravity: those in `CONFIG_FILES` and anything
    inside `.claude/`, `.agents/`, and `.agent/` (an empty directory configures nothing)."""
    found = [name for name in CONFIG_FILES if (folder / name).exists() or (folder / name).is_symlink()]
    for dotdir in (".claude", ".agents", ".agent"):
        inner = folder / dotdir
        if inner.is_symlink() or (inner.exists() and not inner.is_dir()):
            found.append(dotdir)
        elif inner.is_dir():
            found.extend(f"{dotdir}/{child.name}" for child in sorted(inner.iterdir()))
    return found


def check_agent_tools(tools: AgentTools) -> None:
    """Raise `BrainUnavailable` if the tools are invalid or the agent would start in a folder that configures it."""
    if not tools.doc_domains and tools.class_config is None:
        raise BrainUnavailable(t("brain.agent_needs_target"))
    if tools.files not in FILE_ACCESS:
        raise BrainUnavailable(t("brain.invalid_file_access", files=repr(tools.files)))
    if tools.install and tools.class_config is None:
        raise BrainUnavailable(t("brain.install_requires_class"))
    if (tools.files != "none" or tools.class_config is not None) and tools.workdir is None:
        raise BrainUnavailable(t("brain.agent_needs_workdir"))
    if tools.workdir is not None:
        workdir = Path(tools.workdir)
        if not workdir.is_absolute() or not workdir.is_dir():
            raise BrainUnavailable(t("brain.workdir_invalid"))
        try:
            found = [str(folder / name)
                     for folder in (workdir, workdir.parent) for name in config_files_in(folder)]
        except OSError as exc:  # cannot inspect the folder: do not launch anything
            raise BrainUnavailable(t("brain.workdir_check_failed", error=exc)) from None
        if found:
            raise BrainUnavailable(t("brain.workdir_has_config", files=", ".join(found)))
    if tools.class_config is not None:
        config = Path(tools.class_config)
        if not config.is_absolute() or not config.exists():
            raise BrainUnavailable(t("brain.class_config_invalid"))


class AgentSession(Protocol):
    """A conversation with a Claude instance that only sees the app's tools. If anything fails, it is not reused."""

    async def send(self, text: str, timeout_s: float | None = None) -> str: ...

    def docs_read(self) -> frozenset[str]:
        """Normalized URLs of pages read successfully: both requested and final."""
        ...

    async def close(self) -> None: ...


class Brain(Protocol):
    async def open_session(self, system_prompt: str, model: str, effort: str) -> BrainSession: ...

    async def open_agent(self, name: str, system_prompt: str, model: str, effort: str, tools: AgentTools,
                         timeout_s: float) -> AgentSession: ...
