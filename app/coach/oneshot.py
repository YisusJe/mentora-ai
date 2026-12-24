"""One-shot request to Claude: a separate session returning JSON, with one retry and guaranteed close."""
from __future__ import annotations

from collections.abc import Callable
from typing import Protocol, TypeVar

from app.brain.base import Brain, BrainError
from app.i18n import t

T = TypeVar("T")


class Session(Protocol):
    """What `ask_session_json` needs from a session: both a normal session and a Claude session with tools."""

    async def send(self, text: str, timeout_s: float | None = None) -> str: ...

    async def close(self) -> None: ...


class ShownParseError(ValueError):
    """A response rejection whose localized reason is useful to the user (e.g., a private name used):
    if the retry hits it too, ask_json reports it instead of the generic "invalid format"."""


async def ask_json(brain: Brain, system_prompt: str, model: str, effort: str, request: str, fix_message: str,
                   parse: Callable[[str], T], parse_error: type[Exception], timeout_s: float, failure: str,
                   *, on_retry: Callable[[], None] | None = None) -> T:
    """Opens a session, sends `request`, and parses the response; if `parse` raises `parse_error`, sends `fix_message` and
    parses again. Always closes the session. Raises localized ValueError: `failure` and the reason (from a
    ShownParseError on retry, or the generic one)."""
    try:
        session = await brain.open_session(system_prompt, model, effort)
    except BrainError as exc:
        raise ValueError(t("oneshot.failed", failure=failure, error=exc)) from exc
    return await ask_session_json(session, request, fix_message, parse, parse_error, timeout_s, failure,
                                  on_retry=on_retry)


async def ask_session_json(session: Session, request: str, fix_message: str, parse: Callable[[str], T],
                           parse_error: type[Exception], timeout_s: float, failure: str,
                           *, on_retry: Callable[[], None] | None = None) -> T:
    """What `ask_json` does with an already-open session (including an agent session with tools): sends `request`,
    parses, and if `parse` raises `parse_error`, retries once with `fix_message`. Always closes the session, even
    on failure or cancellation."""
    try:
        raw = await session.send(request, timeout_s=timeout_s)
        try:
            return parse(raw)
        except parse_error:
            if on_retry is not None:
                on_retry()
            raw = await session.send(fix_message, timeout_s=timeout_s)
            try:
                return parse(raw)
            except parse_error as exc:
                if isinstance(exc, ShownParseError):
                    raise ValueError(t("oneshot.retry_failed", failure=failure, reason=exc)) from exc
                raise ValueError(t("oneshot.invalid_format_twice", failure=failure)) from exc
    except BrainError as exc:
        raise ValueError(t("oneshot.failed", failure=failure, error=exc)) from exc
    finally:
        await session.close()
