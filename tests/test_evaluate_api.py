import json
import shutil
import time

from fastapi.testclient import TestClient

from app.classes.content import ClassContent
from app.classes.docker import DOCKER_DOWN
from app.classes.preparation import STARTUP_KEY
from app.classes.teaching import class_event
from app.coach.technologies import TECHNOLOGIES_PATH, load_technologies
from tests.helpers import ScriptedResponder, make_app
from tests.test_evaluation import _sample_review, _setup_prepared_class, _vitest_eval_on_run

EVIL = {"Origin": "https://evil.test"}


def wait_for(condition, timeout_s=5.0):
    deadline = time.monotonic() + timeout_s
    while not condition():
        assert time.monotonic() < deadline, "timed out waiting"
        time.sleep(0.05)


def test_evaluate_validation_errors_origin_missing_docker_and_410(tmp_path):
    services, _course, cls = _setup_prepared_class(
        tmp_path,
        responder=ScriptedResponder(),
        on_run=_vitest_eval_on_run(2, 2),
    )
    with TestClient(make_app(lambda: services)) as client:
        wait_for(lambda: STARTUP_KEY not in services.busy)
        assert client.post(f"/api/classes/{cls.id}/evaluate", headers=EVIL).status_code == 403
        assert client.post("/api/classes/9999/evaluate").status_code == 404

        services.docker.problem = DOCKER_DOWN
        assert client.post(f"/api/classes/{cls.id}/evaluate").status_code == 503
        services.docker.problem = None

        # Pending class gives 400
        pend_course = services.store.create_course("node", "x", False)
        from app.store.courses import NewClass
        pend_id = services.store.replace_route(pend_course.id, [NewClass("Pending", "w", "new", (), ())]).classes[0].id
        assert client.post(f"/api/classes/{pend_id}/evaluate").status_code == 400

        # Missing prep_dir/starter gives 410
        starter = services.settings.classes_data_dir / "1-prep1" / "starter"
        import shutil
        shutil.rmtree(starter)
        assert client.post(f"/api/classes/{cls.id}/evaluate").status_code == 410


def test_evaluate_flow_updates_class_allows_speech_and_unlocks_solution(tmp_path):
    services, _course, cls = _setup_prepared_class(
        tmp_path,
        responder=lambda _sys, _msg: _sample_review(4),
        on_run=_vitest_eval_on_run(2, 2),
    )
    with TestClient(make_app(lambda: services)) as client:
        wait_for(lambda: STARTUP_KEY not in services.busy)

        # Solution locked before passing
        assert client.get(f"/api/classes/{cls.id}/solution").status_code == 403

        # Add a prep command so we verify prep + eval commands merge cleanly
        from app.store.courses import CommandEntry
        services.store.add_class_commands(
            cls.id, "1-prep1", [CommandEntry("preparer", "run", "npm test", 0, 1.0, False, False, "", "2026-01-01")]
        )

        started = client.post(f"/api/classes/{cls.id}/evaluate")
        assert started.status_code == 202
        assert started.json()["eval_status"] == "running"

        wait_for(lambda: client.get(f"/api/classes/{cls.id}").json()["eval_status"] == "")
        detail = client.get(f"/api/classes/{cls.id}").json()
        assert detail["status"] == "passed" and detail["score"] == 4
        assert len(detail["evaluations"]) == 1
        ev = detail["evaluations"][0]
        assert ev["score"] == 4 and ev["passed"] is True and ev["review"]["score"] == 4
        assert any(c["detail"] == "npm test" for c in detail["commands"])
        assert any(c["role"] == "app" and c["tool"] == "tests" for c in detail["commands"])

        # Speech endpoint
        speech = client.get(f"/api/classes/{cls.id}/evaluations/{ev['id']}/speech")
        assert speech.status_code == 200
        body = speech.json()
        assert body["mime"] == "audio/wav" and body["face"] == "happy"
        assert body["text"] == ev["review"]["spoken_summary"] and body["audio_b64"]
        assert client.get(f"/api/classes/{cls.id}/evaluations/9999/speech").status_code == 404

        services.tts.fail_timed = True
        assert client.get(f"/api/classes/{cls.id}/evaluations/{ev['id']}/speech").status_code == 503
        services.tts.fail_timed = False

        # Solution unlocked now that class passed
        sol = client.get(f"/api/classes/{cls.id}/solution")
        assert sol.status_code == 200
        assert sol.json() == {"files": [{"path": "src/books.service.ts", "content": "// reference solution"}]}

        # Missing solution folder returns 410
        import shutil
        shutil.rmtree(services.settings.classes_data_dir / "1-prep1" / "solution")
        assert client.get(f"/api/classes/{cls.id}/solution").status_code == 410


def test_solution_stays_locked_after_score_3_and_speech_uses_neutral_face(tmp_path):
    services, _course, cls = _setup_prepared_class(
        tmp_path,
        responder=lambda _sys, _msg: _sample_review(3, spoken_summary="Almost there, check line 12."),
        on_run=_vitest_eval_on_run(2, 2),
    )
    with TestClient(make_app(lambda: services)) as client:
        wait_for(lambda: STARTUP_KEY not in services.busy)
        assert client.post(f"/api/classes/{cls.id}/evaluate").status_code == 202
        wait_for(lambda: client.get(f"/api/classes/{cls.id}").json()["eval_status"] == "")

        detail = client.get(f"/api/classes/{cls.id}").json()
        assert detail["status"] == "ready" and detail["score"] == 3
        ev_id = detail["evaluations"][0]["id"]
        speech = client.get(f"/api/classes/{cls.id}/evaluations/{ev_id}/speech").json()
        assert speech["face"] == "neutral" and speech["text"] == "Almost there, check line 12."
        assert client.get(f"/api/classes/{cls.id}/solution").status_code == 403


def test_concurrent_evaluate_returns_409_and_class_event_carries_eval_fields(tmp_path):
    services, _course, cls = _setup_prepared_class(tmp_path, responder=ScriptedResponder())
    tech = load_technologies(TECHNOLOGIES_PATH)["nestjs"]
    ev = class_event(cls, tech, ClassContent.from_json(cls.content_json))
    assert ev["status"] == "ready" and ev["score"] is None and ev["eval_status"] == ""

    with TestClient(make_app(lambda: services)) as client:
        wait_for(lambda: STARTUP_KEY not in services.busy)
        services.busy.add(f"eval:{cls.id}")
        try:
            assert client.post(f"/api/classes/{cls.id}/evaluate").status_code == 409
        finally:
            services.busy.discard(f"eval:{cls.id}")
