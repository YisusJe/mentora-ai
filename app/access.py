"""API key: a cookie held only by the browser.

A class container has internet access and can reach anything listening on 127.0.0.1 on the PC. A program can spoof
`Host` and `Origin`, but not a key stored in `data/`, which the container cannot see. And the app listens on ::1,
which the container cannot reach (see `listening_problem`). Everything fails closed: without a matching cookie,
`/api/*` and `/ws/*` do not respond.
"""
from __future__ import annotations

import hmac
import html
import ipaddress
import json
import secrets
from pathlib import Path

from starlette.requests import cookie_parser

from app.i18n import DEFAULT_LOCALE, LOCALE_CODE_RE, resolve_locale, t
from app.locales import available_locales

# Browsers do not isolate cookies by port (RFC 6265, 8.5): a `localhost` cookie would also be sent to
# `localhost:3100` (the class port), where its container may be listening. Therefore the key lives under its own
# hostname, which Chrome resolves to the local machine and which receives neither `localhost` nor `127.0.0.1` cookies.
KEY_HOST = "coach.localhost"
KEY_COOKIE = "coach_key"
KEY_FILE = "app_key.txt"
KEY_MAX_AGE_S = 400 * 24 * 3600
PROTECTED_PREFIXES = ("/api/", "/ws/")
MIN_KEY_CHARS = 32
WEB_DIR = Path(__file__).resolve().parent.parent / "web"
NO_KEY_DETAIL = t("access.no_key", locale=DEFAULT_LOCALE)


def _safe_html_lang(locale: str | None) -> str:
    """Return a validated, HTML-escaped locale code present in available_locales, defaulting to 'en'."""
    if isinstance(locale, str):
        lowered = locale.lower()
        if LOCALE_CODE_RE.match(lowered) and lowered in available_locales(WEB_DIR):
            return html.escape(lowered, quote=True)
    return DEFAULT_LOCALE


def locale_from_scope(scope) -> str:
    """Resolve locale solely from Accept-Language against available_locales (never touches SQLite)."""
    accept_values = [
        value.decode("latin-1")
        for key, value in scope.get("headers", ())
        if key.lower() == b"accept-language"
    ]
    accept_language = ", ".join(accept_values) if accept_values else None
    return resolve_locale(None, accept_language, available_locales(WEB_DIR))


def load_or_create_key(path: Path) -> str:
    """Read the key from the file; if missing or too short, write a new one."""
    try:
        key = path.read_text(encoding="utf-8").strip()
    except OSError:
        key = ""
    if len(key) < MIN_KEY_CHARS:
        key = secrets.token_urlsafe(32)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(key + "\n", encoding="utf-8")
    return key


def cookie_key(cookie_header: str | None) -> str | None:
    """The key from the `Cookie` header, parsed with Starlette's parser (which tolerates malformed cookies from other
    local servers); None if the header is missing, lacks the key, or its value is empty."""
    if not cookie_header:
        return None
    # Same parser as `request.cookies`: tolerates malformed third-party cookies (another local server) without losing ours.
    return cookie_parser(cookie_header).get(KEY_COOKIE) or None


def listening_problem(scope, *, locale: str | None = None) -> str | None:
    """Why the app must not serve on the listening address, or None.

    Docker Desktop forwards `host.docker.internal` only to 127.0.0.1 on the host and rejects anything listening on
    [::1] (measured with Docker Desktop 29.7.2), whereas Chrome reaches both `localhost` and `coach.localhost`.
    Listening on ::1 is what keeps class containers out: the key cookie is not isolated by port, so a stolen key
    is only useless if the container cannot reach the app. Fails closed: any IP other than ::1 is a problem;
    hostnames (like `testserver` in tests) and a missing `server` are ignored.
    """
    server = scope.get("server")
    if not server:
        return None
    try:
        address = ipaddress.ip_address(str(server[0]))
    except ValueError:
        return None
    if address == ipaddress.IPv6Address("::1"):
        return None
    loc = locale_from_scope(scope) if locale is None else _safe_html_lang(locale)
    return t("access.listening_problem", locale=loc, address=address)


def problem_page(message: str, *, locale: str = DEFAULT_LOCALE) -> str:
    """The page for a listening problem; never contains the key."""
    lang = _safe_html_lang(locale)
    title = html.escape(t("access.problem_title", locale=lang))
    heading = html.escape(t("access.problem_heading", locale=lang))
    return (
        f'<!doctype html><html lang="{lang}"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{title}</title></head><body>"
        f"<h1>{heading}</h1><p>{html.escape(message)}</p></body></html>")


def key_matches(given: str | None, key: str | None) -> bool:
    if not given or not key:
        return False
    return hmac.compare_digest(given.encode("utf-8"), key.encode("utf-8"))


class KeyMiddleware:
    """Pure ASGI: requires the key cookie on protected routes, HTTP and WebSocket."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] not in ("http", "websocket") or not scope.get("path", "").startswith(PROTECTED_PREFIXES):
            await self.app(scope, receive, send)
            return
        problem = listening_problem(scope, locale=DEFAULT_LOCALE if scope["type"] == "websocket" else None)  # before checking the key
        if problem:
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
                return
            body = json.dumps({"detail": problem}).encode("ascii")
            await send({"type": "http.response.start", "status": 503, "headers": [
                (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode("ascii")),
                (b"cache-control", b"no-store")]})
            await send({"type": "http.response.body", "body": body})
            return
        headers = {k.lower(): v for k, v in scope.get("headers", [])}
        given = cookie_key(headers.get(b"cookie", b"").decode("latin-1"))
        key = getattr(scope["app"].state, "api_key", None)
        if key_matches(given, key):
            await self.app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        locale = locale_from_scope(scope)
        body = json.dumps({"detail": t("access.no_key", locale=locale)}).encode("ascii")
        await send({"type": "http.response.start", "status": 401, "headers": [
            (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"no-store")]})
        await send({"type": "http.response.body", "body": body})


def key_page(wrong: bool = False, *, locale: str = DEFAULT_LOCALE) -> str:
    """The page shown without the key (never contains it)."""
    lang = _safe_html_lang(locale)
    title = html.escape(t("access.key_title", locale=lang))
    heading = html.escape(
        t("access.key_heading_wrong", locale=lang) if wrong else t("access.key_heading_missing", locale=lang)
    )
    key_url = f"http://{KEY_HOST}:8000/key/…"
    url_token = "__COACH_KEY_URL__"
    body = html.escape(t("access.key_body", locale=lang, url=url_token)).replace(
        url_token, f"<code>{html.escape(key_url)}</code>"
    )
    return (
        f'<!doctype html><html lang="{lang}"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{title}</title></head><body>"
        f"<h1>{heading}</h1>"
        f"<p>{body}</p>"
        "</body></html>")
