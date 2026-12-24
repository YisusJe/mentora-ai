"""The API key: a cookie only the browser has, which neither a forged Host nor a forged Origin replaces."""
import logging

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.access import (
    KEY_COOKIE, KEY_FILE, KEY_HOST, listening_problem, KEY_MAX_AGE_S, NO_KEY_DETAIL, cookie_key, key_matches, load_or_create_key,
)
from app.main import create_app
from tests.helpers import TEST_HOSTS, make_app, make_services


def keyed_client(tmp_path):
    # require_key by default; the client enters through the key host
    return TestClient(create_app(lambda: make_services(tmp_path), allowed_hosts=TEST_HOSTS),
                      base_url=f"http://{KEY_HOST}:8000")


def key_of(tmp_path):
    return (tmp_path / KEY_FILE).read_text(encoding="utf-8").strip()


def test_api_and_index_need_the_key(tmp_path):
    with keyed_client(tmp_path) as client:
        r = client.get("/api/profile")
        assert r.status_code == 401 and r.json()["detail"] == NO_KEY_DETAIL
        page = client.get("/")
        assert page.status_code == 401 and "/key/" in page.text and key_of(tmp_path) not in page.text
        assert page.headers["cache-control"] == "no-store"
        assert client.get("/static/app.js").status_code == 200
        assert client.get("/static/locales/en.json").status_code == 200


def test_the_key_link_sets_the_cookie_and_then_everything_works(tmp_path):
    with keyed_client(tmp_path) as client:
        r = client.get(f"/key/{key_of(tmp_path)}", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/"
        cookie = r.headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=lax" in cookie and f"max-age={KEY_MAX_AGE_S}" in cookie
        assert "path=/" in cookie
        assert client.get("/api/profile").status_code == 200
        index = client.get("/")
        assert index.status_code == 200 and index.headers["cache-control"] == "no-cache"


def test_a_wrong_key_sets_nothing(tmp_path):
    with keyed_client(tmp_path) as client:
        r = client.get("/key/otra", follow_redirects=False)
        assert r.status_code == 403 and "set-cookie" not in r.headers
        assert r.headers["cache-control"] == "no-store"
        assert key_of(tmp_path) not in r.text
        client.cookies.set(KEY_COOKIE, "inventada")
        assert client.get("/api/profile").status_code == 401


def test_forged_host_and_origin_do_not_replace_the_key(tmp_path):
    forged = {"Host": "localhost:8000", "Origin": "http://localhost:8000"}
    with keyed_client(tmp_path) as client:
        assert client.get("/api/profile", headers=forged).status_code == 401
        assert client.post("/api/courses", headers=forged, json={}).status_code == 401


def test_the_websocket_needs_the_key(tmp_path):
    with keyed_client(tmp_path) as client:
        with pytest.raises(WebSocketDisconnect) as closed:
            with client.websocket_connect("/ws/session"):
                pass
        assert closed.value.code == 1008
        with client.websocket_connect("/ws/session", headers={"cookie": f"{KEY_COOKIE}={key_of(tmp_path)}"}):
            pass


def test_the_key_is_created_once_and_reused(tmp_path):
    path = tmp_path / KEY_FILE
    first = load_or_create_key(path)
    assert len(first) >= 32 and load_or_create_key(path) == first
    path.write_text("", encoding="utf-8")
    assert len(load_or_create_key(path)) >= 32


def test_the_link_is_logged_at_startup(tmp_path, caplog):
    with caplog.at_level(logging.INFO, logger="app.main"):
        with keyed_client(tmp_path):
            pass
    assert f"http://coach.localhost:8000/key/{key_of(tmp_path)}" in caplog.text


def test_test_apps_skip_the_key(tmp_path):
    with TestClient(make_app(lambda: make_services(tmp_path))) as client:
        assert client.get("/api/profile").status_code == 200


def test_other_hosts_are_sent_to_the_key_host_and_never_get_the_cookie(tmp_path):
    with keyed_client(tmp_path) as client:
        key = key_of(tmp_path)
        for path in ("/", f"/key/{key}"):
            r = client.get(path, headers={"Host": "localhost:8000"}, follow_redirects=False)
            assert r.status_code == 303 and r.headers["location"] == f"http://coach.localhost:8000{path}"
            assert r.headers["cache-control"] == "no-store" and "set-cookie" not in r.headers
        r = client.get("/key/otra", headers={"Host": "127.0.0.1:3000"}, follow_redirects=False)
        assert r.headers["location"] == "http://coach.localhost:3000/key/otra" and "set-cookie" not in r.headers
        assert client.get("/api/profile", headers={"Host": "localhost:8000"}).status_code == 401


def test_the_cookie_is_host_only(tmp_path):
    with keyed_client(tmp_path) as client:
        r = client.get(f"/key/{key_of(tmp_path)}", follow_redirects=False)
        assert "domain=" not in r.headers["set-cookie"].lower()


def test_the_key_is_found_among_odd_cookies_from_other_servers():
    for header in ('other={"a":1}; coach_key=abc', "a=b c; coach_key=abc", 'other="unterminated; coach_key=abc'):
        assert cookie_key(header) == "abc"
    assert cookie_key(f"{KEY_COOKIE}=") is None


def exposed_client(tmp_path, host="127.0.0.1"):
    """A client whose `scope["server"]` is an IP; the Host is still the key host."""
    return TestClient(create_app(lambda: make_services(tmp_path), allowed_hosts=TEST_HOSTS),
                      base_url=f"http://{host}:8000", headers={"Host": f"{KEY_HOST}:8000"})


def test_listening_on_ipv4_is_refused_everywhere_before_the_key(tmp_path):
    with exposed_client(tmp_path) as client:
        key = key_of(tmp_path)
        client.cookies.set(KEY_COOKIE, key, domain="127.0.0.1")
        r = client.get("/api/profile")
        assert r.status_code == 503 and "--host ::1" in r.json()["detail"] and "127.0.0.1" in r.json()["detail"]
        for path in ("/", f"/key/{key}"):
            page = client.get(path, follow_redirects=False)
            assert page.status_code == 503 and "--host ::1" in page.text and key not in page.text
            assert page.headers["cache-control"] == "no-store" and "set-cookie" not in page.headers
        with pytest.raises(WebSocketDisconnect) as closed:
            with client.websocket_connect("/ws/session"):
                pass
        assert closed.value.code == 1008
        assert client.get("/static/app.js").status_code == 200


def test_listening_on_ipv6_loopback_works_normally(tmp_path):
    with exposed_client(tmp_path, host="[::1]") as client:
        r = client.get(f"/key/{key_of(tmp_path)}", follow_redirects=False)
        assert r.status_code == 303 and "set-cookie" in r.headers
        assert client.get("/api/profile").status_code == 200


def test_listening_problem_helper():
    assert listening_problem({"server": ("::1", 8000)}) is None
    assert listening_problem({"server": ("testserver", 80)}) is None
    assert listening_problem({}) is None
    for host in ("127.0.0.1", "0.0.0.0", "::"):
        assert host in listening_problem({"server": (host, 8000)})


def test_cookie_helpers_fail_closed():
    assert cookie_key(None) is None and cookie_key("a=b") is None
    assert cookie_key(f"x=1; {KEY_COOKIE}=abc") == "abc"
    assert key_matches("abc", "abc") and not key_matches(None, "abc") and not key_matches("abc", None)
    assert not key_matches("abd", "abc")


def test_access_pages_use_accept_language_safely_without_db(tmp_path):
    from unittest.mock import MagicMock

    services = make_services(tmp_path)
    spy = MagicMock(wraps=services.store.get_profile)
    services.store.get_profile = spy
    with TestClient(create_app(lambda: services, allowed_hosts=TEST_HOSTS),
                    base_url=f"http://{KEY_HOST}:8000") as client:
        # Startup lifespan recovery reads profile once; reset before testing unauthenticated requests.
        spy.reset_mock()
        # Unauthenticated GET / with es-MX renders Spanish <html lang="es"> without querying DB.
        es_page = client.get("/", headers={"Accept-Language": "es-MX"})
        assert es_page.status_code == 401
        assert '<html lang="es">' in es_page.text
        assert "/key/" in es_page.text
        assert "/llave/" not in es_page.text
        assert "Esta app necesita su llave." in es_page.text

        # Adversarial Accept-Language falls back safely to escaped English <html lang="en">.
        evil_page = client.get("/", headers={"Accept-Language": '" onmouseover="alert(1)'})
        assert evil_page.status_code == 401
        assert '<html lang="en">' in evil_page.text
        assert "onmouseover" not in evil_page.text
        assert "This app needs its key." in evil_page.text

        # Unauthenticated 401 on /api/profile uses Accept-Language without touching DB.
        api_es = client.get("/api/profile", headers={"Accept-Language": "es-ES"})
        assert api_es.status_code == 401
        assert "Falta la llave" in api_es.json()["detail"]
        api_en = client.get("/api/profile", headers={"Accept-Language": "en-US"})
        assert api_en.status_code == 401
        assert "Missing app key" in api_en.json()["detail"]

        # GET /llave/{key} is now 404; GET /key/{key} sets coach_key.
        key = key_of(tmp_path)
        assert client.get(f"/llave/{key}", follow_redirects=False).status_code == 404
        ok = client.get(f"/key/{key}", follow_redirects=False)
        assert ok.status_code == 303 and KEY_COOKIE in ok.headers.get("set-cookie", "")
        assert spy.call_count == 0

    # Unauthenticated 503 on non-::1 listener also never touches SQLite.
    services_503 = make_services(tmp_path)
    spy_503 = MagicMock(wraps=services_503.store.get_profile)
    services_503.store.get_profile = spy_503
    with TestClient(create_app(lambda: services_503, allowed_hosts=TEST_HOSTS),
                    base_url="http://127.0.0.1:8000", headers={"Host": f"{KEY_HOST}:8000"}) as client:
        spy_503.reset_mock()
        r503 = client.get("/api/profile", headers={"Accept-Language": "es-MX"})
        assert r503.status_code == 503
        assert "La app escucha en 127.0.0.1" in r503.json()["detail"]
        p503 = client.get("/", headers={"Accept-Language": "es-MX"})
        assert p503.status_code == 503 and '<html lang="es">' in p503.text
        assert spy_503.call_count == 0


def test_key_page_escapes_html_in_translated_body(monkeypatch):
    import app.access as access_mod

    monkeypatch.setattr(
        access_mod,
        "t",
        lambda key, locale="en", **params: (
            f'<script>alert(1)</script> Open {params["url"]}' if key == "access.key_body" else key
        ),
    )
    page = access_mod.key_page(locale="en")
    assert "<script>" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert f"<code>http://{KEY_HOST}:8000/key/…</code>" in page
