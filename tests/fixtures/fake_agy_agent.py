"""Mimics `agy` launched as an agent with `.agents/mcp_config.json`, `GEMINI.md`, and `--settings` in tests.

On startup it emits `init` once with `tools` and `permission_mode` nested inside `event["init"]` (except in
`no_init`), and then reads `{"event": "user", "message": {"content": ...}}` messages from `stdin`.

FAKE_AGY_AGENT_MODE:
  ok              replies "eco: <text>"
  argv            replies with the JSON of sys.argv
  cwd             replies with the JSON of {"cwd", "files", "agents_files"}
  env             replies "env: SI" if any SCRUBBED_ENV_VARS variable reached the process, "env: NO" if not
  lookup          replies with the JSON of {"no_cwd_lookup", "api_key"}
  reads           before replying, writes two reads with ok: true and one with ok: false to COACH_TOOL_LOG
                  (taken from `.agents/mcp_config.json`)
  error           replies with status="ERROR" and "Usage limit reached"
  hang            emits its init and never replies to messages
  no_init         starts without emitting `init` and replies with `step_update` and `result`
  no_mcp_tool     its init does not include `call_mcp_tool` in `tools`
  always_proceed  its init says `permission_mode: "always-proceed"`

In invalid-init modes (`no_mcp_tool`, `always_proceed`, and after emitting `result` in `no_init`), it waits
`WAIT_AFTER_BAD_INIT_S` and touches `FAKE_AGY_AGENT_MARK`: if the file appears, the app did not kill the process in time.
"""
import json
import os
import sys
import time
from pathlib import Path

sys.stdin.reconfigure(encoding="utf-8")
sys.stdout.reconfigure(encoding="utf-8")

WAIT_AFTER_BAD_INIT_S = 1.0
BAD_INIT_MODES = ("no_mcp_tool", "always_proceed")
SCRUBBED_ENV_VARS = (
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "GOOGLE_GENAI_USE_VERTEXAI",
    "GOOGLE_CLOUD_PROJECT",
    "GOOGLE_CLOUD_LOCATION",
)


def emit(event: dict) -> None:
    sys.stdout.write(json.dumps(event, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def model_arg() -> str:
    if "--model" in sys.argv:
        idx = sys.argv.index("--model")
        if idx + 1 < len(sys.argv):
            return sys.argv[idx + 1]
    return "fake"


def settings_data() -> dict:
    if "--settings" not in sys.argv:
        return {}
    idx = sys.argv.index("--settings")
    if idx + 1 >= len(sys.argv):
        return {}
    raw = sys.argv[idx + 1]
    candidate = Path(raw)
    if candidate.is_file():
        return json.loads(candidate.read_text(encoding="utf-8"))
    return json.loads(raw)


def tool_log() -> Path:
    config = Path(os.getcwd()) / ".agents" / "mcp_config.json"
    return Path(json.loads(config.read_text(encoding="utf-8"))["mcpServers"]["clase"]["env"]["COACH_TOOL_LOG"])


def log_reads() -> None:
    def entry(url: str, final_url: str | None, ok: bool) -> str:
        return json.dumps({
            "tool": "read_doc",
            "url": url,
            "final_url": final_url,
            "ok": ok,
            "chars": 1200 if ok else 0,
            "error": None if ok else "HTTP 404",
            "seconds": 0.1,
            "at": "2026-12-05T10:00:00+00:00",
        }) + "\n"

    with open(tool_log(), "a", encoding="utf-8") as log:
        log.write(entry("https://docs.nestjs.com/guards", "https://docs.nestjs.com/guards", True))
        log.write(entry("https://docs.bullmq.io/guide/queues", "https://docs.bullmq.io/guide/queues/", True))
        log.write(entry("https://docs.nestjs.com/nope", None, False))


def touch_mark() -> None:
    mark = os.environ.get("FAKE_AGY_AGENT_MARK")
    if mark:
        Path(mark).touch()


def init_event(mode: str) -> dict:
    settings = settings_data()
    tools = ["read_file", "write_file"] if mode == "no_mcp_tool" else ["call_mcp_tool", "read_file", "write_file"]
    permission_mode = "always-proceed" if mode == "always_proceed" else settings.get("toolPermission", "request-review")
    return {
        "event": "init",
        "conversation_id": "fake-agent-conv",
        "init": {
            "model": model_arg(),
            "cwd": os.getcwd(),
            "tools": tools,
            "permission_mode": permission_mode,
        },
    }


def reply_for(mode: str, text: str) -> str:
    if mode == "argv":
        return json.dumps(sys.argv)
    if mode == "cwd":
        agents_dir = Path(".agents")
        return json.dumps({
            "cwd": os.getcwd(),
            "files": sorted(os.listdir()),
            "agents_files": sorted(os.listdir(agents_dir)) if agents_dir.is_dir() else [],
        })
    if mode == "env":
        leaked = [key for key in os.environ if key.upper() in SCRUBBED_ENV_VARS]
        return "env: " + ("SI" if leaked else "NO")
    if mode == "lookup":
        return json.dumps({
            "no_cwd_lookup": os.environ.get("NoDefaultCurrentDirectoryInExePath"),
            "api_key": any(key.upper() in SCRUBBED_ENV_VARS for key in os.environ),
        })
    return f"eco: {text}"


def main() -> None:
    mode = os.environ.get("FAKE_AGY_AGENT_MODE", "ok")
    if mode != "no_init":
        emit(init_event(mode))

    for line in sys.stdin:
        if not line.strip():
            continue
        payload = json.loads(line)
        if payload.get("event") != "user":
            raise ValueError(f"Unexpected event on stdin: {payload!r}")
        text = payload["message"]["content"]
        if mode == "hang":
            time.sleep(60)
            continue
        if mode in BAD_INIT_MODES:
            time.sleep(WAIT_AFTER_BAD_INIT_S)
            touch_mark()
        if mode == "error":
            emit({
                "event": "result",
                "result": {
                    "conversation_id": "fake-agent-conv",
                    "status": "ERROR",
                    "error": "Usage limit reached",
                },
            })
            continue
        if mode == "reads":
            log_reads()
        reply = reply_for(mode, text)
        emit({"event": "step_update", "conversation_id": "fake-agent-conv", "step_update": {"text": reply}})
        emit({
            "event": "result",
            "result": {
                "conversation_id": "fake-agent-conv",
                "status": "SUCCESS",
                "response": reply + "\n",
            },
        })
        if mode == "no_init":
            time.sleep(WAIT_AFTER_BAD_INIT_S)
            touch_mark()


if __name__ == "__main__":
    main()
