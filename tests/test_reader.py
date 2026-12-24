"""Reading a project's sources: GitHub (read-only gh), folders, and summaries."""
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from app.projects import reader
from app.projects.reader import (
    PROJECT_TEXT_MAX, GhCli, GhNotFound, SourceError, SourceLimits, SourceText, gather_sources, join_sources,
    limits_for, normalize_repo, read_folder, read_github,
)
from app.store.db import Source
from tests.helpers import FakeGh


@pytest.mark.parametrize("text", [
    "example-org/sample-app", " https://github.com/example-org/sample-app ",
    "https://github.com/example-org/sample-app.git", "github.com/example-org/sample-app/",
])
def test_normalize_repo_accepts_owner_repo_and_urls(text):
    assert normalize_repo(text) == "example-org/sample-app"


@pytest.mark.parametrize("text", ["sample-app", "a/b/c", "../x", "a b/c", ""])
def test_normalize_repo_rejects_other_forms(text):
    with pytest.raises(ValueError, match="owner/repo"):
        normalize_repo(text)


def test_gh_cli_only_runs_read_only_gh_api_get():
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, stdout="{}", stderr="")

    gh = GhCli(run=run)
    assert gh.get("repos/example-org/x") == "{}"
    gh.get("repos/example-org/x/contents/README.md", raw=True)
    assert calls[0][0] == ["gh", "api", "--method", "GET", "repos/example-org/x"]
    assert calls[1][0] == ["gh", "api", "--method", "GET", "-H", "Accept: application/vnd.github.raw",
                           "repos/example-org/x/contents/README.md"]
    for _, kwargs in calls:
        assert kwargs["capture_output"] is True
        assert kwargs["timeout"] == 30.0
        assert kwargs["encoding"] == "utf-8"
        assert kwargs["errors"] == "replace"


def test_gh_cli_replaces_bytes_that_are_not_utf8():
    # A cp1252 README is not lost: non-UTF-8 bytes come out as � (using a real subprocess, not gh).
    def run(argv, **kwargs):
        return subprocess.run([sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'caf\\xe9 ok')"], **kwargs)

    assert GhCli(run=run).get("repos/o/r/contents/README.md", raw=True) == "caf� ok"


def _failing(exc=None, code=0, stderr=""):
    def run(argv, **kwargs):
        if exc is not None:
            raise exc
        return subprocess.CompletedProcess(argv, code, stdout="", stderr=stderr)
    return run


@pytest.mark.parametrize("run,expected,kind", [
    (_failing(exc=FileNotFoundError()), "Could not find the gh CLI", SourceError),
    (_failing(code=4, stderr="To get started with GitHub CLI, please run:  gh auth login"),
     "gh is not logged in", SourceError),
    (_failing(code=1, stderr="gh: Not Found (HTTP 404)"), "", GhNotFound),
    (_failing(exc=subprocess.TimeoutExpired(["gh"], 30.0)), "longer than 30 s", SourceError),
    (_failing(code=1, stderr="boom\nmore"), "gh failed: boom", SourceError),
])
def test_gh_cli_errors_are_localized(run, expected, kind):
    with pytest.raises(kind) as info:
        GhCli(run=run).get("repos/o/r")
    assert type(info.value) is kind
    assert expected in str(info.value)
    assert "more" not in str(info.value)


def _repo_responses(**extra):
    blobs = ["README.md", "docs/a.md", "z/notes.md", "diagramas/flow.mmd", "node_modules/x/README.md",
             "build/out.md", ".idea/w.md", "app/build.gradle.kts", "package.json", "src/Main.kt"]
    responses = {
        "repos/o/r": json.dumps({"default_branch": "main", "description": "Sync service"}),
        "repos/o/r/git/trees/main?recursive=1": json.dumps(
            {"tree": [{"path": p, "type": "blob"} for p in blobs] + [{"path": "docs", "type": "tree"}]}),
        "repos/o/r/contents/README.md?ref=main": "READMETEXT",
        "repos/o/r/contents/docs/a.md?ref=main": "DOCATEXT",
        "repos/o/r/contents/z/notes.md?ref=main": "NOTESTEXT",
        "repos/o/r/contents/diagramas/flow.mmd?ref=main": "FLOWTEXT",
        "repos/o/r/contents/app/build.gradle.kts?ref=main": "implementation(retrofit)",
        "repos/o/r/contents/package.json?ref=main": '{"name": "x"}',
        "repos/o/r/commits?per_page=30": json.dumps([{"commit": {"message": "Fix login\n\nlong body"}}]),
        "repos/o/r/pulls?state=all&per_page=20": json.dumps([{"number": 7, "title": "Add offline cache", "body": "Does X"}]),
    }
    responses.update(extra)
    return responses


def test_read_github_puts_readme_and_docs_first_and_skips_ignored_dirs():
    gh = FakeGh(_repo_responses())
    text = read_github(gh, "o/r", SourceLimits())
    assert text.startswith("=== SOURCE: GitHub repository o/r ===")
    assert "Description: Sync service" in text
    order = [text.index(f"--- {name} ---") for name in ("README.md", "docs/a.md", "diagramas/flow.mmd", "z/notes.md")]
    assert order == sorted(order)
    for header in ("--- DEPENDENCIES: app/build.gradle.kts ---", "--- RECENT COMMITS ---",
                   "--- PULL REQUESTS ---", "--- STRUCTURE ---"):
        assert header in text
    assert "Fix login" in text and "Add offline cache" in text
    assert text.count("src/Main.kt") == 1
    assert text.index("src/Main.kt") > text.index("--- STRUCTURE ---")
    assert not any("Main.kt" in path for path in gh.requested)
    for banned in ("node_modules", "build/", ".idea"):
        assert banned not in text


def test_read_github_quotes_the_branch_in_every_path():
    # A branch with "/", "#", or "&" would break the URL: it is escaped the same way in the tree and in each file.
    branch = "release/1#2&x=y"
    quoted = "release%2F1%232%26x%3Dy"
    gh = FakeGh({
        "repos/o/r": json.dumps({"default_branch": branch}),
        f"repos/o/r/git/trees/{quoted}?recursive=1": json.dumps({"tree": [{"path": "README.md", "type": "blob"}]}),
        f"repos/o/r/contents/README.md?ref={quoted}": "READMETEXT",
        "repos/o/r/commits?per_page=30": "[]",
        "repos/o/r/pulls?state=all&per_page=20": "[]",
    })
    assert "READMETEXT" in read_github(gh, "o/r", SourceLimits())
    assert f"repos/o/r/contents/README.md?ref={quoted}" in gh.requested


def test_read_github_respects_the_limits():
    responses = _repo_responses(**{
        "repos/o/r/contents/README.md?ref=main": "R" * 1000,
        "repos/o/r/contents/docs/a.md?ref=main": "A" * 1000,
        "repos/o/r/contents/z/notes.md?ref=main": "N" * 1000,
        "repos/o/r/contents/diagramas/flow.mmd?ref=main": "F" * 1000,
        "repos/o/r/commits?per_page=2": json.dumps([{"commit": {"message": f"commit{i}"}} for i in range(5)]),
    })
    limits = SourceLimits(doc_file=100, docs=250, commit_count=2, structure=50)
    text = read_github(FakeGh(responses), "o/r", limits)
    assert "R" * 100 in text and "R" * 101 not in text
    assert "A" * 100 in text
    assert "F" * 51 not in text and "N" * 10 not in text
    assert "commit0" in text and "commit1" in text and "commit2" not in text
    structure = text.split("--- STRUCTURE ---\n")[1]
    assert len(structure) <= 50


def test_read_github_missing_repo_is_a_localized_error():
    gh = FakeGh({"repos/o/r": GhNotFound("404")})
    with pytest.raises(SourceError, match='The repository "o/r" does not exist or your GitHub account does not have access'):
        read_github(gh, "o/r", SourceLimits())


def test_read_github_skips_a_file_that_fails():
    responses = _repo_responses(**{"repos/o/r/contents/docs/a.md?ref=main": SourceError("boom")})
    text = read_github(FakeGh(responses), "o/r", SourceLimits())
    assert "DOCATEXT" not in text
    assert "READMETEXT" in text and "NOTESTEXT" in text


def test_read_github_other_failures_after_the_first_call_do_not_abort():
    responses = _repo_responses(**{"repos/o/r/commits?per_page=30": SourceError("x"),
                                   "repos/o/r/pulls?state=all&per_page=20": SourceError("y")})
    text = read_github(FakeGh(responses), "o/r", SourceLimits())
    assert "READMETEXT" in text and "--- RECENT COMMITS ---" not in text and "--- PULL REQUESTS ---" not in text


def test_read_folder_stays_inside_the_root_and_reads_only_text(tmp_path):
    root = tmp_path / "proyecto"
    (root / "docs").mkdir(parents=True)
    (root / "node_modules" / "y").mkdir(parents=True)
    (root / "src").mkdir()
    (root / "README.md").write_text("HOLA README", encoding="utf-8")
    (root / "docs" / "x.mmd").write_text("graph TD", encoding="utf-8")
    (root / "node_modules" / "y" / "README.md").write_text("DEPS", encoding="utf-8")
    (root / "binario.md").write_bytes(b"\x00\x01abc")
    (root / "src" / "App.kt").write_text("class SECRETCODE", encoding="utf-8")
    outside = tmp_path / "secreto.md"
    outside.write_text("CONTENIDO FUERA", encoding="utf-8")
    try:
        os.symlink(outside, root / "fuera.md")
    except OSError:
        pytest.skip("sin permiso para crear enlaces simbólicos")

    def no_git(*args, **kwargs):
        pytest.fail("no debe llamar a git")

    text = read_folder(root, SourceLimits(), run=no_git)
    assert text.startswith("=== SOURCE: folder proyecto ===")
    assert str(tmp_path) not in text
    assert "HOLA README" in text and "graph TD" in text
    assert "node_modules" not in text and "DEPS" not in text
    assert "binario" not in text
    assert "CONTENIDO FUERA" not in text and "fuera.md" not in text
    assert "SECRETCODE" not in text
    assert text.count("src/App.kt") == 1
    assert text.index("src/App.kt") > text.index("--- STRUCTURE ---")


def test_read_folder_reads_git_log_only_when_the_folder_has_its_own_git(tmp_path):
    (tmp_path / "README.md").write_text("x", encoding="utf-8")
    calls = []

    def fake_run(*args, **kwargs):
        calls.append(args)
        raise AssertionError("no debe llamar a git")

    assert "RECENT COMMITS" not in read_folder(tmp_path, SourceLimits(), run=fake_run)
    assert calls == []
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t",
                    "commit", "-q", "-m", "Primer commit de prueba"], check=True)
    text = read_folder(tmp_path, SourceLimits())
    assert "--- RECENT COMMITS ---" in text
    assert "Primer commit de prueba" in text


def test_read_folder_stops_after_the_walk_limit(tmp_path, monkeypatch):
    for i in range(20):
        (tmp_path / f"f{i:02}.txt").write_text("x", encoding="utf-8")
    monkeypatch.setattr(reader, "MAX_WALK_ENTRIES", 5)
    text = read_folder(tmp_path, SourceLimits())
    structure = text.split("--- STRUCTURE ---\n")[1].splitlines()
    assert 1 <= len(structure) <= 5


def test_read_folder_that_does_not_exist_is_a_localized_error(tmp_path):
    with pytest.raises(SourceError, match='The folder ".*" does not exist'):
        read_folder(tmp_path / "nada", SourceLimits())


def test_limits_for_scales_the_code_sources_to_the_project_budget():
    assert limits_for(1, 0) == SourceLimits()
    assert limits_for(0, 0) == SourceLimits()
    assert limits_for(4, 0).docs == int(30_000 * 60_000 / (4 * 44_000))
    assert limits_for(1, 50_000).docs == int(30_000 * 10_000 / 44_000)
    assert limits_for(1, 70_000).docs == 200
    assert limits_for(4, 0).commit_count == 30
    assert SourceLimits().total() == 44_000


def _source(id, kind, location="", summary=""):
    return Source(id, 1, kind, location, summary, None, None)


def test_gather_sources_continues_after_a_failing_source():
    gh = FakeGh({"repos/o/r": GhNotFound("404")})
    out = gather_sources([_source(1, "github", "o/r"), _source(2, "summary", summary="Hice una app")], gh)
    assert [t.source_id for t in out] == [1, 2]
    assert out[0].text == "" and "does not exist" in out[0].error
    assert out[1].error is None
    assert out[1].text.startswith("=== SOURCE: written summary ===") and "Hice una app" in out[1].text


def test_gather_sources_turns_a_bad_repo_name_into_an_error():
    out = gather_sources([_source(1, "github", "nope")], FakeGh({}))
    assert out[0].text == "" and "owner/repo" in out[0].error


def test_join_sources_never_passes_the_project_budget():
    texts = [SourceText(1, "a" * 50_000, None), SourceText(2, "", "fallo"), SourceText(3, "b" * 50_000, None)]
    joined = join_sources(texts)
    assert len(joined) == PROJECT_TEXT_MAX
    assert joined.startswith("a" * 50_000 + "\n\nb")
    assert join_sources([SourceText(2, "", "fallo")]) == ""


@pytest.mark.skipif(os.name != "nt", reason="junctions are Windows-only")
def test_read_folder_does_not_walk_into_junctions(tmp_path):
    import _winapi
    root = tmp_path / "proyecto"
    root.mkdir()
    (root / "README.md").write_text("UNICO README", encoding="utf-8")
    outside = tmp_path / "fuera"
    outside.mkdir()
    (outside / "secreto.md").write_text("CONTENIDO FUERA", encoding="utf-8")
    _winapi.CreateJunction(str(root), str(root / "bucle"))
    _winapi.CreateJunction(str(outside), str(root / "salida"))
    text = read_folder(root, SourceLimits())
    assert text.count("UNICO README") == 1
    assert "bucle" not in text and "salida" not in text and "CONTENIDO FUERA" not in text
