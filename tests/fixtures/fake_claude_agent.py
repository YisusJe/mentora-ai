"""Mimics `claude -p` launched with the app's tools (stream-json) in tests.

Before each message it emits a `system/init` event with `tools` equal to what follows `--tools` plus the `mcp__`
entries from `--allowedTools`, the `clase` server connected, and `apiKeySource: "none"`, and then `result`, with
the USAGE tokens in `usage`.

FAKE_AGENT_MODE:
  ok          replies "eco: <text>"
  no_usage    like ok, but its `result` does not include `usage`
  argv        replies with the JSON of sys.argv
  cwd         replies with the JSON of {"cwd": os.getcwd(), "files": os.listdir()}
  env         replies "env: SI" if ANTHROPIC_API_KEY reached the process, "env: NO" if not
  lookup      replies with the JSON of {"no_cwd_lookup": the value of NoDefaultCurrentDirectoryInExePath or null,
              "api_key": whether ANTHROPIC_API_KEY reached the process}
  reads       before replying, writes two reads with ok: true and one with ok: false to COACH_TOOL_LOG
              (taken from the `--mcp-config` file)
  extra_tool  its init also lists Bash
  mcp_failed  its init says the clase server failed
  api_key     its init says "apiKeySource": "ANTHROPIC_API_KEY"
  no_init     replies without emitting any init
  error       replies with is_error and "Usage limit reached"
  hang        emits its init and never replies
  bad_second_init  the first init is good and subsequent ones also list Bash
In extra_tool, mcp_failed, and api_key, after init it waits WAIT_AFTER_BAD_INIT_S and only then creates
FAKE_AGENT_MARK and replies: if the file appears, the app did not kill the process in time.
"""
import json
import os
import sys
import time
from pathlib import Path

sys.stdin.reconfigure(encoding="utf-8")
sys.stdout.reconfigure(encoding="utf-8")

WAIT_AFTER_BAD_INIT_S = 1.0
BAD_INIT_MODES = ("extra_tool", "mcp_failed", "api_key")  # bad_second_init does not wait: only its 2nd init is bad
USAGE = {"input_tokens": 1234, "cache_creation_input_tokens": 5678, "cache_read_input_tokens": 91011,
         "output_tokens": 42}


def emit(event: dict) -> None:
    sys.stdout.write(json.dumps(event, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def allowed_tools() -> list[str]:
    """What follows `--allowedTools` up to the next option."""
    if "--allowedTools" not in sys.argv:
        return []
    tools = []
    for arg in sys.argv[sys.argv.index("--allowedTools") + 1:]:
        if arg.startswith("--"):
            break
        tools.append(arg)
    return tools


def own_tools() -> list[str]:
    """What follows `--tools`, comma-separated."""
    if "--tools" not in sys.argv:
        return []
    return [name for name in sys.argv[sys.argv.index("--tools") + 1].split(",") if name]


def tool_log() -> Path:
    config = Path(sys.argv[sys.argv.index("--mcp-config") + 1])
    return Path(json.loads(config.read_text(encoding="utf-8"))["mcpServers"]["clase"]["env"]["COACH_TOOL_LOG"])


def log_reads() -> None:
    def entry(url: str, final_url: str | None, ok: bool) -> str:
        return json.dumps({"tool": "read_doc", "url": url, "final_url": final_url, "ok": ok,
                           "chars": 1200 if ok else 0, "error": None if ok else "HTTP 404", "seconds": 0.1,
                           "at": "2026-11-19T10:00:00+00:00"}) + "\n"

    with open(tool_log(), "a", encoding="utf-8") as log:
        log.write(entry("https://docs.nestjs.com/guards", "https://docs.nestjs.com/guards", True))
        log.write(entry("https://docs.bullmq.io/guide/queues", "https://docs.bullmq.io/guide/queues/", True))
        log.write(entry("https://docs.nestjs.com/nope", None, False))


def init_event(mode: str, count: int = 1) -> dict:
    tools = own_tools() + [tool for tool in allowed_tools() if tool.startswith("mcp__")]
    if mode == "extra_tool" or (mode == "bad_second_init" and count > 1):
        tools.append("Bash")
    status = "failed" if mode == "mcp_failed" else "connected"
    source = "ANTHROPIC_API_KEY" if mode == "api_key" else "none"
    return {"type": "system", "subtype": "init", "model": "fake", "tools": tools,
            "mcp_servers": [{"name": "clase", "status": status}], "apiKeySource": source}


def reply_for(mode: str, text: str) -> str:
    if mode == "argv":
        return json.dumps(sys.argv)
    if mode == "cwd":
        return json.dumps({"cwd": os.getcwd(), "files": os.listdir()})
    if mode == "env":
        return "env: " + ("SI" if os.environ.get("ANTHROPIC_API_KEY") else "NO")
    if mode == "lookup":
        return json.dumps({"no_cwd_lookup": os.environ.get("NoDefaultCurrentDirectoryInExePath"),
                           "api_key": bool(os.environ.get("ANTHROPIC_API_KEY"))})
    return f"eco: {text}"


def main() -> None:
    mode = os.environ.get("FAKE_AGENT_MODE", "ok")
    inits = 0
    for line in sys.stdin:
        if not line.strip():
            continue
        text = json.loads(line)["message"]["content"]
        if mode != "no_init":
            inits += 1
            emit(init_event(mode, inits))
        if mode == "hang":
            time.sleep(60)
            continue
        if mode in BAD_INIT_MODES:
            time.sleep(WAIT_AFTER_BAD_INIT_S)
            Path(os.environ["FAKE_AGENT_MARK"]).touch()
        if mode == "error":
            emit({"type": "result", "subtype": "success", "is_error": True, "result": "Usage limit reached",
                  "usage": USAGE})
            continue
        if mode == "reads":
            log_reads()
        reply = reply_for(mode, text)
        emit({"type": "assistant", "message": {"content": [{"type": "text", "text": reply}]}})
        result = {"type": "result", "subtype": "success", "is_error": False, "result": reply}
        emit(result if mode == "no_usage" else {**result, "usage": USAGE})


if __name__ == "__main__":
    main()
