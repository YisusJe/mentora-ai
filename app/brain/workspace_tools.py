"""Workdir-confined file tools (`Read`, `Glob`, `Grep`, `Write`, `Edit`) for OpenAI-compatible agents."""
from __future__ import annotations

import json
import math
import os
import re
import secrets
import stat
import subprocess
import sys
from pathlib import Path

from app.brain.base import CONFIG_FILES
from app.classes.packages import OTHER_LOCKFILES
from app.classes.workspace import is_link

READ_ONLY_TOOLS = ("Read", "Glob", "Grep")
WRITE_TOOLS = ("Write", "Edit")
MAX_FILE_BYTES = 512 * 1024
MAX_OUTPUT_CHARS = 20_000
MAX_GLOB_RESULTS = 200
MAX_GREP_MATCHES = 100
MAX_GREP_FILES = 1000
MAX_GREP_BYTES = 4 * 1024 * 1024
MAX_GREP_PATTERN_CHARS = 300
MAX_GREP_UNBOUNDED_QUANTIFIERS = 5
GREP_TIMEOUT_S = 2.0
READ_DEFAULT_LIMIT = 200

FORBIDDEN_WRITE_NAMES: frozenset[str] = frozenset(
    name.lower()
    for name in (
        ".npmrc",
        ".vscode",
        ".devcontainer",
        ".claude",
        ".agents",
        ".agent",
        "node_modules",
        "package-lock.json",
        *CONFIG_FILES,
        *OTHER_LOCKFILES,
    )
)

_WIN_DEVICE_NAMES: frozenset[str] = frozenset(
    {"con", "prn", "aux", "nul", "conin$", "conout$", "clock$"}
    | {f"com{i}" for i in range(0, 10)}
    | {f"lpt{i}" for i in range(0, 10)}
)

_OUTPUT_TRUNCATED_SUFFIX = "\n... (output truncated)"


def _has_control_chars(text: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F or 0x80 <= ord(ch) <= 0x9F for ch in text)


def _validate_components(parts: tuple[str, ...] | list[str]) -> None:
    for comp in parts:
        if comp in ("", ".", ".."):
            continue
        if comp.endswith((" ", ".")):
            raise ValueError("Path components cannot end with a space or dot.")
        base = comp.split(".")[0].rstrip(" ").lower()
        if base in _WIN_DEVICE_NAMES:
            raise ValueError("Reserved device names are not allowed in workspace paths.")


def _is_forbidden_write(rel_path: Path) -> bool:
    return any(part.lower() in FORBIDDEN_WRITE_NAMES for part in rel_path.parts)


def _resolve_workdir(workdir: Path) -> Path:
    workdir_path = Path(workdir)
    if not os.path.lexists(workdir_path) or is_link(workdir_path) or not workdir_path.is_dir():
        raise ValueError("Workspace directory does not exist, is a link, or is not a directory.")
    return workdir_path.resolve(strict=True)


def _verify_no_links(workdir_resolved: Path, rel_path: Path) -> None:
    if is_link(workdir_resolved):
        raise ValueError("Workspace directory cannot be a link.")
    current = workdir_resolved
    for part in rel_path.parts:
        current = current / part
        if os.path.lexists(current) and is_link(current):
            raise ValueError(f"Links are not allowed in workspace paths: {rel_path.as_posix()}")


def _resolve_target(workdir: Path, raw_path: str, *, must_exist: bool = False) -> tuple[Path, Path]:
    """Resolve `raw_path` strictly inside `workdir`, returning `(workdir_resolved, target_resolved)`."""
    workdir_resolved = _resolve_workdir(workdir)
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError("Path must be a non-empty string.")
    if "\x00" in raw_path or _has_control_chars(raw_path):
        raise ValueError("Path contains NUL or control characters.")

    normalized = raw_path.replace("\\", "/")
    has_drive = len(normalized) >= 2 and normalized[0].isascii() and normalized[0].isalpha() and normalized[1] == ":"
    if has_drive:
        if len(normalized) < 3 or normalized[2] != "/":
            raise ValueError("Drive-relative paths are not allowed.")
        if ":" in normalized[3:]:
            raise ValueError("Alternate data streams or colons are not allowed in workspace paths.")
        _validate_components(normalized[3:].split("/"))
    else:
        if ":" in normalized:
            raise ValueError("Alternate data streams or colons are not allowed in workspace paths.")
        _validate_components(normalized.split("/"))

    is_abs = has_drive or normalized.startswith("/") or Path(normalized).is_absolute()
    if is_abs:
        abs_raw = Path(os.path.abspath(normalized))
        workdir_abs = Path(os.path.abspath(workdir))
        if abs_raw.is_relative_to(workdir_resolved):
            rel_lexical = abs_raw.relative_to(workdir_resolved)
        elif abs_raw.is_relative_to(workdir_abs):
            rel_lexical = abs_raw.relative_to(workdir_abs)
        else:
            raise ValueError("Path escapes the workspace directory.")
    else:
        depth = 0
        for comp in normalized.split("/"):
            if comp in ("", "."):
                continue
            if comp == "..":
                depth -= 1
                if depth < 0:
                    raise ValueError("Path escapes the workspace directory.")
            else:
                depth += 1
        joined = Path(os.path.normpath(os.path.join(str(workdir_resolved), normalized)))
        if not joined.is_relative_to(workdir_resolved):
            raise ValueError("Path escapes the workspace directory.")
        rel_lexical = joined.relative_to(workdir_resolved)

    _validate_components(rel_lexical.parts)
    _verify_no_links(workdir_resolved, rel_lexical)

    current = workdir_resolved.joinpath(*rel_lexical.parts) if rel_lexical.parts else workdir_resolved
    if must_exist and not os.path.lexists(current):
        raise ValueError(f"Path does not exist: {rel_lexical.as_posix()}")

    resolved = current.resolve(strict=must_exist)
    if not resolved.is_relative_to(workdir_resolved):
        raise ValueError("Path escapes the workspace directory.")
    return workdir_resolved, resolved


def _resolve_in_workdir(workdir: Path, raw_path: str, *, must_exist: bool = False) -> Path:
    """Resolve `raw_path` strictly inside `workdir`, rejecting traversal, links, ADS, and unsafe names."""
    return _resolve_target(workdir, raw_path, must_exist=must_exist)[1]


# --- Linear iterative glob matcher (no regex backtracking) ------------------------------------------------

_SegmentToken = tuple[str, object]


def _tokenize_segment(segment: str) -> list[_SegmentToken]:
    tokens: list[_SegmentToken] = []
    i = 0
    n = len(segment)
    while i < n:
        ch = segment[i]
        if ch == "*":
            while i + 1 < n and segment[i + 1] == "*":
                i += 1
            if not tokens or tokens[-1][0] != "star":
                tokens.append(("star", None))
        elif ch == "?":
            tokens.append(("q", None))
        elif ch == "[":
            end = segment.find("]", i + 1)
            if end == -1 or end == i + 1:
                raise ValueError("Invalid character class in glob pattern.")
            body = segment[i + 1 : end]
            negate = False
            if body[0] in ("!", "^"):
                negate = True
                body = body[1:]
                if not body:
                    raise ValueError("Invalid character class in glob pattern.")
            chars: set[str] = set()
            ranges: list[tuple[str, str]] = []
            j = 0
            while j < len(body):
                if j + 2 < len(body) and body[j + 1] == "-":
                    ranges.append((body[j], body[j + 2]))
                    j += 3
                else:
                    chars.add(body[j])
                    j += 1
            tokens.append(("cls", (negate, chars, ranges)))
            i = end
        else:
            tokens.append(("lit", ch))
        i += 1
    return tokens


def _token_matches(token: _SegmentToken, ch: str) -> bool:
    kind, data = token
    if kind == "q":
        return True
    if kind == "lit":
        return ch == data
    if kind == "cls":
        negate, chars, ranges = data  # type: ignore[misc]
        hit = ch in chars or any(lo <= ch <= hi for lo, hi in ranges)
        return (not hit) if negate else hit
    return False


def _match_segment_tokens(tokens: list[_SegmentToken], text: str) -> bool:
    pi = 0
    ti = 0
    star_pi = -1
    star_ti = 0
    n_pat = len(tokens)
    n_txt = len(text)
    while ti < n_txt:
        if pi < n_pat and tokens[pi][0] == "star":
            star_pi = pi
            star_ti = ti
            pi += 1
        elif pi < n_pat and _token_matches(tokens[pi], text[ti]):
            pi += 1
            ti += 1
        elif star_pi != -1:
            pi = star_pi + 1
            star_ti += 1
            ti = star_ti
        else:
            return False
    while pi < n_pat and tokens[pi][0] == "star":
        pi += 1
    return pi == n_pat


def _compile_glob(pattern: str) -> list[str | list[_SegmentToken]]:
    cleaned = pattern.replace("\\", "/").lstrip("/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    raw_segs = [seg for seg in cleaned.split("/") if seg and seg != "."]
    if any(seg == ".." for seg in raw_segs):
        raise ValueError("Glob pattern cannot contain '..'.")
    compiled: list[str | list[_SegmentToken]] = []
    for seg in raw_segs:
        if seg == "**":
            if compiled and compiled[-1] == "**":
                continue
            compiled.append("**")
        else:
            compiled.append(_tokenize_segment(seg))
    if not compiled:
        raise ValueError("Glob pattern must not be empty.")
    return compiled


def _match_glob_segments(compiled: list[str | list[_SegmentToken]], path_segs: tuple[str, ...]) -> bool:
    pi = 0
    ti = 0
    star_pi = -1
    star_ti = 0
    n_pat = len(compiled)
    n_txt = len(path_segs)
    while ti < n_txt:
        if pi < n_pat and compiled[pi] == "**":
            star_pi = pi
            star_ti = ti
            pi += 1
        elif pi < n_pat and compiled[pi] != "**" and _match_segment_tokens(compiled[pi], path_segs[ti]):  # type: ignore[arg-type]
            pi += 1
            ti += 1
        elif star_pi != -1:
            pi = star_pi + 1
            star_ti += 1
            ti = star_ti
        else:
            return False
    while pi < n_pat and compiled[pi] == "**":
        pi += 1
    return pi == n_pat


# --- Regex ReDoS guard & isolated worker ------------------------------------------------------------------

_BRACE_QUANT_RE = re.compile(r"\{(?:(\d+),(\d*)|,(\d+)|(\d+))\}")
_INLINE_FLAG_GROUP_RE = re.compile(r"\(\?[aiLmsux]+(?:-[imsx]+)?:")
_INLINE_GLOBAL_FLAG_RE = re.compile(r"\(\?[aiLmsux]+(?:-[imsx]+)?(?=\))")

_GREP_WORKER_CODE = (
    "import json, re, sys\n"
    "payload = json.loads(sys.stdin.read())\n"
    "flags = re.IGNORECASE if payload.get('ignore_case') else 0\n"
    "regex = re.compile(payload['pattern'], flags)\n"
    "max_matches = int(payload['max_matches'])\n"
    "max_chars = int(payload['max_output_chars'])\n"
    "matches = []\n"
    "truncated_count = False\n"
    "total_chars = 0\n"
    "for rel_posix, text in payload['files']:\n"
    "    for line_no, line in enumerate(text.splitlines(), start=1):\n"
    "        if regex.search(line):\n"
    "            if len(matches) >= max_matches:\n"
    "                truncated_count = True\n"
    "                break\n"
    "            entry = f'{rel_posix}:{line_no}:{line}'\n"
    "            matches.append(entry)\n"
    "            total_chars += len(entry) + 1\n"
    "            if total_chars > max_chars + 1024:\n"
    "                truncated_count = True\n"
    "                break\n"
    "    if truncated_count:\n"
    "        break\n"
    "sys.stdout.write(json.dumps({'matches': matches, 'truncated_count': truncated_count, 'total_matches': len(matches)}))\n"
)


def _check_safe_regex(pattern: str) -> None:
    """Reject overly long regexes, backreferences, inline comments, nested quantifiers, and too many unbounded quantifiers."""
    if len(pattern) > MAX_GREP_PATTERN_CHARS:
        raise ValueError(f"Regex pattern exceeds {MAX_GREP_PATTERN_CHARS} characters.")
    stack: list[dict[str, bool]] = []
    i = 0
    n = len(pattern)
    in_class = False
    unbounded_count = 0
    while i < n:
        ch = pattern[i]
        if ch == "\\":
            nxt = pattern[i + 1] if i + 1 < n else ""
            if not in_class and (nxt in "123456789" or pattern.startswith("\\g<", i)):
                raise ValueError("Backreferences are not allowed in grep patterns.")
            i += 2
            continue
        if in_class:
            if ch == "]":
                in_class = False
            i += 1
            continue
        if ch == "[":
            in_class = True
            i += 1
            if i < n and pattern[i] == "^":
                i += 1
            if i < n and pattern[i] == "]":
                i += 1
            continue
        if ch == "(":
            stack.append({"has_quant": False, "has_alt": False})
            if i + 1 < n and pattern[i + 1] == "?":
                if pattern.startswith("(?#", i):
                    raise ValueError("Inline regex comments are not allowed in grep patterns.")
                if pattern.startswith("(?P=", i):
                    raise ValueError("Backreferences are not allowed in grep patterns.")
                if pattern.startswith(("(?<=", "(?<!"), i):
                    i += 4
                    continue
                if pattern.startswith(("(?:", "(?=", "(?!"), i):
                    i += 3
                    continue
                if pattern.startswith("(?P<", i):
                    gt = pattern.find(">", i + 4)
                    i = (gt + 1) if gt != -1 else (i + 4)
                    continue
                m_flags = _INLINE_FLAG_GROUP_RE.match(pattern, i)
                if m_flags:
                    i = m_flags.end()
                    continue
                m_global = _INLINE_GLOBAL_FLAG_RE.match(pattern, i)
                if m_global:
                    i = m_global.end()
                    continue
                i += 2
                continue
        elif ch == ")":
            if stack:
                frame = stack.pop()
                nxt = pattern[i + 1] if i + 1 < n else ""
                has_trailing_quant = nxt in ("+", "*", "?") or bool(_BRACE_QUANT_RE.match(pattern, i + 1))
                if has_trailing_quant and (frame["has_quant"] or frame["has_alt"]):
                    raise ValueError("Regex pattern contains nested quantifiers or quantified alternation.")
                if stack:
                    if frame["has_quant"] or has_trailing_quant:
                        stack[-1]["has_quant"] = True
                    if frame["has_alt"]:
                        stack[-1]["has_alt"] = True
        elif ch == "|":
            if stack:
                stack[-1]["has_alt"] = True
        elif ch == "{":
            m_brace = _BRACE_QUANT_RE.match(pattern, i)
            if m_brace:
                if m_brace.group(1) is not None and m_brace.group(2) == "":
                    unbounded_count += 1
                    if unbounded_count > MAX_GREP_UNBOUNDED_QUANTIFIERS:
                        raise ValueError(
                            f"Regex pattern exceeds {MAX_GREP_UNBOUNDED_QUANTIFIERS} unbounded quantifiers."
                        )
                if stack:
                    stack[-1]["has_quant"] = True
                i = m_brace.end()
                if i < n and pattern[i] in ("?", "+"):
                    i += 1
                continue
        elif ch in ("*", "+", "?"):
            if ch in ("*", "+"):
                unbounded_count += 1
                if unbounded_count > MAX_GREP_UNBOUNDED_QUANTIFIERS:
                    raise ValueError(
                        f"Regex pattern exceeds {MAX_GREP_UNBOUNDED_QUANTIFIERS} unbounded quantifiers."
                    )
            if stack:
                stack[-1]["has_quant"] = True
            if i + 1 < n and pattern[i + 1] in ("?", "+"):
                i += 1
        i += 1


# --- Output and file I/O helpers --------------------------------------------------------------------------

def _cap_output(text: str, *, suffix: str = "") -> str:
    if suffix:
        if len(text) + len(suffix) <= MAX_OUTPUT_CHARS:
            return text + suffix
        keep = max(0, MAX_OUTPUT_CHARS - len(suffix))
        return text[:keep] + suffix
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    keep = max(0, MAX_OUTPUT_CHARS - len(_OUTPUT_TRUNCATED_SUFFIX))
    return text[:keep] + _OUTPUT_TRUNCATED_SUFFIX


def _extract_file_path(arguments: dict) -> object:
    path = arguments.get("file_path")
    if path is None:
        path = arguments.get("path")
    return path


def _read_utf8_text(target: Path) -> str:
    if is_link(target):
        raise ValueError("Links are not allowed in workspace paths.")
    try:
        lstat_res = os.lstat(target)
    except OSError as exc:
        raise ValueError(f"Cannot inspect file: {exc}") from exc
    if not stat.S_ISREG(lstat_res.st_mode):
        raise ValueError("Target path is not a regular file.")
    if lstat_res.st_nlink > 1:
        raise ValueError("Hardlinked files are not allowed.")
    if lstat_res.st_size > MAX_FILE_BYTES:
        raise ValueError(f"File exceeds the {MAX_FILE_BYTES} byte limit ({lstat_res.st_size} bytes).")

    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(target, flags)
    except OSError as exc:
        raise ValueError(f"Cannot open file: {exc}") from exc

    try:
        fstat_res = os.fstat(fd)
        if not stat.S_ISREG(fstat_res.st_mode):
            raise ValueError("Target path is not a regular file.")
        if fstat_res.st_nlink > 1:
            raise ValueError("Hardlinked files are not allowed.")
        if fstat_res.st_size > MAX_FILE_BYTES:
            raise ValueError(f"File exceeds the {MAX_FILE_BYTES} byte limit ({fstat_res.st_size} bytes).")
        with os.fdopen(fd, "rb") as handle:
            fd = -1  # owned by handle now
            raw_bytes = handle.read(MAX_FILE_BYTES + 1)
    finally:
        if fd != -1:
            os.close(fd)

    if len(raw_bytes) > MAX_FILE_BYTES:
        raise ValueError(f"File exceeds the {MAX_FILE_BYTES} byte limit ({len(raw_bytes)} bytes).")
    if b"\x00" in raw_bytes:
        raise ValueError("Cannot operate on binary file (NUL bytes detected).")
    try:
        return raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("File is not valid UTF-8.") from exc


def _atomic_write_bytes(workdir_resolved: Path, target: Path, rel: Path, encoded: bytes) -> None:
    _verify_no_links(workdir_resolved, rel)
    if os.path.lexists(target):
        if is_link(target):
            raise ValueError(f"Refusing to write through link '{rel.as_posix()}'.")
        st = os.lstat(target)
        if stat.S_ISDIR(st.st_mode):
            raise ValueError(f"Target path '{rel.as_posix()}' is a directory.")
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"Target path '{rel.as_posix()}' is not a regular file.")
        if st.st_nlink > 1:
            raise ValueError(f"Refusing to write to hardlinked file '{rel.as_posix()}'.")

    tmp_name = f".workspace_tmp_{os.getpid()}_{secrets.token_hex(8)}"
    tmp_path = target.parent / tmp_name
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(tmp_path, flags, 0o600)
    try:
        tmp_stat = os.fstat(fd)
        if not stat.S_ISREG(tmp_stat.st_mode) or tmp_stat.st_nlink > 1:
            raise ValueError("Temporary file check failed.")
        with os.fdopen(fd, "wb") as handle:
            fd = -1  # owned by handle now
            handle.write(encoded)
        _verify_no_links(workdir_resolved, rel)
        if os.path.lexists(target):
            st_after = os.lstat(target)
            if is_link(target) or not stat.S_ISREG(st_after.st_mode) or st_after.st_nlink > 1:
                raise ValueError(f"Target '{rel.as_posix()}' changed unsafely before commit.")
        os.replace(tmp_path, target)
    except BaseException:
        if fd != -1:
            os.close(fd)
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


class WorkspaceTools:
    """Sandboxed file tools exposed to OpenAI-compatible agents according to `files_mode`."""

    def __init__(self, workdir: Path, files_mode: str, *, grep_timeout_s: float = GREP_TIMEOUT_S) -> None:
        if files_mode not in ("read", "write"):
            raise ValueError(f"Invalid files_mode: {files_mode!r}")
        if (
            isinstance(grep_timeout_s, bool)
            or not isinstance(grep_timeout_s, (int, float))
            or not math.isfinite(grep_timeout_s)
            or grep_timeout_s <= 0
        ):
            raise ValueError(f"Invalid grep_timeout_s: {grep_timeout_s!r}")
        self._workdir = Path(workdir)
        self._files_mode = files_mode
        self._grep_timeout_s = float(grep_timeout_s)
        self._allowed: tuple[str, ...] = (
            READ_ONLY_TOOLS if files_mode == "read" else READ_ONLY_TOOLS + WRITE_TOOLS
        )

    @property
    def allowed_names(self) -> tuple[str, ...]:
        return self._allowed

    def openai_schemas(self) -> list[dict]:
        """Return OpenAI tool definitions for all tools allowed in this mode."""
        all_schemas = {
            "Read": {
                "type": "function",
                "function": {
                    "name": "Read",
                    "description": "Read a UTF-8 text file inside the workspace with 1-based line numbers.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "file_path": {"type": "string", "description": "File path inside the workspace."},
                            "offset": {"type": "integer", "description": "1-based starting line number (default 1)."},
                            "limit": {
                                "type": "integer",
                                "description": f"Maximum lines to read (default {READ_DEFAULT_LIMIT}).",
                            },
                        },
                        "required": ["file_path"],
                    },
                },
            },
            "Glob": {
                "type": "function",
                "function": {
                    "name": "Glob",
                    "description": "Find files matching a glob pattern (supports **) inside the workspace.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "pattern": {"type": "string", "description": "Glob pattern to match files."},
                            "path": {"type": "string", "description": "Directory to search (default '.')."},
                        },
                        "required": ["pattern"],
                    },
                },
            },
            "Grep": {
                "type": "function",
                "function": {
                    "name": "Grep",
                    "description": "Search UTF-8 text files inside the workspace using a regular expression.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "pattern": {"type": "string", "description": "Regular expression pattern."},
                            "path": {"type": "string", "description": "File or directory to search (default '.')."},
                            "glob": {"type": "string", "description": "Optional glob filter on relative path or name."},
                            "ignore_case": {"type": "boolean", "description": "Case-insensitive search (default false)."},
                        },
                        "required": ["pattern"],
                    },
                },
            },
            "Write": {
                "type": "function",
                "function": {
                    "name": "Write",
                    "description": "Create or overwrite a UTF-8 text file inside the workspace.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "file_path": {"type": "string", "description": "Target file path inside the workspace."},
                            "content": {"type": "string", "description": "UTF-8 file content to write."},
                        },
                        "required": ["file_path", "content"],
                    },
                },
            },
            "Edit": {
                "type": "function",
                "function": {
                    "name": "Edit",
                    "description": "Replace exact text in an existing UTF-8 file inside the workspace.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "file_path": {"type": "string", "description": "Target file path inside the workspace."},
                            "old_string": {"type": "string", "description": "Exact non-empty text to replace."},
                            "new_string": {"type": "string", "description": "Replacement text."},
                            "replace_all": {
                                "type": "boolean",
                                "description": "Replace all occurrences instead of requiring a unique match.",
                            },
                        },
                        "required": ["file_path", "old_string", "new_string"],
                    },
                },
            },
        }
        return [all_schemas[name] for name in self._allowed]

    def call(self, name: str, arguments: dict) -> tuple[str, bool]:
        """Execute an allowed workspace tool and return `(text, is_error)` without raising."""
        if not isinstance(name, str) or name not in self._allowed:
            return f"Tool '{name}' is not allowed in this session.", True
        if not isinstance(arguments, dict):
            return "Tool arguments must be a JSON object.", True
        handlers = {
            "Read": self._read,
            "Glob": self._glob,
            "Grep": self._grep,
            "Write": self._write,
            "Edit": self._edit,
        }
        try:
            return handlers[name](arguments)
        except Exception as exc:
            return f"Error: {exc}", True

    def _read(self, arguments: dict) -> tuple[str, bool]:
        raw_path = _extract_file_path(arguments)
        offset = arguments.get("offset", 1)
        limit = arguments.get("limit", READ_DEFAULT_LIMIT)
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 1:
            return "`offset` must be an integer >= 1.", True
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            return "`limit` must be an integer >= 1.", True

        workdir_resolved, target = _resolve_target(self._workdir, raw_path, must_exist=True)  # type: ignore[arg-type]
        _verify_no_links(workdir_resolved, target.relative_to(workdir_resolved))
        if target.is_dir():
            return "Target path is a directory.", True
        text = _read_utf8_text(target)
        if text == "":
            if offset > 1:
                return f"Offset {offset} is past end of file (0 lines).", True
            return "(empty file)", False
        lines = text.splitlines()
        if offset > len(lines):
            return f"Offset {offset} is past end of file ({len(lines)} lines).", True
        selected = lines[offset - 1 : offset - 1 + limit]
        formatted_lines: list[str] = []
        total_chars = 0
        for line_no, line in enumerate(selected, start=offset):
            entry = f"{line_no}\t{line}"
            formatted_lines.append(entry)
            total_chars += len(entry) + (1 if len(formatted_lines) > 1 else 0)
            if total_chars > MAX_OUTPUT_CHARS:
                break
        return _cap_output("\n".join(formatted_lines)), False

    def _write(self, arguments: dict) -> tuple[str, bool]:
        raw_path = _extract_file_path(arguments)
        content = arguments.get("content")
        if not isinstance(content, str):
            return "`content` must be a string.", True
        encoded = content.encode("utf-8")
        if len(encoded) > MAX_FILE_BYTES:
            return f"Content exceeds the {MAX_FILE_BYTES} byte limit ({len(encoded)} bytes).", True

        workdir_resolved, target = _resolve_target(self._workdir, raw_path, must_exist=False)  # type: ignore[arg-type]
        rel = target.relative_to(workdir_resolved)
        if not rel.parts:
            return "Cannot overwrite the workspace root directory.", True
        if _is_forbidden_write(rel):
            return f"Writing to '{rel.as_posix()}' is forbidden.", True

        target.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_bytes(workdir_resolved, target, rel, encoded)
        return f"Wrote {len(encoded)} bytes to {rel.as_posix()}.", False

    def _edit(self, arguments: dict) -> tuple[str, bool]:
        raw_path = _extract_file_path(arguments)
        old_string = arguments.get("old_string")
        new_string = arguments.get("new_string")
        replace_all = arguments.get("replace_all", False)
        if not isinstance(old_string, str) or not old_string:
            return "`old_string` must be a non-empty string.", True
        if not isinstance(new_string, str):
            return "`new_string` must be a string.", True
        if not isinstance(replace_all, bool):
            return "`replace_all` must be a boolean.", True

        workdir_resolved, target = _resolve_target(self._workdir, raw_path, must_exist=True)  # type: ignore[arg-type]
        rel = target.relative_to(workdir_resolved)
        if not rel.parts or _is_forbidden_write(rel):
            return f"Editing '{rel.as_posix()}' is forbidden.", True
        _verify_no_links(workdir_resolved, rel)
        if target.is_dir():
            return f"Target path '{rel.as_posix()}' is a directory.", True

        text = _read_utf8_text(target)
        count = text.count(old_string)
        if count == 0:
            return f"`old_string` not found in {rel.as_posix()}.", True
        if count > 1 and not replace_all:
            return f"Found {count} occurrences in {rel.as_posix()}; set replace_all=true or give more context.", True

        updated = text.replace(old_string, new_string) if replace_all else text.replace(old_string, new_string, 1)
        encoded = updated.encode("utf-8")
        if len(encoded) > MAX_FILE_BYTES:
            return f"Edited file would exceed the {MAX_FILE_BYTES} byte limit ({len(encoded)} bytes).", True
        _atomic_write_bytes(workdir_resolved, target, rel, encoded)
        replaced = count if replace_all else 1
        return f"Replaced {replaced} occurrence(s) in {rel.as_posix()}.", False

    def _glob(self, arguments: dict) -> tuple[str, bool]:
        pattern = arguments.get("pattern")
        if not isinstance(pattern, str) or not pattern.strip():
            return "`pattern` must be a non-empty string.", True
        if "\x00" in pattern or _has_control_chars(pattern):
            return "`pattern` contains invalid control characters.", True

        raw_dir = arguments.get("path", ".")
        if raw_dir is None:
            raw_dir = "."
        workdir_resolved, base_dir = _resolve_target(self._workdir, raw_dir, must_exist=True)  # type: ignore[arg-type]
        if not base_dir.is_dir():
            return "`path` must be a directory.", True

        compiled = _compile_glob(pattern)
        matches: list[str] = []
        truncated = False
        for root, dirs, files in os.walk(base_dir, followlinks=False):
            root_path = Path(root)
            dirs[:] = sorted(d for d in dirs if d.lower() != "node_modules" and not is_link(root_path / d))
            for fname in sorted(files):
                fpath = root_path / fname
                if is_link(fpath):
                    continue
                rel_to_base = fpath.relative_to(base_dir).parts
                if _match_glob_segments(compiled, rel_to_base):
                    if len(matches) >= MAX_GLOB_RESULTS:
                        truncated = True
                        break
                    matches.append(fpath.relative_to(workdir_resolved).as_posix())
            if truncated:
                break

        matches.sort()
        if not matches:
            return "(no matching files)", False
        suffix = f"\n... (truncated at {MAX_GLOB_RESULTS} results)" if truncated else ""
        return _cap_output("\n".join(matches), suffix=suffix), False

    def _grep(self, arguments: dict) -> tuple[str, bool]:
        pattern = arguments.get("pattern")
        if not isinstance(pattern, str) or not pattern:
            return "`pattern` must be a non-empty string.", True
        ignore_case = arguments.get("ignore_case", False)
        if not isinstance(ignore_case, bool):
            return "`ignore_case` must be a boolean.", True

        glob_filter = arguments.get("glob")
        compiled_glob: list[str | list[_SegmentToken]] | None = None
        glob_has_slash = False
        if glob_filter is not None:
            if not isinstance(glob_filter, str) or not glob_filter.strip():
                return "`glob` must be a non-empty string when provided.", True
            if "\x00" in glob_filter or _has_control_chars(glob_filter):
                return "`glob` contains invalid control characters.", True
            norm_glob = glob_filter.replace("\\", "/")
            glob_has_slash = "/" in norm_glob
            compiled_glob = _compile_glob(norm_glob)

        _check_safe_regex(pattern)
        try:
            re.compile(pattern, re.IGNORECASE if ignore_case else 0)
        except re.error as exc:
            return f"Invalid regular expression: {exc}", True

        raw_path = arguments.get("path", ".")
        if raw_path is None:
            raw_path = "."
        workdir_resolved, target = _resolve_target(self._workdir, raw_path, must_exist=True)  # type: ignore[arg-type]

        collected_files: list[list[str]] = []
        truncated_scan = False
        files_scanned = 0
        bytes_scanned = 0

        def collect_file(fpath: Path) -> None:
            nonlocal truncated_scan, files_scanned, bytes_scanned
            if is_link(fpath):
                return
            rel_path = fpath.relative_to(workdir_resolved)
            rel_posix = rel_path.as_posix()
            if compiled_glob is not None:
                matched_glob = _match_glob_segments(compiled_glob, rel_path.parts) or (
                    not glob_has_slash and _match_glob_segments(compiled_glob, (fpath.name,))
                )
                if not matched_glob:
                    return
            if files_scanned >= MAX_GREP_FILES or bytes_scanned >= MAX_GREP_BYTES:
                truncated_scan = True
                return
            files_scanned += 1
            try:
                text = _read_utf8_text(fpath)
            except ValueError:
                return
            text_bytes = len(text.encode("utf-8"))
            if bytes_scanned + text_bytes > MAX_GREP_BYTES:
                truncated_scan = True
                return
            bytes_scanned += text_bytes
            collected_files.append([rel_posix, text])

        if target.is_dir():
            for root, dirs, files in os.walk(target, followlinks=False):
                root_path = Path(root)
                dirs[:] = sorted(
                    d for d in dirs if d.lower() not in ("node_modules", ".git") and not is_link(root_path / d)
                )
                for fname in sorted(files):
                    collect_file(root_path / fname)
                    if truncated_scan:
                        break
                if truncated_scan:
                    break
        else:
            collect_file(target)

        if not collected_files:
            if truncated_scan:
                return "No matches found (search truncated due to file/byte limit).", False
            return "(no matches)", False

        worker_env = {
            "NoDefaultCurrentDirectoryInExePath": "1",
            **{k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ},
        }
        worker_cwd = str(Path.home() if Path.home().is_dir() else Path(sys.executable).parent)
        payload = json.dumps(
            {
                "pattern": pattern,
                "ignore_case": ignore_case,
                "max_matches": MAX_GREP_MATCHES,
                "max_output_chars": MAX_OUTPUT_CHARS,
                "files": collected_files,
            }
        ).encode("utf-8")

        proc = subprocess.Popen(
            [sys.executable, "-I", "-c", _GREP_WORKER_CODE],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=worker_env,
            cwd=worker_cwd,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        try:
            stdout_bytes, _ = proc.communicate(payload, timeout=self._grep_timeout_s)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            return "Error: grep timed out.", True

        if proc.returncode != 0 or len(stdout_bytes) > MAX_GREP_BYTES:
            return "Error: grep worker failed.", True
        try:
            result = json.loads(stdout_bytes.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return "Error: grep worker returned invalid output.", True
        if not isinstance(result, dict) or not isinstance(result.get("matches"), list):
            return "Error: grep worker returned malformed output.", True

        matches = [m for m in result["matches"] if isinstance(m, str)]
        truncated_count = bool(result.get("truncated_count"))

        if not matches:
            if truncated_scan:
                return "No matches found (search truncated due to file/byte limit).", False
            return "No matches found.", False

        suffix = ""
        if truncated_count:
            suffix = f"\n... (truncated at {MAX_GREP_MATCHES} matches)"
        elif truncated_scan:
            suffix = "\n... (search truncated due to file/byte limit)"
        return _cap_output("\n".join(matches), suffix=suffix), False
