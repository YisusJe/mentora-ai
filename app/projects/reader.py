"""Read a project's sources (GitHub via read-only `gh`, a folder, or a summary) into a bounded text.

The text is sent to Claude to propose facts and is not saved. Source code is never read: only documentation,
dependency files, commit messages, pull requests, and the list of paths.
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Protocol
from urllib.parse import quote

from app.i18n import t

log = logging.getLogger(__name__)

PROJECT_TEXT_MAX = 60_000
GH_TIMEOUT_S = 30.0
MAX_WALK_ENTRIES = 20_000
IGNORED_DIRS = frozenset({"node_modules", "build", "dist", "out", "target", "vendor", "bin", "obj", "coverage", "Pods",
                          "DerivedData", "__pycache__", "venv", "env"})
DOC_SUFFIXES = (".md", ".mdx", ".markdown", ".mmd", ".mermaid")
DEPENDENCY_FILES = frozenset({"package.json", "build.gradle", "build.gradle.kts", "libs.versions.toml",
                              "requirements.txt", "pyproject.toml", "composer.json", "Gemfile", "go.mod",
                              "Cargo.toml", "pubspec.yaml"})
MIN_SCALED_CHARS = 200
_REPO_PART = re.compile(r"^[A-Za-z0-9_.-]+$")


@dataclass(frozen=True)
class SourceLimits:
    docs: int = 30_000
    doc_file: int = 6_000
    dependencies: int = 4_000
    dependency_file: int = 2_000
    commits: int = 3_000
    commit_count: int = 30
    commit_chars: int = 200
    prs: int = 3_000
    pr_count: int = 20
    pr_chars: int = 300
    structure: int = 4_000

    def total(self) -> int:
        """Sum of section caps: the maximum contributed by a single code source."""
        return self.docs + self.dependencies + self.commits + self.prs + self.structure

    def scaled(self, factor: float) -> SourceLimits:
        """Scale character caps by `factor` (minimum 200); counts remain unchanged."""
        char_fields = ("docs", "doc_file", "dependencies", "dependency_file", "commits", "commit_chars",
                       "prs", "pr_chars", "structure")
        values = {name: max(MIN_SCALED_CHARS, int(getattr(self, name) * factor)) for name in char_fields}
        return replace(self, **values)


class SourceError(Exception):
    """A source could not be read; `str(exc)` is the localized error message."""


class GhNotFound(SourceError):
    """GitHub returned 404."""


class Gh(Protocol):
    def get(self, path: str, raw: bool = False) -> str: ...


class GhCli:
    """Read-only GitHub client: the only command is `gh api --method GET <path>`."""

    def __init__(self, run: Callable = subprocess.run, timeout_s: float = GH_TIMEOUT_S) -> None:
        self._run = run
        self._timeout_s = timeout_s

    def get(self, path: str, raw: bool = False) -> str:
        argv = ["gh", "api", "--method", "GET"]
        if raw:
            argv += ["-H", "Accept: application/vnd.github.raw"]
        argv.append(path)
        try:
            # errors="replace": a non-UTF-8 file (e.g. a cp1252 README) is read with replacement chars instead of failing.
            done = self._run(argv, capture_output=True, timeout=self._timeout_s, encoding="utf-8", errors="replace")
        except FileNotFoundError:
            raise SourceError(t("reader.gh_missing")) from None
        except subprocess.TimeoutExpired:
            raise SourceError(t("reader.gh_timeout", timeout_s=f"{self._timeout_s:g}")) from None
        except OSError as exc:
            raise SourceError(t("reader.gh_exec_failed", error=exc)) from None
        if done.returncode == 0:
            return done.stdout or ""
        stderr = (done.stderr or "").strip()
        if done.returncode == 4 or "gh auth login" in stderr:
            raise SourceError(t("reader.gh_not_logged_in"))
        if "404" in stderr or "Not Found" in stderr:
            raise GhNotFound(stderr.splitlines()[0] if stderr else "404")
        first = stderr.splitlines()[0] if stderr else t("reader.gh_exit_code", code=done.returncode)
        raise SourceError(t("reader.gh_failed", detail=first))


def normalize_repo(text: str) -> str:
    """Return `owner/repo` from that form or a GitHub URL; raise localized `ValueError` if not a repository."""
    value = text.strip()
    value = re.sub(r"^(https?://)?(www\.)?github\.com/", "", value, flags=re.IGNORECASE)
    value = value.rstrip("/")
    if value.endswith(".git"):
        value = value[:-4]
    parts = value.split("/")
    if len(parts) != 2 or any(not _REPO_PART.match(p) or p in (".", "..") for p in parts):
        raise ValueError(t("reader.invalid_repo"))
    return value


# --- Common helpers -------------------------------------------------------------------------------------------

def _is_ignored_dir(name: str) -> bool:
    return name in IGNORED_DIRS or (name.startswith(".") and name != ".github")


def _path_ignored(path: str) -> bool:
    return any(_is_ignored_dir(part) for part in path.split("/")[:-1])


def _doc_sort_key(path: str) -> tuple:
    parts = path.split("/")
    if len(parts) == 1 and parts[0].upper().startswith("README"):
        return (0, 0 if parts[0] == "README.md" else 1, path)
    if len(parts) > 1 and parts[0].lower() == "docs":
        return (1, 0, path)
    return (2, 0, path)


def _is_doc(path: str) -> bool:
    return path.lower().endswith(DOC_SUFFIXES)


def _is_dependency(path: str) -> bool:
    return path.split("/")[-1] in DEPENDENCY_FILES


def _section(title: str, body: str) -> str:
    return f"--- {title} ---\n{body}"


def _collect(paths: list[str], fetch: Callable[[str], str | None], prefix: str, total: int, per_file: int) -> list[str]:
    """Sections `--- prefix path ---` with each file's text, capped per file and overall."""
    sections: list[str] = []
    used = 0
    for path in paths:
        remaining = total - used
        if remaining <= 0:
            break
        content = fetch(path)
        if not content or not content.strip():
            continue
        body = content.strip()[:min(per_file, remaining)]
        sections.append(_section(f"{prefix}{path}", body))
        used += len(body)
    return sections


def _one_line(text: str, limit: int) -> str:
    return " ".join(text.split())[:limit]


def _commit_section(messages: list[str], limits: SourceLimits) -> str | None:
    lines = [f"- {line}" for line in (_one_line(m, limits.commit_chars) for m in messages[:limits.commit_count]) if line]
    return _section("RECENT COMMITS", "\n".join(lines)[:limits.commits]) if lines else None


def _structure_section(paths: list[str], limits: SourceLimits) -> str | None:
    return _section("STRUCTURE", "\n".join(sorted(paths))[:limits.structure]) if paths else None


def _assemble(header: str, sections: list[str | None]) -> str:
    return "\n\n".join([header] + [s for s in sections if s])


# --- GitHub ---------------------------------------------------------------------------------------------------

def _json(gh: Gh, path: str):
    return json.loads(gh.get(path))


def read_github(gh: Gh, repo: str, limits: SourceLimits) -> str:
    try:
        info = _json(gh, f"repos/{repo}")
    except GhNotFound:
        raise SourceError(t("reader.repo_not_found", repo=repo)) from None
    except ValueError:
        raise SourceError(t("reader.repo_bad_response", repo=repo)) from None
    branch = info.get("default_branch") or "main"
    header = f"=== SOURCE: GitHub repository {repo} ==="
    if info.get("description"):
        header += f"\nDescription: {info['description']}"

    ref = quote(branch, safe="")  # a branch name with "/", "#", or "&" does not break the path
    paths: list[str] = []
    try:
        tree = _json(gh, f"repos/{repo}/git/trees/{ref}?recursive=1")
        paths = [e["path"] for e in tree.get("tree", []) if e.get("type") == "blob" and not _path_ignored(e["path"])]
    except (SourceError, ValueError, KeyError, TypeError) as exc:
        log.warning("Could not read tree for %s: %s", repo, exc)

    def fetch(path: str) -> str | None:
        try:
            return gh.get(f"repos/{repo}/contents/{quote(path)}?ref={ref}", raw=True)
        except SourceError as exc:
            log.warning("Could not read %s from %s: %s", path, repo, exc)
            return None

    docs = sorted((p for p in paths if _is_doc(p)), key=_doc_sort_key)
    deps = sorted(p for p in paths if _is_dependency(p))
    sections: list[str | None] = _collect(docs, fetch, "", limits.docs, limits.doc_file)
    dep_sections = _collect(deps, fetch, "DEPENDENCIES: ", limits.dependencies, limits.dependency_file)
    sections += dep_sections

    try:
        commits = _json(gh, f"repos/{repo}/commits?per_page={limits.commit_count}")
        sections.append(_commit_section([c["commit"]["message"] for c in commits], limits))
    except (SourceError, ValueError, KeyError, TypeError) as exc:
        log.warning("Could not read commits for %s: %s", repo, exc)
    try:
        prs = _json(gh, f"repos/{repo}/pulls?state=all&per_page={limits.pr_count}")
        lines = []
        for pr in prs[:limits.pr_count]:
            body = _one_line(pr.get("body") or "", limits.pr_chars)
            lines.append(f"- #{pr['number']} {pr['title']}" + (f": {body}" if body else ""))
        if lines:
            sections.append(_section("PULL REQUESTS", "\n".join(lines)[:limits.prs]))
    except (SourceError, ValueError, KeyError, TypeError) as exc:
        log.warning("Could not read pull requests for %s: %s", repo, exc)
    sections.append(_structure_section(paths, limits))
    return _assemble(header, sections)


# --- Folder ---------------------------------------------------------------------------------------------------

def _read_text_file(path: Path, max_bytes: int) -> str | None:
    """Beginning of a text file, or `None` if binary (a NUL byte in the first kilobyte) or unreadable."""
    try:
        with open(path, "rb") as handle:
            data = handle.read(max_bytes)
    except OSError:
        return None
    if b"\x00" in data[:1024]:
        return None
    return data.decode("utf-8", errors="replace")


def _is_link(path: str) -> bool:
    """Symbolic link or Windows junction."""
    return os.path.islink(path) or os.path.isjunction(path)


def _walk(root: Path) -> list[str]:
    """Relative paths (with `/`) of files inside `root`, excluding ignored dirs and links escaping `root`."""
    resolved_root = root.resolve()
    found: list[str] = []
    count = 0
    for current, dirs, files in os.walk(root, followlinks=False):
        # os.walk does not treat Windows junctions as links: prune them here, and directories count toward the limit too.
        dirs[:] = sorted(d for d in dirs if not _is_ignored_dir(d) and not _is_link(os.path.join(current, d)))
        count += len(dirs)
        if count > MAX_WALK_ENTRIES:
            return found
        for name in sorted(files):
            count += 1
            if count > MAX_WALK_ENTRIES:
                return found
            full = Path(current) / name
            try:
                if not full.resolve().is_relative_to(resolved_root):
                    continue
            except (OSError, RuntimeError):
                continue
            found.append(full.relative_to(root).as_posix())
    return found


def _git_messages(root: Path, limits: SourceLimits, run: Callable) -> list[str]:
    if not (root / ".git").exists():
        return []
    try:
        done = run(["git", "-C", str(root), "log", "-n", str(limits.commit_count), "--format=%s%n%b%x1e"],
                   capture_output=True, timeout=GH_TIMEOUT_S, encoding="utf-8")
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning("Could not read git history for %s: %s", root.name, exc)
        return []
    if done.returncode != 0:
        log.warning("git log failed in %s: %s", root.name, (done.stderr or "").strip()[:200])
        return []
    return [m.strip() for m in (done.stdout or "").split("\x1e") if m.strip()]


def read_folder(root: Path, limits: SourceLimits, run: Callable = subprocess.run) -> str:
    root = Path(root)
    if not root.is_dir():
        raise SourceError(t("reader.folder_missing", root=root))
    paths = _walk(root)
    binaries: set[str] = set()

    def fetch_with(max_bytes: int) -> Callable[[str], str | None]:
        def fetch(path: str) -> str | None:
            text = _read_text_file(root / path, max_bytes)
            if text is None:
                binaries.add(path)
            return text
        return fetch

    docs = sorted((p for p in paths if _is_doc(p)), key=_doc_sort_key)
    deps = sorted(p for p in paths if _is_dependency(p))
    sections: list[str | None] = _collect(docs, fetch_with(4 * limits.doc_file), "", limits.docs, limits.doc_file)
    sections += _collect(deps, fetch_with(4 * limits.dependency_file), "DEPENDENCIES: ",
                         limits.dependencies, limits.dependency_file)
    sections.append(_commit_section(_git_messages(root, limits, run), limits))
    sections.append(_structure_section([p for p in paths if p not in binaries], limits))
    return _assemble(f"=== SOURCE: folder {root.resolve().name} ===", sections)


# --- Multiple sources -----------------------------------------------------------------------------------------

@dataclass(frozen=True)
class SourceText:
    source_id: int
    text: str
    error: str | None


def limits_for(code_sources: int, summary_chars: int) -> SourceLimits:
    """Per-code-source limits so all code sources, together with summaries, fit within `PROJECT_TEXT_MAX`."""
    base = SourceLimits()
    if code_sources <= 0:
        return base
    factor = min(1.0, max(0, PROJECT_TEXT_MAX - summary_chars) / (code_sources * base.total()))
    return base if factor >= 1.0 else base.scaled(factor)


def gather_sources(sources: Sequence, gh: Gh) -> list[SourceText]:
    """One `SourceText` per source, in order. A failure in one source does not prevent reading the others."""
    code = [s for s in sources if s.kind in ("github", "folder")]
    limits = limits_for(len(code), sum(len(s.summary) for s in sources if s.kind == "summary"))
    out: list[SourceText] = []
    for source in sources:
        try:
            if source.kind == "summary":
                text = f"=== SOURCE: written summary ===\n{source.summary}"
            elif source.kind == "github":
                text = read_github(gh, normalize_repo(source.location), limits)
            elif source.kind == "folder":
                text = read_folder(Path(source.location), limits)
            else:
                raise SourceError(t("reader.unknown_source_kind", kind=source.kind))
            out.append(SourceText(source.id, text, None))
        except (SourceError, ValueError) as exc:
            out.append(SourceText(source.id, "", str(exc)))
        except Exception as exc:  # a broken source must not take down the others
            log.exception("Unexpected error reading source %s", source.id)
            out.append(SourceText(source.id, "", t("reader.unexpected_source_error", error=exc)))
    return out


def join_sources(texts: Sequence[SourceText]) -> str:
    return "\n\n".join(t.text for t in texts if t.text)[:PROJECT_TEXT_MAX]
