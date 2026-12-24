"""Automated privacy, excluded-path, and English-comment guardrails."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from scripts import export_public
from scripts.check_privacy import (
    ALLOWED_SYNTHETIC_USERS,
    check_tree,
    load_blocklist,
    main as check_main,
)
from scripts.export_public import (
    _has_symlink_component,
    export_tree,
    is_excluded,
    is_forbidden_dotenv,
    main as export_main,
    public_files,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def _init_temp_repo(root: Path, files: dict[str, str]) -> Path:
    """Create a tiny isolated git repository under tmp_path with staged files."""
    root.mkdir(parents=True, exist_ok=True)
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(root), "add", "--all"], check=True)
    return root


def _write(root: Path, rel: str, content: str) -> str:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return rel


def test_check_tree_ignores_spanish_runtime_strings_but_flags_comments_and_docstrings(
    tmp_path: Path,
) -> None:
    clean_rel = _write(
        tmp_path,
        "app/sample.py",
        '"""English module docstring."""\n'
        "def greet() -> str:\n"
        '    """Return a localized greeting."""\n'
        '    return "Acción completada: ¿todo bien?"\n',
    )
    assert check_tree(tmp_path, [clean_rel]) == []

    comment_rel = _write(
        tmp_path,
        "app/bad_comment.py",
        "# Comentario con acción\nx = 1\n",
    )
    module_doc_rel = _write(
        tmp_path,
        "app/bad_module_doc.py",
        '"""Descripción del módulo."""\nx = 1\n',
    )
    class_doc_rel = _write(
        tmp_path,
        "app/bad_class_doc.py",
        "class Item:\n"
        '    """Configuración básica."""\n'
        "    pass\n",
    )
    func_doc_rel = _write(
        tmp_path,
        "app/bad_func_doc.py",
        "def run() -> None:\n"
        '    """Ejecuta la evaluación."""\n'
        "    pass\n",
    )
    async_doc_rel = _write(
        tmp_path,
        "app/bad_async_doc.py",
        "async def fetch() -> None:\n"
        '    """Obtiene la sesión."""\n'
        "    pass\n",
    )

    violations = check_tree(
        tmp_path,
        [comment_rel, module_doc_rel, class_doc_rel, func_doc_rel, async_doc_rel],
    )
    assert any("bad_comment.py" in v for v in violations)
    assert any("bad_module_doc.py" in v for v in violations)
    assert any("bad_class_doc.py" in v for v in violations)
    assert any("bad_func_doc.py" in v for v in violations)
    assert any("bad_async_doc.py" in v for v in violations)
    assert len(violations) == 5


def test_check_tree_yaml_scans_only_comments_not_runtime_values(tmp_path: Path) -> None:
    clean_rel = _write(
        tmp_path,
        "app/coach/sample.yaml",
        "title: Configuración inicial\n"
        "single_quoted: 'nota # acción rápida''s'\n"
        'double_quoted: "valor \\"# sesión útil\\""\n'
        "inline_hash: foo#acción\n"
        "note: keep English comments only # plain comment\n",
    )
    assert check_tree(tmp_path, [clean_rel]) == []

    bad_rel = _write(
        tmp_path,
        "app/coach/bad.yaml",
        "ok: 'safe # descripción'\n"
        "# Encabezado con tilde: sesión\n"
        "item: \"it's fine\" # nota con acción\n",
    )
    violations = check_tree(tmp_path, [bad_rel])
    assert len(violations) == 2
    assert all("bad.yaml" in v for v in violations)


def test_check_tree_scans_sql_comments_and_ignores_sql_strings(tmp_path: Path) -> None:
    clean_rel = _write(
        tmp_path,
        "app/store/clean.sql",
        "-- English comment\n"
        "SELECT 'texto -- con acción''s', \"col--diseño\" FROM items;\n",
    )
    assert check_tree(tmp_path, [clean_rel]) == []

    bad_rel = _write(
        tmp_path,
        "app/store/bad.sql",
        "SELECT 1; -- comentario con sesión\n",
    )
    violations = check_tree(tmp_path, [bad_rel])
    assert len(violations) == 1
    assert "bad.sql" in violations[0]


def test_check_tree_scans_requirements_pytest_ini_and_claude_md(tmp_path: Path) -> None:
    req_rel = _write(
        tmp_path,
        "requirements.txt",
        "pytest==8.0.0  # dependencia rápida\n",
    )
    ini_rel = _write(
        tmp_path,
        "pytest.ini",
        "[pytest]\nmarkers =\n    slow: prueba con duración alta\n",
    )
    claude_rel = _write(
        tmp_path,
        "CLAUDE.md",
        "# Guide\nUsa configuración en inglés.\n",
    )
    violations = check_tree(tmp_path, [req_rel, ini_rel, claude_rel])
    assert any("requirements.txt" in v for v in violations)
    assert any("pytest.ini" in v for v in violations)
    assert any("CLAUDE.md" in v for v in violations)
    assert len(violations) == 3


def test_check_tree_flags_host_paths_emails_excluded_refs_and_blocklist(
    tmp_path: Path,
) -> None:
    synthetic_win_path = "C:\\Users" + "\\someone\\file.txt"
    synthetic_escaped_win_path = "C:\\\\Users" + "\\\\someone\\\\file.txt"
    synthetic_fwd_win_path = "C:/Users" + "/someone/file.txt"
    synthetic_mac_path = "/Users" + "/someone/file.txt"
    gmail = "person@" + "gmail.com"
    hotmail = "person@" + "hotmail.com"
    outlook = "person@" + "outlook.com"
    yahoo = "person@" + "yahoo.com"
    ref_sp = "docs/" + "superpowers/plan.md"
    ref_private = "docs/private_notes/notes.md"
    ref_spike = "sp" + "ike/proto.py"
    ref_win_docs = "DOCS\\PRIVATE\\notes.md"

    allowed_users_content = "\n".join(
        "path = 'C:/" + "Users/" + f"{name}/project'"
        for name in sorted(ALLOWED_SYNTHETIC_USERS)
    )
    clean_rel = _write(tmp_path, "app/allowed_users.py", allowed_users_content + "\n")
    vendor_rel = _write(
        tmp_path,
        "web/vendor/lib.js",
        f"// {synthetic_win_path} {gmail} {ref_sp} SecretProj\n",
    )
    assert check_tree(tmp_path, [clean_rel, vendor_rel], blocklist=["SecretProj"]) == []

    bad_rel = _write(
        tmp_path,
        "app/leaks.py",
        "\n".join(
            [
                f"a = r'{synthetic_win_path}'",
                f'b = "{synthetic_escaped_win_path}"',
                f"c = '{synthetic_fwd_win_path}'",
                f"d = '{synthetic_mac_path}'",
                f"e1 = '{gmail}'",
                f"e2 = '{hotmail}'",
                f"e3 = '{outlook}'",
                f"e4 = '{yahoo}'",
                f"r1 = '{ref_sp}'",
                f"r2 = '{ref_private}'",
                f"r3 = '{ref_spike}'",
                f"r4 = r'{ref_win_docs}'",
                "proj = 'secretproj'",
            ]
        )
        + "\n",
    )

    blocklist_file = tmp_path / "privacy-terms.txt"
    blocklist_file.write_text("# local terms\n\n  SecretProj  \n", encoding="utf-8")
    terms = load_blocklist(blocklist_file)
    assert terms == ["SecretProj"]

    violations = check_tree(tmp_path, [bad_rel], blocklist=terms)
    assert len(violations) >= 13
    assert any("leaks.py:1:" in v for v in violations)
    assert any("leaks.py:2:" in v for v in violations)
    assert any("leaks.py:3:" in v for v in violations)
    assert any("leaks.py:4:" in v for v in violations)
    for line_no in (5, 6, 7, 8):
        assert any(f"leaks.py:{line_no}:" in v for v in violations)
    for line_no in (9, 10, 11, 12):
        assert any(f"leaks.py:{line_no}:" in v for v in violations)
    assert any("leaks.py:13:" in v and "blocklist" in v.lower() for v in violations)


def test_public_files_rejects_forbidden_tracked_prefix(tmp_path: Path) -> None:
    repo = _init_temp_repo(
        tmp_path / "repo",
        {
            "app/ok.py": "x = 1\n",
            "data/secret.txt": "nope\n",
        },
    )
    assert is_excluded("docs\\superpowers\\plan.md") is True
    assert is_excluded("app/ok.py") is False
    with pytest.raises(RuntimeError, match="data/"):
        public_files(repo)


def test_export_tree_refuses_destination_inside_repo(tmp_path: Path) -> None:
    repo = _init_temp_repo(tmp_path / "repo", {"app/ok.py": "x = 1\n"})
    with pytest.raises(ValueError, match="inside"):
        export_tree(repo, repo)
    with pytest.raises(ValueError, match="inside"):
        export_tree(repo, repo / "dist")


def test_export_tree_refuses_non_empty_dir_unless_forced(tmp_path: Path) -> None:
    repo = _init_temp_repo(
        tmp_path / "repo",
        {
            "app/ok.py": "x = 1\n",
            "docs/superpowers/private.md": "skip me\n",
        },
    )
    out_dir = tmp_path / "export"
    out_dir.mkdir()
    (out_dir / "existing.txt").write_text("keep", encoding="utf-8")

    with pytest.raises(ValueError, match="not empty"):
        export_tree(repo, out_dir)

    copied = export_tree(repo, out_dir, force=True)
    assert copied == ["app/ok.py"]
    assert (out_dir / "app" / "ok.py").read_text(encoding="utf-8") == "x = 1\n"
    assert not (out_dir / "docs" / "superpowers" / "private.md").exists()


def test_cli_require_blocklist_fails_closed_when_missing(tmp_path: Path) -> None:
    missing = tmp_path / "does-not-exist.txt"
    assert (
        check_main(
            ["--root", str(tmp_path), "--blocklist", str(missing), "--require-blocklist"]
        )
        == 2
    )
    assert (
        export_main(
            ["--dry-run", "--blocklist", str(missing), "--require-blocklist"]
        )
        == 2
    )

    blocklist = tmp_path / "terms.txt"
    blocklist.write_text("SecretProj\n", encoding="utf-8")
    repo = _init_temp_repo(tmp_path / "repo", {"app/file.py": "name = 'SecretProj'\n"})
    assert check_main(["--root", str(repo), "--blocklist", str(blocklist)]) == 1

    clean_repo = _init_temp_repo(tmp_path / "clean", {"app/file.py": "name = 'Demo'\n"})
    assert check_main(["--root", str(clean_repo), "--blocklist", str(blocklist)]) == 0


def test_public_repo_passes_privacy_and_english_checks() -> None:
    assert check_tree(REPO_ROOT, public_files(REPO_ROOT)) == []


def test_load_blocklist_strips_utf8_bom(tmp_path: Path) -> None:
    blocklist_file = tmp_path / "bom-terms.txt"
    blocklist_file.write_bytes("\ufeffSecretProj\nSecondTerm\n".encode("utf-8"))
    terms = load_blocklist(blocklist_file)
    assert terms == ["SecretProj", "SecondTerm"]

    hit_rel = _write(tmp_path, "app/bom_hit.py", "name = 'secretproj'\n")
    violations = check_tree(tmp_path, [hit_rel], blocklist=terms)
    assert len(violations) == 1
    assert "bom_hit.py:1:" in violations[0]


def test_check_tree_host_user_path_case_double_slash_spaces_and_unicode(
    tmp_path: Path,
) -> None:
    upper_win = "C:\\USERS" + "\\Someone\\file.txt"
    lower_fwd = "c:/users" + "/someone/file.txt"
    double_slash = "/users" + "//realname/x"
    space_name = "C:\\Users" + "\\user realname\\file.txt"
    unicode_name = "C:\\Users" + "\\üser\\file.txt"
    angle_real = "C:\\Users" + "\\<real>\\file.txt"
    allowed_angle = "C:\\Users" + "\\<user>\\file.txt"

    bad_rel = _write(
        tmp_path,
        "app/path_variants.py",
        "\n".join(
            [
                f"p1 = r'{upper_win}'",
                f"p2 = '{lower_fwd}'",
                f"p3 = '{double_slash}'",
                f"p4 = r'{space_name}'",
                f"p5 = r'{unicode_name}'",
                f"p6 = r'{angle_real}'",
            ]
        )
        + "\n",
    )
    clean_rel = _write(tmp_path, "app/path_ok.py", f"ok = r'{allowed_angle}'\n")

    assert check_tree(tmp_path, [clean_rel]) == []
    violations = check_tree(tmp_path, [bad_rel])
    for line_no in range(1, 7):
        assert any(f"path_variants.py:{line_no}:" in v for v in violations)


def test_check_tree_yaml_unquoted_apostrophe_or_inch_does_not_mask_comment(
    tmp_path: Path,
) -> None:
    rel = _write(
        tmp_path,
        "app/coach/unquoted_quotes.yaml",
        "note: don't skip # acción aquí\n"
        'size: 5" screen # sesión\n'
        "safe: 'don''t flag # acción'\n"
        'list: ["ok # sesión", \'ok2 # descripción\']\n',
    )
    violations = check_tree(tmp_path, [rel])
    assert any("unquoted_quotes.yaml:1:" in v for v in violations)
    assert any("unquoted_quotes.yaml:2:" in v for v in violations)
    assert len(violations) == 2


def test_export_public_excludes_and_forbidden_prefixes_case_insensitive(
    tmp_path: Path,
) -> None:
    assert is_excluded("DOCS/SUPERPOWERS/plan.md") is True
    assert is_excluded("Docs\\Private\\notes.md") is True
    assert is_excluded("SPIKE/proto.py") is True

    repo = _init_temp_repo(
        tmp_path / "repo_case",
        {
            "app/ok.py": "x = 1\n",
            "DATA/secret.txt": "nope\n",
        },
    )
    with pytest.raises(RuntimeError, match="DATA/"):
        public_files(repo)


def test_export_public_excludes_non_public_docs_subdirs_but_keeps_top_level_docs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert is_excluded("docs/ui-checklist.md") is False
    assert is_excluded("DOCS/UI-CHECKLIST.MD") is False
    assert is_excluded("./docs/ui-checklist.md") is False
    assert is_excluded("docs/superpowers/plan.md") is True
    assert is_excluded("./docs/superpowers/plan.md") is True
    assert is_excluded("docs/private_notes/ref.md") is True
    assert is_excluded("DOCS\\PRIVATE\\ref.md") is True
    assert is_excluded("./docs/private/a.md") is True
    assert is_excluded(r".\docs\private\a.md") is True
    assert is_excluded("./data/app.db") is True
    assert is_excluded("docs//private/a.md") is True

    monkeypatch.setattr(export_public, "PUBLIC_DOC_SUBDIRS", ("docs/guide",))
    assert is_excluded("docs/guide/a.md") is False
    assert is_excluded("docs//guide/a.md") is False
    assert is_excluded("docs/guided-private/a.md") is True


def test_check_tree_fails_closed_on_binary_or_invalid_utf8_auditable_files(
    tmp_path: Path,
) -> None:
    null_py = tmp_path / "app" / "null_byte.py"
    null_py.parent.mkdir(parents=True, exist_ok=True)
    null_py.write_bytes(b"x = 1\x00\n")

    bad_utf8_yaml = tmp_path / "app" / "bad_enc.yaml"
    bad_utf8_yaml.write_bytes(b"key: \xff\xfe\n")

    png_file = tmp_path / "web" / "icon.png"
    png_file.parent.mkdir(parents=True, exist_ok=True)
    png_file.write_bytes(b"\x89PNG\r\n\x1a\n\x00\xff")

    violations = check_tree(
        tmp_path, ["app/null_byte.py", "app/bad_enc.yaml", "web/icon.png"]
    )
    assert any("app/null_byte.py" in v for v in violations)
    assert any("app/bad_enc.yaml" in v for v in violations)
    assert not any("icon.png" in v for v in violations)


def test_check_tree_flags_non_public_docs_subdir_references_and_duplicate_locale_keys(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ok_md = _write(
        tmp_path,
        "README.md",
        "See docs/ui-checklist.md, DOCS/UI-CHECKLIST.MD, and https://developer.mozilla.org/en-US/docs/Web/JavaScript.\n",
    )
    assert check_tree(tmp_path, [ok_md]) == []

    bad_refs = [
        'r1 = "docs/private_notes/a.md"',
        'r2 = "./docs/private/a.md"',
        r'r3 = r".\docs\private\a.md"',
        'r4 = "./docs/superpowers/plan.md"',
        'r5 = "docs//private/a.md"',
        'r6 = "../docs/private/a.md"',
        'r7 = "/docs/private/a.md"',
        r'r8 = r"C:\repo\docs\private\a.md"',
    ]
    bad_md = _write(tmp_path, "app/bad_ref.py", "\n".join(bad_refs) + "\n")
    bad_web_locale = _write(
        tmp_path,
        "web/locales/en.json",
        "{\n"
        '  "classes.hint": "Ask the instructor.",\n'
        '  "classes.hint": "Ask the coach."\n'
        "}\n",
    )
    bad_app_locale = _write(
        tmp_path,
        "app/locales/en.json",
        "{\n"
        '  "coach.language_name": "English",\n'
        '  "coach.language_name": "English (US)"\n'
        "}\n",
    )
    violations = check_tree(tmp_path, [bad_md, bad_web_locale, bad_app_locale])
    for line_no in range(1, len(bad_refs) + 1):
        assert any(f"bad_ref.py:{line_no}:" in v and "excluded path" in v.lower() for v in violations)
    assert any("web/locales/en.json" in v and "duplicate" in v.lower() and "classes.hint" in v for v in violations)
    assert any("app/locales/en.json" in v and "duplicate" in v.lower() and "coach.language_name" in v for v in violations)

    monkeypatch.setattr(export_public, "PUBLIC_DOC_SUBDIRS", ("docs/guide",))
    guide_ok = _write(
        tmp_path,
        "app/guide_ok.py",
        'a = "docs/guide/a.md"\nb = "docs//guide/a.md"\n',
    )
    assert check_tree(tmp_path, [guide_ok]) == []
    guided_bad = _write(
        tmp_path,
        "app/guided_bad.py",
        'a = "docs/guided-private/a.md"\n',
    )
    guided_violations = check_tree(tmp_path, [guided_bad])
    assert len(guided_violations) == 1
    assert "guided_bad.py:1:" in guided_violations[0]


def test_cli_blocklist_directory_returns_exit_2(tmp_path: Path) -> None:
    blocklist_dir = tmp_path / "terms_dir"
    blocklist_dir.mkdir()
    assert check_main(["--root", str(tmp_path), "--blocklist", str(blocklist_dir)]) == 2
    assert (
        check_main(
            [
                "--root",
                str(tmp_path),
                "--blocklist",
                str(blocklist_dir),
                "--require-blocklist",
            ]
        )
        == 2
    )
    assert export_main(["--dry-run", "--blocklist", str(blocklist_dir)]) == 2
    assert (
        export_main(
            ["--dry-run", "--blocklist", str(blocklist_dir), "--require-blocklist"]
        )
        == 2
    )


def test_check_tree_sql_strings_after_operators_and_parens_ignored(
    tmp_path: Path,
) -> None:
    clean_rel = _write(
        tmp_path,
        "app/store/literals.sql",
        "SELECT ('-- acción');\n"
        "SELECT 1 WHERE x='-- acción';\n"
        "SELECT 'a'||'-- acción';\n"
        "SELECT COALESCE('-- acción', 'ok');\n",
    )
    assert check_tree(tmp_path, [clean_rel]) == []

    bad_rel = _write(
        tmp_path,
        "app/store/comment.sql",
        "SELECT 1;-- acción\n",
    )
    violations = check_tree(tmp_path, [bad_rel])
    assert len(violations) == 1
    assert "comment.sql:1:" in violations[0]


def test_cli_non_git_exported_snapshot_passes(tmp_path: Path) -> None:
    repo = _init_temp_repo(
        tmp_path / "repo",
        {
            "app/ok.py": "x = 1\n",
            "docs/superpowers/private.md": "skip me\n",
        },
    )
    out_dir = tmp_path / "export"
    export_tree(repo, out_dir)
    assert not (out_dir / ".git").exists()
    assert check_main(["--root", str(out_dir)]) == 0


def test_cli_non_git_dir_flags_excluded_and_forbidden_paths(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data_dir = tmp_path / "non_git_data"
    _write(data_dir, "app/ok.py", "x = 1\n")
    _write(data_dir, "data/secret.txt", "nope\n")
    assert check_main(["--root", str(data_dir)]) == 1
    assert "data/secret.txt" in capsys.readouterr().err

    case_dir = tmp_path / "non_git_case_data"
    _write(case_dir, "DATA/secret.txt", "nope\n")
    assert check_main(["--root", str(case_dir)]) == 1
    assert "DATA/secret.txt" in capsys.readouterr().err

    excluded_dir = tmp_path / "non_git_excluded"
    _write(excluded_dir, "app/ok.py", "x = 1\n")
    _write(excluded_dir, "docs/superpowers/x.md", "hidden\n")
    assert check_main(["--root", str(excluded_dir)]) == 1
    assert "docs/superpowers/x.md" in capsys.readouterr().err

    excluded_docs_dir = tmp_path / "non_git_excluded_docs"
    _write(excluded_docs_dir, "docs/ui-checklist.md", "# Checklist\n")
    assert check_main(["--root", str(excluded_docs_dir)]) == 0
    _write(excluded_docs_dir, "docs/private_notes/x.md", "hidden\n")
    assert check_main(["--root", str(excluded_docs_dir)]) == 1
    assert "docs/private_notes/x.md" in capsys.readouterr().err

    leak_dir = tmp_path / "non_git_leak"
    _write(leak_dir, "app/bad.py", "# Comentario con acción\n")
    assert check_main(["--root", str(leak_dir)]) == 1
    assert "app/bad.py:1:" in capsys.readouterr().err


def test_cli_nonexistent_root_returns_exit_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "does-not-exist"
    assert check_main(["--root", str(missing)]) == 2
    assert capsys.readouterr().err.strip() != ""

    regular_file = tmp_path / "not-a-dir.txt"
    regular_file.write_text("hi\n", encoding="utf-8")
    assert check_main(["--root", str(regular_file)]) == 2
    assert capsys.readouterr().err.strip() != ""


def test_cli_non_git_subdir_inside_parent_git_repo_audits_only_subdir(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    parent = _init_temp_repo(
        tmp_path / "parent",
        {
            "parent_leak.py": "# Comentario con acción\n",
            "sub/ok.py": "x = 1\n",
        },
    )
    assert check_main(["--root", str(parent / "sub")]) == 0
    assert capsys.readouterr().err == ""

    _write(parent / "sub", "local_leak.py", "# Sesión aquí\n")
    assert check_main(["--root", str(parent / "sub")]) == 1
    err = capsys.readouterr().err
    assert "local_leak.py:1:" in err
    assert "parent_leak.py" not in err


@pytest.mark.skipif(os.name != "nt", reason="junctions are Windows-only")
def test_cli_non_git_junction_fails_closed_without_escaping(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import _winapi

    root = tmp_path / "non_git_root"
    _write(root, "app/ok.py", "x = 1\n")
    outside = tmp_path / "outside"
    _write(outside, "escaped_leak.py", "# Comentario con acción\n")
    _winapi.CreateJunction(str(outside), str(root / "escape_link"))

    assert check_main(["--root", str(root)]) == 1
    err = capsys.readouterr().err
    assert "escape_link" in err
    assert "escaped_leak.py" not in err


@pytest.mark.skipif(os.name != "nt", reason="junctions are Windows-only")
def test_export_has_symlink_component_detects_junction(tmp_path: Path) -> None:
    import _winapi

    base = tmp_path / "base"
    base.mkdir()
    outside = tmp_path / "outside"
    _write(outside, "file.txt", "hello\n")
    _winapi.CreateJunction(str(outside), str(base / "junc"))

    assert _has_symlink_component(base, base / "junc" / "file.txt") is True


def test_check_tree_self_file_no_excluded_token_self_match(
    tmp_path: Path,
) -> None:
    self_rel = _write(tmp_path, "scripts/check_privacy.py", 'REF = "docs/private_notes/a.md"\n')
    assert check_tree(tmp_path, [self_rel]) == []


def test_check_tree_enforces_blocklist_on_privacy_scripts_themselves(
    tmp_path: Path,
) -> None:
    sentinel = "SyntheticSelfSentinel42"
    rels = [
        _write(tmp_path, "scripts/check_privacy.py", f"# {sentinel}\n"),
        _write(tmp_path, "scripts/export_public.py", f"# {sentinel}\n"),
        _write(tmp_path, "tests/test_privacy.py", f"# {sentinel}\n"),
    ]
    violations = check_tree(tmp_path, rels, blocklist=[sentinel])
    assert len(violations) == 3
    for rel in rels:
        assert any(f"{rel}:1:" in v and "blocklist" in v.lower() for v in violations)


def test_check_tree_yaml_dash_quote_does_not_mask_comment(tmp_path: Path) -> None:
    rel = _write(
        tmp_path,
        "app/coach/dash_quote.yaml",
        "val: a-'b # acción\n"
        "items: -'safe # acción'\n"
        'other: a-"b # sesión\n'
        "seq:\n"
        "  - 'safe # acción'\n",
    )
    violations = check_tree(tmp_path, [rel])
    assert any("dash_quote.yaml:1:" in v for v in violations)
    assert any("dash_quote.yaml:2:" in v for v in violations)
    assert any("dash_quote.yaml:3:" in v for v in violations)
    assert len(violations) == 3


def test_check_tree_host_user_path_trailing_punctuation(tmp_path: Path) -> None:
    prefix = "C:\\Users" + "\\"
    clean_rel = _write(
        tmp_path,
        "app/path_punct_ok.py",
        "\n".join(
            [
                f"s1 = r'see ({prefix}example)'",
                f"s2 = r'see {prefix}example, next'",
                f"s3 = r'see ({prefix}example), next'",
                f"s4 = r'see ({prefix}example).'",
            ]
        )
        + "\n",
    )
    clean_md = _write(
        tmp_path,
        "docs/path_punct_ok.md",
        f"see ({prefix}example)\nsee {prefix}example, next\n",
    )
    assert check_tree(tmp_path, [clean_rel, clean_md]) == []

    bad_rel = _write(
        tmp_path,
        "app/path_punct_bad.py",
        "\n".join(
            [
                f"b1 = r'{prefix}realname)\\x'",
                f"b2 = r'{prefix}example)\\x'",
                f"b3 = r'{prefix}user realname\\x'",
                f"b4 = r'see ({prefix}realname)'",
                f"b5 = r'see {prefix}realname, next'",
                f"b6 = r'see ({prefix}user realname)'",
                f"b7 = r'{prefix}user,realname\\x'",
                f"b8 = r'{prefix})bad\\x'",
            ]
        )
        + "\n",
    )
    violations = check_tree(tmp_path, [bad_rel])
    for line_no in range(1, 9):
        assert any(f"path_punct_bad.py:{line_no}:" in v for v in violations)
    assert len(violations) == 8


def test_forbidden_dotenv_blocked_in_export_and_non_git_audit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert is_forbidden_dotenv(".env") is True
    assert is_forbidden_dotenv(".ENV") is True
    assert is_forbidden_dotenv(".env.local") is True
    assert is_forbidden_dotenv("sub/.env.prod") is True
    assert is_forbidden_dotenv("sub\\.ENV.Secret") is True
    assert is_forbidden_dotenv(".env.example") is False
    assert is_forbidden_dotenv(".ENV.EXAMPLE") is False
    assert is_forbidden_dotenv("app/env.py") is False

    assert is_excluded(".env") is True
    assert is_excluded("sub/.env.local") is True
    assert is_excluded(".env.example") is False

    for bad_name in (".env", ".env.local", "sub/.env.prod", ".ENV.DEV"):
        repo = _init_temp_repo(
            tmp_path / f"repo_{bad_name.replace('/', '_').replace('.', '_')}",
            {"app/ok.py": "x = 1\n", bad_name: "COACH_OPENAI_API_KEY=secret\n"},
        )
        with pytest.raises(RuntimeError, match="dotenv|env"):
            public_files(repo)

    non_git_bad = tmp_path / "non_git_dotenv"
    _write(non_git_bad, "app/ok.py", "x = 1\n")
    _write(non_git_bad, "sub/.env.local", "COACH_OPENAI_API_KEY=secret\n")
    assert check_main(["--root", str(non_git_bad)]) == 1
    assert "sub/.env.local" in capsys.readouterr().err

    clean_env_example = _write(
        tmp_path,
        ".env.example",
        "# English configuration template\nCOACH_OPENAI_BASE_URL=https://api.openai.com/v1 # inline comment\n",
    )
    assert check_tree(tmp_path, [clean_env_example]) == []

    bad_env_example = _write(
        tmp_path,
        "bad_snapshot/.env.example",
        "# Comentario con acción\nCOACH_OPENAI_BASE_URL=\n",
    )
    violations = check_tree(tmp_path, [bad_env_example])
    assert len(violations) == 1
    assert ".env.example:1:" in violations[0]

    upper_env_example = _write(
        tmp_path,
        "upper_snapshot/.ENV.EXAMPLE",
        "# Comentario con sesión\nCOACH_OPENAI_BASE_URL=\n",
    )
    upper_violations = check_tree(tmp_path, [upper_env_example])
    assert len(upper_violations) == 1
    assert ".ENV.EXAMPLE:1:" in upper_violations[0]


def test_forbidden_dotenv_directory_segments_blocked(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    nested_bad = (".env/secret.txt", ".env.local/creds", ".env.example/secret.txt")
    for rel in nested_bad:
        assert is_forbidden_dotenv(rel) is True
        assert is_excluded(rel) is True

        repo = _init_temp_repo(
            tmp_path / f"repo_{rel.replace('/', '_').replace('.', '_')}",
            {"app/ok.py": "x = 1\n", rel: "COACH_OPENAI_API_KEY=secret\n"},
        )
        with pytest.raises(RuntimeError, match="dotenv|env"):
            public_files(repo)

        non_git = tmp_path / f"non_git_{rel.replace('/', '_').replace('.', '_')}"
        _write(non_git, "app/ok.py", "x = 1\n")
        _write(non_git, rel, "COACH_OPENAI_API_KEY=secret\n")
        assert check_main(["--root", str(non_git)]) == 1
        assert rel in capsys.readouterr().err


def test_export_public_allows_docs_screenshots_only_and_check_tree_matches(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert is_excluded("docs/screenshots/home.png") is False
    assert is_excluded("DOCS/SCREENSHOTS/home.png") is False
    assert is_excluded("docs/screenshots-private/x.png") is True
    assert is_excluded("docs/superpowers/x.md") is True
    assert is_excluded("docs/screenshots/nested/../../superpowers/secret.md") is True
    assert is_excluded("docs/screenshots/../superpowers/secret.md") is True
    assert is_excluded("docs/screenshots/..") is True
    assert is_excluded("docs\\screenshots\\..\\private\\x.md") is True
    assert is_excluded("docs/..") is True

    ok_rel = _write(
        tmp_path,
        "README.md",
        "![Home](docs/screenshots/home.png)\n",
    )
    assert check_tree(tmp_path, [ok_rel]) == []

    bad_rel = _write(
        tmp_path,
        "docs/bad_ref.md",
        "See docs/screenshots-private/x.png for details.\n",
    )
    violations = check_tree(tmp_path, [bad_rel])
    assert len(violations) == 1
    assert "bad_ref.md:1:" in violations[0]
    assert "excluded path" in violations[0].lower()

    traversal_rel = _write(
        tmp_path,
        "docs/traversal_ref.md",
        "\n".join(
            [
                "a = docs/screenshots/../superpowers/x.md",
                r"b = docs\screenshots\..\private\x.md",
                "c = docs/screenshots/..",
                "d = docs/screenshots/nested/../../superpowers/secret.md",
            ]
        )
        + "\n",
    )
    traversal_violations = check_tree(tmp_path, [traversal_rel])
    for line_no in range(1, 5):
        assert any(
            f"traversal_ref.md:{line_no}:" in v and "excluded path" in v.lower()
            for v in traversal_violations
        )
    assert len(traversal_violations) == 4

    non_git_dir = tmp_path / "non_git_traversal"
    _write(
        non_git_dir,
        "README.md",
        "See [design](docs/screenshots/../superpowers/design.md).\n",
    )
    assert check_main(["--root", str(non_git_dir)]) == 1
    assert "README.md:1:" in capsys.readouterr().err


def test_check_tree_scans_public_root_docs_and_github_files_for_spanish(
    tmp_path: Path,
) -> None:
    clean_files = [
        _write(tmp_path, "README.md", "# Mentora AI\nEnglish documentation.\n"),
        _write(tmp_path, "CONTRIBUTING.md", "# Contributing\nOpen a pull request.\n"),
        _write(tmp_path, "SECURITY.md", "# Security\nReport vulnerabilities privately.\n"),
        _write(tmp_path, "THIRD_PARTY_NOTICES.md", "# Notices\nMIT and ISC components.\n"),
        _write(tmp_path, "LICENSE", "PolyForm Noncommercial License 1.0.0\n"),
        _write(tmp_path, "NOTICE", "Copyright (c) 2026 YisusJe\n"),
        _write(tmp_path, ".github/ISSUE_TEMPLATE/bug.md", "## Bug Report\nSteps to reproduce.\n"),
        _write(
            tmp_path,
            ".github/workflows/ci.yml",
            "name: CI\n"
            "# Run automated test suite\n"
            "jobs:\n"
            "  test:\n"
            "    runs-on: ubuntu-latest\n"
            "    steps:\n"
            "      - run: echo 'Nota: Español in runtime echo is allowed'\n",
        ),
    ]
    assert check_tree(tmp_path, clean_files) == []

    bad_root = tmp_path / "bad_root"
    bad_rels = [
        _write(bad_root, "README.md", "# Mentora AI\nDocumentación en inglés.\n"),
        _write(bad_root, "CONTRIBUTING.md", "# Contribución\n"),
        _write(bad_root, "SECURITY.md", "# Seguridad\nPolítica de reporte.\n"),
        _write(bad_root, "THIRD_PARTY_NOTICES.md", "# Avisos\nLicencias de código.\n"),
        _write(bad_root, "LICENSE", "Licencia con cláusula.\n"),
        _write(bad_root, "NOTICE", "Aviso de atribución.\n"),
        _write(bad_root, ".github/ISSUE_TEMPLATE/bug.md", "## Descripción del error\n"),
        _write(
            bad_root,
            ".github/workflows/ci.yml",
            "name: CI\n# Ejecuta pruebas automáticas\non: [push]\n",
        ),
    ]
    violations = check_tree(bad_root, bad_rels)
    for rel in bad_rels:
        assert any(rel in v for v in violations), f"Expected violation for {rel}"
    assert len(violations) == len(bad_rels)

    binary_root = tmp_path / "binary_root"
    binary_root.mkdir(parents=True, exist_ok=True)
    (binary_root / "LICENSE").write_bytes(b"PolyForm\x00\n")
    (binary_root / "notice").write_bytes(b"Copyright \xff\xfe\n")
    binary_violations = check_tree(binary_root, ["LICENSE", "notice"])
    assert any("LICENSE" in v for v in binary_violations)
    assert any("notice" in v for v in binary_violations)
    assert len(binary_violations) == 2

    dot_slash_violations = check_tree(bad_root, ["./README.md", "./LICENSE"])
    assert any("./README.md:2:" in v for v in dot_slash_violations)
    assert any("./LICENSE:1:" in v for v in dot_slash_violations)
    assert len(dot_slash_violations) == 2
