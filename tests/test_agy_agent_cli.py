import asyncio
import json
import os
import sys
import time
from pathlib import Path

import pytest

from app.brain import agy_cli
from app.brain.agent_cli import sweep_agent_runs
from app.brain.agy_agent_cli import (
    AGY_FORBIDDEN_ARGS,
    agy_agent_argv,
    agy_agent_settings,
    check_agy_init,
    normalize_agy_path,
)
from app.brain.agy_cli import AgyCliBrain, _AgyProcess
from app.brain.base import AgentTools, BrainError, BrainTimeout, BrainUnavailable
from app.classes.tool_server import TOOL_SERVER_PATH

FAKE_AGY_AGENT = Path(__file__).parent / "fixtures" / "fake_agy_agent.py"
TOOLS = AgentTools(doc_domains=("docs.nestjs.com", "docs.bullmq.io"))
# After a bad init, the fake waits 1 s before leaving its mark: waiting a bit longer proves it was already dead.
AFTER_THE_FAKE_WOULD_ACT_S = 1.5


@pytest.fixture
async def agy_agent(tmp_path, monkeypatch):
    opened = []

    async def make(mode: str, timeout_s: float = 10.0, tools: AgentTools = TOOLS, name: str = "route-1",
                   model: str = "gemini-4-carbon", effort: str = "medium"):
        monkeypatch.setenv("FAKE_AGY_AGENT_MODE", mode)
        monkeypatch.setenv("FAKE_AGY_AGENT_MARK", str(tmp_path / "mark"))
        brain = AgyCliBrain(tmp_path / "cwd", command=[sys.executable, str(FAKE_AGY_AGENT)])
        session = await brain.open_agent(name, "Eres quien escribe la ruta.", model, effort, tools, timeout_s)
        opened.append(session)
        return session

    yield make
    for session in opened:
        await session.close()


def run_dirs(tmp_path: Path) -> list[Path]:
    root = tmp_path / "cwd" / "agents"
    return sorted(root.iterdir()) if root.exists() else []


def class_folders(tmp_path: Path, parent_name: str = "clase", project_name: str = "project"):
    root = tmp_path / parent_name
    project = root / project_name
    project.mkdir(parents=True)
    box = tmp_path / "box.json"
    box.write_text("{}", encoding="utf-8")
    return root, project, box


def preparer(project: Path, box: Path, **changes) -> AgentTools:
    values = dict(workdir=project, files="write", class_config=box, install=True)
    values.update(changes)
    return AgentTools(("docs.nestjs.com",), **values)


async def assert_killed_before_it_could_act(session, tmp_path: Path) -> None:
    assert session._proc.proc.poll() is not None
    await asyncio.sleep(AFTER_THE_FAKE_WOULD_ACT_S)
    assert not (tmp_path / "mark").exists()


async def test_agent_answers_and_keeps_conversation(agy_agent):
    session = await agy_agent("ok")
    pid = session._proc.proc.pid
    assert await session.send("hola") == "eco: hola"
    assert await session.send("¿y ahora? — café") == "eco: ¿y ahora? — café"
    assert session._proc.proc.pid == pid and session._proc.proc.poll() is None


def test_normalize_agy_path_strips_drive_keeps_leading_slash_and_handles_spaces(tmp_path):
    spaced = tmp_path / "coach-classes" / "mi clase"
    spaced.mkdir(parents=True)
    normalized = normalize_agy_path(spaced)
    assert normalized.startswith("/")
    assert not normalized.endswith("/")
    assert not normalized.endswith("/**")
    assert normalized.endswith("/coach-classes/mi clase")
    assert ":" not in normalized[:2]

    if sys.platform == "win32":
        assert normalize_agy_path(Path(r"C:\Users\andré\Desktop\coach-classes\mi clase")) == (
            "/Users/andré/Desktop/coach-classes/mi clase"
        )
        assert normalize_agy_path(Path("C:/")) == "/"


def test_agy_agent_settings_by_file_access(tmp_path):
    _, project, box = class_folders(tmp_path, "mi clase", "proyectó")
    workdir_norm = normalize_agy_path(project)

    none_settings = agy_agent_settings(TOOLS)
    assert none_settings["agentMode"] == ""
    assert none_settings["toolPermission"] == "request-review"
    assert none_settings["allowNonWorkspaceAccess"] is False
    assert none_settings["disableSlashCommands"] is True
    assert "modelProvider" not in none_settings
    assert none_settings["permissions"]["allow"] == ["mcp(clase/read_doc)", "mcp(clase/doc_links)"]
    assert set(none_settings["permissions"]["deny"]) >= {
        "command(*)", "read_url(*)", "execute_url(*)", "read_file(*)", "write_file(*)",
    }

    read_settings = agy_agent_settings(preparer(project, box, files="read", install=False))
    assert read_settings["agentMode"] == ""
    assert read_settings["toolPermission"] == "request-review"
    assert read_settings["allowNonWorkspaceAccess"] is False
    assert read_settings["disableSlashCommands"] is True
    assert f"read_file({workdir_norm})" in read_settings["permissions"]["allow"]
    assert "mcp(clase/run)" in read_settings["permissions"]["allow"]
    assert "mcp(clase/install)" not in read_settings["permissions"]["allow"]
    assert "write_file(*)" in read_settings["permissions"]["deny"]
    assert "read_file(*)" not in read_settings["permissions"]["deny"]

    write_settings = agy_agent_settings(preparer(project, box, files="write", install=True))
    assert write_settings["agentMode"] == "accept-edits"
    assert write_settings["toolPermission"] == "request-review"
    assert write_settings["allowNonWorkspaceAccess"] is False
    assert write_settings["disableSlashCommands"] is True
    assert "modelProvider" not in write_settings
    assert "mcp(clase/run)" in write_settings["permissions"]["allow"]
    assert "mcp(clase/install)" in write_settings["permissions"]["allow"]
    assert f"write_file({workdir_norm})" in write_settings["permissions"]["allow"]
    assert "read_file(*)" not in write_settings["permissions"]["deny"]
    assert "write_file(*)" not in write_settings["permissions"]["deny"]
    assert {"command(*)", "read_url(*)", "execute_url(*)"}.issubset(set(write_settings["permissions"]["deny"]))


async def test_workdir_stays_clean_and_is_passed_via_add_dir_with_spaces_and_accents(agy_agent, tmp_path):
    root, project, box = class_folders(tmp_path, "mi clase", "proyectó")
    tools = preparer(project, box, files="write", install=True)
    session = await agy_agent("argv", tools=tools, name="prepare-1", model="gemini-4-carbon", effort="medium")
    argv = json.loads(await session.send("x"))

    assert "--add-dir" in argv
    assert argv[argv.index("--add-dir") + 1] == str(project)
    assert argv[argv.index("--model") + 1] == "gemini-4-carbon-medium"
    assert "--effort" not in argv
    assert "--disable-slash-commands" in argv
    assert not set(argv) & set(AGY_FORBIDDEN_ARGS)

    settings_path = Path(argv[argv.index("--settings") + 1])
    assert settings_path.is_file()
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    assert "modelProvider" not in settings
    assert f"write_file({normalize_agy_path(project)})" in settings["permissions"]["allow"]

    [run_dir] = run_dirs(tmp_path)
    assert settings_path.parent == run_dir
    expected_cwd = run_dir / "cwd"
    assert (expected_cwd / "GEMINI.md").read_text(encoding="utf-8") == "Eres quien escribe la ruta."
    mcp_path = expected_cwd / ".agents" / "mcp_config.json"
    mcp_config = json.loads(mcp_path.read_text(encoding="utf-8"))
    assert list(mcp_config["mcpServers"]) == ["clase"]
    server = mcp_config["mcpServers"]["clase"]
    assert server["command"] == sys.executable
    assert server["args"] == [str(TOOL_SERVER_PATH)] and Path(server["args"][0]).is_absolute()
    assert server["env"]["COACH_DOC_DOMAINS"] == "docs.nestjs.com"
    assert server["env"]["COACH_CLASS_CONFIG"] == str(box)
    assert server["env"]["NoDefaultCurrentDirectoryInExePath"] == "1"

    session_cwd = await agy_agent("cwd", tools=tools, name="prepare-2")
    seen_cwd = json.loads(await session_cwd.send("x"))
    run_dirs_now = run_dirs(tmp_path)
    prepare_2_dir = [d for d in run_dirs_now if d.name.startswith("prepare-2-")][0]
    assert Path(seen_cwd["cwd"]).resolve() == (prepare_2_dir / "cwd").resolve()
    assert "GEMINI.md" in seen_cwd["files"]
    assert "mcp_config.json" in seen_cwd["agents_files"]

    # Neither `tools.workdir` nor its parent receives Antigravity config files.
    assert list(project.iterdir()) == []
    assert sorted(p.name for p in root.iterdir()) == ["proyectó"]


async def test_api_keys_and_cwd_lookup_are_blocked(agy_agent, monkeypatch):
    monkeypatch.setenv("Gemini_Api_Key", "gk-test")
    monkeypatch.setenv("google_api_key", "gk-other")
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "1")
    monkeypatch.setenv("google_cloud_project", "proj")
    monkeypatch.setenv("Google_Cloud_Location", "us-central1")
    monkeypatch.setenv("NoDefaultCurrentDirectoryInExePath", "0")

    assert await (await agy_agent("env")).send("x") == "env: NO"
    seen = json.loads(await (await agy_agent("lookup")).send("x"))
    assert seen == {"no_cwd_lookup": "1", "api_key": False}


async def test_docs_read_returns_successful_reads_after_close(agy_agent):
    session = await agy_agent("reads")
    assert session.docs_read() == frozenset()
    await session.send("x")
    expected = {"https://docs.nestjs.com/guards", "https://docs.bullmq.io/guide/queues"}
    assert session.docs_read() == expected
    await session.close()
    assert session.docs_read() == expected


@pytest.mark.parametrize("mode", ["no_init", "no_mcp_tool", "always_proceed"])
async def test_bad_init_kills_process_before_reply(agy_agent, tmp_path, mode):
    session = await agy_agent(mode)
    with pytest.raises(BrainUnavailable):
        await session.send("x")
    await assert_killed_before_it_could_act(session, tmp_path)
    with pytest.raises(BrainUnavailable):
        await session.send("otra vez")


def test_fake_agy_agent_leaves_mark_when_unchecked(tmp_path, monkeypatch):
    # Control for the previous test: without validating `init`, the fake does touch the mark.
    monkeypatch.setenv("FAKE_AGY_AGENT_MODE", "no_mcp_tool")
    monkeypatch.setenv("FAKE_AGY_AGENT_MARK", str(tmp_path / "mark"))
    process = _AgyProcess([sys.executable, str(FAKE_AGY_AGENT)], tmp_path)
    try:
        assert process.ask("x", 10.0) == "eco: x"
    finally:
        process.close()
    assert (tmp_path / "mark").exists()


async def test_close_deletes_clean_run_dir_and_keeps_failed_one(agy_agent, tmp_path, caplog):
    clean = await agy_agent("ok")
    assert await clean.send("x") == "eco: x"
    [clean_dir] = run_dirs(tmp_path)
    assert clean_dir.name.startswith("route-1-") and len(clean_dir.name) == len("route-1-") + 8
    assert sorted(p.name for p in clean_dir.iterdir()) == ["cwd", "settings.json", "tools.jsonl"]
    await clean.close()
    assert run_dirs(tmp_path) == []

    failed = await agy_agent("error", name="route-2")
    with pytest.raises(BrainUnavailable, match="Usage limit reached"):
        await failed.send("x")
    [failed_dir] = run_dirs(tmp_path)
    with caplog.at_level("WARNING", logger="app.brain.agy_agent_cli"):
        await failed.close()
    assert run_dirs(tmp_path) == [failed_dir]
    assert (failed_dir / "settings.json").is_file()
    assert any(str(failed_dir) in r.getMessage() for r in caplog.records)


# --- pure helpers, validation, and lifecycle ---------------------------------------------------------------------


def test_agy_agent_argv_model_effort_and_forbidden_args(tmp_path):
    settings_file = tmp_path / "settings.json"
    argv_known = agy_agent_argv(["agy"], "gemini-4-carbon", "high", TOOLS, settings_file)
    assert argv_known == [
        "agy",
        "--input-format", "stream-json",
        "--output-format", "stream-json",
        "--disable-slash-commands",
        "--model", "gemini-4-carbon-high",
        "--settings", str(settings_file),
    ]

    argv_custom = agy_agent_argv(["agy"], "custom-model", "low", TOOLS, settings_file)
    assert argv_custom[argv_custom.index("--model") + 1] == "custom-model"
    assert argv_custom[argv_custom.index("--effort") + 1] == "low"

    for bad_cmd in (
        ["agy", "--dangerously-skip-permissions"],
        ["agy", "--dangerously-skip-permissions=true"],
        ["agy", "--mode=auto"],
        ["agy", "--mode", "auto"],
        ["agy", "--permission-mode=always-proceed"],
    ):
        with pytest.raises(BrainUnavailable, match="forbidden arguments"):
            agy_agent_argv(bad_cmd, "gemini-4-carbon", "medium", TOOLS, settings_file)

    for bad_model, bad_effort in (
        ("", "low"),
        ("--settings", "low"),
        ("gemini-4-carbon", ""),
        ("gemini-4-carbon", "--settings"),
        ("always-proceed", "low"),
    ):
        with pytest.raises(BrainUnavailable):
            agy_agent_argv(["agy"], bad_model, bad_effort, TOOLS, settings_file)

    with pytest.raises(BrainUnavailable):
        agy_agent_argv([], "gemini-4-carbon", "medium", TOOLS, settings_file)


@pytest.mark.parametrize("bad_tools", [
    AgentTools(files="rw"),
    AgentTools(files="read", workdir=None),
    AgentTools(install=True),
])
def test_agy_agent_settings_rejects_invalid_tools(bad_tools):
    with pytest.raises(BrainUnavailable):
        agy_agent_settings(bad_tools)


async def test_bad_init_kills_process_in_event_handler_immediately(agy_agent):
    session = await agy_agent("hang")
    assert session._proc.proc.poll() is None
    with pytest.raises(BrainUnavailable, match="call_mcp_tool"):
        session._on_event({"event": "init", "init": {"tools": ["read_file"], "permission_mode": "request-review"}})
    assert session._proc.proc.poll() is not None


def test_check_agy_init_accepts_valid_and_fails_closed():
    valid = {
        "event": "init",
        "init": {"tools": ["call_mcp_tool", "read_file"], "permission_mode": "request-review"},
    }
    check_agy_init(valid)

    for bad in (
        {"event": "result", "init": {"tools": ["call_mcp_tool"], "permission_mode": "request-review"}},
        {"event": "init", "init": None},
        {"event": "init", "init": {"tools": [], "permission_mode": "request-review"}},
        {"event": "init", "init": {"tools": "call_mcp_tool", "permission_mode": "request-review"}},
        {"event": "init", "init": {"tools": ["read_file"], "permission_mode": "request-review"}},
        {"event": "init", "init": {"tools": ["call_mcp_tool"], "permission_mode": "always-proceed"}},
        {"event": "init", "init": {"tools": ["call_mcp_tool"], "permission_mode": "ALWAYS-PROCEED"}},
    ):
        with pytest.raises(BrainUnavailable):
            check_agy_init(bad)


@pytest.mark.parametrize("domains", [("docs.nestjs.com,evil.test",), ("https://docs.nestjs.com",), ("github.com",), ()])
async def test_dirty_domains_are_refused_without_creating_run_dir(tmp_path, domains):
    brain = AgyCliBrain(tmp_path / "cwd", command=[sys.executable, str(FAKE_AGY_AGENT)])
    with pytest.raises(BrainUnavailable):
        await brain.open_agent("route-1", "x", "gemini-4-carbon", "medium", AgentTools(domains), 10.0)
    assert run_dirs(tmp_path) == []


@pytest.mark.parametrize("name", ["../fuera", "route 1", "", "Route-1", "a/b"])
async def test_invalid_run_name_is_refused_without_creating_cwd(tmp_path, name):
    brain = AgyCliBrain(tmp_path / "cwd", command=[sys.executable, str(FAKE_AGY_AGENT)])
    with pytest.raises(ValueError):
        await brain.open_agent(name, "x", "gemini-4-carbon", "medium", TOOLS, 10.0)
    assert not (tmp_path / "cwd").exists()


@pytest.mark.parametrize("where", ["project", "root"])
@pytest.mark.parametrize("planted", ["GEMINI.md", "AGENTS.md", ".agents/rules.md", ".agent", "CLAUDE.md"])
async def test_config_files_in_workdir_or_parent_are_refused_before_launch(tmp_path, where, planted):
    root, project, box = class_folders(tmp_path)
    target = (project if where == "project" else root) / planted
    target.parent.mkdir(exist_ok=True)
    target.write_text("# config", encoding="utf-8")
    brain = AgyCliBrain(tmp_path / "cwd", command=[sys.executable, str(FAKE_AGY_AGENT)])
    with pytest.raises(BrainUnavailable, match="config files"):
        await brain.open_agent("class-1", "x", "gemini-4-carbon", "medium", preparer(project, box), 10.0)
    assert run_dirs(tmp_path) == [] and not (tmp_path / "cwd").exists()


async def test_timeout_cancel_close_during_send_and_send_after_close(agy_agent, tmp_path):
    timed_out = await agy_agent("hang", timeout_s=0.5, name="hang-1")
    proc = timed_out._proc
    start = time.monotonic()
    with pytest.raises(BrainTimeout):
        await timed_out.send("x")
    assert time.monotonic() - start < 3
    assert proc.proc.poll() is not None and timed_out._proc is proc
    with pytest.raises(BrainUnavailable):
        await timed_out.send("otra vez")

    cancelled = await agy_agent("hang", timeout_s=30.0, name="hang-2")
    task = asyncio.create_task(cancelled.send("x"))
    await asyncio.sleep(0.5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cancelled._proc.proc.poll() is not None
    with pytest.raises(BrainUnavailable):
        await cancelled.send("otra vez")

    closing = await agy_agent("hang", timeout_s=60.0, name="hang-3")
    inflight = asyncio.create_task(closing.send("x"))
    await asyncio.sleep(0.5)
    await closing.close()
    with pytest.raises(BrainError):
        await asyncio.wait_for(inflight, 10)
    with pytest.raises(BrainUnavailable, match="already closed"):
        await closing.send("otra vez")
    assert any(d.name.startswith("hang-3-") for d in run_dirs(tmp_path))


async def test_missing_command_cleans_orphan_run_dir(tmp_path):
    brain = AgyCliBrain(tmp_path / "cwd", command=["comando-inexistente-agy-xyz"])
    with pytest.raises(BrainUnavailable):
        await brain.open_agent("route-1", "x", "gemini-4-carbon", "medium", TOOLS, 10.0)
    assert run_dirs(tmp_path) == []


async def test_open_agent_uses_default_agy_command_when_omitted(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_AGY_AGENT_MODE", "ok")
    monkeypatch.setattr(agy_cli, "default_agy_command", lambda: [sys.executable, str(FAKE_AGY_AGENT)])
    brain = AgyCliBrain(tmp_path / "cwd")
    session = await brain.open_agent("route-1", "x", "gemini-4-carbon", "medium", TOOLS, 10.0)
    try:
        assert await session.send("hola") == "eco: hola"
    finally:
        await session.close()


def test_sweep_agent_runs_cleans_old_agy_runs(tmp_path):
    root = tmp_path / "agy_cwd" / "agents"
    old, recent = root / "prepare-1-aaaaaaaa", root / "route-2-bbbbbbbb"
    for folder in (old, recent):
        folder.mkdir(parents=True)
        (folder / "settings.json").write_text("{}", encoding="utf-8")
    loose = root / "suelto.txt"
    loose.write_text("x", encoding="utf-8")
    long_ago = time.time() - 10 * 24 * 3600
    for path in (old, loose):
        os.utime(path, (long_ago, long_ago))
    assert sweep_agent_runs(root) == 1
    assert not old.exists() and recent.exists() and loose.exists()


def test_agy_reviewer_no_web_read_only_settings_and_argv(tmp_path):
    _, project, box = class_folders(tmp_path)
    tools = AgentTools(doc_domains=(), workdir=project, files="read", class_config=box, install=False)
    settings = agy_agent_settings(tools)
    assert settings["agentMode"] == ""
    assert settings["toolPermission"] == "request-review"
    assert settings["permissions"]["allow"] == ["mcp(clase/run)", f"read_file({normalize_agy_path(project)})"]
    assert set(settings["permissions"]["deny"]) >= {"command(*)", "read_url(*)", "execute_url(*)", "write_file(*)"}
    argv = agy_agent_argv(["agy"], "gemini-4-carbon", "medium", tools, tmp_path / "settings.json")
    assert "--add-dir" in argv and argv[argv.index("--add-dir") + 1] == str(project)

