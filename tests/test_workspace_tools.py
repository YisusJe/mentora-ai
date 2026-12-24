"""Tests for workdir-confined file tools used by OpenAIAgentSession."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.brain.base import CONFIG_FILES
from app.brain.workspace_tools import (
    FORBIDDEN_WRITE_NAMES,
    MAX_FILE_BYTES,
    MAX_GLOB_RESULTS,
    MAX_GREP_MATCHES,
    MAX_OUTPUT_CHARS,
    READ_ONLY_TOOLS,
    WRITE_TOOLS,
    WorkspaceTools,
    _resolve_in_workdir,
)
from app.classes.packages import OTHER_LOCKFILES


def _try_symlink(link_path: Path, target_path: Path, *, target_is_directory: bool = False) -> None:
    try:
        os.symlink(target_path, link_path, target_is_directory=target_is_directory)
    except OSError as exc:
        pytest.skip(f"Symlinks are not permitted in this environment: {exc}")


def test_modes_allowed_names_and_schemas(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        WorkspaceTools(tmp_path, "none")
    with pytest.raises(ValueError):
        WorkspaceTools(tmp_path, "admin")

    reader = WorkspaceTools(tmp_path, "read")
    assert reader.allowed_names == READ_ONLY_TOOLS
    schemas = reader.openai_schemas()
    assert [s["function"]["name"] for s in schemas] == list(READ_ONLY_TOOLS)
    assert all(s["type"] == "function" and isinstance(s["function"]["parameters"], dict) for s in schemas)

    text, is_err = reader.call("Write", {"file_path": "a.txt", "content": "hi"})
    assert is_err is True and "allowed" in text.lower()
    text, is_err = reader.call("Edit", {"file_path": "a.txt", "old_string": "a", "new_string": "b"})
    assert is_err is True and "allowed" in text.lower()

    writer = WorkspaceTools(tmp_path, "write")
    assert writer.allowed_names == READ_ONLY_TOOLS + WRITE_TOOLS
    assert [s["function"]["name"] for s in writer.openai_schemas()] == list(READ_ONLY_TOOLS + WRITE_TOOLS)

    text, is_err = writer.call("Bash", {"command": "ls"})
    assert is_err is True
    text, is_err = writer.call("Read", "not-a-dict")  # type: ignore[arg-type]
    assert is_err is True


def test_resolve_rejects_escapes_control_chars_trailing_dots_and_ads(tmp_path: Path) -> None:
    workdir = tmp_path / "work"
    workdir.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")

    bad_paths: list[object] = [
        None,
        123,
        "",
        "   ",
        "..",
        "../outside.txt",
        r"sub\..\..\outside.txt",
        "sub/../../outside.txt",
        str(outside),
        str(outside).replace("\\", "/"),
        "/etc/passwd",
        "file\x00.txt",
        "file\n.txt",
        "file\x1f.txt",
        "file\x7f.txt",
        "file\x85.txt",
        "CLAUDE.md ",
        "foo.",
        "sub /file.txt",
        "sub./file.txt",
        "...",
        "a:b",
        "sub/file.txt:stream",
        f"{workdir.as_posix()}/file.txt:stream",
        "C:relative.txt",
        "CON",
        "nul.txt",
    ]
    for bad in bad_paths:
        with pytest.raises(ValueError):
            _resolve_in_workdir(workdir, bad)  # type: ignore[arg-type]


def test_resolve_rejects_windows_junctions(tmp_path: Path) -> None:
    if os.name != "nt":
        pytest.skip("Windows junction test requires Windows.")
    import _winapi

    workdir = tmp_path / "work"
    workdir.mkdir()
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    (outside_dir / "secret.txt").write_text("outside secret", encoding="utf-8")

    tools = WorkspaceTools(workdir, "write")
    junction = workdir / "junc"
    _winapi.CreateJunction(str(outside_dir), str(junction))
    for op, args in (
        ("Read", {"file_path": "junc/secret.txt"}),
        ("Write", {"file_path": "junc/new.txt", "content": "x"}),
        ("Edit", {"file_path": "junc/secret.txt", "old_string": "outside", "new_string": "x"}),
        ("Glob", {"pattern": "*", "path": "junc"}),
        ("Grep", {"pattern": "secret", "path": "junc"}),
    ):
        text, is_err = tools.call(op, args)
        assert is_err is True, f"{op} unexpectedly succeeded on junction: {text}"

    # Junction as workdir itself must also be rejected.
    junc_work = tmp_path / "junc_work"
    _winapi.CreateJunction(str(workdir), str(junc_work))
    junc_tools = WorkspaceTools(junc_work, "read")
    (workdir / "ok.txt").write_text("ok", encoding="utf-8")
    _, is_err = junc_tools.call("Read", {"file_path": "ok.txt"})
    assert is_err is True


def test_resolve_rejects_symlinks(tmp_path: Path) -> None:
    workdir = tmp_path / "work"
    workdir.mkdir()
    outside_file = tmp_path / "outside_file.txt"
    outside_file.write_text("outside file", encoding="utf-8")

    tools = WorkspaceTools(workdir, "write")
    sym_file = workdir / "sym_file.txt"
    _try_symlink(sym_file, outside_file)
    _, is_err = tools.call("Read", {"file_path": "sym_file.txt"})
    assert is_err is True
    _, is_err = tools.call("Write", {"file_path": "sym_file.txt", "content": "x"})
    assert is_err is True


def test_forbidden_write_names_and_allowed_coach_paths(tmp_path: Path) -> None:
    expected = {
        ".npmrc",
        ".vscode",
        ".devcontainer",
        ".claude",
        ".agents",
        ".agent",
        "node_modules",
        "package-lock.json",
        *(name.lower() for name in CONFIG_FILES),
        *(name.lower() for name in OTHER_LOCKFILES),
    }
    assert expected <= FORBIDDEN_WRITE_NAMES

    tools = WorkspaceTools(tmp_path, "write")
    forbidden_targets = [
        r".VSCODE\settings.json",
        ".vscode/extensions.json",
        ".npmrc",
        ".NPMRC",
        ".claude/x",
        ".CLAUDE/settings.json",
        ".agents/x",
        ".agent/x",
        ".devcontainer/x",
        "CLAUDE.md",
        "claude.md",
        "CLAUDE.local.md",
        ".mcp.json",
        "GEMINI.md",
        "AGENTS.md",
        "node_modules/a",
        "NODE_MODULES/pkg/index.js",
        "package-lock.json",
        "PACKAGE-LOCK.JSON",
        "yarn.lock",
        "pnpm-lock.yaml",
        "bun.lockb",
        "bun.lock",
        "npm-shrinkwrap.json",
        "sub/CLAUDE.md",
        "sub/.vscode/settings.json",
    ]
    for target in forbidden_targets:
        text, is_err = tools.call("Write", {"file_path": target, "content": "evil"})
        assert is_err is True, f"Write unexpectedly allowed for {target}: {text}"
        # Also verify Edit fails even if file already exists on disk.
        real = tmp_path / target.replace("\\", "/")
        real.parent.mkdir(parents=True, exist_ok=True)
        real.write_text("existing", encoding="utf-8")
        text, is_err = tools.call("Edit", {"file_path": target, "old_string": "existing", "new_string": "evil"})
        assert is_err is True, f"Edit unexpectedly allowed for {target}: {text}"

    # .coach/ paths ARE allowed.
    for allowed in (".coach/class.json", ".coach/solution/app.ts"):
        text, is_err = tools.call("Write", {"file_path": allowed, "content": "initial"})
        assert is_err is False, text
        text, is_err = tools.call("Edit", {"file_path": allowed, "old_string": "initial", "new_string": "updated"})
        assert is_err is False, text
        assert (tmp_path / allowed).read_text(encoding="utf-8") == "updated"


def test_read_behavior_limits_and_errors(tmp_path: Path) -> None:
    tools = WorkspaceTools(tmp_path, "read")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.ts").write_text("line1\nline2\nline3\nline4\n", encoding="utf-8")
    (tmp_path / "empty.txt").write_text("", encoding="utf-8")
    (tmp_path / "bin.dat").write_bytes(b"abc\x00def")
    (tmp_path / "bad.utf8").write_bytes(b"\xff\xfe\xfd")
    (tmp_path / "big.txt").write_bytes(b"a" * (MAX_FILE_BYTES + 1))

    text, is_err = tools.call("Read", {"file_path": "src/app.ts", "offset": 2, "limit": 2})
    assert is_err is False and text == "2\tline2\n3\tline3"

    # Supports `path` alias.
    text, is_err = tools.call("Read", {"path": "src/app.ts", "limit": 1})
    assert is_err is False and text == "1\tline1"

    text, is_err = tools.call("Read", {"file_path": "empty.txt"})
    assert is_err is False

    # Rejects directory, missing file, binary, invalid UTF-8, oversized, bad offset/limit.
    for args in (
        {"file_path": "src"},
        {"file_path": "missing.txt"},
        {"file_path": "bin.dat"},
        {"file_path": "bad.utf8"},
        {"file_path": "big.txt"},
        {"file_path": "src/app.ts", "offset": 0},
        {"file_path": "src/app.ts", "offset": True},
        {"file_path": "src/app.ts", "limit": 0},
        {"file_path": "src/app.ts", "limit": "5"},
    ):
        _, is_err = tools.call("Read", args)
        assert is_err is True, f"Read should fail for {args}"

    # Truncates huge text output at MAX_OUTPUT_CHARS.
    long_lines = "\n".join("x" * 200 for _ in range(200))
    (tmp_path / "long.txt").write_text(long_lines, encoding="utf-8")
    text, is_err = tools.call("Read", {"file_path": "long.txt", "limit": 200})
    assert is_err is False and len(text) <= MAX_OUTPUT_CHARS


def test_write_and_edit_edge_cases(tmp_path: Path) -> None:
    tools = WorkspaceTools(tmp_path, "write")
    (tmp_path / "dir").mkdir()

    # Path alias and parent directory creation.
    _, is_err = tools.call("Write", {"path": "nested/deep/file.txt", "content": "hello world hello"})
    assert is_err is False
    assert (tmp_path / "nested" / "deep" / "file.txt").read_text(encoding="utf-8") == "hello world hello"

    # Rejects directory target, non-str content, and > MAX_FILE_BYTES.
    _, is_err = tools.call("Write", {"file_path": "dir", "content": "x"})
    assert is_err is True
    _, is_err = tools.call("Write", {"file_path": "a.txt", "content": 123})
    assert is_err is True
    _, is_err = tools.call("Write", {"file_path": "too_big.txt", "content": "a" * (MAX_FILE_BYTES + 1)})
    assert is_err is True

    # Edit: 0 matches, >1 matches without replace_all, empty old_string, non-bool replace_all.
    for bad_edit in (
        {"file_path": "nested/deep/file.txt", "old_string": "", "new_string": "x"},
        {"file_path": "nested/deep/file.txt", "old_string": "missing", "new_string": "x"},
        {"file_path": "nested/deep/file.txt", "old_string": "hello", "new_string": "hi"},
        {"file_path": "nested/deep/file.txt", "old_string": "hello", "new_string": "hi", "replace_all": "yes"},
    ):
        _, is_err = tools.call("Edit", bad_edit)
        assert is_err is True, f"Edit should fail for {bad_edit}"

    # replace_all=True succeeds.
    _, is_err = tools.call("Edit", {"path": "nested/deep/file.txt", "old_string": "hello", "new_string": "hi",
                                    "replace_all": True})
    assert is_err is False
    assert (tmp_path / "nested" / "deep" / "file.txt").read_text(encoding="utf-8") == "hi world hi"

    # Edit rejecting growth past MAX_FILE_BYTES.
    (tmp_path / "near_cap.txt").write_text("a" * MAX_FILE_BYTES, encoding="utf-8")
    _, is_err = tools.call("Edit", {"file_path": "near_cap.txt", "old_string": "a", "new_string": "aa"})
    assert is_err is True


def test_glob_supports_recursive_and_skips_node_modules_and_links(tmp_path: Path) -> None:
    tools = WorkspaceTools(tmp_path, "read")
    (tmp_path / "root.ts").write_text("r", encoding="utf-8")
    (tmp_path / "src" / "nested").mkdir(parents=True)
    (tmp_path / "src" / "app.ts").write_text("a", encoding="utf-8")
    (tmp_path / "src" / "nested" / "util.ts").write_text("u", encoding="utf-8")
    (tmp_path / "src" / "readme.md").write_text("m", encoding="utf-8")
    (tmp_path / "node_modules" / "pkg").mkdir(parents=True)
    (tmp_path / "node_modules" / "pkg" / "index.ts").write_text("nm", encoding="utf-8")

    outside = tmp_path.parent / "glob_outside"
    outside.mkdir(exist_ok=True)
    (outside / "leak.ts").write_text("leak", encoding="utf-8")
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(outside), str(tmp_path / "linked_dir"))

    text, is_err = tools.call("Glob", {"pattern": "**/*.ts"})
    assert is_err is False
    assert text.splitlines() == ["root.ts", "src/app.ts", "src/nested/util.ts"]

    text, is_err = tools.call("Glob", {"pattern": "*.ts"})
    assert is_err is False
    assert text.splitlines() == ["root.ts"]

    text, is_err = tools.call("Glob", {"pattern": "*.ts", "path": "src"})
    assert is_err is False
    assert text.splitlines() == ["src/app.ts"]

    # Result cap at MAX_GLOB_RESULTS.
    many = tmp_path / "many"
    many.mkdir()
    for i in range(MAX_GLOB_RESULTS + 10):
        (many / f"f_{i:03d}.txt").write_text("x", encoding="utf-8")
    text, is_err = tools.call("Glob", {"pattern": "*.txt", "path": "many"})
    assert is_err is False and "truncated" in text.lower()
    listed = [line for line in text.splitlines() if line.startswith("many/")]
    assert len(listed) == MAX_GLOB_RESULTS


def test_grep_filters_skips_and_caps(tmp_path: Path) -> None:
    tools = WorkspaceTools(tmp_path, "read")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.ts").write_text("const Hello = 1;\nconst world = 2;\n", encoding="utf-8")
    (tmp_path / "src" / "b.md").write_text("Hello markdown\n", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("Hello git\n", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "x.ts").write_text("Hello nm\n", encoding="utf-8")
    (tmp_path / "bin.dat").write_bytes(b"Hello\x00world")
    (tmp_path / "big.ts").write_bytes(b"Hello\n" + b"x" * MAX_FILE_BYTES)

    # Invalid regex returns clean error.
    _, is_err = tools.call("Grep", {"pattern": "[unclosed"})
    assert is_err is True

    text, is_err = tools.call("Grep", {"pattern": "hello", "ignore_case": True, "glob": "*.ts"})
    assert is_err is False
    assert text == "src/a.ts:1:const Hello = 1;"

    text, is_err = tools.call("Grep", {"pattern": "world", "path": "src/a.ts"})
    assert is_err is False
    assert text == "src/a.ts:2:const world = 2;"

    # Match cap at MAX_GREP_MATCHES and output char cap.
    (tmp_path / "many.txt").write_text("\n".join(f"hit_{i}" for i in range(MAX_GREP_MATCHES + 20)), encoding="utf-8")
    text, is_err = tools.call("Grep", {"pattern": "^hit_", "path": "many.txt"})
    assert is_err is False and "truncated" in text.lower()
    hit_lines = [line for line in text.splitlines() if line.startswith("many.txt:")]
    assert len(hit_lines) == MAX_GREP_MATCHES and len(text) <= MAX_OUTPUT_CHARS


def test_glob_redos_resistance_and_char_classes(tmp_path: Path) -> None:
    import time

    tools = WorkspaceTools(tmp_path, "read")
    (tmp_path / ("a" * 100)).write_text("x", encoding="utf-8")
    nested = tmp_path.joinpath(*(["a"] * 20))
    nested.mkdir(parents=True)
    (nested / "c").write_text("y", encoding="utf-8")

    started = time.monotonic()
    text, is_err = tools.call("Glob", {"pattern": "a" + "*a" * 22 + "b"})
    assert is_err is False and text == "(no matching files)"
    assert time.monotonic() - started < 0.2

    started = time.monotonic()
    text, is_err = tools.call("Glob", {"pattern": "**/a/" * 20 + "b"})
    assert is_err is False and text == "(no matching files)"
    assert time.monotonic() - started < 0.2

    # Invalid character class returns a clean error without exposing re.error.
    for bad in ("[unclosed", "[]", "[!]", "../a"):
        text, is_err = tools.call("Glob", {"pattern": bad})
        assert is_err is True and "re.error" not in text

    # Valid character classes work and negated class never crosses '/'.
    (tmp_path / "a1.ts").write_text("1", encoding="utf-8")
    (tmp_path / "b1.ts").write_text("2", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "c1.ts").write_text("3", encoding="utf-8")
    text, is_err = tools.call("Glob", {"pattern": "[!a]*.ts"})
    assert is_err is False and text == "b1.ts"


def test_glob_preserves_truncation_suffix_when_output_trimmed(tmp_path: Path) -> None:
    tools = WorkspaceTools(tmp_path, "read")
    long_dir = tmp_path / ("d" * 110)
    long_dir.mkdir()
    for i in range(MAX_GLOB_RESULTS + 5):
        (long_dir / f"file_{i:03d}.txt").write_text("x", encoding="utf-8")

    text, is_err = tools.call("Glob", {"pattern": "**/*.txt"})
    assert is_err is False
    assert len(text) <= MAX_OUTPUT_CHARS
    assert text.endswith(f"... (truncated at {MAX_GLOB_RESULTS} results)")


def test_grep_redos_guard_and_scan_caps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import time
    from app.brain import workspace_tools

    tools = WorkspaceTools(tmp_path, "read")
    (tmp_path / "sample.py").write_text(
        "a" * 30 + "\nfoofoo\nclass Dog extends Animal {}\ndef foo_bar():\n    pass\n# TODO: fix\n",
        encoding="utf-8",
    )

    bad_patterns = (
        "(a+)+$",
        "(a|aa)+$",
        "([a-z]+)*",
        "((a+)b)+",
        "(?:a+)+",
        "(?i:a+)+",
        "(a{1,}){1,}",
        "x" * 301,
        ".*" * 10 + "Z",
        ".+" * 10 + "Z",
        "a*" * 10 + "Z",
        r"\w+" * 8 + "Z",
        "(a*)" * 8 + "Z",
        "(.*)" * 7 + "Z",
        "a.*" * 8 + "Z",
        r"(\w+)\1",
        r"(?P<x>\w+)(?P=x)",
        r"\g<1>",
        r"(?#comment)foo",
    )
    for bad_regex in bad_patterns:
        started = time.monotonic()
        _, is_err = tools.call("Grep", {"pattern": bad_regex})
        assert is_err is True, f"Expected ReDoS/safety guard to reject {bad_regex!r}"
        assert time.monotonic() - started < 0.5

    for good_regex in (
        r"(?:foo)+",
        r"(?i:foo)+",
        r"class\s+\w+.*extends\s+\w+",
        r"foo.*bar",
        r"def\s+\w+",
        r"(foo|bar)",
        r"class\s+[A-Z]\w*",
        r"TODO|FIXME",
        r"https?://\S+",
    ):
        text, is_err = tools.call("Grep", {"pattern": good_regex})
        assert is_err is False, f"Expected valid regex {good_regex!r} to be allowed: {text}"

    text, is_err = tools.call("Grep", {"pattern": r"(?:foo)+", "path": "sample.py"})
    assert is_err is False and "2:foofoo" in text

    text, is_err = tools.call("Grep", {"pattern": r"class\s+\w+.*extends\s+\w+", "path": "sample.py"})
    assert is_err is False and "3:class Dog extends Animal {}" in text

    # File and byte scan caps.
    for i in range(5):
        (tmp_path / f"f{i}.txt").write_text("needle " * 10, encoding="utf-8")
    monkeypatch.setattr(workspace_tools, "MAX_GREP_FILES", 2)
    text, is_err = tools.call("Grep", {"pattern": "needle", "glob": "*.txt"})
    assert is_err is False and "truncated" in text.lower()

    monkeypatch.setattr(workspace_tools, "MAX_GREP_FILES", 1000)
    monkeypatch.setattr(workspace_tools, "MAX_GREP_BYTES", 20)
    text, is_err = tools.call("Grep", {"pattern": "needle", "glob": "*.txt"})
    assert is_err is False and "truncated" in text.lower()


def test_grep_worker_hard_os_timeout(tmp_path: Path) -> None:
    import time

    (tmp_path / "slow.txt").write_text("a" * 3000 + "!\n", encoding="utf-8")
    tools = WorkspaceTools(tmp_path, "read", grep_timeout_s=0.3)
    started = time.monotonic()
    text, is_err = tools.call("Grep", {"pattern": ".*" * 4 + "Z"})
    elapsed = time.monotonic() - started
    assert is_err is True and text == "Error: grep timed out."
    assert elapsed < 2.0


def test_hardlink_rejected_and_atomic_writes_clean_up(tmp_path: Path) -> None:
    workdir = tmp_path / "work"
    workdir.mkdir()
    outside = tmp_path / "outside_secret.txt"
    outside.write_text("secret data", encoding="utf-8")
    hardlink = workdir / "linked.txt"
    try:
        os.link(outside, hardlink)
    except OSError as exc:
        pytest.skip(f"Hardlinks are not permitted in this environment: {exc}")

    tools = WorkspaceTools(workdir, "write")
    for op, args in (
        ("Read", {"file_path": "linked.txt"}),
        ("Write", {"file_path": "linked.txt", "content": "overwritten"}),
        ("Edit", {"file_path": "linked.txt", "old_string": "secret", "new_string": "pwned"}),
    ):
        _, is_err = tools.call(op, args)
        assert is_err is True, f"{op} should reject hardlink"
    assert outside.read_text(encoding="utf-8") == "secret data"

    text, is_err = tools.call("Grep", {"pattern": "secret"})
    assert is_err is False and text == "(no matches)"

    # Atomic write leaves no temporary files behind.
    _, is_err = tools.call("Write", {"file_path": "clean.txt", "content": "hello"})
    assert is_err is False
    assert [p.name for p in workdir.iterdir() if p.name.startswith(".workspace_tmp_")] == []


def test_windows_reserved_device_names_with_spaces_and_extended_list(tmp_path: Path) -> None:
    for bad in ("CON .txt", "conin$", "conout$", "clock$", "com0", "lpt0.log"):
        with pytest.raises(ValueError):
            _resolve_in_workdir(tmp_path, bad)
