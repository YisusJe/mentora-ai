import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from app.classes.courses import MAX_CLASSES_PER_COURSE
from app.coach import technologies
from app.origin import ORIGIN_REFUSED
from app.store.courses import NewClass
from tests.helpers import ScriptedResponder, make_app, make_services, route_reply

START = {"technology": "nestjs", "knowledge": "Llegué hasta las relaciones con TypeORM.", "knows_nothing": False}
EVIL = {"Origin": "https://evil.test"}


class CountingResponder(ScriptedResponder):
    """Counts Claude calls and, if `before` is provided, runs it before answering (e.g. deleting the course)."""

    def __init__(self, before=None, **kwargs) -> None:
        super().__init__(**kwargs)
        self.calls = 0
        self.before = before

    def __call__(self, system_prompt: str, text: str) -> str:
        self.calls += 1
        if self.before:
            self.before()
        return super().__call__(system_prompt, text)


def make_client(tmp_path, responder=None):
    tmp_path.mkdir(parents=True, exist_ok=True)
    services = make_services(tmp_path, responder or ScriptedResponder())
    return TestClient(make_app(lambda: services)), services


def routed_course(client) -> dict:
    course = client.post("/api/courses", json=START).json()
    client.post(f"/api/courses/{course['id']}/questions")
    response = client.post(f"/api/courses/{course['id']}/route", json={"answers": ["a"]})
    assert response.status_code == 200, response.text
    return response.json()


def set_class_status(services, class_id: int, status: str) -> None:
    with closing(sqlite3.connect(services.store._db_path)) as conn, conn:
        conn.execute("UPDATE course_classes SET status = ? WHERE id = ?", (status, class_id))


def test_full_flow_from_start_to_route(tmp_path):
    client, services = make_client(tmp_path)
    with client:
        tech = client.get("/api/technologies").json()["technologies"][0]
        assert tech["id"] == "nestjs" and tech["course"] is None and tech["services"] == ["postgres", "redis"]
        course = client.post("/api/courses", json=START).json()
        assert course["status"] == "start" and course["technology_name"] == "NestJS"
        asked = client.post(f"/api/courses/{course['id']}/questions").json()
        assert asked["status"] == "questions" and 4 <= len(asked["questions"]) <= 6
        routed = client.post(f"/api/courses/{course['id']}/route", json={"answers": ["With a pipe.", ""]}).json()
        assert routed["status"] == "route" and routed["total"] == 8 and routed["passed"] == 0
        assert routed["questions"][0]["answer"] == "With a pipe." and routed["classes"][0]["kind_label"] in ("new", "review")
        assert client.get("/api/technologies").json()["technologies"][0]["course"]["total"] == 8


def test_knowing_nothing_skips_the_questions(tmp_path):
    client, _ = make_client(tmp_path)
    with client:
        course = client.post("/api/courses", json={"technology": "nestjs", "knowledge": "", "knows_nothing": True}).json()
        assert client.post(f"/api/courses/{course['id']}/questions").status_code == 400
        routed = client.post(f"/api/courses/{course['id']}/route", json={"answers": []})
        assert routed.status_code == 200 and routed.json()["total"] == 8 and routed.json()["knows_nothing"] is True


def test_route_before_the_questions_is_a_400(tmp_path):
    responder = CountingResponder()
    client, _ = make_client(tmp_path, responder)
    with client:
        course = client.post("/api/courses", json=START).json()
        response = client.post(f"/api/courses/{course['id']}/route", json={"answers": []})
        assert response.status_code == 400 and response.json()["detail"] == "Answer the instructor's questions first."
        assert responder.calls == 0


def test_answers_are_kept_when_claude_fails(tmp_path):
    client, services = make_client(tmp_path, ScriptedResponder(route_error=True))
    with client:
        course = client.post("/api/courses", json=START).json()
        client.post(f"/api/courses/{course['id']}/questions")
        response = client.post(f"/api/courses/{course['id']}/route", json={"answers": ["With a pipe."]})
        assert response.status_code == 502 and response.json()["detail"].startswith("Could not propose the route")
        saved = services.store.get_course(course["id"])
        assert saved.questions[0].answer == "With a pipe." and saved.classes == ()
        assert f"course:{course['id']}" not in services.busy


def test_a_failed_second_route_keeps_the_course_in_route(tmp_path):
    client, services = make_client(tmp_path, ScriptedResponder(route_replies=[route_reply(8)]))
    with client:
        routed = routed_course(client)
        base = f"/api/courses/{routed['id']}"
        services.brain._responder.route_error = True  # the second route fails
        response = client.post(f"{base}/route", json={"answers": ["new answer"]})
        assert response.status_code == 502
        course = services.store.get_course(routed["id"])
        assert course.status == "route" and len(course.classes) == 8 and course.questions[0].answer == "new answer"
        services.brain._responder.route_error = False
        added = client.post(f"{base}/classes", json={"request": "Upload large files"})
        assert added.status_code == 200 and added.json()["course"]["total"] == 9


def test_second_request_while_claude_works_is_a_409(tmp_path):
    responder = CountingResponder()
    client, services = make_client(tmp_path, responder)
    with client:
        course = client.post("/api/courses", json=START).json()
        base = f"/api/courses/{course['id']}"
        client.post(f"{base}/questions")
        busy_key = f"course:{course['id']}"
        services.busy.add(busy_key)
        calls = responder.calls
        responses = [client.post(f"{base}/questions"), client.post(f"{base}/route", json={"answers": ["a"]})]
        assert services.store.get_course(course["id"]).questions[0].answer == ""  # the 409 route did not save "a"
        services.busy.discard(busy_key)
        client.post(f"{base}/route", json={"answers": []})
        services.busy.add(busy_key)
        calls_routed = responder.calls
        responses.append(client.post(f"{base}/classes", json={"request": "Upload files"}))
        for response in responses:
            assert response.status_code == 409 and response.json()["detail"] == "The AI engine is already working on this course."
        assert responder.calls == calls_routed and calls_routed > calls


def class_rows(services) -> int:
    with closing(sqlite3.connect(services.store._db_path)) as conn:
        return conn.execute("SELECT COUNT(*) FROM course_classes").fetchone()[0]


def test_course_deleted_while_claude_writes_is_a_404_and_saves_nothing(tmp_path):
    state = {}
    responder = CountingResponder(before=lambda: state["services"].store.remove_course(state["id"]))
    client, services = make_client(tmp_path, responder)
    state["services"] = services
    with client:
        course = client.post("/api/courses", json=START).json()
        state["id"] = course["id"]
        response = client.post(f"/api/courses/{course['id']}/questions")
        assert response.status_code == 404 and response.json()["detail"] == "That course does not exist."
        assert services.store.list_courses() == []


@pytest.mark.parametrize("step", ["route", "class", "missing"])
def test_course_deleted_while_claude_writes_the_route_or_a_class_is_a_404_and_saves_nothing(tmp_path, step):
    missing = ['{"missing": "No hay página oficial."}'] if step == "missing" else None
    responder = CountingResponder(single_class_replies=missing)
    client, services = make_client(tmp_path, responder)
    with client:
        if step == "route":
            course = client.post("/api/courses", json=START).json()
            client.post(f"/api/courses/{course['id']}/questions")
            request = (f"/api/courses/{course['id']}/route", {"answers": ["With a pipe."]})
        else:
            course = routed_course(client)
            request = (f"/api/courses/{course['id']}/classes", {"request": "Upload large files"})
        calls = responder.calls
        responder.before = lambda: services.store.remove_course(course["id"])
        response = client.post(request[0], json=request[1])
        assert response.status_code == 404 and response.json()["detail"] == "That course does not exist."
        assert responder.calls == calls + 1  # Claude did write: the course vanished in the meantime
        assert services.store.list_courses() == [] and class_rows(services) == 0


def test_requested_class_is_added_or_explains_what_is_missing(tmp_path):
    client, _ = make_client(tmp_path / "a")
    with client:
        routed = routed_course(client)
        url = f"/api/courses/{routed['id']}/classes"
        added = client.post(url, json={"request": "Upload large files"})
        assert added.status_code == 200 and added.json()["missing"] is None
        classes = added.json()["course"]["classes"]
        assert len(classes) == 9 and classes[-1]["origin"] == "requested" and classes[-1]["title"] == "Upload large files"
        assert client.post(url, json={"request": ""}).status_code == 422
        assert client.post(url, json={"request": "x" * 501}).status_code == 422

    client, services = make_client(tmp_path / "b", ScriptedResponder(single_class_replies=['{"missing": "No hay página oficial."}']))
    with client:
        routed = routed_course(client)
        missing = client.post(f"/api/courses/{routed['id']}/classes", json={"request": "Teach me Rust"}).json()
        assert missing["missing"] == "No hay página oficial." and missing["course"]["total"] == 8

    client, _ = make_client(tmp_path / "c")
    with client:
        course = client.post("/api/courses", json=START).json()
        assert client.post(f"/api/courses/{course['id']}/classes", json={"request": "Upload"}).status_code == 400


def test_request_class_on_a_full_course_is_400(tmp_path):
    responder = CountingResponder()
    client, services = make_client(tmp_path, responder)
    with client:
        routed = routed_course(client)
        for i in range(MAX_CLASSES_PER_COURSE - routed["total"]):
            services.store.add_class(routed["id"], NewClass(f"Extra {i}", "x", "new", ("https://docs.nestjs.com/x",), ()),
                                     MAX_CLASSES_PER_COURSE)
        calls = responder.calls
        response = client.post(f"/api/courses/{routed['id']}/classes", json={"request": "Upload"})
        assert response.status_code == 400 and "at most" in response.json()["detail"]
        assert responder.calls == calls  # without calling Claude


def test_request_class_filled_up_while_claude_writes_is_400_from_the_store(tmp_path):
    state = {}

    def fill_up():
        if "services" in state and not state.get("done"):
            state["done"] = True
            store = state["services"].store
            for i in range(MAX_CLASSES_PER_COURSE - state["total"]):
                store.add_class(state["id"], NewClass(f"Extra {i}", "x", "new", ("https://docs.nestjs.com/x",), ()),
                                MAX_CLASSES_PER_COURSE)

    client, services = make_client(tmp_path, CountingResponder(before=fill_up))
    with client:
        routed = routed_course(client)
        state.update(services=services, id=routed["id"], total=routed["total"])
        response = client.post(f"/api/courses/{routed['id']}/classes", json={"request": "Upload"})
        assert response.status_code == 400 and "at most" in response.json()["detail"]
        assert len(services.store.get_course(routed["id"]).classes) == MAX_CLASSES_PER_COURSE


def test_remove_and_reorder(tmp_path):
    client, services = make_client(tmp_path)
    with client:
        routed = routed_course(client)
        base = f"/api/courses/{routed['id']}"
        ids = [c["id"] for c in routed["classes"]]
        reordered = client.put(f"{base}/order", json={"class_ids": ids[::-1]}).json()
        assert [c["id"] for c in reordered["classes"]] == ids[::-1]
        assert [c["position"] for c in reordered["classes"]] == list(range(1, 9))
        assert client.put(f"{base}/order", json={"class_ids": ids[1:]}).status_code == 400
        assert client.delete(f"{base}/classes/{ids[0]}").status_code == 204
        after = services.store.get_course(routed["id"])
        assert len(after.classes) == 7 and [c.position for c in after.classes] == list(range(1, 8))
        assert client.delete(f"{base}/classes/{ids[0]}").status_code == 404
        set_class_status(services, ids[1], "ready")
        blocked = client.delete(f"{base}/classes/{ids[1]}")
        assert blocked.status_code == 400 and blocked.json()["detail"] == "That class is already prepared or being prepared: it cannot be removed."
        refused = client.delete(base)
        assert refused.status_code == 400 and refused.json()["detail"] == "This course has prepared or preparing classes: it cannot be deleted."
        set_class_status(services, ids[1], "pending")
        assert client.delete(base).status_code == 204
        assert client.get("/api/technologies").json()["technologies"][0]["course"] is None
        assert client.delete(base).status_code == 404


def test_a_new_route_replaces_the_pending_classes(tmp_path):
    client, services = make_client(tmp_path, ScriptedResponder(route_replies=[route_reply(8), route_reply(9)]))
    with client:
        routed = routed_course(client)
        keep = routed["classes"][0]["id"]
        set_class_status(services, keep, "passed")
        again = client.post(f"/api/courses/{routed['id']}/route", json={"answers": []})
        assert again.status_code == 400  # with a class that is no longer pending, the route is not redone
        set_class_status(services, keep, "pending")
        again = client.post(f"/api/courses/{routed['id']}/route", json={"answers": ["b"]}).json()
        assert again["total"] == 9 and keep not in [c["id"] for c in again["classes"]]
        assert again["questions"][0]["answer"] == "b"


def test_route_answers_input_errors(tmp_path):
    responder = CountingResponder()
    client, _ = make_client(tmp_path, responder)
    with client:
        course = client.post("/api/courses", json=START).json()
        client.post(f"/api/courses/{course['id']}/questions")
        calls = responder.calls
        url = f"/api/courses/{course['id']}/route"
        assert client.post(url, json={"answers": ["a"] * 7}).status_code == 422
        assert client.post(url, json={"answers": ["x" * 2001]}).status_code == 422
        assert responder.calls == calls


def test_other_origin_is_403_on_every_write(tmp_path):
    responder = CountingResponder()
    client, services = make_client(tmp_path, responder)
    with client:
        routed = routed_course(client)
        calls = responder.calls
        base = f"/api/courses/{routed['id']}"
        class_id = routed["classes"][0]["id"]
        responses = [
            client.post("/api/courses", json={**START, "technology": "other"}, headers=EVIL),
            client.post(f"{base}/questions", headers=EVIL),
            client.post(f"{base}/route", json={"answers": []}, headers=EVIL),
            client.post(f"{base}/classes", json={"request": "Upload"}, headers=EVIL),
            client.delete(f"{base}/classes/{class_id}", headers=EVIL),
            client.put(f"{base}/order", json={"class_ids": []}, headers=EVIL),
            client.delete(base, headers=EVIL),
        ]
        assert [r.status_code for r in responses] == [403] * 7
        assert {r.json()["detail"] for r in responses} == {ORIGIN_REFUSED}
        assert responder.calls == calls and services.store.get_course(routed["id"]).classes[0].id == class_id


def test_broken_yaml_is_a_500_with_the_reason(tmp_path, monkeypatch):
    broken = tmp_path / "broken.yaml"
    broken.write_text("nestjs: [sin cerrar", encoding="utf-8")
    monkeypatch.setattr(technologies, "TECHNOLOGIES_PATH", broken)
    client, _ = make_client(tmp_path / "db")
    with client:
        response = client.get("/api/technologies")
        assert response.status_code == 500 and response.json()["detail"].startswith("technologies.yaml:")
        assert client.post("/api/courses", json=START).status_code == 500


def test_technology_removed_from_the_yaml_is_a_400(tmp_path, monkeypatch):
    client, _ = make_client(tmp_path)
    with client:
        course = client.post("/api/courses", json=START).json()
        other = tmp_path / "other.yaml"
        text = technologies.TECHNOLOGIES_PATH.read_text(encoding="utf-8")
        assert "nestjs:" in text
        other.write_text(text.replace("nestjs:", "nestjs2:", 1), encoding="utf-8")
        monkeypatch.setattr(technologies, "TECHNOLOGIES_PATH", other)
        response = client.post(f"/api/courses/{course['id']}/questions")
        assert response.status_code == 400 and response.json()["detail"] == "That technology is no longer in technologies.yaml."


def test_start_input_errors(tmp_path):
    client, _ = make_client(tmp_path)
    with client:
        assert client.post("/api/courses", json={**START, "technology": "cobol"}).status_code == 400
        assert client.post("/api/courses", json={**START, "knowledge": "x" * 20_001}).status_code == 422
        assert client.post("/api/courses", json={**START, "knowledge": "  "}).status_code == 422
        assert client.post("/api/courses", json=START).status_code == 200
        again = client.post("/api/courses", json=START)
        assert again.status_code == 409 and again.json()["detail"] == "You already have a course for that technology."


def test_unknown_course_and_class_are_404(tmp_path):
    client, _ = make_client(tmp_path)
    with client:
        assert client.post("/api/courses/99/questions").json()["detail"] == "That course does not exist."
        routed = routed_course(client)
        missing = client.delete(f"/api/courses/{routed['id']}/classes/9999")
        assert missing.status_code == 404 and missing.json()["detail"] == "That class does not exist."


def test_course_activity_endpoint_tracks_route_generation_and_cleans_up(tmp_path):
    client, services = make_client(tmp_path)
    with client:
        assert client.get("/api/courses/999/activity").status_code == 404

        course = client.post("/api/courses", json=START).json()
        cid = course["id"]
        idle = client.get(f"/api/courses/{cid}/activity")
        assert idle.status_code == 200
        assert idle.json() == {"active": False, "kind": "", "stage": "", "docs_read": 0, "elapsed_s": 0, "lines": []}

        client.post(f"/api/courses/{cid}/questions")
        routed = client.post(f"/api/courses/{cid}/route", json={"answers": ["a"]})
        assert routed.status_code == 200

        done = client.get(f"/api/courses/{cid}/activity").json()
        assert done["active"] is False and done["kind"] == "route" and done["stage"] == "saving"
        assert done["lines"]

        assert client.delete(f"/api/courses/{cid}").status_code == 204
        assert cid not in services.course_activities


def test_course_endpoints_pass_student_profile_background_to_prompts(tmp_path):
    from app.store.db import Profile

    client, services = make_client(tmp_path)
    services.store.save_profile(Profile(target_role="Security engineer", experience="4 years with Rust."))
    with client:
        course = client.post("/api/courses", json=START).json()
        cid = course["id"]
        assert client.post(f"/api/courses/{cid}/questions").status_code == 200
        assert client.post(f"/api/courses/{cid}/route", json={"answers": ["With a pipe."]}).status_code == 200
        assert client.post(f"/api/courses/{cid}/classes", json={"request": "Upload files"}).status_code == 200
    for prompt in (
        services.brain.sessions[0].system_prompt,
        services.brain.agents[0].system_prompt,
        services.brain.agents[1].system_prompt,
    ):
        assert "Security engineer" in prompt and "4 years with Rust." in prompt
        assert "7 años" not in prompt

