"""Tests for OpenAIAgentSession and OpenAIBrain.open_agent tool-calling loop."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from app.brain.base import AgentTools, BrainTimeout, BrainUnavailable
from app.brain.openai_agent import MAX_TOOL_CALLS_PER_TURN, OpenAIAgentSession
from app.brain.openai_api import OpenAIBrain
from app.classes.activity import ActivityLog
from app.classes.box import ClassBox
from app.classes.docker import RunResult
from app.classes.docs import FetchResult
from tests.helpers import FakeDocker


def _ok_json(message: dict, *, finish_reason: str = "stop") -> httpx.Response:
    return httpx.Response(
        200,
        json={"choices": [{"message": message, "finish_reason": finish_reason}]},
    )


def _fake_fetch_factory(pages: dict[str, tuple[int, str]]):
    seen_urls: list[str] = []

    def fetch(url: str) -> FetchResult:
        seen_urls.append(url)
        entry = pages.get(url)
        if entry is None:
            return FetchResult(404, {"content-type": "text/html; charset=utf-8"}, b"Not found")
        status, html = entry
        return FetchResult(
            status,
            {"content-type": "text/html; charset=utf-8"},
            html.encode("utf-8"),
        )

    return fetch, seen_urls


def _make_box(tmp_path: Path, *, install: bool = True) -> tuple[Path, Path, ClassBox]:
    class_dir = tmp_path / "cls"
    project = class_dir / "project"
    project.mkdir(parents=True)
    box_path = class_dir / "box.json"
    box = ClassBox(
        folder=project,
        image="coach-class-node:fake",
        network="coach-class-net-1",
        deps_volume="coach-class-deps-1",
        label="coach.prep=1",
        approved=(("express", "4"), ("vitest", None)),
        lock_mark=class_dir / "lock.mark",
        commands_log=class_dir / "commands.jsonl",
        install=install,
        run_timeout_s=30.0,
        app_id="testapp1",
        docker_exe=FakeDocker.exe,
    )
    box.write(box_path)
    return project, box_path, box


async def test_doc_tools_loop_writes_log_and_preserves_docs_read_after_close(tmp_path: Path) -> None:
    doc_a = "https://docs.python.org/3/library/json.html"
    doc_b = "https://docs.python.org/3/library/pathlib.html"
    long_body_a = "JSON documentation body. " * 20
    long_body_b = "Pathlib documentation body. " * 20
    fetch, seen_urls = _fake_fetch_factory({
        doc_a: (200, f"<html><body><main><h1>JSON</h1><p>{long_body_a}</p><a href='{doc_b}'>pathlib</a></main></body></html>"),
        doc_b: (200, f"<html><body><main><h1>Pathlib</h1><p>{long_body_b}</p></main></body></html>"),
    })

    seen_requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_requests.append(body)
        step = len(seen_requests)
        if step == 1:
            return _ok_json(
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call_links",
                            "type": "function",
                            "function": {"name": "mcp__clase__doc_links", "arguments": json.dumps({"url": doc_a})},
                        }
                    ],
                },
                finish_reason="tool_calls",
            )
        if step == 2:
            return _ok_json(
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call_read",
                            "type": "function",
                            "function": {"name": "mcp__clase__read_doc", "arguments": json.dumps({"url": doc_b})},
                        }
                    ],
                },
                finish_reason="tool_calls",
            )
        return _ok_json({"role": "assistant", "content": "Final answer using pathlib docs."})

    root = tmp_path / "agents"
    session = OpenAIAgentSession(
        name="route-1",
        system_prompt="Read docs first.",
        model="gpt-4o",
        effort="",
        tools=AgentTools(doc_domains=("docs.python.org",)),
        timeout_s=15.0,
        root=root,
        base_url="https://api.example.com/v1",
        transport=httpx.MockTransport(handler),
        fetch=fetch,
    )
    run_dir = session.log_path.parent
    try:
        assert session.log_path.exists()
        assert session.docs_read() == frozenset()

        reply = await session.send("Plan the route.")
        assert reply == "Final answer using pathlib docs."
        assert doc_b in session.docs_read()
        assert doc_a not in session.docs_read()  # doc_links does not count as read_doc
        assert seen_urls == [doc_a, doc_b]

        log_lines = session.log_path.read_text(encoding="utf-8").splitlines()
        assert len(log_lines) == 2
        assert json.loads(log_lines[0])["tool"] == "doc_links"
        assert json.loads(log_lines[1])["tool"] == "read_doc"

        tool_names_sent = [t["function"]["name"] for t in seen_requests[0]["tools"]]
        assert tool_names_sent == ["mcp__clase__read_doc", "mcp__clase__doc_links"]
    finally:
        await session.close()
        await session.close()  # idempotent

    assert not run_dir.exists()
    assert doc_b in session.docs_read()
    with pytest.raises(BrainUnavailable, match="already closed"):
        await session.send("after close")


async def test_class_box_run_and_install_with_fake_docker_and_files_write(tmp_path: Path) -> None:
    project, box_path, box = _make_box(tmp_path, install=True)
    fake_docker = FakeDocker(on_run=lambda folder, cmd, opts: RunResult(0, "tests passed", 0.1))

    seen_requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_requests.append(body)
        step = len(seen_requests)
        if step == 1:
            return _ok_json({
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {
                            "name": "Write",
                            "arguments": json.dumps({"file_path": "src/index.ts", "content": "export const ok = true;\n"}),
                        },
                    },
                    {
                        "id": "c2",
                        "type": "function",
                        "function": {
                            "name": "mcp__clase__install",
                            "arguments": json.dumps({"packages": ["express"], "dev": False}),
                        },
                    },
                ],
            })
        if step == 2:
            return _ok_json({
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "c3",
                        "type": "function",
                        "function": {
                            "name": "Edit",
                            "arguments": json.dumps({
                                "file_path": "src/index.ts",
                                "old_string": "true",
                                "new_string": "1",
                            }),
                        },
                    },
                    {
                        "id": "c4",
                        "type": "function",
                        "function": {
                            "name": "mcp__clase__run",
                            "arguments": json.dumps({"command": "npm test"}),
                        },
                    },
                ],
            })
        return _ok_json({"role": "assistant", "content": "Prepared."})

    session = OpenAIAgentSession(
        name="prep-1",
        system_prompt="Prepare class.",
        model="gpt-4o",
        effort="",
        tools=AgentTools(
            doc_domains=("expressjs.com",),
            workdir=project,
            files="write",
            class_config=box_path,
            install=True,
        ),
        timeout_s=15.0,
        root=tmp_path / "agents",
        base_url="https://api.example.com/v1",
        transport=httpx.MockTransport(handler),
        docker=fake_docker,
    )
    try:
        reply = await session.send("Build it.")
        assert reply == "Prepared."
    finally:
        await session.close()

    assert (project / "src/index.ts").read_text(encoding="utf-8") == "export const ok = 1;\n"
    assert any(call[0] == "run" and "npm install" in call[2] for call in fake_docker.calls)
    assert any(call[0] == "run" and call[2] == "npm test" for call in fake_docker.calls)
    assert box.commands_log.exists()
    tool_names_sent = [t["function"]["name"] for t in seen_requests[0]["tools"]]
    assert tool_names_sent == [
        "mcp__clase__read_doc",
        "mcp__clase__doc_links",
        "mcp__clase__run",
        "mcp__clase__install",
        "Read",
        "Glob",
        "Grep",
        "Write",
        "Edit",
    ]


async def test_files_read_mode_and_disallowed_tools_fail_closed(tmp_path: Path) -> None:
    project, box_path, _ = _make_box(tmp_path, install=True)
    (project / "app.ts").write_text("const answer = 42;\n", encoding="utf-8")
    fake_docker = FakeDocker()
    fetch, seen_urls = _fake_fetch_factory({})

    seen_requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_requests.append(body)
        if len(seen_requests) == 1:
            return _ok_json({
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "t1", "type": "function", "function": {"name": "Read", "arguments": '{"file_path": "app.ts"}'}},
                    {"id": "t2", "type": "function", "function": {"name": "Write", "arguments": '{"file_path": "app.ts", "content": "hacked"}'}},
                    {"id": "t3", "type": "function", "function": {"name": "mcp__clase__read_doc", "arguments": '{"url": "https://docs.python.org/"}'}},
                    {"id": "t4", "type": "function", "function": {"name": "read_doc", "arguments": '{"url": "https://docs.python.org/"}'}},
                    {"id": "t5", "type": "function", "function": {"name": "mcp__clase__install", "arguments": '{"packages": ["express"]}'}},
                    {"id": "t6", "type": "function", "function": {"name": "install", "arguments": '{"packages": ["express"]}'}},
                    {"id": "t7", "type": "function", "function": {"name": "Bash", "arguments": '{"command": "whoami"}'}},
                ],
            })
        return _ok_json({"role": "assistant", "content": "Done reviewing."})

    # Reviewer profile: doc_domains=(), files="read", install=False
    session = OpenAIAgentSession(
        name="review-1",
        system_prompt="Review.",
        model="gpt-4o",
        effort="",
        tools=AgentTools(doc_domains=(), workdir=project, files="read", class_config=box_path, install=False),
        timeout_s=15.0,
        root=tmp_path / "agents",
        base_url="https://api.example.com/v1",
        transport=httpx.MockTransport(handler),
        fetch=fetch,
        docker=fake_docker,
    )
    try:
        reply = await session.send("Review solution.")
        assert reply == "Done reviewing."
    finally:
        await session.close()

    assert (project / "app.ts").read_text(encoding="utf-8") == "const answer = 42;\n"
    assert seen_urls == []
    assert fake_docker.calls == []

    tool_names_sent = [t["function"]["name"] for t in seen_requests[0]["tools"]]
    assert tool_names_sent == ["mcp__clase__run", "Read", "Glob", "Grep"]

    tool_msgs = [m for m in seen_requests[1]["messages"] if m["role"] == "tool"]
    assert len(tool_msgs) == 7
    assert "42" in tool_msgs[0]["content"]
    for disallowed_msg in tool_msgs[1:]:
        assert "unknown or disallowed tool" in disallowed_msg["content"]


async def test_bare_alias_inside_allowlist_and_quirks_recovery(tmp_path: Path) -> None:
    doc_url = "https://docs.python.org/3/tutorial/index.html"
    fetch, _ = _fake_fetch_factory({
        doc_url: (200, f"<html><body><main><h1>Tutorial</h1><p>{'Python tutorial. ' * 20}</p></main></body></html>"),
    })
    project, box_path, _ = _make_box(tmp_path, install=True)
    fake_docker = FakeDocker(on_run=lambda folder, cmd, opts: RunResult(0, "ran ok", 0.1))

    seen_requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_requests.append(body)
        step = len(seen_requests)
        if step == 1:
            # Test: finish_reason="stop" with tool_calls, missing id, bare alias, dict arguments,
            # malformed JSON, non-dict JSON, and assistant content alongside tool_calls.
            return _ok_json(
                {
                    "role": "assistant",
                    "content": "Checking documentation and running command.",
                    "tool_calls": [
                        {
                            "type": "function",
                            "function": {"name": "read_doc", "arguments": {"url": doc_url}},
                        },
                        {
                            "id": "   ",
                            "type": "function",
                            "function": {"name": "run", "arguments": "{bad json"},
                        },
                        {
                            "id": "arr-id",
                            "type": "function",
                            "function": {"name": "run", "arguments": "[1, 2, 3]"},
                        },
                        "not-a-dict-call",
                    ],
                },
                finish_reason="stop",
            )
        if step == 2:
            # Model self-corrects the malformed run call.
            return _ok_json(
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "fixed-run",
                            "type": "function",
                            "function": {"name": "run", "arguments": json.dumps({"command": "echo ok"})},
                        }
                    ],
                },
                finish_reason="stop",
            )
        return _ok_json({"role": "assistant", "content": "All recovered."})

    activity = ActivityLog("prep")
    session = OpenAIAgentSession(
        name="quirks-1",
        system_prompt="System.",
        model="gpt-4o",
        effort="",
        tools=AgentTools(
            doc_domains=("docs.python.org",),
            workdir=project,
            files="read",
            class_config=box_path,
            install=True,
        ),
        timeout_s=15.0,
        root=tmp_path / "agents",
        base_url="https://api.example.com/v1",
        transport=httpx.MockTransport(handler),
        fetch=fetch,
        docker=fake_docker,
    )
    session.set_event_listener(activity.record_agent_event)
    try:
        assert await session.send("Turn 1") == "All recovered."
        assert await session.send("Turn 2") == "All recovered."
    finally:
        await session.close()

    # Check assistant message normalization and tool_call_id consistency in round 2 request.
    assistant_msg = seen_requests[1]["messages"][2]
    assert assistant_msg["role"] == "assistant"
    assert assistant_msg["content"] == "Checking documentation and running command."
    assert assistant_msg["tool_calls"][0]["id"] == "call_0_0"
    assert assistant_msg["tool_calls"][0]["function"]["arguments"] == json.dumps({"url": doc_url})
    assert assistant_msg["tool_calls"][1]["id"] == "call_0_1"
    assert assistant_msg["tool_calls"][2]["id"] == "arr-id"
    assert assistant_msg["tool_calls"][3]["id"] == "call_0_3"

    tool_msgs = [m for m in seen_requests[1]["messages"] if m["role"] == "tool"]
    assert tool_msgs[0]["tool_call_id"] == "call_0_0"
    assert "Python tutorial." in tool_msgs[0]["content"]
    assert tool_msgs[1]["tool_call_id"] == "call_0_1"
    assert "Error: invalid JSON arguments" in tool_msgs[1]["content"]
    assert tool_msgs[2]["tool_call_id"] == "arr-id"
    assert "Error: invalid JSON arguments" in tool_msgs[2]["content"]
    assert tool_msgs[3]["tool_call_id"] == "call_0_3"
    assert "unknown or disallowed tool" in tool_msgs[3]["content"]

    # Second send() preserved full history from turn 1.
    last_turn_msgs = seen_requests[3]["messages"]
    assert last_turn_msgs[0]["role"] == "system"
    assert last_turn_msgs[1] == {"role": "user", "content": "Turn 1"}
    assert last_turn_msgs[-2] == {"role": "assistant", "content": "All recovered."}
    assert last_turn_msgs[-1] == {"role": "user", "content": "Turn 2"}

    # ActivityLog received init (once), assistant text, and canonical run tool_use (read_doc is silent there).
    snap = activity.snapshot()
    lines = "\n".join(snap["lines"])
    assert "Checking documentation and running command." in lines
    assert "run: echo ok" in lines
    assert doc_url in session.docs_read()


async def test_listener_exceptions_are_swallowed(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _ok_json({"role": "assistant", "content": "Hello."})

    session = OpenAIAgentSession(
        name="listener-1",
        system_prompt="Sys.",
        model="gpt-4o",
        effort="",
        tools=AgentTools(doc_domains=("docs.python.org",)),
        timeout_s=10.0,
        root=tmp_path / "agents",
        base_url="https://api.example.com/v1",
        transport=httpx.MockTransport(handler),
    )

    def broken_listener(event: dict) -> None:
        raise RuntimeError("boom")

    session.set_event_listener(broken_listener)
    try:
        with caplog.at_level(logging.DEBUG, logger="app.brain.openai_agent"):
            assert await session.send("Hi") == "Hello."
    finally:
        await session.close()
    assert any("boom" in rec.getMessage() or rec.exc_info for rec in caplog.records)


async def test_max_tool_rounds_exceeded_poisons_and_retains_run_dir(tmp_path: Path) -> None:
    doc_url = "https://docs.python.org/3/"
    fetch, _ = _fake_fetch_factory({
        doc_url: (200, f"<html><body><main><p>{'Docs text. ' * 25}</p></main></body></html>"),
    })

    def handler(request: httpx.Request) -> httpx.Response:
        return _ok_json({
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "mcp__clase__read_doc", "arguments": json.dumps({"url": doc_url})}},
            ],
        })

    session = OpenAIAgentSession(
        name="rounds-1",
        system_prompt="Sys.",
        model="gpt-4o",
        effort="",
        tools=AgentTools(doc_domains=("docs.python.org",)),
        timeout_s=10.0,
        root=tmp_path / "agents",
        base_url="https://api.example.com/v1",
        max_tool_rounds=2,
        transport=httpx.MockTransport(handler),
        fetch=fetch,
    )
    run_dir = session.log_path.parent
    try:
        with pytest.raises(BrainUnavailable, match="2"):
            await session.send("Loop forever")
        with pytest.raises(BrainUnavailable, match="already failed"):
            await session.send("Reuse attempt")
    finally:
        await session.close()

    assert run_dir.exists()


async def test_max_tool_calls_per_turn_exceeded_poisons_session(tmp_path: Path) -> None:
    assert MAX_TOOL_CALLS_PER_TURN == 20

    def handler(request: httpx.Request) -> httpx.Response:
        calls = [
            {"id": f"id-{i}", "type": "function", "function": {"name": "mcp__clase__doc_links", "arguments": "{}"}}
            for i in range(MAX_TOOL_CALLS_PER_TURN + 1)
        ]
        return _ok_json({"role": "assistant", "content": "", "tool_calls": calls})

    session = OpenAIAgentSession(
        name="toomany-1",
        system_prompt="Sys.",
        model="gpt-4o",
        effort="",
        tools=AgentTools(doc_domains=("docs.python.org",)),
        timeout_s=10.0,
        root=tmp_path / "agents",
        base_url="https://api.example.com/v1",
        transport=httpx.MockTransport(handler),
    )
    run_dir = session.log_path.parent
    try:
        with pytest.raises(BrainUnavailable, match=str(MAX_TOOL_CALLS_PER_TURN)):
            await session.send("Too many")
        with pytest.raises(BrainUnavailable, match="already failed"):
            await session.send("Again")
    finally:
        await session.close()

    assert run_dir.exists()


async def test_timeout_during_tool_loop_raises_brain_timeout_and_keeps_run_dir(tmp_path: Path) -> None:
    doc_url = "https://docs.python.org/3/"

    def slow_fetch(url: str) -> FetchResult:
        time.sleep(0.12)
        return FetchResult(
            200,
            {"content-type": "text/html; charset=utf-8"},
            f"<html><body><main><p>{'Slow docs. ' * 25}</p></main></body></html>".encode("utf-8"),
        )

    def handler(request: httpx.Request) -> httpx.Response:
        return _ok_json({
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "mcp__clase__read_doc", "arguments": json.dumps({"url": doc_url})}},
            ],
        })

    session = OpenAIAgentSession(
        name="timeout-1",
        system_prompt="Sys.",
        model="gpt-4o",
        effort="",
        tools=AgentTools(doc_domains=("docs.python.org",)),
        timeout_s=0.05,
        root=tmp_path / "agents",
        base_url="https://api.example.com/v1",
        transport=httpx.MockTransport(handler),
        fetch=slow_fetch,
    )
    run_dir = session.log_path.parent
    try:
        with pytest.raises(BrainTimeout):
            await session.send("Run slow tool")
        with pytest.raises(BrainUnavailable, match="already failed"):
            await session.send("After timeout")
    finally:
        await session.close()

    assert run_dir.exists()


async def test_cancellation_poisons_session_and_keeps_run_dir(tmp_path: Path) -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        started.set()
        await release.wait()
        return _ok_json({"role": "assistant", "content": "unreachable"})

    session = OpenAIAgentSession(
        name="cancel-1",
        system_prompt="Sys.",
        model="gpt-4o",
        effort="",
        tools=AgentTools(doc_domains=("docs.python.org",)),
        timeout_s=10.0,
        root=tmp_path / "agents",
        base_url="https://api.example.com/v1",
        transport=httpx.MockTransport(handler),
    )
    run_dir = session.log_path.parent
    task = asyncio.create_task(session.send("Wait"))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    with pytest.raises(BrainUnavailable, match="already failed"):
        await session.send("Reuse after cancel")
    await session.close()
    assert run_dir.exists()


async def test_close_during_inflight_send_marks_failure_and_keeps_run_dir(tmp_path: Path) -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        started.set()
        await release.wait()
        return _ok_json({"role": "assistant", "content": "late"})

    session = OpenAIAgentSession(
        name="close-inflight-1",
        system_prompt="Sys.",
        model="gpt-4o",
        effort="",
        tools=AgentTools(doc_domains=("docs.python.org",)),
        timeout_s=10.0,
        root=tmp_path / "agents",
        base_url="https://api.example.com/v1",
        transport=httpx.MockTransport(handler),
    )
    run_dir = session.log_path.parent
    task = asyncio.create_task(session.send("In flight"))
    await started.wait()
    await session.close()
    release.set()
    with pytest.raises(BrainUnavailable):
        await task
    assert run_dir.exists()


async def test_close_during_multi_tool_turn_stops_remaining_tools(tmp_path: Path) -> None:
    import threading

    urls = [f"https://docs.python.org/{i}" for i in (1, 2, 3)]
    first_started = threading.Event()
    release_first = threading.Event()
    seen_urls: list[str] = []

    def fetch(url: str) -> FetchResult:
        seen_urls.append(url)
        if url == urls[0]:
            first_started.set()
            release_first.wait(timeout=5.0)
        return FetchResult(
            200,
            {"content-type": "text/html; charset=utf-8"},
            f"<html><body><main><p>{'Doc content. ' * 20}</p></main></body></html>".encode("utf-8"),
        )

    def handler(request: httpx.Request) -> httpx.Response:
        return _ok_json({
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": f"c{i}", "type": "function", "function": {"name": "mcp__clase__read_doc", "arguments": json.dumps({"url": u})}}
                for i, u in enumerate(urls)
            ],
        })

    session = OpenAIAgentSession(
        name="close-tool-1",
        system_prompt="Sys.",
        model="gpt-4o",
        effort="",
        tools=AgentTools(doc_domains=("docs.python.org",)),
        timeout_s=10.0,
        root=tmp_path / "agents",
        base_url="https://api.example.com/v1",
        transport=httpx.MockTransport(handler),
        fetch=fetch,
    )
    run_dir = session.log_path.parent
    task = asyncio.create_task(session.send("Read three pages"))
    while not first_started.is_set():
        await asyncio.sleep(0.01)
    await session.close()
    release_first.set()
    with pytest.raises(BrainUnavailable):
        await task

    assert seen_urls == [urls[0]]
    assert run_dir.exists()


async def test_tool_call_id_trimming_and_collision_disambiguation(tmp_path: Path) -> None:
    doc_url = "https://docs.python.org/3/"
    fetch, _ = _fake_fetch_factory({
        doc_url: (200, f"<html><body><main><p>{'Docs body. ' * 25}</p></main></body></html>"),
    })
    seen_requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_requests.append(body)
        if len(seen_requests) == 1:
            args = json.dumps({"url": doc_url})
            return _ok_json({
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "call_0_1", "type": "function", "function": {"name": "mcp__clase__read_doc", "arguments": args}},
                    {"type": "function", "function": {"name": "mcp__clase__read_doc", "arguments": args}},
                    {"id": "dup", "type": "function", "function": {"name": "mcp__clase__read_doc", "arguments": args}},
                    {"id": "dup", "type": "function", "function": {"name": "mcp__clase__read_doc", "arguments": args}},
                    {"id": " padded ", "type": "function", "function": {"name": "mcp__clase__read_doc", "arguments": args}},
                ],
            })
        return _ok_json({"role": "assistant", "content": "Done."})

    session = OpenAIAgentSession(
        name="ids-1",
        system_prompt="Sys.",
        model="gpt-4o",
        effort="",
        tools=AgentTools(doc_domains=("docs.python.org",)),
        timeout_s=10.0,
        root=tmp_path / "agents",
        base_url="https://api.example.com/v1",
        transport=httpx.MockTransport(handler),
        fetch=fetch,
    )
    try:
        assert await session.send("Go") == "Done."
    finally:
        await session.close()

    assistant_msg = seen_requests[1]["messages"][2]
    assistant_ids = [tc["id"] for tc in assistant_msg["tool_calls"]]
    tool_ids = [m["tool_call_id"] for m in seen_requests[1]["messages"] if m["role"] == "tool"]
    assert assistant_ids == ["call_0_1", "call_0_1_1", "dup", "dup_1", "padded"]
    assert len(set(assistant_ids)) == 5
    assert tool_ids == assistant_ids


async def test_open_agent_uses_agent_timeout_not_session_timeout(tmp_path: Path) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.1)
        return _ok_json({"role": "assistant", "content": "Completed."})

    brain = OpenAIBrain(
        "https://api.example.com/v1",
        cwd=tmp_path,
        timeout_s=0.05,
        transport=httpx.MockTransport(handler),
    )
    agent = await brain.open_agent(
        "timeout-budget-1",
        "Sys",
        "gpt-4o",
        "",
        AgentTools(doc_domains=("docs.python.org",)),
        5.0,
    )
    try:
        assert await agent.send("Go") == "Completed."
    finally:
        await agent.close()


async def test_box_install_false_overrides_tools_install_true(tmp_path: Path) -> None:
    project, box_path, _ = _make_box(tmp_path, install=False)
    fake_docker = FakeDocker()
    seen_requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_requests.append(body)
        if len(seen_requests) == 1:
            return _ok_json({
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "i1", "type": "function", "function": {"name": "mcp__clase__install", "arguments": '{"packages": ["express"]}'}},
                    {"id": "i2", "type": "function", "function": {"name": "install", "arguments": '{"packages": ["express"]}'}},
                ],
            })
        return _ok_json({"role": "assistant", "content": "No install."})

    session = OpenAIAgentSession(
        name="no-install-1",
        system_prompt="Sys.",
        model="gpt-4o",
        effort="",
        tools=AgentTools(doc_domains=(), workdir=project, files="read", class_config=box_path, install=True),
        timeout_s=10.0,
        root=tmp_path / "agents",
        base_url="https://api.example.com/v1",
        transport=httpx.MockTransport(handler),
        docker=fake_docker,
    )
    try:
        assert await session.send("Try install") == "No install."
    finally:
        await session.close()

    tool_names_sent = [t["function"]["name"] for t in seen_requests[0]["tools"]]
    assert "mcp__clase__install" not in tool_names_sent
    tool_msgs = [m for m in seen_requests[1]["messages"] if m["role"] == "tool"]
    assert all("unknown or disallowed tool" in m["content"] for m in tool_msgs)
    assert fake_docker.calls == []


async def test_open_agent_ignores_preparer_effort_unless_coach_effort_set(tmp_path: Path) -> None:
    seen_bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_bodies.append(json.loads(request.content.decode("utf-8")))
        return _ok_json({"role": "assistant", "content": "Ready."})

    # Default coach_effort="" ignores caller effort="medium"
    brain_default = OpenAIBrain(
        "https://api.example.com/v1",
        api_key="sk-agent-secret",
        cwd=tmp_path,
        max_tool_rounds=12,
        coach_effort="",
        transport=httpx.MockTransport(handler),
    )
    agent1 = await brain_default.open_agent(
        "prep-a",
        "Sys",
        "gpt-4o",
        "medium",
        AgentTools(doc_domains=("docs.python.org",)),
        30.0,
    )
    try:
        assert await agent1.send("Go") == "Ready."
    finally:
        await agent1.close()

    assert "reasoning_effort" not in seen_bodies[0]

    # Explicit coach_effort="low" overrides caller effort="medium"
    brain_explicit = OpenAIBrain(
        "https://api.example.com/v1",
        api_key="sk-agent-secret",
        cwd=tmp_path,
        max_tool_rounds=12,
        coach_effort="low",
        transport=httpx.MockTransport(handler),
    )
    agent2 = await brain_explicit.open_agent(
        "prep-b",
        "Sys",
        "gpt-4o",
        "medium",
        AgentTools(doc_domains=("docs.python.org",)),
        30.0,
    )
    try:
        assert await agent2.send("Go") == "Ready."
    finally:
        await agent2.close()

    assert seen_bodies[1]["reasoning_effort"] == "low"


def test_init_validation_and_cleanup_on_failure(tmp_path: Path) -> None:
    root = tmp_path / "agents"

    for bad_name in ("", "UpperCase", "../escape", "bad name"):
        with pytest.raises(ValueError, match="Invalid agent run name"):
            OpenAIAgentSession(
                name=bad_name,
                system_prompt="Sys",
                model="gpt-4o",
                effort="",
                tools=AgentTools(doc_domains=("docs.python.org",)),
                timeout_s=10.0,
                root=root,
                base_url="https://api.example.com/v1",
            )
    assert not root.exists()

    # check_agent_tools rejection (e.g., no target or CLAUDE.md in workdir)
    with pytest.raises(BrainUnavailable):
        OpenAIAgentSession(
            name="bad-tools",
            system_prompt="Sys",
            model="gpt-4o",
            effort="",
            tools=AgentTools(),
            timeout_s=10.0,
            root=root,
            base_url="https://api.example.com/v1",
        )
    assert not root.exists()

    workdir = tmp_path / "proj"
    workdir.mkdir()
    (workdir / "CLAUDE.md").write_text("do not launch", encoding="utf-8")
    with pytest.raises(BrainUnavailable, match="config files"):
        OpenAIAgentSession(
            name="bad-workdir",
            system_prompt="Sys",
            model="gpt-4o",
            effort="",
            tools=AgentTools(doc_domains=("docs.python.org",), workdir=workdir, files="read"),
            timeout_s=10.0,
            root=root,
            base_url="https://api.example.com/v1",
        )
    assert not root.exists()

    # Cleanup of run_dir if setup fails after creating run_dir
    clean_workdir = tmp_path / "clean_proj"
    clean_workdir.mkdir()
    with patch("app.brain.openai_agent.WorkspaceTools", side_effect=RuntimeError("init boom")):
        with pytest.raises(RuntimeError, match="init boom"):
            OpenAIAgentSession(
                name="cleanup-test",
                system_prompt="Sys",
                model="gpt-4o",
                effort="",
                tools=AgentTools(doc_domains=("docs.python.org",), workdir=clean_workdir, files="read"),
                timeout_s=10.0,
                root=root,
                base_url="https://api.example.com/v1",
            )
    assert not list(root.glob("cleanup-test-*"))
