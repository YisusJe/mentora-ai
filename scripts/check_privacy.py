"""Privacy, excluded-path, and English-comment auditor for public files.

Usage:
    python scripts/check_privacy.py
    python scripts/check_privacy.py --blocklist data/privacy-terms.txt --require-blocklist
"""
from __future__ import annotations

import argparse
import ast
import io
import json
import os
import re
import subprocess
import sys
import tokenize
from collections.abc import Sequence
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

PRIVACY_SELF_FILES: frozenset[str] = frozenset(
    {
        "scripts/check_privacy.py",
        "scripts/export_public.py",
        "tests/test_privacy.py",
    }
)

ALLOWED_SYNTHETIC_USERS: frozenset[str] = frozenset(
    {
        "example",
        "alice",
        "bob",
        "user",
        "evil",
        "andré",
        "<user>",
    }
)

SPANISH_RE = re.compile(r"[áéíóúñ¿¡ÁÉÍÓÚÑ]")

_HOST_USER_PATH_RE = re.compile(
    r"(?:[A-Za-z]:[/\\]+users[/\\]+|(?<![A-Za-z0-9_:])/users[/\\]+)"
    r"(<[^/\r\n<>]*>|(?:[^/\\'" + '"' + r"`\r\n<>|:*?),]+|[),]+(?![\s),.;:\]}'" + '"' + r"`!?<>|]|$))+)",
    re.IGNORECASE,
)
_PERSONAL_EMAIL_RE = re.compile(r"@(?:gmail|hotmail|outlook|yahoo)\.", re.IGNORECASE)
_URL_RE = re.compile(r"https?://[^\s\"'`()\[\]<>,;]+", re.IGNORECASE)
_EXCLUDED_REF_RE = re.compile(
    r"docs[/\\]+superpowers[/\\]+|\bspike[/\\]+",
    re.IGNORECASE,
)
_DOCS_SUBDIR_REF_RE = re.compile(
    r"(?:^|[\s\"'`(\[{=:,;./\\])docs[/\\]+([^/\\\s\"'`)\]}:,;]+)[/\\]+([^\s\"'`)\]}:,;]*)",
    re.IGNORECASE,
)
_LOCALE_FILES: frozenset[str] = frozenset(
    {
        "web/locales/en.json",
        "web/locales/es.json",
        "app/locales/en.json",
        "app/locales/es.json",
    }
)
_AUDITABLE_SUFFIXES: frozenset[str] = frozenset(
    {".py", ".yaml", ".yml", ".sql", ".json", ".md"}
)
_AUDITABLE_NAMES: frozenset[str] = frozenset(
    {"requirements.txt", "pytest.ini", ".env.example", "license", "notice"}
)
_AUDITABLE_ENGLISH_ROOT_FILES: frozenset[str] = frozenset(
    {
        "claude.md",
        "readme.md",
        "contributing.md",
        "security.md",
        "third_party_notices.md",
        "license",
        "notice",
    }
)


def _is_auditable_text_file(rel: str) -> bool:
    path = Path(rel)
    return (
        path.suffix.lower() in _AUDITABLE_SUFFIXES
        or path.name.lower() in _AUDITABLE_NAMES
    )


def load_blocklist(path: Path) -> list[str]:
    """Load non-empty, non-comment privacy terms from a local UTF-8 text file."""
    terms: list[str] = []
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        terms.append(stripped)
    return terms


def _hash_comment_portion(line: str, *, extra_openers: tuple[str, ...] = ()) -> str:
    """Return the unquoted # comment portion of a YAML, requirements.txt, or dotenv line."""
    quote: str | None = None
    openers = (":", ",", "[", "{", *extra_openers)
    i = 0
    length = len(line)
    while i < length:
        ch = line[i]
        if quote == "'":
            if ch == "'":
                if i + 1 < length and line[i + 1] == "'":
                    i += 2
                    continue
                quote = None
            i += 1
            continue
        if quote == '"':
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                quote = None
            i += 1
            continue
        if ch in ("'", '"') and (
            i == 0 or line[i - 1].isspace() or line[i - 1] in openers
        ):
            quote = ch
            i += 1
            continue
        if ch == "#" and (i == 0 or line[i - 1].isspace()):
            return line[i:]
        i += 1
    return ""


def _sql_comment_portion(line: str) -> str:
    """Return the unquoted -- comment portion of a SQL line."""
    quote: str | None = None
    i = 0
    length = len(line)
    while i < length:
        ch = line[i]
        if quote is not None:
            if ch == quote:
                if i + 1 < length and line[i + 1] == quote:
                    i += 2
                    continue
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            i += 1
            continue
        if ch == "-" and i + 1 < length and line[i + 1] == "-":
            return line[i:]
        i += 1
    return ""


def _check_python_english(rel: str, text: str) -> list[str]:
    violations: list[str] = []
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
    except (tokenize.TokenError, IndentationError) as exc:
        return [f"{rel}:1: could not tokenize Python file: {exc}"]

    for tok in tokens:
        if tok.type == tokenize.COMMENT and SPANISH_RE.search(tok.string):
            violations.append(
                f"{rel}:{tok.start[0]}: Spanish diacritic found in Python comment"
            )

    try:
        tree = ast.parse(text, filename=rel)
    except SyntaxError as exc:
        return violations + [f"{rel}:1: could not parse Python file: {exc}"]

    docstring_nodes = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
    for node in ast.walk(tree):
        if not isinstance(node, docstring_nodes):
            continue
        doc = ast.get_docstring(node, clean=False)
        if doc and SPANISH_RE.search(doc):
            line_no = node.body[0].lineno if node.body else 1
            violations.append(
                f"{rel}:{line_no}: Spanish diacritic found in Python docstring"
            )
    return violations


def _has_excluded_ref(line: str) -> bool:
    """Return True if line references docs/superpowers/, spike/, or any non-public docs/<subdir>/."""
    if _EXCLUDED_REF_RE.search(line):
        return True
    from scripts.export_public import PUBLIC_DOC_SUBDIRS, normalize_doc_subdir

    allowed = tuple(
        norm for prefix in PUBLIC_DOC_SUBDIRS if (norm := normalize_doc_subdir(prefix))
    )
    scrubbed = _URL_RE.sub(" ", line)
    for match in _DOCS_SUBDIR_REF_RE.finditer(scrubbed):
        subdir = match.group(1).lower()
        rest = match.group(2)
        if subdir == ".." or ".." in re.split(r"[/\\]+", rest):
            return True
        doc_prefix = f"docs/{subdir}/"
        if not doc_prefix.startswith(allowed):
            return True
    return False


def _check_locale_json(rel: str, text: str) -> list[str]:
    duplicates: list[str] = []

    def _no_duplicate_hook(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        obj: dict[str, Any] = {}
        for key, value in pairs:
            if key in obj:
                duplicates.append(key)
            obj[key] = value
        return obj

    try:
        data = json.loads(text, object_pairs_hook=_no_duplicate_hook)
    except json.JSONDecodeError as exc:
        return [f"{rel}:1: invalid JSON in locale file: {exc}"]
    if not isinstance(data, dict):
        return [f"{rel}:1: locale file root must be a JSON object"]

    return [
        f"{rel}:1: duplicate JSON key {key!r} in locale file" for key in duplicates
    ]


def _check_english_comments(rel: str, text: str) -> list[str]:
    display_name = Path(rel).name
    name = display_name.lower()
    suffix = Path(rel).suffix.lower()
    rel_norm = re.sub(r"/+", "/", rel.replace("\\", "/"))
    while rel_norm.startswith("./"):
        rel_norm = rel_norm[2:]
    rel_lower = rel_norm.lower()

    if suffix == ".py":
        return _check_python_english(rel, text)

    if suffix in (".yaml", ".yml") or name in ("requirements.txt", ".env.example"):
        extra_openers = ("=",) if name == ".env.example" else ()
        violations: list[str] = []
        for line_no, line in enumerate(text.splitlines(), 1):
            comment = _hash_comment_portion(line, extra_openers=extra_openers)
            if comment and SPANISH_RE.search(comment):
                violations.append(
                    f"{rel}:{line_no}: Spanish diacritic found in comment"
                )
        return violations

    if suffix == ".sql":
        violations = []
        for line_no, line in enumerate(text.splitlines(), 1):
            comment = _sql_comment_portion(line)
            if comment and SPANISH_RE.search(comment):
                violations.append(
                    f"{rel}:{line_no}: Spanish diacritic found in SQL comment"
                )
        return violations

    if (
        name == "pytest.ini"
        or rel_lower in _AUDITABLE_ENGLISH_ROOT_FILES
        or (rel_lower.startswith(".github/") and suffix == ".md")
    ):
        violations = []
        for line_no, line in enumerate(text.splitlines(), 1):
            if SPANISH_RE.search(line):
                violations.append(
                    f"{rel}:{line_no}: Spanish diacritic found in {display_name}"
                )
        return violations

    return []


def check_tree(
    root: Path,
    rel_paths: Sequence[str],
    *,
    blocklist: Sequence[str] = (),
) -> list[str]:
    """Audit repository-relative text files and return English violation messages."""
    violations: list[str] = []
    folded_terms = [(term, term.casefold()) for term in blocklist if term]

    for raw_rel in rel_paths:
        rel = raw_rel.replace("\\", "/")
        if rel.startswith("web/vendor/"):
            continue
        file_path = root / rel
        if not file_path.is_file():
            continue
        raw = file_path.read_bytes()
        if b"\x00" in raw:
            if _is_auditable_text_file(rel):
                violations.append(
                    f"{rel}:1: auditable text file contains null byte"
                )
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            if _is_auditable_text_file(rel):
                violations.append(
                    f"{rel}:1: auditable text file is not valid UTF-8: {exc}"
                )
            continue

        is_self = rel in PRIVACY_SELF_FILES
        lines = text.splitlines()

        for line_no, line in enumerate(lines, 1):
            for match in _HOST_USER_PATH_RE.finditer(line):
                user = match.group(1).strip()
                if user.lower() not in ALLOWED_SYNTHETIC_USERS:
                    violations.append(
                        f"{rel}:{line_no}: host user path detected ({match.group(0)})"
                    )
            if _PERSONAL_EMAIL_RE.search(line):
                violations.append(
                    f"{rel}:{line_no}: personal email domain detected"
                )
            if not is_self and _has_excluded_ref(line):
                violations.append(
                    f"{rel}:{line_no}: reference to excluded path detected"
                )
            folded_line = line.casefold()
            for term, term_cf in folded_terms:
                if term_cf in folded_line:
                    violations.append(
                        f"{rel}:{line_no}: blocklist term match ({term!r})"
                    )

        if rel in _LOCALE_FILES:
            violations.extend(_check_locale_json(rel, text))

        violations.extend(_check_english_comments(rel, text))

    return violations


def _is_link_or_junction(path: Path) -> bool:
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def _walk_non_git_files(root: Path) -> tuple[list[str], list[str]]:
    """Walk a non-git root fail-closed, rejecting links/junctions and excluded paths."""
    from scripts.export_public import (
        FORBIDDEN_TRACKED_PREFIXES,
        is_excluded,
        is_forbidden_dotenv,
    )

    forbidden_lower = tuple(prefix.lower() for prefix in FORBIDDEN_TRACKED_PREFIXES)
    files: list[str] = []
    violations: list[str] = []

    def _on_walk_error(exc: OSError) -> None:
        violations.append(f"{exc.filename or '.'}:1: could not walk directory: {exc}")

    for current_root, dirnames, filenames in os.walk(
        root, topdown=True, followlinks=False, onerror=_on_walk_error
    ):
        current_dir = Path(current_root)
        kept_dirs: list[str] = []
        for dirname in sorted(dirnames):
            entry = current_dir / dirname
            rel = entry.relative_to(root).as_posix().replace("\\", "/")
            if _is_link_or_junction(entry):
                violations.append(
                    f"{rel}:1: symlink or junction directory is not allowed in non-git root"
                )
                continue
            try:
                resolved = entry.resolve()
            except OSError as exc:
                violations.append(
                    f"{rel}:1: could not resolve directory in non-git root: {exc}"
                )
                continue
            if not resolved.is_relative_to(root):
                violations.append(
                    f"{rel}:1: directory resolves outside non-git root"
                )
                continue
            kept_dirs.append(dirname)
        dirnames[:] = kept_dirs

        for filename in sorted(filenames):
            entry = current_dir / filename
            rel = entry.relative_to(root).as_posix().replace("\\", "/")
            if _is_link_or_junction(entry):
                violations.append(
                    f"{rel}:1: symlink or junction file is not allowed in non-git root"
                )
                continue
            try:
                resolved = entry.resolve()
            except OSError as exc:
                violations.append(
                    f"{rel}:1: could not resolve file in non-git root: {exc}"
                )
                continue
            if not resolved.is_relative_to(root):
                violations.append(
                    f"{rel}:1: file resolves outside non-git root"
                )
                continue
            rel_lower = rel.lower()
            if (
                rel_lower.startswith(".git/")
                or is_excluded(rel)
                or is_forbidden_dotenv(rel)
                or rel_lower.startswith(forbidden_lower)
            ):
                violations.append(
                    f"{rel}:1: excluded or forbidden path present in non-git root"
                )
                continue
            files.append(rel)

    return sorted(files), violations


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint to audit public files under a git repo or non-git snapshot."""
    from scripts.export_public import public_files

    parser = argparse.ArgumentParser(
        description="Audit public files in a git repo or directory snapshot for privacy leaks and Spanish comments."
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=REPO_ROOT,
        help="Repository or snapshot root directory to audit (default: current repository).",
    )
    parser.add_argument(
        "--blocklist",
        type=Path,
        default=None,
        help="Path to local newline-delimited privacy blocklist (default: <root>/data/privacy-terms.txt).",
    )
    parser.add_argument(
        "--require-blocklist",
        action="store_true",
        help="Fail with exit code 2 if the blocklist file does not exist.",
    )
    args = parser.parse_args(argv)

    root = args.root.resolve()
    if not root.is_dir():
        print(f"Audit root is not an existing directory: {root}", file=sys.stderr)
        return 2

    blocklist_path = args.blocklist or (root / "data" / "privacy-terms.txt")
    if blocklist_path.is_file():
        terms = load_blocklist(blocklist_path)
    elif blocklist_path.exists():
        print(
            f"Privacy blocklist path is not a file: {blocklist_path}",
            file=sys.stderr,
        )
        return 2
    elif args.require_blocklist:
        print(
            f"Required privacy blocklist file not found: {blocklist_path}",
            file=sys.stderr,
        )
        return 2
    else:
        terms = []

    walk_violations: list[str] = []
    if (root / ".git").exists():
        try:
            files = public_files(root)
        except (RuntimeError, subprocess.CalledProcessError) as exc:
            print(f"Failed to enumerate public files: {exc}", file=sys.stderr)
            return 2
    else:
        files, walk_violations = _walk_non_git_files(root)

    violations = walk_violations + check_tree(root, files, blocklist=terms)
    if violations:
        for violation in violations:
            print(violation, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
