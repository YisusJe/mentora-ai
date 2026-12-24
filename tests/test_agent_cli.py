import asyncio
import json
import os
import sys
import time
from pathlib import Path

import pytest

from app.brain import agent_cli, base
from app.brain.agent_cli import (DOC_TOOLS, FORBIDDEN_ARGS, NEVER_TOOLS, agent_argv, check_init,
                                  successful_reads, sweep_agent_runs)
from app.brain.base import AgentTools, BrainError, BrainTimeout, BrainUnavailable
from app.brain.fake import FakeBrain
from app.brain.claude_cli import ClaudeCliBrain, _Process
from app.classes.tool_server import TOOL_SERVER_PATH

FAKE_AGENT = Path(__file__).parent / "fixtures" / "fake_claude_agent.py"
TOOLS = AgentTools(doc_domains=("docs.nestjs.com", "docs.bullmq.io"))
# After a bad init, the fake waits 1 s before leaving its mark: waiting a bit longer proves it was already dead.
AFTER_THE_FAKE_WOULD_ACT_S = 1.5


@pytest.fixture
async def agent(tmp_path, monkeypatch):
    opened = []

    async def make(mode, timeout_s=10.0):
        monkeypatch.setenv("FAKE_AGENT_MODE", mode)
        monkeypatch.setenv("FAKE_AGENT_MARK", str(tmp_path / "mark"))
        brain = ClaudeCliBrain(tmp_path / "cwd", command=[sys.executable, str(FAKE_AGENT)])
        session = await brain.open_agent("route-1", "Eres quien escribe la ruta.", "sonnet", "low", TOOLS, timeout_s)
        opened.append(session)
        return session

    yield make
    for session in opened:  # closing twice does nothing: tests that close themselves do not interfere
        await session.close()


def run_dirs(tmp_path: Path) -> list[Path]:
    root = tmp_path / "cwd" / "agents"
    return sorted(root.iterdir()) if root.exists() else []


async def assert_killed_before_it_could_act(session, tmp_path: Path) -> None:
    assert session._proc.proc.poll() is not None  # already dead when send returned the error
    await asyncio.sleep(AFTER_THE_FAKE_WOULD_ACT_S)
    assert not (tmp_path / "mark").exists()


async def test_the_agent_answers_and_keeps_the_conversation(agent):
    session = await agent("ok")
    pid = session._proc.proc.pid
    assert await session.send("hola") == "eco: hola"
    assert await session.send("¿y ahora? — café") == "eco: ¿y ahora? — café"
    assert session._proc.proc.pid == pid and session._proc.proc.poll() is None  # same process, alive


async def test_argv_has_the_limits_and_none_of_the_forbidden_flags(agent):
    argv = json.loads(await (await agent("argv")).send("x"))
    assert argv[argv.index("--tools") + 1] == ""
    for flag in ("--restricted", "--strict-mcp-config", "--no-session-persistence"):
        assert flag in argv
    assert argv[argv.index("--permission-prompts") + 1] == "none"
    start = argv.index("--allowedTools") + 1
    assert argv[start:start + 3] == ["mcp__clase__read_doc", "mcp__clase__doc_links", "--mcp-config"]
    assert (argv[argv.index("--model") + 1], argv[argv.index("--effort") + 1]) == ("sonnet", "low")
    assert Path(argv[argv.index("--system-prompt-file") + 1]).read_text(encoding="utf-8") == (
        "Eres quien escribe la ruta.")
    assert not set(argv) & set(FORBIDDEN_ARGS)


async def test_mcp_config_points_at_the_app_server_with_the_domains(agent):
    configs = []
    for _ in range(2):
        argv = json.loads(await (await agent("argv")).send("x"))
        path = Path(argv[argv.index("--mcp-config") + 1])
        configs.append((path, json.loads(path.read_text(encoding="utf-8"))))
    (path, config), (_, other) = configs
    assert list(config["mcpServers"]) == ["clase"]
    server = config["mcpServers"]["clase"]
    assert server["command"] == sys.executable
    assert server["args"] == [str(TOOL_SERVER_PATH)] and Path(server["args"][0]).is_absolute()
    assert server["env"]["COACH_DOC_DOMAINS"] == "docs.nestjs.com,docs.bullmq.io"
    # The Preparer's tool server starts in the class project: it never looks up programs in it.
    assert server["env"]["NoDefaultCurrentDirectoryInExePath"] == "1"
    log_path = Path(server["env"]["COACH_TOOL_LOG"])
    workdir = path.parent / "cwd"
    assert workdir.is_dir()
    assert log_path.is_absolute() and log_path.is_file() and not log_path.is_relative_to(workdir)
    assert log_path != Path(other["mcpServers"]["clase"]["env"]["COACH_TOOL_LOG"])  # a new one per session


async def test_claude_starts_in_an_empty_folder_of_its_own(agent, tmp_path):
    seen = json.loads(await (await agent("cwd")).send("x"))
    assert seen["files"] == []
    assert Path(seen["cwd"]).resolve().is_relative_to((tmp_path / "cwd" / "agents").resolve())
    assert Path(seen["cwd"]).name == "cwd" and Path(seen["cwd"]).parent.name.startswith("route-1-")


async def test_the_api_key_never_reaches_the_process(agent, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    assert await (await agent("env")).send("x") == "env: NO"


async def test_claude_never_looks_up_programs_in_its_working_folder(agent, monkeypatch):
    """Claude Code and its children start in the working folder, which for the Preparer is the class folder: looking up
    a program by name does not search inside it, even if the app environment says otherwise, and the API key stays out."""
    monkeypatch.setenv("NoDefaultCurrentDirectoryInExePath", "0")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    seen = json.loads(await (await agent("lookup")).send("x"))
    assert seen == {"no_cwd_lookup": "1", "api_key": False}


async def test_docs_read_are_the_successful_reads_normalized(agent):
    session = await agent("reads")
    assert session.docs_read() == frozenset()
    await session.send("x")
    expected = {"https://docs.nestjs.com/guards", "https://docs.bullmq.io/guide/queues"}
    assert session.docs_read() == expected
    await session.close()
    assert session.docs_read() == expected  # its folder no longer exists, but what was read is not lost


async def test_unexpected_tool_kills_the_agent(agent, tmp_path):
    session = await agent("extra_tool")
    with pytest.raises(BrainUnavailable, match="tools the app did not grant: Bash"):
        await session.send("x")
    await assert_killed_before_it_could_act(session, tmp_path)
    with pytest.raises(BrainUnavailable):  # not reused
        await session.send("otra vez")


async def test_a_failed_tool_server_kills_the_agent(agent, tmp_path):
    session = await agent("mcp_failed")
    with pytest.raises(BrainUnavailable, match="app tools did not start"):
        await session.send("x")
    await assert_killed_before_it_could_act(session, tmp_path)


async def test_an_api_key_source_kills_the_agent(agent, tmp_path):
    session = await agent("api_key")
    with pytest.raises(BrainUnavailable, match="subscription"):
        await session.send("x")
    await assert_killed_before_it_could_act(session, tmp_path)


async def test_a_bad_init_kills_the_process_in_the_event_handler_itself(agent):
    # The `ask` thread kills it immediately: it does not wait for a free thread in the shared pool to do it in `send`.
    session = await agent("hang")
    assert session._proc.proc.poll() is None
    with pytest.raises(BrainUnavailable, match="subscription"):
        session._on_event(init(apiKeySource="ANTHROPIC_API_KEY"))
    assert session._proc.proc.poll() is not None


async def test_each_result_logs_its_token_usage_with_the_session_name(agent, caplog):
    session = await agent("ok")
    with caplog.at_level("INFO", logger="app.brain.agent_cli"):
        assert await session.send("x") == "eco: x"
    [record] = [r for r in caplog.records if "tokens" in r.getMessage()]
    message = record.getMessage()
    assert record.levelname == "INFO" and "route-1" in message
    for number in ("1234", "5678", "91011", "42"):  # input, cache creation, cache read, and output from the fake
        assert number in message


async def test_a_result_without_usage_logs_nothing_and_does_not_fail(agent, caplog):
    session = await agent("no_usage")
    with caplog.at_level("INFO", logger="app.brain.agent_cli"):
        assert await session.send("x") == "eco: x"
        session._on_event({"type": "result", "usage": "no es un objeto"})
    assert not [r for r in caplog.records if "tokens" in r.getMessage()]


def test_the_fake_leaves_its_mark_when_nobody_stops_it(tmp_path, monkeypatch):
    # Control for the three previous tests: without the init check, the fake does leave its mark.
    monkeypatch.setenv("FAKE_AGENT_MODE", "extra_tool")
    monkeypatch.setenv("FAKE_AGENT_MARK", str(tmp_path / "mark"))
    process = _Process([sys.executable, str(FAKE_AGENT), "--allowedTools", *DOC_TOOLS], tmp_path)
    try:
        assert process.ask("x", 10.0) == "eco: x"
    finally:
        process.close()
    assert (tmp_path / "mark").exists()


async def test_a_reply_without_init_is_refused(agent):
    session = await agent("no_init")
    with pytest.raises(BrainUnavailable, match="tools"):
        await session.send("x")
    assert session._proc.proc.poll() is not None


async def test_timeout_kills_the_process_without_retrying(agent):
    session = await agent("hang", timeout_s=0.5)
    process = session._proc
    start = time.monotonic()
    with pytest.raises(BrainTimeout):
        await session.send("x")
    assert time.monotonic() - start < 3
    assert process.proc.poll() is not None and session._proc is process  # dead and without another process
    with pytest.raises(BrainUnavailable):
        await session.send("otra vez")


async def test_a_cancelled_send_kills_the_agent(agent):
    session = await agent("hang", timeout_s=30.0)
    task = asyncio.create_task(session.send("x"))
    await asyncio.sleep(0.5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert session._proc.proc.poll() is not None
    with pytest.raises(BrainUnavailable):
        await session.send("otra vez")


async def test_error_result_raises_unavailable(agent):
    session = await agent("error")
    with pytest.raises(BrainUnavailable, match="Usage limit reached"):
        await session.send("x")
    assert session._proc.proc.poll() is not None


async def test_send_after_close_raises(agent):
    session = await agent("ok")
    await session.close()
    with pytest.raises(BrainUnavailable, match="already closed"):
        await session.send("x")


async def test_close_removes_the_run_folder_after_a_clean_run(agent, tmp_path):
    session = await agent("ok")
    await session.send("x")
    [run] = run_dirs(tmp_path)
    assert run.name.startswith("route-1-") and len(run.name) == len("route-1-") + 8
    assert sorted(child.name for child in run.iterdir()) == ["cwd", "mcp.json", "prompt.md", "tools.jsonl"]
    await session.close()
    assert run_dirs(tmp_path) == []


async def test_a_failed_run_keeps_its_folder_for_diagnosis(agent, tmp_path, caplog):
    session = await agent("error")
    with pytest.raises(BrainUnavailable):
        await session.send("x")
    [run] = run_dirs(tmp_path)
    with caplog.at_level("WARNING", logger="app.brain.agent_cli"):
        await session.close()
    assert run_dirs(tmp_path) == [run] and (run / "mcp.json").is_file()
    assert any(str(run) in record.getMessage() for record in caplog.records)


@pytest.mark.parametrize("domains", [("docs.nestjs.com,evil.test",), ("https://docs.nestjs.com",), ("github.com",),
                                     ("Docs.NestJS.com",), ()])
async def test_dirty_domains_never_reach_the_command_line(tmp_path, domains):
    brain = ClaudeCliBrain(tmp_path / "cwd", command=[sys.executable, str(FAKE_AGENT)])
    with pytest.raises(BrainUnavailable):
        await brain.open_agent("route-1", "x", "sonnet", "low", AgentTools(domains), 10.0)
    assert run_dirs(tmp_path) == []  # neither folder nor process


@pytest.mark.parametrize("name", ["../fuera", "route 1", "", "Route-1", "a/b"])
async def test_a_name_that_is_not_a_plain_folder_name_is_refused(tmp_path, name):
    brain = ClaudeCliBrain(tmp_path / "cwd", command=[sys.executable, str(FAKE_AGENT)])
    with pytest.raises(ValueError):
        await brain.open_agent(name, "x", "sonnet", "low", TOOLS, 10.0)
    assert not (tmp_path / "cwd").exists()


# --- pure helpers ------------------------------------------------------------------------------------------------

def test_agent_argv_is_exactly_the_documented_command(tmp_path):
    argv = agent_argv(["claude"], "sonnet", "low", TOOLS, tmp_path / "mcp.json", tmp_path / "prompt.md")
    assert argv == [
        "claude", "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
        "--model", "sonnet", "--effort", "low", "--no-session-persistence",
        "--restricted", "--strict-mcp-config", "--permission-prompts", "none",
        "--tools", "", "--allowedTools", "mcp__clase__read_doc", "mcp__clase__doc_links",
        "--mcp-config", str(tmp_path / "mcp.json"), "--system-prompt-file", str(tmp_path / "prompt.md"),
    ]


@pytest.mark.parametrize("command", [["claude", "--safe-mode"], ["claude", "--bare"],
                                     ["claude", "--dangerously-skip-permissions"],
                                     ["claude", "--allow-dangerously-skip-permissions"],
                                     ["claude", "--permission-mode", "bypassPermissions"],
                                     ["claude", "--permission-mode=bypassPermissions"],
                                     ["claude", "--safe-mode=true"]])
def test_agent_argv_refuses_any_forbidden_argument(tmp_path, command):
    with pytest.raises(BrainUnavailable, match="forbidden arguments"):
        agent_argv(command, "sonnet", "low", TOOLS, tmp_path / "mcp.json", tmp_path / "prompt.md")


@pytest.mark.parametrize("model, effort", [("bypassPermissions", "low"), ("--safe-mode", "low"), ("sonnet", ""),
                                           ("sonnet", "--settings")])
def test_agent_argv_refuses_values_that_are_missing_or_options(tmp_path, model, effort):
    with pytest.raises(BrainUnavailable):
        agent_argv(["claude"], model, effort, TOOLS, tmp_path / "mcp.json", tmp_path / "prompt.md")


@pytest.mark.parametrize("never", [*NEVER_TOOLS, "--settings", "Bash(ls)"])
def test_agent_argv_refuses_never_tools_and_options_as_tools(tmp_path, monkeypatch, never):
    monkeypatch.setattr(agent_cli, "tool_names", lambda tools: ((never,), DOC_TOOLS))
    with pytest.raises(BrainUnavailable):
        agent_argv(["claude"], "sonnet", "low", TOOLS, tmp_path / "mcp.json", tmp_path / "prompt.md")


# --- the Preparer: Claude files in the class project -------------------------------------------------------------

def class_folders(tmp_path: Path):
    root = tmp_path / "clase"
    project = root / "project"
    project.mkdir(parents=True)
    box = tmp_path / "box.json"
    box.write_text("{}")
    return root, project, box


def preparer(project: Path, box: Path, **changes) -> AgentTools:
    values = dict(workdir=project, files="write", class_config=box, install=True)
    values.update(changes)
    return AgentTools(("docs.nestjs.com",), **values)


def test_the_preparer_argv(tmp_path):
    _, project, box = class_folders(tmp_path)
    argv = agent_argv(["claude"], "sonnet", "medium", preparer(project, box), tmp_path / "mcp.json",
                      tmp_path / "prompt.md")
    assert argv[argv.index("--tools") + 1] == "Read,Glob,Grep,Write,Edit"
    allowed = argv[argv.index("--allowedTools") + 1: argv.index("--mcp-config")]
    assert allowed == ["mcp__clase__read_doc", "mcp__clase__doc_links", "mcp__clase__run", "mcp__clase__install",
                       "Edit(./**)"]
    assert "--restricted" in argv and "--safe-mode" not in argv


def test_the_route_writer_argv_is_unchanged(tmp_path):
    argv = agent_argv(["claude"], "sonnet", "low", TOOLS, tmp_path / "mcp.json", tmp_path / "prompt.md")
    assert argv[argv.index("--tools") + 1] == ""
    assert argv[argv.index("--allowedTools") + 1: argv.index("--mcp-config")] == list(DOC_TOOLS)


def test_read_only_files_and_run_without_install(tmp_path):
    _, project, box = class_folders(tmp_path)
    tools = preparer(project, box, files="read", install=False)
    argv = agent_argv(["claude"], "sonnet", "low", tools, tmp_path / "mcp.json", tmp_path / "prompt.md")
    assert argv[argv.index("--tools") + 1] == "Read,Glob,Grep"
    allowed = argv[argv.index("--allowedTools") + 1: argv.index("--mcp-config")]
    assert allowed == [*DOC_TOOLS, "mcp__clase__run"]


def test_init_with_file_tools_is_accepted_and_bash_is_not():
    allowed = ["Read", "Glob", *DOC_TOOLS]
    check_init(init(tools=allowed), allowed)
    with pytest.raises(BrainUnavailable, match="Bash"):
        check_init(init(tools=[*allowed, "Bash"]), allowed)


@pytest.mark.parametrize("where", ["project", "root"])
@pytest.mark.parametrize("planted", ["CLAUDE.md", "CLAUDE.local.md", ".mcp.json", ".claude/settings.json"])
async def test_a_folder_with_config_files_is_refused_before_launch(tmp_path, where, planted):
    root, project, box = class_folders(tmp_path)
    target = (project if where == "project" else root) / planted
    target.parent.mkdir(exist_ok=True)
    target.write_text("{}")
    tools = preparer(project, box)
    brain = ClaudeCliBrain(tmp_path / "cwd", command=[sys.executable, str(FAKE_AGENT)])
    with pytest.raises(BrainUnavailable, match="config files"):
        await brain.open_agent("class-1", "x", "sonnet", "low", tools, 10.0)
    assert run_dirs(tmp_path) == [] and not (tmp_path / "cwd").exists()  # neither run folder nor cwd/
    with pytest.raises(BrainUnavailable, match="config files"):
        await FakeBrain(lambda s, t: t).open_agent("class-1", "x", "sonnet", "low", tools, 10.0)


async def test_an_empty_claude_folder_is_allowed(tmp_path):
    root, project, box = class_folders(tmp_path)
    (project / ".claude").mkdir()
    (root / ".claude").mkdir()
    agent = await FakeBrain(lambda s, t: t).open_agent("class-1", "x", "sonnet", "low", preparer(project, box), 10.0)
    assert agent is not None


@pytest.mark.parametrize("where", ["project", "root"])
@pytest.mark.parametrize("planted", ["GEMINI.md", "AGENTS.md", ".agents/rules.md", ".agent"])
def test_agy_config_files_are_refused_by_config_files_in_and_check_agent_tools(tmp_path, where, planted):
    root, project, box = class_folders(tmp_path)
    folder = project if where == "project" else root
    target = folder / planted
    target.parent.mkdir(exist_ok=True)
    target.write_text("# config")
    assert base.config_files_in(folder) == [planted]
    with pytest.raises(BrainUnavailable, match="config files"):
        base.check_agent_tools(preparer(project, box))


@pytest.mark.parametrize("where", ["project", "root"])
def test_agent_symlink_is_refused_by_config_files_in_and_check_agent_tools(tmp_path, where, monkeypatch):
    root, project, box = class_folders(tmp_path)
    folder = project if where == "project" else root
    link = folder / ".agent"
    try:
        link.symlink_to(tmp_path / "outside")
    except OSError:
        # Without symlink privileges on Windows, simulate a broken symlink at `.agent`.
        original_is_symlink = Path.is_symlink
        monkeypatch.setattr(Path, "is_symlink", lambda self: self == link or original_is_symlink(self))
    assert base.config_files_in(folder) == [".agent"]
    with pytest.raises(BrainUnavailable, match="config files"):
        base.check_agent_tools(preparer(project, box))


def test_an_empty_agents_folder_is_allowed(tmp_path):
    root, project, box = class_folders(tmp_path)
    (project / ".agents").mkdir()
    (root / ".agents").mkdir()
    assert base.config_files_in(project) == []
    assert base.config_files_in(root) == []
    base.check_agent_tools(preparer(project, box))


@pytest.mark.parametrize("changes", [dict(files="rw"), dict(workdir=None), dict(class_config=None),
                                     dict(workdir=Path("relativa")), dict(class_config=Path("relativa"))])
async def test_bad_tool_combinations_are_refused(tmp_path, changes):
    _, project, box = class_folders(tmp_path)
    with pytest.raises(BrainUnavailable):
        await FakeBrain(lambda s, t: t).open_agent("class-1", "x", "sonnet", "low", preparer(project, box, **changes),
                                                   10.0)


async def test_install_without_a_class_is_refused():
    tools = AgentTools(("docs.nestjs.com",), install=True)
    with pytest.raises(BrainUnavailable):
        await FakeBrain(lambda s, t: t).open_agent("x", "x", "sonnet", "low", tools, 10.0)


async def test_the_agent_works_in_the_project_folder_and_gets_the_class_config(tmp_path, monkeypatch):
    _, project, box = class_folders(tmp_path)
    monkeypatch.setenv("FAKE_AGENT_MODE", "cwd")
    brain = ClaudeCliBrain(tmp_path / "cwd", command=[sys.executable, str(FAKE_AGENT)])
    session = await brain.open_agent("class-1", "x", "sonnet", "low", preparer(project, box), 10.0)
    try:
        assert Path(json.loads(await session.send("x"))["cwd"]).resolve() == project.resolve()
        (run,) = run_dirs(tmp_path)
        config = json.loads((run / "mcp.json").read_text(encoding="utf-8"))
        assert config["mcpServers"]["clase"]["env"]["COACH_CLASS_CONFIG"] == str(box)
    finally:
        await session.close()


async def test_the_preparer_init_lists_the_file_tools_and_is_accepted(tmp_path, monkeypatch):
    _, project, box = class_folders(tmp_path)
    monkeypatch.setenv("FAKE_AGENT_MODE", "ok")
    brain = ClaudeCliBrain(tmp_path / "cwd", command=[sys.executable, str(FAKE_AGENT)])
    session = await brain.open_agent("class-1", "x", "sonnet", "low", preparer(project, box), 10.0)
    try:
        assert await session.send("hola") == "eco: hola"
    finally:
        await session.close()


async def test_a_bad_init_on_a_later_turn_kills_the_agent(agent):
    session = await agent("bad_second_init")
    assert await session.send("uno") == "eco: uno"
    with pytest.raises(BrainUnavailable, match="Bash"):
        await session.send("dos")
    assert session._proc.proc.poll() is not None


async def test_close_during_a_send_kills_the_process(agent, tmp_path):
    session = await agent("hang", timeout_s=60.0)
    task = asyncio.create_task(session.send("x"))
    await asyncio.sleep(0.5)
    started = time.monotonic()
    await session.close()
    with pytest.raises(BrainError):
        await asyncio.wait_for(task, 10)
    assert time.monotonic() - started < 10
    assert len(run_dirs(tmp_path)) == 1  # as on any failure, its folder is preserved


def test_sweep_removes_only_old_runs(tmp_path):
    root = tmp_path / "agents"
    old, recent = root / "route-1-aaaaaaaa", root / "route-2-bbbbbbbb"
    for folder in (old, recent):
        folder.mkdir(parents=True)
        (folder / "prompt.md").write_text("texto")
    loose = root / "suelto.txt"
    loose.write_text("x")
    long_ago = time.time() - 10 * 24 * 3600
    for path in (old, loose):
        os.utime(path, (long_ago, long_ago))
    assert sweep_agent_runs(root) == 1
    assert not old.exists() and recent.exists() and loose.exists()


def test_sweep_only_touches_folders_named_like_runs(tmp_path):
    root = tmp_path / "agents"
    long_ago = time.time() - 10 * 24 * 3600
    names = ["route-1-aaaaaaaa", "notarun", "route-2-BBBBBBBB", "route-1-aaaaaaa", "route-1-aaaaaaaaa", "Route-3-cccccccc"]
    for name in names:
        (root / name).mkdir(parents=True)
        os.utime(root / name, (long_ago, long_ago))
    assert sweep_agent_runs(root) == 1
    assert sorted(child.name for child in root.iterdir()) == sorted(names[1:])


def test_a_permission_error_while_checking_the_folder_is_a_refusal(tmp_path, monkeypatch):
    _, project, box = class_folders(tmp_path)

    def denied(folder):
        raise PermissionError("denegado")

    monkeypatch.setattr(base, "config_files_in", denied)
    with pytest.raises(BrainUnavailable, match="Could not inspect"):
        base.check_agent_tools(preparer(project, box))


def test_sweep_of_a_missing_root_does_nothing(tmp_path):
    assert sweep_agent_runs(tmp_path / "nada") == 0


def init(**changes):
    event = {"type": "system", "subtype": "init", "tools": list(DOC_TOOLS),
             "mcp_servers": [{"name": "clase", "status": "connected"}], "apiKeySource": "none"}
    event.update(changes)
    return {key: value for key, value in event.items() if value is not ...}


@pytest.mark.parametrize("event", [init(), init(tools=["mcp__clase__read_doc"])])
def test_check_init_accepts_what_the_app_gave(event):
    check_init(event, DOC_TOOLS)


@pytest.mark.parametrize("event, message", [
    (init(tools=[*DOC_TOOLS, "Bash"]), "tools the app did not grant: Bash"),
    (init(tools=["WebFetch", "Read"]), "tools the app did not grant: WebFetch, Read"),
    (init(tools=...), "tools"),
    (init(tools="mcp__clase__read_doc"), "tools"),
    (init(tools=None), "tools"),
    (init(mcp_servers=[{"name": "clase", "status": "failed"}]), "app tools did not start"),
    (init(mcp_servers=[{"name": "clase"}]), "app tools did not start"),
    (init(mcp_servers=[]), "app tools did not start"),
    (init(mcp_servers=...), "app tools did not start"),
    (init(mcp_servers={"clase": "connected"}), "app tools did not start"),
    (init(mcp_servers=[{"name": "clase", "status": "connected"}, {"name": "otro", "status": "connected"}]),
     "tool servers the app did not grant: otro"),
    (init(mcp_servers=[{"name": "clase", "status": "connected"}, "raro"]), "tool servers the app did not grant"),
    (init(apiKeySource="ANTHROPIC_API_KEY"), "subscription"),
    (init(apiKeySource=None), "subscription"),
    (init(apiKeySource=...), "subscription"),  # real init always includes it: if missing, subscription is not confirmed
])
def test_check_init_fails_closed(event, message):
    with pytest.raises(BrainUnavailable, match=message):
        check_init(event, DOC_TOOLS)


def test_successful_reads_tolerates_a_missing_file(tmp_path):
    assert successful_reads(tmp_path / "no-existe.jsonl") == frozenset()


def test_successful_reads_counts_only_read_doc_lines_that_worked(tmp_path):
    def line(**entry):
        base = {"tool": "read_doc", "url": None, "final_url": None, "ok": True, "chars": 10, "error": None,
                "seconds": 0.1, "at": "2026-11-19T10:00:00+00:00"}
        return json.dumps({**base, **entry})

    log = tmp_path / "tools.jsonl"
    log.write_text("\n".join([
        line(url="https://DOCS.nestjs.com/guards/#uso", final_url="https://docs.nestjs.com/guards"),
        "",
        "esto no es JSON",
        "[1, 2]",
        line(tool="doc_links", url="https://docs.nestjs.com/modules", final_url="https://docs.nestjs.com/modules"),
        line(url="https://docs.nestjs.com/nope", ok=False, error="HTTP 404"),
        line(url=None, ok=False, error="`url` must be a string."),
        line(url={"no": "texto"}, ok=False),
        line(url="https://docs.nestjs.com/pipes", final_url=None, ok="true"),
        line(url="https://docs.bullmq.io/guide", final_url="https://docs.bullmq.io/guide/intro/"),
        line(url="https://[roto", final_url="https://docs.bullmq.io/what-is-bullmq"),
        '{"tool": "read_doc", "url": "https://docs.nestjs.com/cortada',
    ]) + "\n", encoding="utf-8")
    assert successful_reads(log) == {
        "https://docs.nestjs.com/guards",
        "https://docs.bullmq.io/guide", "https://docs.bullmq.io/guide/intro",
        "https://docs.bullmq.io/what-is-bullmq",
    }


def test_reviewer_no_web_read_only_files_with_run_only(tmp_path):
    _, project, box = class_folders(tmp_path)
    tools = AgentTools(doc_domains=(), workdir=project, files="read", class_config=box, install=False)
    base.check_agent_tools(tools)
    argv = agent_argv(["claude"], "sonnet", "medium", tools, tmp_path / "mcp.json", tmp_path / "prompt.md")
    assert argv[argv.index("--tools") + 1] == "Read,Glob,Grep"
    allowed = argv[argv.index("--allowedTools") + 1: argv.index("--mcp-config")]
    assert allowed == ["mcp__clase__run"]
    assert agent_cli.tool_names(tools) == (("Read", "Glob", "Grep"), ("mcp__clase__run",))
    with pytest.raises(BrainUnavailable):
        base.check_agent_tools(AgentTools(doc_domains=(), workdir=project, files="read", class_config=None))

