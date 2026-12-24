from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app.i18n import use_locale
from app.origin import ORIGIN_REFUSED, busy_key, require_origin


def test_busy_key_refuses_the_second_and_always_releases():
    services = SimpleNamespace(busy=set())
    with busy_key(services, "course:1", "ocupado"):
        with pytest.raises(HTTPException) as exc:
            with busy_key(services, "course:1", "ocupado"):
                pass
        assert exc.value.status_code == 409 and exc.value.detail == "ocupado"
    assert services.busy == set()
    with pytest.raises(RuntimeError):
        with busy_key(services, "course:1", "ocupado"):
            raise RuntimeError
    assert services.busy == set()


def request_with(**headers: str) -> Request:
    raw = [(k.encode(), v.encode()) for k, v in headers.items()]
    return Request({"type": "http", "method": "POST", "path": "/", "headers": raw})


def test_require_origin_refuses_another_origin():
    assert ORIGIN_REFUSED == "Origin not allowed."
    with pytest.raises(HTTPException) as exc:
        require_origin(request_with(origin="http://evil.test", host="localhost:8000"))
    assert exc.value.status_code == 403 and exc.value.detail == ORIGIN_REFUSED
    with use_locale("es"):
        with pytest.raises(HTTPException) as exc_es:
            require_origin(request_with(origin="http://evil.test", host="localhost:8000"))
        assert exc_es.value.status_code == 403 and exc_es.value.detail == "Origen no permitido."
    require_origin(request_with(host="localhost:8000"))
    require_origin(request_with(origin="http://localhost:8000", host="localhost:8000"))
    require_origin(request_with(origin="http://COACH.LOCALHOST:8000", host="coach.localhost:8000"))
    for bad_origin in (
        "https://coach.localhost:8000",
        "javascript://coach.localhost:8000/%0a",
        "http://coach.localhost:8000/path",
        "http://coach.localhost:8000?x=1",
        "http://coach.localhost:8000#frag",
        "",
    ):
        with pytest.raises(HTTPException) as exc_bad:
            require_origin(request_with(origin=bad_origin, host="coach.localhost:8000"))
        assert exc_bad.value.status_code == 403
