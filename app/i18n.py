"""Backend internationalization: locale resolution, ContextVar propagation, JSON lookup, and YAML text helpers."""
from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

from app.locales import available_locales

DEFAULT_LOCALE = "en"
LOCALES_DIR = Path(__file__).parent / "locales"
WEB_LOCALES_DIR = Path(__file__).resolve().parent.parent / "web" / "locales"
LOCALE_CODE_RE = re.compile(r"^[a-z]{2,8}(?:-[a-z0-9]{2,8})*\Z")

_QVALUE_RE = re.compile(r"^(?:0(?:\.[0-9]{1,3})?|1(?:\.0{1,3})?)\Z", re.ASCII)
_PLACEHOLDER_RE = re.compile(r"\{(\w+)\}")
_STATIC_PREFIX = "/static/"
_current_locale: ContextVar[str] = ContextVar("coach_locale", default=DEFAULT_LOCALE)
log = logging.getLogger(__name__)

# Cache parsed JSON files keyed by resolved path -> (mtime_ns, size, mapping) for hot reload.
_LOCALE_CACHE: dict[Path, tuple[int, int, dict[str, str]]] = {}
_INDEX_CACHE: dict[Path, tuple[int, int, dict[str, str]]] = {}


@dataclass(frozen=True)
class WarningSpec:
    """Deferred warning message resolved into the active locale when served."""

    key: str
    params: tuple[tuple[str, object], ...] = ()


def warning(key: str, **params: object) -> WarningSpec:
    """Build a translatable warning specification."""
    return WarningSpec(key=key, params=tuple(params.items()))


def render_warning(item: WarningSpec | str, *, locale: str | None = None) -> str:
    """Render a WarningSpec in the requested/active locale, or return a plain string unchanged."""
    if isinstance(item, WarningSpec):
        return t(item.key, locale=locale, **dict(item.params))
    return str(item)


def _valid_locale_code(code: object) -> str | None:
    if not isinstance(code, str):
        return None
    lowered = code.lower()
    if LOCALE_CODE_RE.match(lowered):
        return lowered
    return None


def parse_accept_language(header: str | None) -> tuple[str, ...]:
    """Parse an Accept-Language header into deduplicated base locale codes ordered by quality weight."""
    if not header or not isinstance(header, str):
        return ()
    entries: list[tuple[float, int, str]] = []
    for index, raw_part in enumerate(header.split(",")):
        part = raw_part.strip(" \t")
        if not part:
            continue
        tag_raw, *params = part.split(";")
        tag = tag_raw.strip(" \t").lower()
        if not LOCALE_CODE_RE.match(tag):
            continue
        quality = 1.0
        seen_q = False
        invalid = False
        for raw_param in params:
            if any((ord(c) < 32 and c != "\t") or ord(c) == 127 for c in raw_param):
                invalid = True
                break
            param = raw_param.strip(" \t")
            if not param:
                continue
            if "=" not in param:
                if param.lower() == "q":
                    invalid = True
                    break
                continue
            name, value = param.split("=", 1)
            if name.strip(" \t").lower() != "q":
                continue
            if seen_q:
                invalid = True
                break
            seen_q = True
            q_text = value.strip(" \t")
            if not _QVALUE_RE.match(q_text):
                invalid = True
                break
            quality = float(q_text)
        if invalid or quality <= 0.0:
            continue
        base = tag.split("-", 1)[0]
        entries.append((-quality, index, base))

    ordered: list[str] = []
    seen: set[str] = set()
    for _, _, base in sorted(entries):
        if base not in seen:
            seen.add(base)
            ordered.append(base)
    return tuple(ordered)


def resolve_locale(saved: str | None, accept_language: str | None, available: Sequence[str]) -> str:
    """Resolve the active locale: saved profile language -> Accept-Language -> DEFAULT_LOCALE."""
    available_set = {code for code in available if _valid_locale_code(code) == code}
    saved_code = _valid_locale_code(saved)
    if saved_code and saved_code in available_set:
        return saved_code
    for candidate in parse_accept_language(accept_language):
        if candidate in available_set:
            return candidate
    return DEFAULT_LOCALE


def current_locale() -> str:
    """Return the active locale for the current async/thread context."""
    return _current_locale.get()


@contextmanager
def use_locale(locale: str) -> Iterator[str]:
    """Temporarily set the active locale in the current context, restoring it on exit."""
    valid = _valid_locale_code(locale) or DEFAULT_LOCALE
    token = _current_locale.set(valid)
    try:
        yield valid
    finally:
        _current_locale.reset(token)


def _load_locale_messages(locale: str, locales_dir: Path) -> dict[str, str]:
    valid = _valid_locale_code(locale)
    if valid is None:
        return {}
    base_dir = Path(locales_dir).resolve()
    path = (base_dir / f"{valid}.json").resolve()
    if not path.is_relative_to(base_dir):
        return {}
    if not path.is_file():
        _LOCALE_CACHE.pop(path, None)
        return {}
    try:
        stat = path.stat()
    except OSError:
        _LOCALE_CACHE.pop(path, None)
        return {}
    cached = _LOCALE_CACHE.get(path)
    if cached is not None and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
        return cached[2]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        _LOCALE_CACHE.pop(path, None)
        log.warning("Could not load %s: %s", path.name, exc)
        return {}
    if not isinstance(data, dict):
        return {}
    mapping = {str(key): value for key, value in data.items() if isinstance(value, str)}
    _LOCALE_CACHE[path] = (stat.st_mtime_ns, stat.st_size, mapping)
    return mapping


def _load_web_locale_names(web_locales_dir: Path) -> dict[str, str]:
    base_dir = Path(web_locales_dir).resolve()
    path = (base_dir / "index.json").resolve()
    if not path.is_relative_to(base_dir):
        return {}
    if not path.is_file():
        _INDEX_CACHE.pop(path, None)
        return {}
    try:
        stat = path.stat()
    except OSError:
        _INDEX_CACHE.pop(path, None)
        return {}
    cached = _INDEX_CACHE.get(path)
    if cached is not None and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
        return cached[2]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        _INDEX_CACHE.pop(path, None)
        log.warning("Could not load %s: %s", path.name, exc)
        return {}
    if not isinstance(data, list):
        return {}
    names: dict[str, str] = {}
    for entry in data:
        if not isinstance(entry, dict):
            continue
        code = _valid_locale_code(entry.get("code"))
        name = entry.get("name")
        if code and isinstance(name, str) and name.strip():
            names[code] = name.strip()
    _INDEX_CACHE[path] = (stat.st_mtime_ns, stat.st_size, names)
    return names


def _substitute(template: str, params: dict[str, object]) -> str:
    if not params:
        return template
    return _PLACEHOLDER_RE.sub(
        lambda match: str(params[match.group(1)]) if match.group(1) in params else match.group(0),
        template,
    )


def t(
    key: str,
    *,
    locale: str | None = None,
    locales_dir: Path = LOCALES_DIR,
    **params: object,
) -> str:
    """Translate a key in the active/requested locale, falling back to English and then the raw key."""
    raw_locale = current_locale() if locale is None else locale
    loc = _valid_locale_code(raw_locale) or DEFAULT_LOCALE
    template = _load_locale_messages(loc, locales_dir).get(key)
    if template is None and loc != DEFAULT_LOCALE:
        template = _load_locale_messages(DEFAULT_LOCALE, locales_dir).get(key)
    if template is None:
        return key
    return _substitute(template, params)


def language_name(
    locale: str | None = None,
    *,
    locales_dir: Path = LOCALES_DIR,
    web_locales_dir: Path = WEB_LOCALES_DIR,
) -> str:
    """Return the human-readable language name without falling back to English for other locales."""
    raw_locale = current_locale() if locale is None else locale
    loc = _valid_locale_code(raw_locale) or DEFAULT_LOCALE
    name = _load_locale_messages(loc, locales_dir).get("coach.language_name")
    if isinstance(name, str) and name.strip():
        return name.strip()
    web_name = _load_web_locale_names(web_locales_dir).get(loc)
    if web_name:
        return web_name
    return loc


def native_coach_notes(locale: str | None = None, *, locales_dir: Path = LOCALES_DIR) -> str:
    """Return optional native-language coaching notes defined solely for the requested/active locale."""
    raw_locale = current_locale() if locale is None else locale
    loc = _valid_locale_code(raw_locale) or DEFAULT_LOCALE
    notes = _load_locale_messages(loc, locales_dir).get("coach.native_notes")
    return notes.strip() if isinstance(notes, str) else ""


def localized_text(value: object, *, locale: str | None = None, field: str, where: str) -> str:
    """Resolve a YAML text value given either as a plain string or as a locale map requiring 'en'."""
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError(f"{where}: {field} must be a non-empty string or locale map.")
        return text
    if isinstance(value, dict):
        for key, item in value.items():
            if _valid_locale_code(key) != key:
                raise ValueError(f"{where}: {field} contains invalid locale key {key!r}.")
            if not isinstance(item, str) or not item.strip():
                raise ValueError(f"{where}: {field}[{key!r}] must be a non-empty string.")
        if DEFAULT_LOCALE not in value:
            raise ValueError(f"{where}: {field} locale map must include '{DEFAULT_LOCALE}'.")
        raw_locale = current_locale() if locale is None else locale
        loc = _valid_locale_code(raw_locale) or DEFAULT_LOCALE
        selected = value.get(loc, value[DEFAULT_LOCALE])
        return selected.strip()
    raise ValueError(f"{where}: {field} must be a non-empty string or locale map.")


class LocaleMiddleware:
    """Pure ASGI middleware that binds the resolved request locale in a ContextVar.

    Register inside KeyMiddleware so unauthenticated API and WebSocket requests never touch SQLite.
    """

    def __init__(self, app, *, web_dir: Path | None = None) -> None:
        self.app = app
        self._web_dir = Path(web_dir) if web_dir is not None else WEB_LOCALES_DIR.parent

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        saved: str | None = None
        asgi_app = scope.get("app")
        state = getattr(asgi_app, "state", None)
        from app.access import PROTECTED_PREFIXES

        path = str(scope.get("path") or "")
        # Skip SQLite on static assets unconditionally, and on non-protected public paths
        # (/, /key/) when key auth is enabled.
        has_key_gate = getattr(state, "api_key", None) is not None
        if not path.startswith(_STATIC_PREFIX) and not (has_key_gate and not path.startswith(PROTECTED_PREFIXES)):
            services = getattr(state, "services", None)
            store = getattr(services, "store", None)
            get_profile = getattr(store, "get_profile", None)
            if callable(get_profile):
                profile = get_profile()
                saved = getattr(profile, "language", None) if profile is not None else None

        accept_values = [
            value.decode("latin-1")
            for key, value in scope.get("headers", ())
            if key.lower() == b"accept-language"
        ]
        accept_language = ", ".join(accept_values) if accept_values else None
        locale = resolve_locale(saved, accept_language, available_locales(self._web_dir))
        token = _current_locale.set(locale)
        try:
            await self.app(scope, receive, send)
        finally:
            _current_locale.reset(token)
