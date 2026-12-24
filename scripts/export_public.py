"""Export the public, history-free source tree and run privacy guardrails.

Usage:
    python scripts/export_public.py --dry-run
    python scripts/export_public.py --out ../public-export
    python scripts/export_public.py --dry-run --blocklist data/privacy-terms.txt --require-blocklist
"""
from __future__ import annotations

import argparse
import posixpath
import re
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path, PurePosixPath

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

PUBLIC_EXCLUDES: tuple[str, ...] = (
    "docs/superpowers/",
    "spike/",
    ".superpowers/",
    ".claude/",
    ".worktrees/",
    ".tools/",
    "data/",
)

PUBLIC_DOC_SUBDIRS: tuple[str, ...] = ("docs/screenshots/",)

FORBIDDEN_TRACKED_PREFIXES: tuple[str, ...] = (
    ".superpowers/",
    ".claude/",
    ".worktrees/",
    ".tools/",
    "data/",
)


def normalize_doc_subdir(prefix: str) -> str:
    """Normalize a PUBLIC_DOC_SUBDIRS prefix to lowercase POSIX form with collapsed slashes and trailing '/'."""
    normalized = re.sub(r"/+", "/", prefix.replace("\\", "/")).lower()
    while normalized.startswith("./"):
        normalized = normalized[2:]
    normalized = normalized.strip("/")
    return f"{normalized}/" if normalized else ""


_PUBLIC_EXCLUDES_LOWER: tuple[str, ...] = tuple(
    prefix.lower() for prefix in PUBLIC_EXCLUDES
)
_PUBLIC_DOC_SUBDIRS_LOWER: tuple[str, ...] = tuple(
    norm for prefix in PUBLIC_DOC_SUBDIRS if (norm := normalize_doc_subdir(prefix))
)
_FORBIDDEN_TRACKED_PREFIXES_LOWER: tuple[str, ...] = tuple(
    prefix.lower() for prefix in FORBIDDEN_TRACKED_PREFIXES
)


def _is_dotenv_segment(segment: str) -> bool:
    lower = segment.lower()
    return lower == ".env" or lower.startswith(".env.")


def is_forbidden_dotenv(rel_path: str) -> bool:
    """Return True when any parent segment or non-example final segment is `.env` or `.env.*`."""
    normalized = re.sub(r"/+", "/", rel_path.replace("\\", "/")).strip("/")
    if not normalized:
        return False
    parts = PurePosixPath(normalized).parts
    if not parts:
        return False
    if any(_is_dotenv_segment(part) for part in parts[:-1]):
        return True
    last = parts[-1].lower()
    if last == ".env.example":
        return False
    return _is_dotenv_segment(last)


def is_excluded(rel_path: str) -> bool:
    """Return True when a repository-relative path falls under PUBLIC_EXCLUDES, forbidden dotenvs, or non-public docs/."""
    if is_forbidden_dotenv(rel_path):
        return True
    normalized = re.sub(r"/+", "/", rel_path.replace("\\", "/")).lower()
    while normalized.startswith("./"):
        normalized = normalized[2:]
    if normalized.startswith(_PUBLIC_EXCLUDES_LOWER):
        return True
    if normalized.startswith("docs/"):
        if ".." in normalized.split("/"):
            return True
        collapsed = posixpath.normpath(normalized)
        if normalized.endswith("/") and not collapsed.endswith("/"):
            collapsed += "/"
        if collapsed.startswith("docs/") and "/" in collapsed[len("docs/"):]:
            allowed = tuple(
                norm for prefix in PUBLIC_DOC_SUBDIRS if (norm := normalize_doc_subdir(prefix))
            )
            return not collapsed.startswith(allowed)
    return False


def public_files(repo_root: Path) -> list[str]:
    """List sorted git-tracked public files, failing if forbidden prefixes or dotenv files are tracked."""
    result = subprocess.run(
        ["git", "-C", str(repo_root), "ls-files", "-z"],
        check=True,
        capture_output=True,
    )
    tracked = [
        entry.decode("utf-8").replace("\\", "/")
        for entry in result.stdout.split(b"\0")
        if entry
    ]
    forbidden = sorted(
        path
        for path in tracked
        if path.lower().startswith(_FORBIDDEN_TRACKED_PREFIXES_LOWER)
        or is_forbidden_dotenv(path)
    )
    if forbidden:
        preview = ", ".join(forbidden[:5])
        raise RuntimeError(
            f"Forbidden private/local or dotenv paths are tracked in git: {preview}"
        )
    return sorted(path for path in tracked if not is_excluded(path))


def _has_symlink_component(base: Path, target: Path) -> bool:
    """Check whether target or any directory between base and target is a symlink or junction."""
    current = base
    for part in target.relative_to(base).parts:
        current = current / part
        if current.is_symlink() or (
            hasattr(current, "is_junction") and current.is_junction()
        ):
            return True
    return False


def _validate_relative_path(rel_path: str) -> PurePosixPath:
    pure = PurePosixPath(rel_path)
    if pure.is_absolute() or ".." in pure.parts or not pure.parts:
        raise ValueError(f"Unsafe relative path in export list: {rel_path!r}")
    if ":" in pure.parts[0]:
        raise ValueError(f"Drive-qualified path in export list: {rel_path!r}")
    return pure


def export_tree(repo_root: Path, out_dir: Path, *, force: bool = False) -> list[str]:
    """Copy public git-tracked files into out_dir, failing closed on unsafe targets."""
    root_resolved = repo_root.resolve()
    out_resolved = out_dir.resolve()

    if out_resolved == root_resolved or out_resolved.is_relative_to(root_resolved):
        raise ValueError(
            f"Export destination must not be inside the repository: {out_resolved}"
        )

    if out_resolved.exists():
        if not out_resolved.is_dir():
            raise ValueError(
                f"Export destination exists and is not a directory: {out_resolved}"
            )
        if any(out_resolved.iterdir()) and not force:
            raise ValueError(
                f"Export destination is not empty (pass --force to overwrite): {out_resolved}"
            )

    files = public_files(root_resolved)
    copy_plan: list[tuple[str, Path, Path]] = []
    for rel in files:
        pure = _validate_relative_path(rel)
        src = root_resolved.joinpath(*pure.parts)
        if _has_symlink_component(root_resolved, src):
            raise ValueError(f"Refusing to export symlink path: {rel}")
        src_resolved = src.resolve()
        if not src_resolved.is_relative_to(root_resolved):
            raise ValueError(f"Source path escapes repository root: {rel}")
        if not src_resolved.is_file():
            raise ValueError(f"Tracked source file is missing or not a file: {rel}")

        dst = out_resolved.joinpath(*pure.parts)
        if out_resolved.exists() and _has_symlink_component(out_resolved, dst):
            raise ValueError(f"Refusing to write through symlink destination: {rel}")
        if not dst.resolve(strict=False).is_relative_to(out_resolved):
            raise ValueError(f"Destination path escapes export directory: {rel}")

        copy_plan.append((rel, src_resolved, dst))

    out_resolved.mkdir(parents=True, exist_ok=True)
    copied: list[str] = []
    for rel, src, dst in copy_plan:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        copied.append(rel)
    return copied


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for dry-run privacy verification or clean tree export."""
    from scripts.check_privacy import check_tree, load_blocklist

    parser = argparse.ArgumentParser(
        description="Verify and export the public source tree without git history."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="List exportable file count and run privacy checks without copying.",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Target directory outside the repository for the exported tree.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Allow exporting into a non-empty destination directory.",
    )
    parser.add_argument(
        "--blocklist",
        type=Path,
        default=None,
        help="Path to local newline-delimited privacy blocklist (default: data/privacy-terms.txt).",
    )
    parser.add_argument(
        "--require-blocklist",
        action="store_true",
        help="Fail with exit code 2 if the blocklist file does not exist.",
    )
    args = parser.parse_args(argv)

    blocklist_path = args.blocklist or (REPO_ROOT / "data" / "privacy-terms.txt")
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

    try:
        files = public_files(REPO_ROOT)
    except (RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"Failed to enumerate public files: {exc}", file=sys.stderr)
        return 1

    violations = check_tree(REPO_ROOT, files, blocklist=terms)
    if violations:
        for violation in violations:
            print(violation, file=sys.stderr)
        return 1

    if args.dry_run or args.out is None:
        print(f"Dry run OK: {len(files)} public files passed privacy checks.")
        return 0

    try:
        copied = export_tree(REPO_ROOT, args.out, force=args.force)
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"Export failed: {exc}", file=sys.stderr)
        return 2

    print(f"Exported {len(copied)} public files to {args.out.resolve()}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
