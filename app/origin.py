"""Origin check for requests to the local server."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from urllib.parse import urlparse

from fastapi import HTTPException, Request

from app.i18n import DEFAULT_LOCALE, t

ORIGIN_REFUSED = t("access.origin_refused", locale=DEFAULT_LOCALE)


def same_origin(headers) -> bool:
    """Valid without an Origin header; when present, it must match the local HTTP Host (RFC 6454)."""
    origin = headers.get("origin")
    if origin is None:
        return True
    host = headers.get("host")
    if not host or not origin:
        return False
    parsed = urlparse(origin)
    return (
        parsed.scheme == "http"
        and parsed.netloc.lower() == host.lower()
        and parsed.path in ("", "/")
        and not parsed.params
        and not parsed.query
        and not parsed.fragment
    )


def require_origin(request: Request) -> None:
    """403 if the request carries an Origin that does not match the server."""
    if not same_origin(request.headers):
        raise HTTPException(status_code=403, detail=t("access.origin_refused"))


@contextmanager
def busy_key(services, key: str, detail: str) -> Iterator[None]:
    """At most one Claude request at a time per key (409 with `detail` for the second); the key is always released."""
    if key in services.busy:
        raise HTTPException(status_code=409, detail=detail)
    services.busy.add(key)
    try:
        yield
    finally:
        services.busy.discard(key)
