import json

from app.classes.activity import MAX_LINES, ActivityLog, clean_line, format_command_output, tail_tools_jsonl
from app.store.courses import CommandEntry


def test_clean_line_strips_ansi_control_chars_and_caps_length():
    raw = "\x1b[32m✓ passed\x1b[0m\x07\x08   \r\n"
    assert clean_line(raw) == "✓ passed"
    capped = clean_line("x" * 300, limit=20)
    assert len(capped) == 20 and capped.endswith("…")


def test_activity_log_ring_buffer_and_dedup():
    log = ActivityLog(kind="prepare", stage="init")
    log.add("line one")
    log.add("line one")
    assert log.snapshot()["lines"] == ["line one"]

    for i in range(MAX_LINES + 25):
        log.add(f"item {i}")
    snap = log.snapshot()
    assert len(snap["lines"]) == MAX_LINES
    assert snap["lines"][0] == "item 25" and snap["lines"][-1] == f"item {MAX_LINES + 24}"

    log.set_stage("writing")
    log.finish()
    done = log.snapshot()
    assert done["stage"] == "writing" and done["active"] is False


def test_activity_log_records_docs_and_claude_or_agy_events():
    log = ActivityLog(kind="route")
    log.record_doc("read_doc", "https://docs.aws.amazon.com/s3", True, 0.42)
    log.record_doc("doc_links", "https://docs.aws.amazon.com/s3", False, 1.1, "timeout")
    assert log.snapshot()["docs_read"] == 1
    assert log.snapshot()["stage"] == "docs"

    log.record_agent_event({"type": "system", "subtype": "init"})
    log.record_agent_event({
        "type": "assistant",
        "message": {
            "content": [
                {"type": "tool_use", "name": "mcp__clase__read_doc", "input": {"url": "https://docs.aws.amazon.com/x"}},
                {"type": "tool_use", "name": "mcp__clase__run", "input": {"command": "npx vitest run"}},
                {"type": "tool_use", "name": "mcp__clase__install", "input": {"packages": ["@aws-sdk/client-s3"]}},
                {"type": "tool_use", "name": "Write", "input": {"file_path": "src/s3.ts"}},
                {"type": "text", "text": '{"classes": [{"title": "x"}]}'},
                {"type": "text", "text": "Drafting the route outline\nSecond line"},
            ]
        },
    })
    log.record_agent_event({"event": "init"})
    log.record_agent_event({"event": "tool_call", "tool": "Read", "input": {"path": "package.json"}})
    log.record_agent_event({"event": "assistant", "content": "Checking S3 docs next"})

    lines = log.snapshot()["lines"]
    assert any(line.startswith("✓ read_doc https://docs.aws.amazon.com/s3") for line in lines)
    assert any("✗ doc_links https://docs.aws.amazon.com/s3 (timeout)" == line for line in lines)
    assert "[agent] run: npx vitest run" in lines
    assert "[agent] install: @aws-sdk/client-s3" in lines
    assert "[agent] Write src/s3.ts" in lines
    assert "[Instructor] Drafting the route outline" in lines
    assert "[agent] Read package.json" in lines
    assert "[Instructor] Checking S3 docs next" in lines
    assert not any("mcp__clase__read_doc" in line for line in lines)
    assert not any('"classes"' in line for line in lines)


def test_tail_tools_jsonl_reads_only_complete_lines_from_offset(tmp_path):
    path = tmp_path / "tools.jsonl"
    first = json.dumps({"tool": "read_doc", "url": "https://docs.aws.amazon.com/a", "ok": True, "seconds": 0.5})
    second_partial = '{"tool": "read_doc", "url": "https://docs.aws.amazon.com/b"'
    path.write_bytes(f"{first}\n{second_partial}".encode("utf-8"))

    log = ActivityLog(kind="route")
    offset = tail_tools_jsonl(path, 0, log)
    assert log.snapshot()["docs_read"] == 1
    assert offset == len(f"{first}\n".encode("utf-8"))

    with open(path, "ab") as f:
        f.write(b', "ok": true, "seconds": 0.3}\n')
    offset2 = tail_tools_jsonl(path, offset, log)
    assert log.snapshot()["docs_read"] == 2
    assert offset2 > offset


def test_format_command_output_includes_header_and_tail_lines():
    out_lines = "\n".join(f"line {i}" for i in range(15))
    entry = CommandEntry(
        role="app", tool="run", detail="npx vitest run", exit_code=1,
        seconds=4.26, timed_out=False, refused=False, output=out_lines, at="now",
    )
    formatted = format_command_output(entry)
    assert formatted[0] == "$ npx vitest run · 4.3 s (exit 1)"
    assert len(formatted) == 9
    assert formatted[-1] == "  line 14"
