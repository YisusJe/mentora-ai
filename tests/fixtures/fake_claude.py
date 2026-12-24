"""Mimics the stream-json protocol of `claude -p` in tests.

FAKE_CLAUDE_MODE:
  echo         replies "eco: <text>" (plus a non-ASCII suffix) to each message
  error        replies with is_error (like a usage limit)
  hang_second  the first process replies to 1 message and hangs on the 2nd; subsequent ones echo
  exit_second  the first process replies to 1 message and exits on the 2nd; subsequent ones echo
  error_first  the first process replies to its 1st message with is_error and then echoes; subsequent ones echo
  hang_always  never replies
  env          replies "env: SI" if ANTHROPIC_API_KEY reached the process, "env: NO" if not
  junk         before the normal echo, writes JSON lines that are not objects ([1, 2] and "texto")
  slow         waits FAKE_CLAUDE_DELAY seconds (1.5 by default) before each echo
FAKE_CLAUDE_STATE: file indicating that the first process already existed.
If the system prompt contains the prior-conversation marker, the echo ends with " [con historial]".
"""
import json
import os
import sys
import time
from pathlib import Path

sys.stdin.reconfigure(encoding="utf-8")
sys.stdout.reconfigure(encoding="utf-8")


def emit(event: dict) -> None:
    sys.stdout.write(json.dumps(event, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def system_prompt() -> str:
    if "--system-prompt-file" in sys.argv:
        return Path(sys.argv[sys.argv.index("--system-prompt-file") + 1]).read_text(encoding="utf-8")
    return ""


def main() -> None:
    mode = os.environ.get("FAKE_CLAUDE_MODE", "echo")
    first_process = False
    if mode in ("hang_second", "exit_second", "error_first"):
        state = Path(os.environ["FAKE_CLAUDE_STATE"])
        first_process = not state.exists()
        state.touch()
    resumed = "Previous conversation" in system_prompt()
    count = 0
    for line in sys.stdin:
        if not line.strip():
            continue
        text = json.loads(line)["message"]["content"]
        count += 1
        if mode == "hang_always" or (mode == "hang_second" and first_process and count == 2):
            time.sleep(60)
            continue
        if mode == "exit_second" and first_process and count == 2:
            sys.exit(1)
        if mode == "slow":
            time.sleep(float(os.environ.get("FAKE_CLAUDE_DELAY", "1.5")))
        if mode == "junk":
            sys.stdout.write('[1, 2]\n"texto"\n')
            sys.stdout.flush()
        emit({"type": "system", "subtype": "init", "model": "fake"})
        if mode == "error" or (mode == "error_first" and first_process and count == 1):
            emit({"type": "result", "subtype": "success", "is_error": True, "result": "Usage limit reached"})
            continue
        if mode == "env":
            reply = "env: " + ("SI" if os.environ.get("ANTHROPIC_API_KEY") else "NO")
        else:
            reply = f"eco: {text} — ñ" + (" [con historial]" if resumed else "")
        emit({"type": "assistant", "message": {"content": [{"type": "text", "text": reply}]}})
        emit({"type": "result", "subtype": "success", "is_error": False, "result": reply})


if __name__ == "__main__":
    main()
