"""Tests for the OpenAI-compatible HTTP client and chat session."""
from __future__ import annotations

import asyncio
import gzip
import json
import logging
from pathlib import Path

import httpx
import pytest

from app.brain.base import AgentTools, BrainTimeout, BrainUnavailable
from app.brain.openai_api import (
    CONNECT_TIMEOUT_S,
    MAX_ERROR_DETAIL_CHARS,
    MAX_RESPONSE_BYTES,
    MIN_RETRY_REMAINING_S,
    RETRYABLE_STATUSES,
    OpenAIBrain,
    OpenAIChatSession,
    chat_completion,
    extract_message_text,
    scrub_secret,
)
from app.i18n import use_locale


def _json_response(status: int, payload: object, *, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(status, json=payload, headers=headers)


def test_constants_and_helpers() -> None:
    assert MAX_RESPONSE_BYTES == 4 * 1024 * 1024
    assert MAX_ERROR_DETAIL_CHARS == 300
    assert CONNECT_TIMEOUT_S == 30.0
    assert RETRYABLE_STATUSES == frozenset({502, 503, 504})
    assert MIN_RETRY_REMAINING_S == 1.0

    secret = "sk-test-secret-987654321"
    assert scrub_secret(f"Invalid key {secret} provided", secret) == "Invalid key [REDACTED] provided"
    assert scrub_secret("short abc key", "abc") == "short abc key"
    assert scrub_secret("no secret", "") == "no secret"

    assert extract_message_text("Hello world") == "Hello world"
    assert extract_message_text(None) == ""
    assert extract_message_text(123) == ""
    assert extract_message_text([
        {"type": "reasoning", "text": "hidden"},
        {"type": "text", "text": "Hello "},
        {"type": "text", "text": "world"},
    ]) == "Hello world"


async def test_multiturn_conversation_and_request_headers(tmp_path: Path) -> None:
    seen_requests: list[tuple[str, dict[str, str], dict[str, object]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_requests.append((str(request.url), dict(request.headers), body))
        turn = len(seen_requests)
        return _json_response(200, {
            "choices": [{"message": {"role": "assistant", "content": f"reply-{turn}"}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        })

    brain = OpenAIBrain(
        "https://api.example.com/v1/chat/completions",
        api_key="sk-secret-key-1234",
        timeout_s=15.0,
        cwd=tmp_path,
        transport=httpx.MockTransport(handler),
    )
    session = await brain.open_session("You are a coach.", "gpt-4o-mini", "")
    try:
        assert session._client.follow_redirects is False
        assert session._client.trust_env is False

        assert await session.send("first question") == "reply-1"
        assert await session.send("second question") == "reply-2"
    finally:
        await session.close()

    assert len(seen_requests) == 2
    url1, hdrs1, body1 = seen_requests[0]
    assert url1 == "https://api.example.com/v1/chat/completions"
    assert hdrs1["authorization"] == "Bearer sk-secret-key-1234"
    assert hdrs1["content-type"] == "application/json"
    assert hdrs1["accept"] == "application/json"
    assert "reasoning_effort" not in body1
    assert "tools" not in body1
    assert body1["model"] == "gpt-4o-mini"
    assert body1["messages"] == [
        {"role": "system", "content": "You are a coach."},
        {"role": "user", "content": "first question"},
    ]

    _, _, body2 = seen_requests[1]
    assert body2["messages"] == [
        {"role": "system", "content": "You are a coach."},
        {"role": "user", "content": "first question"},
        {"role": "assistant", "content": "reply-1"},
        {"role": "user", "content": "second question"},
    ]


async def test_omits_auth_when_no_key_and_includes_effort_and_parts_content(tmp_path: Path) -> None:
    seen: list[tuple[dict[str, str], dict[str, object]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((dict(request.headers), json.loads(request.content.decode("utf-8"))))
        return _json_response(200, {
            "choices": [{
                "message": {
                    "role": "assistant",
                    "content": [
                        {"type": "text", "text": "Part A "},
                        {"type": "text", "text": "Part B"},
                    ],
                },
            }],
        })

    brain = OpenAIBrain(
        "http://localhost:11434/v1/",
        api_key="",
        timeout_s=15.0,
        cwd=tmp_path,
        transport=httpx.MockTransport(handler),
    )
    session = await brain.open_session("System.", "llama3.2", "medium")
    try:
        reply = await session.send("hi")
    finally:
        await session.close()

    assert reply == "Part A Part B"
    hdrs, body = seen[0]
    assert "authorization" not in hdrs
    assert body["reasoning_effort"] == "medium"


async def test_chat_completion_tools_payload_and_usage_logging(caplog: pytest.LogCaptureFixture) -> None:
    seen_bodies: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_bodies.append(json.loads(request.content.decode("utf-8")))
        return _json_response(200, {
            "choices": [{"message": {"role": "assistant", "content": "secret reply text"}}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15},
        })

    tools = [{"type": "function", "function": {"name": "read_doc", "parameters": {"type": "object"}}}]
    secret = "sk-never-log-this-secret"
    async with httpx.AsyncClient(
        follow_redirects=False,
        trust_env=False,
        transport=httpx.MockTransport(handler),
    ) as client:
        with caplog.at_level(logging.DEBUG, logger="app.brain.openai_api"):
            msg = await chat_completion(
                client,
                base_url="https://api.example.com/v1",
                api_key=secret,
                model="gpt-4o",
                messages=[{"role": "user", "content": "secret prompt text"}],
                timeout_s=10.0,
                tools=tools,
            )
            await chat_completion(
                client,
                base_url="https://api.example.com/v1",
                api_key=secret,
                model="gpt-4o",
                messages=[{"role": "user", "content": "no tools"}],
                timeout_s=10.0,
                tools=[],
            )

    assert msg["content"] == "secret reply text"
    assert seen_bodies[0]["tools"] == tools
    assert seen_bodies[0]["tool_choice"] == "auto"
    assert "tools" not in seen_bodies[1]
    assert "tool_choice" not in seen_bodies[1]
    joined_logs = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "secret prompt text" not in joined_logs
    assert "secret reply text" not in joined_logs
    assert secret not in joined_logs


async def test_redo_last_success_and_rollback_on_error(tmp_path: Path) -> None:
    mode = "ok"
    seen_messages: list[list[dict[str, object]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_messages.append(body["messages"])
        if mode == "fail":
            return _json_response(500, {"error": {"message": "server exploded"}})
        return _json_response(200, {
            "choices": [{"message": {"role": "assistant", "content": f"ok-{len(seen_messages)}"}}],
        })

    brain = OpenAIBrain("https://api.example.com/v1", cwd=tmp_path, transport=httpx.MockTransport(handler))
    session = await brain.open_session("sys", "m", "")
    try:
        with pytest.raises(BrainUnavailable):
            await session.redo_last("too early")

        assert await session.send("u1") == "ok-1"
        assert await session.send("u2") == "ok-2"

        mode = "fail"
        with pytest.raises(BrainUnavailable):
            await session.redo_last("u2-bad")

        # Old (u2, ok-2) exchange must be restored on failure.
        mode = "ok"
        assert await session.send("u3") == "ok-4"
        assert seen_messages[-1] == [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "u1"},
            {"role": "assistant", "content": "ok-1"},
            {"role": "user", "content": "u2"},
            {"role": "assistant", "content": "ok-2"},
            {"role": "user", "content": "u3"},
        ]

        # Successful redo_last replaces the last exchange (u3, ok-4).
        assert await session.redo_last("u3-fixed") == "ok-5"
        assert seen_messages[-1] == [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "u1"},
            {"role": "assistant", "content": "ok-1"},
            {"role": "user", "content": "u2"},
            {"role": "assistant", "content": "ok-2"},
            {"role": "user", "content": "u3-fixed"},
        ]
    finally:
        await session.close()


async def test_redo_last_rollback_on_cancellation(tmp_path: Path) -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    seen_messages: list[list[dict[str, object]]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_messages.append(body["messages"])
        if len(seen_messages) == 2:
            started.set()
            await release.wait()
        return _json_response(200, {
            "choices": [{"message": {"role": "assistant", "content": f"r-{len(seen_messages)}"}}],
        })

    brain = OpenAIBrain("https://api.example.com/v1", cwd=tmp_path, transport=httpx.MockTransport(handler))
    session = await brain.open_session("sys", "m", "")
    try:
        assert await session.send("u1") == "r-1"
        task = asyncio.create_task(session.redo_last("u1-cancelled"))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert await session.send("u2") == "r-3"
        assert seen_messages[-1] == [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "u1"},
            {"role": "assistant", "content": "r-1"},
            {"role": "user", "content": "u2"},
        ]
    finally:
        release.set()
        await session.close()


@pytest.mark.parametrize("status", [301, 302, 307, 308])
async def test_redirects_blocked_without_retry(tmp_path: Path, status: int) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status, headers={"Location": "https://evil.example/steal"})

    brain = OpenAIBrain(
        "https://api.example.com/v1",
        api_key="sk-secret-redirect-test",
        cwd=tmp_path,
        transport=httpx.MockTransport(handler),
    )
    session = await brain.open_session("sys", "m", "")
    try:
        with use_locale("en"):
            with pytest.raises(BrainUnavailable, match=f"HTTP {status}"):
                await session.send("hello")
    finally:
        await session.close()
    assert calls == 1


async def test_oversized_response_rejected(tmp_path: Path) -> None:
    class OversizedStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            chunk = b"x" * (1024 * 1024)
            for _ in range(5):
                yield chunk

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=OversizedStream())

    brain = OpenAIBrain("https://api.example.com/v1", cwd=tmp_path, transport=httpx.MockTransport(handler))
    session = await brain.open_session("sys", "m", "")
    try:
        with use_locale("en"):
            with pytest.raises(BrainUnavailable, match="maximum allowed size"):
                await session.send("hello")
    finally:
        await session.close()


async def test_oversized_content_length_header_rejected(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"Content-Length": str(MAX_RESPONSE_BYTES + 1)},
            content=b"{}",
        )

    brain = OpenAIBrain("https://api.example.com/v1", cwd=tmp_path, transport=httpx.MockTransport(handler))
    session = await brain.open_session("sys", "m", "")
    try:
        with use_locale("en"):
            with pytest.raises(BrainUnavailable, match="maximum allowed size"):
                await session.send("hello")
    finally:
        await session.close()


async def test_stream_deadline_exceeded_mid_stream(tmp_path: Path) -> None:
    class SlowStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'{"choices":'
            await asyncio.sleep(0.15)
            yield b'[]}'

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=SlowStream())

    brain = OpenAIBrain("https://api.example.com/v1", timeout_s=0.05, cwd=tmp_path, transport=httpx.MockTransport(handler))
    session = await brain.open_session("sys", "m", "")
    try:
        with pytest.raises(BrainTimeout):
            await session.send("hello")
    finally:
        await session.close()


@pytest.mark.parametrize("status", sorted(RETRYABLE_STATUSES))
async def test_single_retry_on_retryable_status(tmp_path: Path, status: int) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return _json_response(status, {"error": {"message": "temporary outage"}})
        return _json_response(200, {"choices": [{"message": {"role": "assistant", "content": "recovered"}}]})

    brain = OpenAIBrain("https://api.example.com/v1", timeout_s=10.0, cwd=tmp_path, transport=httpx.MockTransport(handler))
    session = await brain.open_session("sys", "m", "")
    try:
        assert await session.send("hi") == "recovered"
    finally:
        await session.close()
    assert calls == 2


async def test_retry_exhausted_after_one_retry_and_respects_min_remaining(tmp_path: Path) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return _json_response(503, {"error": {"message": "still down"}})

    brain = OpenAIBrain("https://api.example.com/v1", timeout_s=10.0, cwd=tmp_path, transport=httpx.MockTransport(handler))
    session = await brain.open_session("sys", "m", "")
    try:
        with pytest.raises(BrainUnavailable, match="503"):
            await session.send("hi")
        assert calls == 2

        calls = 0
        # Less than MIN_RETRY_REMAINING_S left -> do not retry.
        with pytest.raises(BrainUnavailable, match="503"):
            await session.send("hi", timeout_s=MIN_RETRY_REMAINING_S * 0.5)
        assert calls == 1
    finally:
        await session.close()


@pytest.mark.parametrize("exc_cls", [httpx.ConnectError, httpx.RemoteProtocolError])
async def test_single_retry_on_transient_network_errors(tmp_path: Path, exc_cls: type[httpx.HTTPError]) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise exc_cls("transient failure", request=request)
        return _json_response(200, {"choices": [{"message": {"role": "assistant", "content": "ok-after-net"}}]})

    brain = OpenAIBrain("https://api.example.com/v1", timeout_s=10.0, cwd=tmp_path, transport=httpx.MockTransport(handler))
    session = await brain.open_session("sys", "m", "")
    try:
        assert await session.send("hi") == "ok-after-net"
    finally:
        await session.close()
    assert calls == 2


async def test_no_retry_on_timeout_and_raises_brain_timeout(tmp_path: Path) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("timed out", request=request)

    brain = OpenAIBrain("https://api.example.com/v1", timeout_s=5.0, cwd=tmp_path, transport=httpx.MockTransport(handler))
    session = await brain.open_session("sys", "m", "")
    try:
        with pytest.raises(BrainTimeout):
            await session.send("hi")
    finally:
        await session.close()
    assert calls == 1


@pytest.mark.parametrize("status,expected_fragment", [
    (400, "HTTP 400"),
    (401, "HTTP 401"),
    (403, "HTTP 403"),
    (404, "HTTP 404"),
    (429, "HTTP 429"),
    (500, "HTTP 500"),
])
async def test_http_errors_no_retry_and_scrub_secret(tmp_path: Path, status: int, expected_fragment: str) -> None:
    calls = 0
    secret = "sk-very-secret-token-value"
    long_filler = "x" * 500

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status, text=f"Line1\nLine2 with {secret} and {long_filler}")

    brain = OpenAIBrain(
        "https://api.example.com/v1",
        api_key=secret,
        cwd=tmp_path,
        transport=httpx.MockTransport(handler),
    )
    session = await brain.open_session("sys", "m", "")
    try:
        with use_locale("en"):
            with pytest.raises(BrainUnavailable) as exc_info:
                await session.send("hi")
    finally:
        await session.close()

    assert calls == 1
    msg = str(exc_info.value)
    assert expected_fragment in msg
    assert secret not in msg
    assert "[REDACTED]" in msg
    assert "\n" not in msg and "\r" not in msg
    assert len(msg) <= MAX_ERROR_DETAIL_CHARS + 120


async def test_network_error_scrubs_secret(tmp_path: Path) -> None:
    secret = "sk-secret-in-exc"

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"Failed connecting with {secret}", request=request)

    brain = OpenAIBrain(
        "https://api.example.com/v1",
        api_key=secret,
        timeout_s=0.5,
        cwd=tmp_path,
        transport=httpx.MockTransport(handler),
    )
    session = await brain.open_session("sys", "m", "")
    try:
        with pytest.raises(BrainUnavailable) as exc_info:
            await session.send("hi")
    finally:
        await session.close()

    assert secret not in str(exc_info.value)
    assert "[REDACTED]" in str(exc_info.value)


@pytest.mark.parametrize("status,body_bytes", [
    (200, b"<html>not json</html>"),
    (200, b"{}"),
    (200, b'{"choices": []}'),
    (200, b'{"choices": [{}]}'),
    (200, b'{"choices": [{"message": "not-a-dict"}]}'),
])
async def test_invalid_200_responses_raise_unavailable(tmp_path: Path, status: int, body_bytes: bytes) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, content=body_bytes)

    brain = OpenAIBrain("https://api.example.com/v1", cwd=tmp_path, transport=httpx.MockTransport(handler))
    session = await brain.open_session("sys", "m", "")
    try:
        with pytest.raises(BrainUnavailable):
            await session.send("hi")
    finally:
        await session.close()


async def test_empty_reply_raises_and_does_not_pollute_history(tmp_path: Path) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        content = "   \n\t  " if calls == 1 else "valid reply"
        return _json_response(200, {"choices": [{"message": {"role": "assistant", "content": content}}]})

    brain = OpenAIBrain("https://api.example.com/v1", cwd=tmp_path, transport=httpx.MockTransport(handler))
    session = await brain.open_session("sys", "m", "")
    try:
        with pytest.raises(BrainUnavailable):
            await session.send("bad-turn")
        assert await session.send("good-turn") == "valid reply"
    finally:
        await session.close()


async def test_closed_session_and_unconfigured_brain(tmp_path: Path) -> None:
    session = OpenAIChatSession(
        base_url="https://api.example.com/v1",
        api_key="",
        model="m",
        effort="",
        system_prompt="sys",
        timeout_s=5.0,
        transport=httpx.MockTransport(lambda req: _json_response(200, {})),
    )
    await session.close()
    await session.close()  # idempotent
    with pytest.raises(BrainUnavailable, match="already closed"):
        await session.send("hello")
    with pytest.raises(BrainUnavailable, match="already closed"):
        await session.redo_last("hello")

    unconfigured_url = OpenAIBrain("   ", cwd=tmp_path)
    with pytest.raises(BrainUnavailable):
        await unconfigured_url.open_session("sys", "m", "")

    unconfigured_model = OpenAIBrain("https://api.example.com/v1", cwd=tmp_path)
    with pytest.raises(BrainUnavailable):
        await unconfigured_model.open_session("sys", "  ", "")
    with pytest.raises(BrainUnavailable):
        await unconfigured_url.open_agent("test", "sys", "m", "", AgentTools(doc_domains=("python",)), 10.0)
    with pytest.raises(BrainUnavailable):
        await unconfigured_model.open_agent("test", "sys", "  ", "", AgentTools(doc_domains=("python",)), 10.0)


def test_scrub_secret_redacts_json_and_slash_escaped_forms() -> None:
    secret = 'sk-a"b\\c/d'
    escaped_json = json.dumps(secret)[1:-1]
    escaped_slash = secret.replace("/", r"\/")
    escaped_both = escaped_json.replace("/", r"\/")
    assert scrub_secret(f'msg "{escaped_json}"', secret) == 'msg "[REDACTED]"'
    assert scrub_secret(f"url {escaped_slash}", secret) == "url [REDACTED]"
    assert scrub_secret(f"both {escaped_both}", secret) == "both [REDACTED]"


async def test_deep_json_recursion_and_invalid_utf8_handled_cleanly(tmp_path: Path) -> None:
    deep_json = ("[" * 50000 + "]" * 50000).encode("utf-8")

    for status, body in [(200, deep_json), (200, b"\xff\xfe\xfd"), (500, deep_json)]:
        def handler(request: httpx.Request, s: int = status, b: bytes = body) -> httpx.Response:
            return httpx.Response(s, content=b)

        brain = OpenAIBrain("https://api.example.com/v1", cwd=tmp_path, transport=httpx.MockTransport(handler))
        session = await brain.open_session("sys", "m", "")
        try:
            with pytest.raises(BrainUnavailable):
                await session.send("hi")
        finally:
            await session.close()


async def test_gzip_compressed_response_rejected_without_decompression(tmp_path: Path) -> None:
    # 50 MiB of zeros compresses to ~50 KiB in gzip; must be rejected before decompression.
    compressed = gzip.compress(b"A" * (50 * 1024 * 1024))
    seen_accept_encoding: list[str] = []
    stream_read = False

    class GzipStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            nonlocal stream_read
            stream_read = True
            yield compressed

    def handler(request: httpx.Request) -> httpx.Response:
        seen_accept_encoding.append(request.headers.get("accept-encoding", ""))
        return httpx.Response(
            200,
            headers={"Content-Encoding": "gzip"},
            stream=GzipStream(),
        )

    brain = OpenAIBrain("https://api.example.com/v1", cwd=tmp_path, transport=httpx.MockTransport(handler))
    session = await brain.open_session("sys", "m", "")
    try:
        with use_locale("en"):
            with pytest.raises(BrainUnavailable, match="invalid JSON response"):
                await session.send("hi")
    finally:
        await session.close()
    assert seen_accept_encoding == ["identity"]
    assert stream_read is False


async def test_chat_completion_normalizes_inputs_and_validates_bounds() -> None:
    seen: list[tuple[dict[str, str], dict[str, object]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((dict(request.headers), json.loads(request.content.decode("utf-8"))))
        return _json_response(200, {"choices": [{"message": {"role": "assistant", "content": "ok"}}]})

    async with httpx.AsyncClient(
        follow_redirects=False,
        trust_env=False,
        transport=httpx.MockTransport(handler),
    ) as client:
        msg = await chat_completion(
            client,
            base_url="https://api.example.com/v1",
            api_key="  sk-trimmed-key  ",
            model="  gpt-4o  ",
            messages=[{"role": "user", "content": "hi"}],
            timeout_s=5.0,
            effort="  low  ",
        )
        assert msg["content"] == "ok"
        assert seen[0][0]["authorization"] == "Bearer sk-trimmed-key"
        assert seen[0][1]["model"] == "gpt-4o"
        assert seen[0][1]["reasoning_effort"] == "low"

        for bad_timeout in (0.0, -1.0, float("nan"), float("inf"), True):
            with pytest.raises(ValueError, match="timeout_s"):
                await chat_completion(
                    client,
                    base_url="https://api.example.com/v1",
                    api_key="sk-key",
                    model="gpt-4o",
                    messages=[{"role": "user", "content": "hi"}],
                    timeout_s=bad_timeout,
                )

        bad_secret = "sk-bad-secret\r\nX-Injected: 1"
        with pytest.raises(ValueError) as exc_info:
            await chat_completion(
                client,
                base_url="https://api.example.com/v1",
                api_key=bad_secret,
                model="gpt-4o",
                messages=[{"role": "user", "content": "hi"}],
                timeout_s=5.0,
            )
        assert "sk-bad-secret" not in str(exc_info.value)

    brain = OpenAIBrain("https://api.example.com/v1", cwd=Path("."), coach_effort="  high  ")
    assert brain._coach_effort == "high"
