import json
import shutil
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.prepare_api as api
from app.classes import docker as docker_module
from app.classes.docker import DOCKER_DOWN
from app.classes.courses import COURSE_BUSY
from app.classes.environment import ENV_GONE
from app.classes.preparation import INTERRUPTED, PREPARE_BUSY, PREPARE_KEY, STARTING, STARTUP_KEY, STEP_SETUP
from app.origin import ORIGIN_REFUSED
from app.prepare_api import NOT_READY, NOT_WAITING, WAITING_FOR_DECISION
from tests.helpers import FakeDocker, make_app
from tests.test_classes_api import set_class_status
from tests.test_preparation import Preparer, checks, ok, setup

EVIL = {"Origin": "https://evil.test"}
NEEDS = 'Missing one.\nNEEDS_PACKAGE: {"name": "multer", "why": "file uploads", "docs": null}'


def wait_for(condition, timeout_s=5.0):
    deadline = time.monotonic() + timeout_s
    while not condition():
        assert time.monotonic() < deadline, "no llegó a pasar"
        time.sleep(0.05)


def idle(services):
    """Waits for the startup sweep and any preparation to release their locks."""
    wait_for(lambda: STARTUP_KEY not in services.busy and PREPARE_KEY not in services.busy)


def status_of(client, class_id):
    return client.get(f"/api/classes/{class_id}").json()["status"]


def prepared(client, services, class_id):
    idle(services)
    assert client.post(f"/api/classes/{class_id}/prepare").status_code == 202
    wait_for(lambda: status_of(client, class_id) in ("ready", "needs_approval", "failed_prep"))
    idle(services)


def test_prepare_starts_in_the_background_and_reports_progress(tmp_path, monkeypatch):
    checks(monkeypatch, ok(5))
    services, course, cls = setup(tmp_path, docker=FakeDocker())
    with TestClient(make_app(lambda: services)) as client:
        idle(services)
        response = client.post(f"/api/classes/{cls.id}/prepare")
        assert response.status_code == 202
        body = response.json()
        assert body["status"] == "preparing" and body["prep_step"] == STEP_SETUP and body["course_id"] == course.id
        wait_for(lambda: status_of(client, cls.id) == "ready")
        done = client.get(f"/api/classes/{cls.id}").json()
        assert done["test_count"] == 5 and done["folder"] and done["status_label"] == "ready"
        assert done["commands"]
        assert {"role", "tool", "detail", "exit_code", "seconds", "timed_out", "refused", "at"} \
            == set(done["commands"][0])


def test_prepare_without_docker_is_503(tmp_path):
    services, _, cls = setup(tmp_path, docker=FakeDocker(problem=DOCKER_DOWN))
    with TestClient(make_app(lambda: services)) as client:
        response = client.post(f"/api/classes/{cls.id}/prepare")
        assert response.status_code == 503 and response.json()["detail"] == DOCKER_DOWN
        assert status_of(client, cls.id) == "pending"


def test_prepare_twice_is_409(tmp_path):
    services, _, cls = setup(tmp_path, docker=FakeDocker())
    with TestClient(make_app(lambda: services)) as client:
        idle(services)
        services.busy.add(PREPARE_KEY)  # as if another class were being prepared
        response = client.post(f"/api/classes/{cls.id}/prepare")
        assert response.status_code == 409 and response.json()["detail"] == PREPARE_BUSY
        assert status_of(client, cls.id) == "pending"


def test_prepare_while_the_course_is_busy_is_409(tmp_path):
    services, course, cls = setup(tmp_path, docker=FakeDocker())
    with TestClient(make_app(lambda: services)) as client:
        idle(services)
        services.busy.add(f"course:{course.id}")
        response = client.post(f"/api/classes/{cls.id}/prepare")
        assert response.status_code == 409 and response.json()["detail"] == COURSE_BUSY
        assert status_of(client, cls.id) == "pending"


def test_prepare_while_the_startup_sweep_runs_is_409(tmp_path):
    services, _, cls = setup(tmp_path, docker=FakeDocker())
    with TestClient(make_app(lambda: services)) as client:
        idle(services)
        services.busy.add(STARTUP_KEY)
        response = client.post(f"/api/classes/{cls.id}/prepare")
        assert response.status_code == 409 and response.json()["detail"] == STARTING


def test_prepare_a_ready_class_is_400(tmp_path, monkeypatch):
    checks(monkeypatch, ok())
    services, _, cls = setup(tmp_path, docker=FakeDocker())
    with TestClient(make_app(lambda: services)) as client:
        prepared(client, services, cls.id)
        assert status_of(client, cls.id) == "ready"
        assert client.post(f"/api/classes/{cls.id}/prepare").status_code == 400


def test_a_missing_class_is_404(tmp_path):
    services, _, _ = setup(tmp_path, docker=FakeDocker())
    with TestClient(make_app(lambda: services)) as client:
        assert client.get("/api/classes/999").status_code == 404
        for path in ("prepare", "package", "vscode", "terminal"):
            assert client.post(f"/api/classes/999/{path}", json={"approve": True}).status_code == 404


@pytest.mark.parametrize("path", ["prepare", "package", "vscode", "terminal"])
def test_posts_check_the_origin(tmp_path, path):
    services, _, cls = setup(tmp_path, docker=FakeDocker())
    with TestClient(make_app(lambda: services)) as client:
        response = client.post(f"/api/classes/{cls.id}/{path}", json={"approve": True}, headers=EVIL)
        assert response.status_code == 403 and response.json()["detail"] == ORIGIN_REFUSED


def test_approving_a_package_records_it_and_prepares_again(tmp_path, monkeypatch):
    checks(monkeypatch, ok())
    services, _, cls = setup(tmp_path, Preparer(NEEDS), docker=FakeDocker())
    with TestClient(make_app(lambda: services)) as client:
        prepared(client, services, cls.id)
        waiting = client.get(f"/api/classes/{cls.id}").json()
        assert waiting["status"] == "needs_approval"
        assert waiting["pending_package"] == {"name": "multer", "url": "https://www.npmjs.com/package/multer",
                                              "why": "file uploads", "docs": None}
        refused = client.post(f"/api/classes/{cls.id}/prepare")
        assert refused.status_code == 400 and refused.json()["detail"] == WAITING_FOR_DECISION
        response = client.post(f"/api/classes/{cls.id}/package", json={"approve": True})
        assert response.status_code == 202 and response.json()["status"] == "preparing"
        assert [a.name for a in services.store.approved_packages("nestjs")] == ["multer"]
        wait_for(lambda: status_of(client, cls.id) == "ready")


def test_denying_a_package_prepares_again_without_it(tmp_path, monkeypatch):
    checks(monkeypatch, ok())
    preparer = Preparer(NEEDS)
    services, _, cls = setup(tmp_path, preparer, docker=FakeDocker())
    with TestClient(make_app(lambda: services)) as client:
        prepared(client, services, cls.id)
        response = client.post(f"/api/classes/{cls.id}/package", json={"approve": False})
        assert response.status_code == 202
        assert services.store.get_class(cls.id).denied_packages == ("multer",)
        assert services.store.approved_packages("nestjs") == ()
        wait_for(lambda: status_of(client, cls.id) == "ready")
        agents = preparer.brain.agents
        assert len(agents) == 2
        assert "Do not use" not in agents[0].sent[0]
        assert "Do not use these packages (the student said no): multer" in agents[1].sent[0]


def test_a_class_not_waiting_for_a_package_is_400(tmp_path):
    services, _, cls = setup(tmp_path, docker=FakeDocker())
    with TestClient(make_app(lambda: services)) as client:
        response = client.post(f"/api/classes/{cls.id}/package", json={"approve": True})
        assert response.status_code == 400 and response.json()["detail"] == NOT_WAITING


@pytest.mark.parametrize("key", [PREPARE_KEY, "course", STARTUP_KEY])
def test_a_package_decision_while_busy_is_409_and_not_recorded(tmp_path, monkeypatch, key):
    checks(monkeypatch, ok())
    services, course, cls = setup(tmp_path, Preparer(NEEDS), docker=FakeDocker())
    with TestClient(make_app(lambda: services)) as client:
        prepared(client, services, cls.id)
        services.busy.add(f"course:{course.id}" if key == "course" else key)
        expected = {PREPARE_KEY: PREPARE_BUSY, "course": COURSE_BUSY, STARTUP_KEY: STARTING}[key]
        for approve in (True, False):
            response = client.post(f"/api/classes/{cls.id}/package", json={"approve": approve})
            assert response.status_code == 409 and response.json()["detail"] == expected
        assert services.store.approved_packages("nestjs") == ()
        after = services.store.get_class(cls.id)
        assert after.denied_packages == () and after.status == "needs_approval"


def test_a_package_decision_without_docker_is_503_and_not_recorded(tmp_path, monkeypatch):
    checks(monkeypatch, ok())
    docker = FakeDocker()
    services, _, cls = setup(tmp_path, Preparer(NEEDS), docker=docker)
    with TestClient(make_app(lambda: services)) as client:
        prepared(client, services, cls.id)
        docker.problem = DOCKER_DOWN
        services.docker_status = None
        response = client.post(f"/api/classes/{cls.id}/package", json={"approve": False})
        assert response.status_code == 503
        assert services.store.get_class(cls.id).denied_packages == ()
        assert services.store.approved_packages("nestjs") == ()


def test_vscode_and_terminal_only_for_prepared_classes(tmp_path, monkeypatch):
    opened = []
    monkeypatch.setattr(api, "open_vscode", lambda folder, cwd: opened.append(("code", folder, cwd)))
    monkeypatch.setattr(api, "open_terminal", lambda launcher: opened.append(("terminal", launcher)))
    checks(monkeypatch, ok())
    services, _, cls = setup(tmp_path, docker=FakeDocker())
    with TestClient(make_app(lambda: services)) as client:
        for path in ("vscode", "terminal"):
            response = client.post(f"/api/classes/{cls.id}/{path}")
            assert response.status_code == 400 and response.json()["detail"] == NOT_READY
        prepared(client, services, cls.id)
        ready = services.store.get_class(cls.id)
        assert ready.status == "ready"
        assert (Path(ready.prep_dir) / "terminal.cmd").is_file()
        assert client.post(f"/api/classes/{cls.id}/vscode").status_code == 204
        assert client.post(f"/api/classes/{cls.id}/terminal").status_code == 204
        assert opened == [("code", Path(ready.folder), services.settings.data_dir),
                          ("terminal", Path(ready.prep_dir) / "terminal.cmd")]
        services.docker.problem = DOCKER_DOWN
        services.docker_status = None
        assert client.post(f"/api/classes/{cls.id}/terminal").status_code == 503
        assert client.post(f"/api/classes/{cls.id}/vscode").status_code == 204
        shutil.rmtree(ready.folder)
        gone = client.post(f"/api/classes/{cls.id}/vscode")
        assert gone.status_code == 410 and ready.folder in gone.json()["detail"]


def test_a_launcher_that_fails_is_400(tmp_path, monkeypatch):
    def boom(folder, cwd):
        raise ValueError("No encuentro VS Code.")

    monkeypatch.setattr(api, "open_vscode", boom)
    checks(monkeypatch, ok())
    services, _, cls = setup(tmp_path, docker=FakeDocker())
    with TestClient(make_app(lambda: services)) as client:
        prepared(client, services, cls.id)
        response = client.post(f"/api/classes/{cls.id}/vscode")
        assert response.status_code == 400 and response.json()["detail"] == "No encuentro VS Code."


def test_health_and_technologies_report_docker(tmp_path):
    services, _, _ = setup(tmp_path, docker=FakeDocker())
    with TestClient(make_app(lambda: services)) as client:
        assert client.get("/api/technologies").json()["docker"] is None
        health = client.get("/api/health").json()
        assert health["docker"] is None and DOCKER_DOWN not in health["warnings"]
        services.docker.problem = DOCKER_DOWN
        services.docker_status = None
        assert client.get("/api/technologies").json()["docker"] == DOCKER_DOWN
        health = client.get("/api/health").json()
        assert health["docker"] == DOCKER_DOWN and DOCKER_DOWN in health["warnings"]
        assert DOCKER_DOWN not in services.warnings


def test_the_docker_status_is_cached_for_a_while(tmp_path, monkeypatch):
    docker = FakeDocker()
    services, _, _ = setup(tmp_path, docker=docker)

    def asked():
        return len([c for c in docker.calls if c == ("status",)])

    with TestClient(make_app(lambda: services)) as client:
        idle(services)  # the startup sweep also queries Docker
        services.docker_status = None
        before = asked()
        client.get("/api/health")
        client.get("/api/health")
        assert asked() == before + 1
        monkeypatch.setattr(docker_module, "DOCKER_STATUS_TTL_S", 0.0)
        client.get("/api/health")
        assert asked() == before + 2


def test_course_json_carries_the_preparation_fields(tmp_path):
    services, course, cls = setup(tmp_path, docker=FakeDocker())
    services.store.begin_preparation(cls.id, f"{cls.id}-0123abcd", "d", STEP_SETUP)  # startup marks it interrupted
    with TestClient(make_app(lambda: services)) as client:
        tech = client.get("/api/technologies").json()["technologies"][0]
        first = tech["course"]["classes"][0]
        assert first["status"] == "failed_prep" and first["status_label"] == "preparation failed"
        assert first["prep_step"] == STEP_SETUP and first["prep_error"] == INTERRUPTED
        assert first["pending_package"] is None
        assert first["folder"] == "" and first["test_count"] == 0
        assert tech["course"]["classes"][1]["status_label"] == "pending"


def test_removing_a_failed_class_works_and_a_ready_one_does_not(tmp_path):
    services, course, cls = setup(tmp_path, docker=FakeDocker())
    other = course.classes[1]
    with TestClient(make_app(lambda: services)) as client:
        set_class_status(services, cls.id, "failed_prep")
        assert client.delete(f"/api/courses/{course.id}/classes/{cls.id}").status_code == 204
        set_class_status(services, other.id, "ready")
        blocked = client.delete(f"/api/courses/{course.id}/classes/{other.id}")
        assert blocked.status_code == 400 and "being prepared" in blocked.json()["detail"]


def test_the_terminal_rewrites_the_environment_before_opening_it(tmp_path, monkeypatch):
    """A class prepared earlier: its compose published the port on `app` and had no `dev`. Opening the terminal rewrites
    it first (along with the launcher, which no longer explains the port), even if the launcher had disappeared."""
    seen = []

    def opening(launcher):
        compose = json.loads((launcher.parent / "compose.yaml").read_text(encoding="utf-8"))
        seen.append((launcher, set(compose["services"]), launcher.read_bytes().decode("ascii")))

    monkeypatch.setattr(api, "open_terminal", opening)
    checks(monkeypatch, ok())
    services, _, cls = setup(tmp_path, docker=FakeDocker())
    with TestClient(make_app(lambda: services)) as client:
        prepared(client, services, cls.id)
        ready = services.store.get_class(cls.id)
        compose, launcher = Path(ready.prep_dir) / "compose.yaml", Path(ready.prep_dir) / "terminal.cmd"
        old = json.loads(compose.read_text(encoding="utf-8"))
        del old["services"]["dev"]
        old["services"]["app"]["ports"] = ["127.0.0.1:3100:3100"]
        compose.write_text(json.dumps(old), encoding="utf-8")
        launcher.unlink()
        assert client.post(f"/api/classes/{cls.id}/terminal").status_code == 204
        assert len(seen) == 1 and seen[0][0] == launcher and seen[0][1] == {"app", "dev", "redis"}
        assert "Start your app button" in seen[0][2]
        assert "ports" not in json.loads(compose.read_text(encoding="utf-8"))["services"]["app"]


def test_the_environment_missing_or_the_terminal_failing_is_a_spanish_error(tmp_path, monkeypatch):
    def broken(*args, **kwargs):
        raise OSError("boom")

    monkeypatch.setattr(api, "open_terminal", broken)  # nothing real is ever opened
    monkeypatch.setattr(api, "open_vscode", broken)
    checks(monkeypatch, ok())
    services, _, cls = setup(tmp_path, docker=FakeDocker())
    with TestClient(make_app(lambda: services)) as client:
        prepared(client, services, cls.id)
        ready = services.store.get_class(cls.id)
        box = Path(ready.prep_dir) / "box.json"
        box.rename(box.with_name("moved.json"))
        gone = client.post(f"/api/classes/{cls.id}/terminal")
        assert gone.status_code == 410 and gone.json()["detail"] == ENV_GONE.format(path=box)
        assert str(box) in gone.json()["detail"]
        box.with_name("moved.json").rename(box)
        for path in ("terminal", "vscode"):
            response = client.post(f"/api/classes/{cls.id}/{path}")
            assert response.status_code == 400 and "boom" in response.json()["detail"]


def test_a_class_without_an_absolute_prep_dir_is_410_for_the_terminal(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "open_terminal", lambda launcher: None)
    checks(monkeypatch, ok())
    services, _, cls = setup(tmp_path, docker=FakeDocker())
    with TestClient(make_app(lambda: services)) as client:
        prepared(client, services, cls.id)
        for value in ("", "relative"):
            with closing(sqlite3.connect(services.store._db_path)) as conn, conn:
                conn.execute("UPDATE course_classes SET prep_dir = ? WHERE id = ?", (value, cls.id))
            assert client.post(f"/api/classes/{cls.id}/terminal").status_code == 410


def test_a_package_decision_for_a_class_deleted_meanwhile_is_404_and_not_recorded(tmp_path, monkeypatch):
    checks(monkeypatch, ok())
    services, course, cls = setup(tmp_path, Preparer(NEEDS), docker=FakeDocker())
    with TestClient(make_app(lambda: services)) as client:
        prepared(client, services, cls.id)

        async def deleting(services_, *, fresh_if_problem=False):
            services_.store.remove_class(course.id, cls.id)
            return None

        monkeypatch.setattr(api, "docker_problem", deleting)
        response = client.post(f"/api/classes/{cls.id}/package", json={"approve": True})
        assert response.status_code == 404
        assert services.store.approved_packages("nestjs") == ()


def test_actions_check_docker_fresh_when_the_cached_answer_is_a_problem(tmp_path, monkeypatch):
    checks(monkeypatch, ok())
    docker = FakeDocker(problem=DOCKER_DOWN)
    services, _, cls = setup(tmp_path, docker=docker)
    with TestClient(make_app(lambda: services)) as client:
        idle(services)
        assert client.post(f"/api/classes/{cls.id}/prepare").status_code == 503  # problem stays cached
        docker.problem = None  # user opened Docker Desktop
        assert client.post(f"/api/classes/{cls.id}/prepare").status_code == 202
        wait_for(lambda: status_of(client, cls.id) == "ready")


@pytest.mark.parametrize("value", ["no", "yes", 1, 0, None])
def test_the_package_decision_must_be_a_real_boolean(tmp_path, monkeypatch, value):
    checks(monkeypatch, ok())
    services, _, cls = setup(tmp_path, Preparer(NEEDS), docker=FakeDocker())
    with TestClient(make_app(lambda: services)) as client:
        prepared(client, services, cls.id)
        response = client.post(f"/api/classes/{cls.id}/package", json={"approve": value})
        assert response.status_code == 422
        assert services.store.get_class(cls.id).denied_packages == ()


def test_terminal_ensures_recipe_service_image_before_rewriting_compose(tmp_path, monkeypatch):
    from dataclasses import replace as dc_replace
    from app.classes.box import ClassBox
    from app.store.courses import NewClass
    from tests.helpers import make_content, make_services

    monkeypatch.setattr(api, "open_terminal", lambda launcher: None)
    docker = FakeDocker()
    services = make_services(tmp_path)
    services.docker = docker
    aws_course = services.store.create_course("aws", "", True)
    aws_course = services.store.replace_route(
        aws_course.id, [NewClass("Upload file to S3", "Why", "new", ("https://docs.aws.amazon.com/",), ("aws",))]
    )
    aws_cls = aws_course.classes[0]
    root = tmp_path / "clases" / "aws" / "01-upload"
    (root / "project").mkdir(parents=True)
    prep_dir = services.settings.classes_data_dir / f"{aws_cls.id}-aabbccdd"
    prep_dir.mkdir(parents=True)
    ClassBox(
        folder=root / "project",
        image="coach-class-aws:abc",
        network=f"container:coach-class-{aws_cls.id}-aabbccdd-aws",
        deps_volume=f"coach-class-{aws_cls.id}-aabbccdd-deps",
        label=f"coach.prep={aws_cls.id}-aabbccdd",
        approved=(),
        lock_mark=prep_dir / "lock.sha256",
        commands_log=prep_dir / "commands.jsonl",
        docker_exe=FakeDocker.exe,
    ).write(prep_dir / "box.json")
    services.store.begin_preparation(aws_cls.id, f"{aws_cls.id}-aabbccdd", str(prep_dir), STEP_SETUP)
    content = dc_replace(make_content(), services=("aws",))
    services.store.finish_preparation(
        aws_cls.id,
        f"{aws_cls.id}-aabbccdd",
        folder=str(root),
        deps_volume=f"coach-class-{aws_cls.id}-aabbccdd-deps",
        test_count=2,
        content_json=content.to_json(),
    )

    with TestClient(make_app(lambda: services)) as client:
        idle(services)
        docker.calls.clear()
        response = client.post(f"/api/classes/{aws_cls.id}/terminal")
        assert response.status_code == 204
        assert any(call[0] == "ensure_service_image" and call[1].id == "aws" for call in docker.calls)
        compose = json.loads((prep_dir / "compose.yaml").read_text(encoding="utf-8"))
        assert compose["services"]["app"]["network_mode"] == "service:aws"
        assert compose["services"]["aws"]["image"] == "coach-class-svc-aws-emulator:fake"

        # 503 when building recipe image fails with DockerError, 400 with ValueError
        from app.classes.docker import DockerError

        def fail_docker(service):
            raise DockerError("boom docker")

        def fail_arch(service):
            raise ValueError("bad arch")

        monkeypatch.setattr(docker, "ensure_service_image", fail_docker)
        assert client.post(f"/api/classes/{aws_cls.id}/terminal").status_code == 503
        monkeypatch.setattr(docker, "ensure_service_image", fail_arch)
        assert client.post(f"/api/classes/{aws_cls.id}/terminal").status_code == 400

        # 410 before building recipe images if box.json is missing
        docker.calls.clear()
        called_build = []
        monkeypatch.setattr(docker, "ensure_service_image", lambda s: called_build.append(s.id) or "img")
        (prep_dir / "box.json").unlink()
        assert client.post(f"/api/classes/{aws_cls.id}/terminal").status_code == 410
        assert called_build == []


def test_prepare_exposes_live_activity_on_class_detail(tmp_path, monkeypatch):
    checks(monkeypatch, ok())
    services, _, cls = setup(tmp_path, docker=FakeDocker())
    with TestClient(make_app(lambda: services)) as client:
        assert client.get(f"/api/classes/{cls.id}").json()["activity"] is None
        prepared(client, services, cls.id)
        done = client.get(f"/api/classes/{cls.id}").json()
        assert done["activity"] is not None
        assert done["activity"]["active"] is False and done["activity"]["kind"] == "prepare"
        assert any("[step]" in line for line in done["activity"]["lines"])
        assert {"role", "tool", "detail", "exit_code", "seconds", "timed_out", "refused", "at"} == set(done["commands"][0])


