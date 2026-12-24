import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.access import KEY_HOST
from app.classes.box import ClassBox
from app.classes.docker import DOCKER_DOWN, DockerError
from app.classes.environment import ENV_GONE, LOG_LINES
from app.classes.preparation import STARTUP_KEY
from app.classroom_api import APP_START_FAILED, ENV_BUSY, NO_APP, PART_NOT_FOUND, PORT_BUSY
from app.coach import technologies
from app.coach.modes import CLASS_CONTENT_BROKEN
from app.main import create_app
from app.origin import ORIGIN_REFUSED
from app.prepare_api import NOT_READY
from tests.helpers import TEST_HOSTS, FakeDocker, FakeTTS, make_app, make_content, make_services, ready_class_in
from tests.test_classes_api import set_class_status

CONTENT = make_content()
APP_ID = "0123abcdef45"
EVIL = {"Origin": "https://evil.test"}
ENV_CALLS = ("compose_up", "compose_stop", "compose_down", "compose_logs", "compose_running", "stop_other_apps")
APP_POSTS = ("app/start", "app/stop", "environment/stop")


@pytest.fixture
def setup(tmp_path):
    tts = FakeTTS()
    services = make_services(tmp_path, tts=tts)
    _, cls = ready_class_in(services.store, CONTENT)
    with TestClient(make_app(lambda: services)) as client:
        yield client, cls, tts, services


def speech(client, class_id, section, index):
    return client.get(f"/api/classes/{class_id}/speech", params={"section": section, "index": index})


def test_speech_reads_the_text_from_the_class_never_from_the_browser(setup):
    client, cls, tts, _ = setup
    r = client.get(f"/api/classes/{cls.id}/speech", params={"section": 0, "index": 1, "text": "evil"})
    assert r.status_code == 200 and tts.texts[-1] == CONTENT.sections[0].narration[0]
    assert set(r.json()) == {"mime", "text", "audio_b64", "visemes"} and r.json()["mime"] == "audio/wav"
    assert r.json()["text"] == CONTENT.sections[0].narration[0]
    speech(client, cls.id, 1, 0)
    assert tts.texts[-1] == CONTENT.sections[1].spoken_intro
    assert tts.timed_calls[-1] == (None, None)  # the instructor's voice as-is


def test_the_activity_is_the_section_after_the_last(setup):
    client, cls, tts, _ = setup
    r = speech(client, cls.id, len(CONTENT.sections), 0)
    assert r.status_code == 200
    assert r.json()["text"] == CONTENT.activity.spoken_brief
    assert tts.texts[-1] == CONTENT.activity.spoken_brief


@pytest.mark.parametrize("section, index", [(0, 99), (99, 0), (2, 1)])
def test_a_part_that_does_not_exist_is_404(setup, section, index):
    client, cls, tts, _ = setup
    r = speech(client, cls.id, section, index)
    assert r.status_code == 404 and r.json()["detail"] == PART_NOT_FOUND and not tts.texts


def test_speech_needs_a_ready_class(setup):
    client, cls, tts, services = setup
    assert speech(client, 9999, 0, 0).status_code == 404
    set_class_status(services, cls.id, "pending")
    r = speech(client, cls.id, 0, 0)
    assert r.status_code == 400 and r.json()["detail"] == NOT_READY and not tts.texts


def test_speech_with_broken_content_is_400(tmp_path):
    services = make_services(tmp_path)
    _, cls = ready_class_in(services.store, "no es json")
    with TestClient(make_app(lambda: services)) as client:
        r = speech(client, cls.id, 0, 0)
        assert r.status_code == 400 and r.json()["detail"] == CLASS_CONTENT_BROKEN


@pytest.mark.parametrize("section, index", [(-1, 0), (0, -1), ("x", 0), (0, "x")])
def test_speech_refuses_negative_or_non_numbers(setup, section, index):
    client, cls, _, _ = setup
    assert speech(client, cls.id, section, index).status_code == 422


def test_a_kokoro_failure_is_a_503(setup):
    client, cls, tts, _ = setup
    tts.fail_timed = True
    r = speech(client, cls.id, 0, 0)
    assert r.status_code == 503 and "Kokoro falló" in r.json()["detail"]


def test_speech_without_the_key_is_refused(tmp_path):
    services = make_services(tmp_path)
    _, cls = ready_class_in(services.store, CONTENT)
    app = create_app(lambda: services, allowed_hosts=TEST_HOSTS)
    with TestClient(app, base_url=f"http://{KEY_HOST}:8000") as client:
        assert speech(client, cls.id, 0, 0).status_code == 401


# --- the class app (the `dev` service) and its environment ---

@pytest.fixture
def fake_docker():
    return FakeDocker(app_id=APP_ID)


@pytest.fixture
def app_services(tmp_path, fake_docker):
    services = make_services(tmp_path)
    services.docker = fake_docker
    return services


@pytest.fixture
def ready_class(tmp_path, app_services):
    """A ready class as left by delivery: its folder, its volume, and its `box.json` in the preparation folder.
    Its compose file does not exist yet: each route writes it."""
    _, cls = ready_class_in(app_services.store, CONTENT)
    root = tmp_path / "clases" / "nestjs" / "01-protect-routes-by-role"
    (root / "project").mkdir(parents=True)
    prep_dir = tmp_path / "classes" / cls.prep_id
    prep_dir.mkdir(parents=True)
    ClassBox(folder=root / "project", image="coach-class-nestjs:fake", network=f"coach-class-{cls.prep_id}-net",
             deps_volume=f"coach-class-{cls.prep_id}-work", label=f"coach.prep={cls.prep_id}", approved=(),
             lock_mark=prep_dir / "lock.sha256", commands_log=prep_dir / "commands.jsonl",
             docker_exe=FakeDocker.exe).write(prep_dir / "box.json")
    with closing(sqlite3.connect(app_services.store._db_path)) as conn, conn:
        conn.execute("UPDATE course_classes SET prep_dir = ?, folder = ?, deps_volume = ? WHERE id = ?",
                     (str(prep_dir), str(root), f"coach-class-{cls.prep_id}-deps", cls.id))
    return app_services.store.get_class(cls.id)


@pytest.fixture
def client(app_services, ready_class, fake_docker):
    with TestClient(make_app(lambda: app_services)) as test_client:
        deadline = time.monotonic() + 5
        while STARTUP_KEY in app_services.busy:  # the startup sweep also talks to Docker
            assert time.monotonic() < deadline, "el barrido del arranque no terminó"
            time.sleep(0.02)
        fake_docker.calls.clear()
        yield test_client


def env_calls(docker):
    return [call for call in docker.calls if call[0] in ENV_CALLS]


def compose_of(cls) -> Path:
    return Path(cls.prep_dir) / "compose.yaml"


def routes():
    return (("get", "app"), *(("post", path) for path in APP_POSTS))


def test_starting_the_app_stops_the_other_classes_apps_first(client, ready_class, fake_docker):
    fake_docker.logs = "dev-1  | \x1b[32m[Nest] listening\x1b[39m\n"
    r = client.post(f"/api/classes/{ready_class.id}/app/start")
    assert r.status_code == 200 and r.json() == {"running": True, "url": "http://localhost:3100",
                                                 "log": ["[Nest] listening"]}
    compose = compose_of(ready_class)
    calls = env_calls(fake_docker)
    assert calls[:2] == [("stop_other_apps", f"coach-class-{ready_class.prep_id}"), ("compose_up", compose, "dev")]
    assert ("compose_logs", compose, "dev", LOG_LINES) in calls
    data = json.loads(compose.read_text(encoding="utf-8"))  # rewritten before starting: with `dev`
    assert data["services"]["dev"]["ports"] == ["127.0.0.1:3100:3100"] and "ports" not in data["services"]["app"]
    assert "Start your app button" in (Path(ready_class.prep_dir) / "terminal.cmd").read_text(encoding="ascii")
    again = client.post(f"/api/classes/{ready_class.id}/app/start")  # lock was released
    assert again.status_code == 200


def test_the_app_state_and_stopping_it(client, ready_class, fake_docker):
    url = f"/api/classes/{ready_class.id}/app"
    assert client.get(url).json() == {"running": False, "url": "http://localhost:3100", "log": []}
    client.post(f"{url}/start")
    fake_docker.logs = "dev-1  | one\ndev-1  | two\n"
    assert client.get(url).json() == {"running": True, "url": "http://localhost:3100", "log": ["one", "two"]}
    fake_docker.calls.clear()
    stopped = client.post(f"{url}/stop")
    assert stopped.status_code == 200
    assert stopped.json() == {"running": False, "url": "http://localhost:3100", "log": ["one", "two"]}  # whatever remains
    assert env_calls(fake_docker)[0] == ("compose_stop", compose_of(ready_class), "dev")
    assert "compose_up" not in [call[0] for call in env_calls(fake_docker)]


PORT_ERROR = "Arrancar dev: Bind for 127.0.0.1:3100 failed: port is already allocated"


def dev_fails(docker, times, message=PORT_ERROR):
    """`dev` `compose_up` fails (and is recorded) the first `times` times, as with a busy port."""
    original, left = docker.compose_up, [times]

    def up(compose, service):
        if service == "dev" and left[0] > 0:
            left[0] -= 1
            docker.calls.append(("compose_up", compose, service))
            raise DockerError(message)
        original(compose, service)

    docker.compose_up = up


def ups(docker):
    return [call[2] for call in docker.calls if call[0] == "compose_up"]


@pytest.mark.parametrize("message", [
    PORT_ERROR, "Arrancar dev: listen tcp 127.0.0.1:3100: bind: address already in use",
    # What Docker Desktop says when a Windows program holds the port (measured 2026-12-03).
    "Arrancar dev: Error response from daemon: ports are not available: exposing port TCP 127.0.0.1:3100 -> "
    "127.0.0.1:0: listen tcp4 127.0.0.1:3100: bind: Solo se permite un uso de cada direcci�n de socket"])
def test_a_port_held_by_another_program_is_409_with_the_port(client, ready_class, fake_docker, message):
    fake_docker.up_error = DockerError(message)
    r = client.post(f"/api/classes/{ready_class.id}/app/start")
    assert r.status_code == 409 and "3100" in r.json()["detail"]
    assert r.json()["detail"] == PORT_BUSY.format(port=3100)
    assert ups(fake_docker) == ["dev"]  # its terminal is not running: left untouched


@pytest.mark.parametrize("message", [ENV_GONE, CLASS_CONTENT_BROKEN, PORT_BUSY])
def test_no_message_advises_preparing_a_ready_class_again(message):
    """A ready class cannot be prepared again: no message advises it."""
    assert "prepar" not in message.lower()


def test_a_busy_port_may_be_another_classes_environment():
    text = PORT_BUSY.format(port=3100)
    assert "3100" in text and "another program" in text and "another class" in text and '"Stop environment"' in text


def test_a_terminal_from_before_c1c_holding_the_port_is_recreated_and_the_app_starts(client, ready_class, fake_docker):
    """Its compose published the port on `app`, and `up -d dev` leaves it untouched: `up -d app` recreates it with
    the rewritten compose, without the port, and `dev` starts on the second try."""
    fake_docker.running.add((compose_of(ready_class), "app"))
    dev_fails(fake_docker, 1)
    r = client.post(f"/api/classes/{ready_class.id}/app/start")
    assert r.status_code == 200 and r.json()["running"]
    assert ups(fake_docker) == ["dev", "app", "dev"]


def test_with_the_terminal_open_a_port_held_by_another_program_is_still_409(client, ready_class, fake_docker):
    fake_docker.running.add((compose_of(ready_class), "app"))
    dev_fails(fake_docker, 2)
    r = client.post(f"/api/classes/{ready_class.id}/app/start")
    assert r.status_code == 409 and r.json()["detail"] == PORT_BUSY.format(port=3100)
    assert ups(fake_docker) == ["dev", "app", "dev"]  # only once


def test_another_docker_failure_is_502_with_its_reason(client, ready_class, fake_docker):
    fake_docker.running.add((compose_of(ready_class), "app"))
    fake_docker.up_error = DockerError("Arrancar dev: no space left on device")
    r = client.post(f"/api/classes/{ready_class.id}/app/start")
    assert r.status_code == 502
    assert r.json()["detail"] == APP_START_FAILED.format(reason="Arrancar dev: no space left on device")
    assert ups(fake_docker) == ["dev"]  # without a busy port, the terminal is left untouched
    fake_docker.up_error = None
    fake_docker.compose_error = DockerError("Parar dev: boom")
    for method, path in routes():
        r = getattr(client, method)(f"/api/classes/{ready_class.id}/{path}")
        assert r.status_code == 502 and "Parar dev: boom" in r.json()["detail"], path


def test_environment_stop_never_removes_volumes(client, ready_class, fake_docker):
    compose = compose_of(ready_class)
    compose.write_text("{}", encoding="utf-8")  # old compose: rewritten before stopping
    r = client.post(f"/api/classes/{ready_class.id}/environment/stop")
    assert r.status_code == 204 and fake_docker.calls[-1] == ("compose_down", compose)
    assert "dev" in json.loads(compose.read_text(encoding="utf-8"))["services"]
    assert not [call for call in fake_docker.calls if call[0] in ("remove_volume", "clean_labeled")]


def test_docker_down_is_503_with_its_reason(client, ready_class, fake_docker, app_services):
    fake_docker.problem = DOCKER_DOWN
    app_services.docker_status = None
    for method, path in routes():
        r = getattr(client, method)(f"/api/classes/{ready_class.id}/{path}")
        assert r.status_code == 503 and r.json()["detail"] == DOCKER_DOWN, path
    assert env_calls(fake_docker) == []


@pytest.mark.parametrize("method, path", routes())
def test_docker_stopping_while_the_status_cache_says_ok_is_still_503(client, ready_class, fake_docker, app_services,
                                                                       method, path):
    """The panel polls the app every 2 s, so the cached Docker response (30 s) usually says it responds. If Docker
    stops in the meantime, the Docker failure is rechecked immediately: 503 with its reason, and the cached answer
    becomes that failure."""
    app_services.docker_status = (time.monotonic(), None)  # "responding", freshly cached
    fake_docker.problem = DOCKER_DOWN
    fake_docker.compose_error = DockerError("Arrancar dev: error during connect: open //./pipe/dockerDesktopLinuxEngine")
    r = getattr(client, method)(f"/api/classes/{ready_class.id}/{path}")
    assert r.status_code == 503 and r.json()["detail"] == DOCKER_DOWN
    assert env_calls(fake_docker)  # reached Docker: the cached answer did not stop it
    assert app_services.docker_status[1] == DOCKER_DOWN


def test_with_docker_answering_a_failure_keeps_its_own_status(client, ready_class, fake_docker, app_services):
    """If Docker responds when rechecked, the failure is another one: 409 when the port is busy, 502 otherwise."""
    app_services.docker_status = (time.monotonic(), None)
    fake_docker.up_error = DockerError(PORT_ERROR)
    assert client.post(f"/api/classes/{ready_class.id}/app/start").status_code == 409
    fake_docker.up_error = DockerError("Arrancar dev: no space left on device")
    assert client.post(f"/api/classes/{ready_class.id}/app/start").status_code == 502
    assert ("status",) in fake_docker.calls and app_services.docker_status[1] is None


def test_a_missing_box_json_is_410(client, ready_class, fake_docker):
    box = Path(ready_class.prep_dir) / "box.json"
    box.unlink()
    for method, path in routes():
        r = getattr(client, method)(f"/api/classes/{ready_class.id}/{path}")
        assert r.status_code == 410 and r.json()["detail"] == ENV_GONE.format(path=box), path
    assert env_calls(fake_docker) == [] and not compose_of(ready_class).exists()


def test_app_routes_refuse_another_origin(client, ready_class, fake_docker):
    for path in APP_POSTS:
        r = client.post(f"/api/classes/{ready_class.id}/{path}", headers=EVIL)
        assert r.status_code == 403 and r.json()["detail"] == ORIGIN_REFUSED, path
    assert env_calls(fake_docker) == []


def test_only_one_environment_operation_at_a_time(client, ready_class, fake_docker, app_services):
    app_services.busy.add(f"env:{ready_class.id}")
    for path in APP_POSTS:
        r = client.post(f"/api/classes/{ready_class.id}/{path}")
        assert r.status_code == 409 and r.json()["detail"] == ENV_BUSY, path
    assert env_calls(fake_docker) == []
    assert client.get(f"/api/classes/{ready_class.id}/app").status_code == 200  # inspecting waits for no one
    app_services.busy.discard(f"env:{ready_class.id}")
    app_services.busy.add(f"env:{ready_class.id + 1}")  # another busy class does not block this one
    assert client.post(f"/api/classes/{ready_class.id}/app/stop").status_code == 200


def test_a_technology_without_a_dev_command_has_no_app(client, ready_class, fake_docker, monkeypatch, tmp_path):
    text = technologies.TECHNOLOGIES_PATH.read_text(encoding="utf-8")
    assert "    dev: npm run start:dev\n" in text
    plain = tmp_path / "plain.yaml"
    plain.write_text(text.replace("    dev: npm run start:dev\n", "", 1), encoding="utf-8")
    monkeypatch.setattr(technologies, "TECHNOLOGIES_PATH", plain)
    r = client.post(f"/api/classes/{ready_class.id}/app/start")
    assert r.status_code == 400 and r.json()["detail"] == NO_APP
    state = {"running": False, "url": None, "log": []}
    assert client.get(f"/api/classes/{ready_class.id}/app").json() == state
    assert client.post(f"/api/classes/{ready_class.id}/app/stop").json() == state
    assert env_calls(fake_docker) == []
    assert client.post(f"/api/classes/{ready_class.id}/environment/stop").status_code == 204
    assert env_calls(fake_docker) == [("compose_down", compose_of(ready_class))]


def test_app_routes_need_a_ready_class(client, ready_class, fake_docker, app_services):
    for method, path in routes():
        assert getattr(client, method)(f"/api/classes/9999/{path}").status_code == 404, path
    set_class_status(app_services, ready_class.id, "pending")
    for method, path in routes():
        r = getattr(client, method)(f"/api/classes/{ready_class.id}/{path}")
        assert r.status_code == 400 and r.json()["detail"] == NOT_READY, path
    assert env_calls(fake_docker) == []


def test_app_routes_without_the_key_are_refused(app_services, ready_class):
    app = create_app(lambda: app_services, allowed_hosts=TEST_HOSTS)
    with TestClient(app, base_url=f"http://{KEY_HOST}:8000") as client:
        assert client.get(f"/api/classes/{ready_class.id}/app").status_code == 401
        assert client.post(f"/api/classes/{ready_class.id}/app/start").status_code == 401


def test_app_start_handles_braces_in_docker_error_and_locale(client, ready_class, fake_docker, monkeypatch):
    import app.classroom_api as classroom_api

    fake_docker.running.add((compose_of(ready_class), "app"))
    fake_docker.up_error = DockerError("boom {foo} and }")
    monkeypatch.setattr(
        classroom_api,
        "t",
        lambda key, **params: "Fail {other}: " + str(params.get("reason", ""))
        if key == "classroom.app_start_failed"
        else key,
    )
    r = client.post(f"/api/classes/{ready_class.id}/app/start")
    assert r.status_code == 502
    assert r.json()["detail"] == "Fail {other}: boom {foo} and }"
