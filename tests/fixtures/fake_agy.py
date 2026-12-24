"""Mimics the stream-json protocol of `agy.exe` in tests.

FAKE_AGY_MODE:
  echo            emits `init` and replies "eco: <text>" (plus a non-ASCII suffix) to each message
  error           emits `init` and replies with status="ERROR", error="Usage limit reached"
  hang_second     the first process replies to 1 message and hangs on the 2nd; subsequent ones echo
  exit_second     the first process replies to 1 message and exits on the 2nd; subsequent ones echo
  error_first     the first process replies to its 1st message with status="ERROR" and then echoes
  hang_always     emits `init` and never replies to messages
  env             replies "env: SI" if any AGY_SCRUBBED_ENV_VARS variable reached the process, "env: NO" if not
  junk            before `step_update` and `result`, writes JSON lines that are not objects ([1, 2] and "texto")
  slow            waits FAKE_AGY_DELAY seconds (1.5 by default) before each echo
  no_init         does not emit `init` on startup; replies with `step_update` and `result`
  always_proceed  emits `init` with `permission_mode: "always-proceed"` on startup
FAKE_AGY_STATE: file indicating that the first process already existed.
If `GEMINI.md` in `os.getcwd()` contains the prior-conversation marker, the echo ends with " [con historial]".
"""
import json
import os
import sys
import time
from pathlib import Path

sys.stdin.reconfigure(encoding="utf-8")
sys.stdout.reconfigure(encoding="utf-8")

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


def system_prompt() -> str:
    gemini_md = Path(os.getcwd()) / "GEMINI.md"
    if gemini_md.is_file():
        return gemini_md.read_text(encoding="utf-8")
    return ""


def main() -> None:
    mode = os.environ.get("FAKE_AGY_MODE", "echo")
    first_process = False
    if mode in ("hang_second", "exit_second", "error_first"):
        state = Path(os.environ["FAKE_AGY_STATE"])
        first_process = not state.exists()
        state.touch()

    if mode != "no_init":
        permission_mode = "always-proceed" if mode == "always_proceed" else "strict"
        emit({
            "event": "init",
            "conversation_id": "fake-conv",
            "init": {
                "model": model_arg(),
                "cwd": os.getcwd(),
                "tools": [],
                "permission_mode": permission_mode,
            },
        })

    resumed = "Previous conversation" in system_prompt()
    count = 0
    for line in sys.stdin:
        if not line.strip():
            continue
        payload = json.loads(line)
        if payload.get("event") != "user":
            raise ValueError(f"Unexpected event on stdin: {payload!r}")
        text = payload["message"]["content"]
        count += 1
        if mode == "hang_always" or (mode == "hang_second" and first_process and count == 2):
            time.sleep(60)
            continue
        if mode == "exit_second" and first_process and count == 2:
            sys.exit(1)
        if mode == "slow":
            time.sleep(float(os.environ.get("FAKE_AGY_DELAY", "1.5")))
        if mode == "junk":
            sys.stdout.write('[1, 2]\n"texto"\n')
            sys.stdout.flush()
        if mode == "error" or (mode == "error_first" and first_process and count == 1):
            emit({
                "event": "result",
                "result": {
                    "conversation_id": "fake-conv",
                    "status": "ERROR",
                    "error": "Usage limit reached",
                },
            })
            continue
        if mode == "env":
            leaked = [key for key in os.environ if key.upper() in SCRUBBED_ENV_VARS]
            reply = "env: " + ("SI" if leaked else "NO")
        else:
            reply = f"eco: {text} — ñ" + (" [con historial]" if resumed else "")
        emit({"event": "step_update", "conversation_id": "fake-conv", "step_update": {"text": reply}})
        emit({
            "event": "result",
            "result": {
                "conversation_id": "fake-conv",
                "status": "SUCCESS",
                "response": reply + "\n",
            },
        })


if __name__ == "__main__":
    main()
