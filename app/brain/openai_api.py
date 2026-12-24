"""OpenAI-compatible HTTP client and conversational session (`/chat/completions`)."""
from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from pathlib import Path
from typing import TYPE_CHECKING

import httpx

from app.brain.base import AgentTools, BrainTimeout, BrainUnavailable
from app.config import normalize_openai_base_url
from app.i18n import t

if TYPE_CHECKING:
    from app.brain.openai_agent import OpenAIAgentSession

log = logging.getLogger(__name__)

MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_ERROR_DETAIL_CHARS = 300
CONNECT_TIMEOUT_S = 30.0
RETRYABLE_STATUSES = frozenset({502, 503, 504})
MIN_RETRY_REMAINING_S = 1.0


def scrub_secret(text: str, api_key: str) -> str:
    """Redact `api_key` (and escaped forms, when at least 4 characters) from error or diagnostic text."""
    if not text or not api_key or len(api_key) < 4:
        return text
    json_escaped = json.dumps(api_key)[1:-1]
    variants = {
        api_key,
        json_escaped,
        api_key.replace("/", r"\/"),
        json_escaped.replace("/", r"\/"),
    }
    result = text
    for variant in sorted(variants, key=len, reverse=True):
        if variant:
            result = result.replace(variant, "[REDACTED]")
    return result


def extract_message_text(content: object) -> str:
    """Extract plain text from an OpenAI `message.content` value (`str`, `None`, or list of parts)."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and item.get("type") in (None, "text", "output_text"):
                text = item.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "".join(parts)
    return ""


def _format_error_detail(raw: str, api_key: str) -> str:
    """Scrub secrets, collapse whitespace to a single line, and cap length."""
    scrubbed = scrub_secret(raw, api_key)
    single_line = " ".join(scrubbed.split())
    if not single_line:
        return t("brain.no_details")
    if len(single_line) > MAX_ERROR_DETAIL_CHARS:
        return single_line[:MAX_ERROR_DETAIL_CHARS - 3] + "..."
    return single_line


def _extract_error_detail(raw_body: bytes, api_key: str) -> str:
    """Extract a readable, secret-scrubbed single-line detail from an HTTP error body."""
    text = raw_body.decode("utf-8", errors="replace")
    candidate = text
    try:
        parsed = json.loads(text)
    except (json.JSONDecodeError, RecursionError):
        parsed = None
    if isinstance(parsed, dict):
        err = parsed.get("error")
        if isinstance(err, dict) and isinstance(err.get("message"), str) and err["message"].strip():
            candidate = err["message"]
        elif isinstance(err, str) and err.strip():
            candidate = err
        elif isinstance(parsed.get("detail"), str) and parsed["detail"].strip():
            candidate = parsed["detail"]
        elif isinstance(parsed.get("message"), str) and parsed["message"].strip():
            candidate = parsed["message"]
    return _format_error_detail(candidate, api_key)


async def _read_limited_body(response: httpx.Response, deadline: float, timeout_s: float) -> bytes:
    """Stream raw response bytes while rejecting compressed encodings and enforcing `deadline` and `MAX_RESPONSE_BYTES`."""
    content_encoding = response.headers.get("content-encoding", "").strip().lower()
    if content_encoding not in ("", "identity"):
        raise BrainUnavailable(t("brain.openai_invalid_response"))

    content_length_raw = response.headers.get("content-length")
    if content_length_raw is not None:
        try:
            content_length = int(content_length_raw)
        except ValueError:
            content_length = 0
        if content_length > MAX_RESPONSE_BYTES:
            raise BrainUnavailable(t("brain.openai_response_too_large"))

    chunks: list[bytes] = []
    total = 0
    async for chunk in response.aiter_bytes():
        if deadline - time.monotonic() <= 0:
            raise BrainTimeout(t("brain.openai_timeout", timeout_s=f"{timeout_s:.0f}"))
        total += len(chunk)
        if total > MAX_RESPONSE_BYTES:
            raise BrainUnavailable(t("brain.openai_response_too_large"))
        chunks.append(chunk)
    return b"".join(chunks)


def _map_http_error(status: int, detail: str) -> BrainUnavailable:
    """Map a non-200 HTTP status to a localized `BrainUnavailable`."""
    if status in (401, 403):
        return BrainUnavailable(t("brain.openai_auth_error", status=status, detail=detail))
    if status == 404:
        return BrainUnavailable(t("brain.openai_not_found", detail=detail))
    if status == 429:
        return BrainUnavailable(t("brain.openai_rate_limit", detail=detail))
    return BrainUnavailable(t("brain.openai_http_error", status=status, detail=detail))


async def chat_completion(
    client: httpx.AsyncClient,
    *,
    base_url: str,
    api_key: str,
    model: str,
    messages: list[dict],
    timeout_s: float,
    effort: str = "",
    tools: list[dict] | None = None,
) -> dict:
    """Send a `/chat/completions` POST request and return `choices[0]['message']`."""
    if isinstance(timeout_s, bool) or not math.isfinite(timeout_s) or timeout_s <= 0:
        raise ValueError("timeout_s must be a finite positive number.")
    if any(ord(c) < 0x20 or ord(c) == 0x7F or 0x80 <= ord(c) <= 0x9F for c in api_key):
        raise ValueError("api_key contains invalid control characters.")

    api_key = api_key.strip()
    model = model.strip()
    effort = effort.strip()
    normalized_url = normalize_openai_base_url(base_url)
    if not normalized_url or not model:
        raise BrainUnavailable(t("brain.openai_not_configured"))

    url = f"{normalized_url}/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Accept-Encoding": "identity",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    payload: dict[str, object] = {
        "model": model,
        "messages": messages,
    }
    if effort:
        payload["reasoning_effort"] = effort
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"

    deadline = time.monotonic() + timeout_s
    raw_body = b""
    status = 0

    for attempt in range(2):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise BrainTimeout(t("brain.openai_timeout", timeout_s=f"{timeout_s:.0f}"))
        req_timeout = httpx.Timeout(remaining, connect=min(remaining, CONNECT_TIMEOUT_S))
        try:
            async with client.stream("POST", url, headers=headers, json=payload, timeout=req_timeout) as response:
                status = response.status_code
                if (
                    status in RETRYABLE_STATUSES
                    and attempt == 0
                    and (deadline - time.monotonic()) >= MIN_RETRY_REMAINING_S
                ):
                    continue
                if 300 <= status < 400:
                    raise BrainUnavailable(t("brain.openai_redirect", status=status))
                raw_body = await _read_limited_body(response, deadline, timeout_s)
                break
        except httpx.TimeoutException:
            raise BrainTimeout(t("brain.openai_timeout", timeout_s=f"{timeout_s:.0f}")) from None
        except (httpx.ConnectError, httpx.RemoteProtocolError) as exc:
            if attempt == 0 and (deadline - time.monotonic()) >= MIN_RETRY_REMAINING_S:
                continue
            detail = _format_error_detail(str(exc), api_key)
            raise BrainUnavailable(t("brain.openai_network_error", detail=detail)) from None
        except httpx.HTTPError as exc:
            detail = _format_error_detail(str(exc), api_key)
            raise BrainUnavailable(t("brain.openai_network_error", detail=detail)) from None

    if status != 200:
        detail = _extract_error_detail(raw_body, api_key)
        raise _map_http_error(status, detail)

    try:
        data = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        raise BrainUnavailable(t("brain.openai_invalid_response")) from None

    if not isinstance(data, dict):
        raise BrainUnavailable(t("brain.openai_invalid_response"))
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise BrainUnavailable(t("brain.openai_invalid_response"))
    message = choices[0].get("message")
    if not isinstance(message, dict):
        raise BrainUnavailable(t("brain.openai_invalid_response"))

    usage = data.get("usage")
    if isinstance(usage, dict):
        log.debug(
            "OpenAI completion (%s): prompt_tokens=%s completion_tokens=%s total_tokens=%s",
            model,
            usage.get("prompt_tokens"),
            usage.get("completion_tokens"),
            usage.get("total_tokens"),
        )
    return message


class OpenAIChatSession:
    """Multi-turn conversational `BrainSession` over an OpenAI-compatible `/chat/completions` API."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        effort: str,
        system_prompt: str,
        timeout_s: float,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url
        self._api_key = api_key
        self._model = model
        self._effort = effort
        self._system_prompt = system_prompt
        self._timeout_s = timeout_s
        self._history: list[tuple[str, str]] = []
        self._lock = asyncio.Lock()
        self._closed = False
        self._client = httpx.AsyncClient(follow_redirects=False, trust_env=False, transport=transport)

    def _build_messages(self, user_text: str) -> list[dict[str, str]]:
        messages: list[dict[str, str]] = []
        if self._system_prompt:
            messages.append({"role": "system", "content": self._system_prompt})
        for user_msg, assistant_msg in self._history:
            messages.append({"role": "user", "content": user_msg})
            messages.append({"role": "assistant", "content": assistant_msg})
        messages.append({"role": "user", "content": user_text})
        return messages

    async def _request_reply(self, user_text: str, timeout_s: float) -> str:
        message = await chat_completion(
            self._client,
            base_url=self._base_url,
            api_key=self._api_key,
            model=self._model,
            messages=self._build_messages(user_text),
            timeout_s=timeout_s,
            effort=self._effort,
        )
        reply = extract_message_text(message.get("content")).strip()
        if not reply:
            raise BrainUnavailable(t("brain.openai_empty_reply"))
        return reply

    async def send(self, text: str, timeout_s: float | None = None) -> str:
        """Send a user turn and return the assistant reply."""
        if self._closed:
            raise BrainUnavailable(t("brain.openai_session_closed"))
        timeout = self._timeout_s if timeout_s is None else timeout_s
        async with self._lock:
            if self._closed:
                raise BrainUnavailable(t("brain.openai_session_closed"))
            reply = await self._request_reply(text, timeout)
            self._history.append((text, reply))
            return reply

    async def redo_last(self, text: str, timeout_s: float | None = None) -> str:
        """Replace the last exchange with `text`; restore the previous exchange on any failure."""
        if self._closed:
            raise BrainUnavailable(t("brain.openai_session_closed"))
        timeout = self._timeout_s if timeout_s is None else timeout_s
        async with self._lock:
            if self._closed:
                raise BrainUnavailable(t("brain.openai_session_closed"))
            if not self._history:
                raise BrainUnavailable(t("brain.nothing_to_redo"))
            old = self._history.pop()
            try:
                reply = await self._request_reply(text, timeout)
            except BaseException:
                self._history.append(old)
                raise
            self._history.append((text, reply))
            return reply

    async def close(self) -> None:
        """Close the HTTP client idempotently."""
        if self._closed:
            return
        self._closed = True
        await self._client.aclose()


class OpenAIBrain:
    """`Brain` implementation backed by an OpenAI-compatible HTTP endpoint."""

    def __init__(
        self,
        base_url: str,
        *,
        api_key: str = "",
        timeout_s: float = 60.0,
        cwd: Path,
        max_tool_rounds: int = 40,
        coach_effort: str = "",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = normalize_openai_base_url(base_url)
        self._api_key = api_key
        self._timeout_s = timeout_s
        self._cwd = cwd
        self._max_tool_rounds = max_tool_rounds
        self._coach_effort = coach_effort.strip()
        self._transport = transport

    async def open_session(self, system_prompt: str, model: str, effort: str) -> OpenAIChatSession:
        """Open a tool-free conversational session."""
        if not self._base_url or not model or not model.strip():
            raise BrainUnavailable(t("brain.openai_not_configured"))
        return OpenAIChatSession(
            base_url=self._base_url,
            api_key=self._api_key,
            model=model.strip(),
            effort=effort.strip(),
            system_prompt=system_prompt,
            timeout_s=self._timeout_s,
            transport=self._transport,
        )

    async def open_agent(
        self,
        name: str,
        system_prompt: str,
        model: str,
        effort: str,
        tools: AgentTools,
        timeout_s: float,
    ) -> OpenAIAgentSession:
        """Open a tool-calling agent session scoped to `tools`."""
        if not self._base_url or not model or not model.strip():
            raise BrainUnavailable(t("brain.openai_not_configured"))

        from app.brain.openai_agent import OpenAIAgentSession

        # Ignore caller `effort` (e.g. PREPARER_EFFORT="medium"); only use configured `coach_effort`.
        return OpenAIAgentSession(
            name=name,
            system_prompt=system_prompt,
            model=model.strip(),
            effort=self._coach_effort,
            tools=tools,
            timeout_s=timeout_s,
            root=self._cwd / "agents",
            base_url=self._base_url,
            api_key=self._api_key,
            max_tool_rounds=self._max_tool_rounds,
            transport=self._transport,
        )
