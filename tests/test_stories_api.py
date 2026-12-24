import json

import pytest
from fastapi.testclient import TestClient

from app.coach.stories import STORY_CATEGORIES
from app.origin import ORIGIN_REFUSED
from app.projects.reader import GhNotFound
from tests.helpers import (
    VALID_FACTS, VALID_STORY_DRAFT, VALID_STORY_QUESTIONS, FakeGh, ScriptedResponder, make_app, make_services,
)

PROJECT = {"name": "AcmePay", "stack": "TypeScript, Postgres", "built_with": "claude_code", "contribution": "Todo el backend",
           "use_in_stories": True, "private_names": ["Acme", " acme ", ""]}
REPO = "owner/sync-service"
GH_OK = {
    f"repos/{REPO}": json.dumps({"default_branch": "main", "description": "Sync service"}),
    f"repos/{REPO}/git/trees/main?recursive=1": json.dumps({"tree": [{"path": "README.md", "type": "blob"}]}),
    f"repos/{REPO}/contents/README.md?ref=main": "Sync service works offline",
    f"repos/{REPO}/commits?per_page=30": "[]",
    f"repos/{REPO}/pulls?state=all&per_page=20": "[]",
}


def make_client(tmp_path, responder=None, gh=None):
    services = make_services(tmp_path, responder or ScriptedResponder(), gh=gh or FakeGh({}))
    return TestClient(make_app(lambda: services)), services


def create_project(client, **changes) -> dict:
    response = client.post("/api/projects", json={**PROJECT, **changes})
    assert response.status_code == 200, response.text
    return response.json()


def test_projects_crud_round_trip(tmp_path):
    with TestClient(make_app(lambda: make_services(tmp_path))) as client:
        assert client.get("/api/projects").json() == []
        created = create_project(client)
        assert created["name"] == "AcmePay" and created["built_with_label"] == "with Claude Code"
        assert created["private_names"] == ["Acme"] and created["sources"] == [] and created["facts"] == []
        changed = client.put(f"/api/projects/{created['id']}", json={**PROJECT, "name": "Nuevo", "built_with": "by_hand"})
        assert changed.status_code == 200 and changed.json()["name"] == "Nuevo"
        assert changed.json()["built_with_label"] == "by hand"
        assert [p["name"] for p in client.get("/api/projects").json()] == ["Nuevo"]
        assert client.put("/api/projects/999", json=PROJECT).status_code == 404
        assert client.delete(f"/api/projects/{created['id']}").status_code == 204
        assert client.delete(f"/api/projects/{created['id']}").status_code == 404
        assert client.get("/api/projects").json() == []


def test_long_private_names_are_kept_and_case_duplicates_collapsed(tmp_path):
    long_name = "A" * 100
    names = [long_name, long_name.lower(), "  Acme   Corp ", "ACME CORP"]
    with TestClient(make_app(lambda: make_services(tmp_path))) as client:
        created = create_project(client, private_names=names)
        assert created["private_names"] == [long_name, "Acme Corp"]
        changed = client.put(f"/api/projects/{created['id']}", json={**PROJECT, "private_names": names})
        assert changed.json()["private_names"] == [long_name, "Acme Corp"]


@pytest.mark.parametrize("changes", [
    {"name": "   "}, {"built_with": "magic"}, {"private_names": [f"n{i}" for i in range(31)]},
    {"private_names": ["x" * 101]},
])
def test_project_input_errors_are_422(tmp_path, changes):
    with TestClient(make_app(lambda: make_services(tmp_path))) as client:
        assert client.post("/api/projects", json={**PROJECT, **changes}).status_code == 422


def test_add_source_validates_github_folder_and_summary(tmp_path):
    with TestClient(make_app(lambda: make_services(tmp_path))) as client:
        pid = create_project(client)["id"]
        url = f"/api/projects/{pid}/sources"
        ok = client.post(url, json={"kind": "github", "location": "https://github.com/owner/repo.git"})
        assert ok.status_code == 200 and ok.json()["sources"][0]["location"] == "owner/repo"
        bad = client.post(url, json={"kind": "github", "location": "no es un repo"})
        assert bad.status_code == 400 and "owner/repo" in bad.json()["detail"]
        missing = client.post(url, json={"kind": "folder", "location": str(tmp_path / "nada")})
        assert missing.status_code == 400 and "does not exist or is not a folder" in missing.json()["detail"]
        assert client.post(url, json={"kind": "folder", "location": "relativa"}).status_code == 400
        assert client.post(url, json={"kind": "folder", "location": str(tmp_path)}).status_code == 200
        assert client.post(url, json={"kind": "summary", "summary": "  "}).status_code == 400
        assert client.post(url, json={"kind": "summary", "summary": "Una app"}).status_code == 200
        for i in range(4):
            assert client.post(url, json={"kind": "summary", "summary": f"Resumen {i}"}).status_code == 200
        assert len(client.get("/api/projects").json()[0]["sources"]) == 7
        assert client.post(url, json={"kind": "summary", "summary": "Octava"}).status_code == 200
        assert client.post(url, json={"kind": "summary", "summary": "Novena"}).status_code == 400
        assert client.post("/api/projects/999/sources", json={"kind": "summary", "summary": "x"}).status_code == 404
        sid = client.get("/api/projects").json()[0]["sources"][0]["id"]
        assert client.delete(f"{url}/{sid}").status_code == 204
        assert client.delete(f"{url}/{sid}").status_code == 404


def add_github(client, pid):
    response = client.post(f"/api/projects/{pid}/sources", json={"kind": "github", "location": REPO})
    assert response.status_code == 200
    return response.json()["sources"][-1]["id"]


def test_read_sources_proposes_facts_and_keeps_approved(tmp_path):
    client, services = make_client(tmp_path, gh=FakeGh(GH_OK))
    with client:
        pid = create_project(client)["id"]
        add_github(client, pid)
        client.post(f"/api/projects/{pid}/facts", json={"text": "Lo uso a diario"})
        response = client.post(f"/api/projects/{pid}/read")
        assert response.status_code == 200
        body = response.json()
        assert body["errors"] == []
        facts = body["project"]["facts"]
        proposed = [f["text"] for f in facts if f["status"] == "proposed"]
        assert proposed == json.loads(VALID_FACTS)["facts"]
        assert [f["text"] for f in facts if f["status"] == "approved"] == ["Lo uso a diario"]
        assert all(s["last_read_at"] for s in body["project"]["sources"])
    session = services.brain.sessions[0]
    assert session.sent[0].startswith("PROJECT SOURCES") and "Sync service works offline" in session.sent[0]
    assert session.system_prompt.startswith("PROJECT FACTS") and "- Lo uso a diario" in session.system_prompt
    assert session.model == services.settings.coach_model
    assert session.timeouts == [120.0] and session.closed


def test_read_sources_twice_replaces_only_the_proposals(tmp_path):
    client, _ = make_client(tmp_path, gh=FakeGh(GH_OK))
    with client:
        pid = create_project(client)["id"]
        add_github(client, pid)
        first = client.post(f"/api/projects/{pid}/read").json()["project"]["facts"]
        fid = first[0]["id"]
        client.put(f"/api/projects/{pid}/facts/{fid}", json={"text": first[0]["text"], "status": "approved"})
        second = client.post(f"/api/projects/{pid}/read").json()["project"]["facts"]
        assert [f["status"] for f in second].count("approved") == 1
        assert len(second) == 2  # the approved one and the new proposal (the duplicate of the approved one is discarded)
        assert fid in [f["id"] for f in second]


def test_read_sources_reports_a_failing_source_and_uses_the_rest(tmp_path):
    gh = FakeGh({f"repos/{REPO}": GhNotFound("Not Found (HTTP 404)")})
    client, _ = make_client(tmp_path, gh=gh)
    with client:
        pid = create_project(client)["id"]
        gid = add_github(client, pid)
        client.post(f"/api/projects/{pid}/sources", json={"kind": "summary", "summary": "Un servicio de sincronización"})
        response = client.post(f"/api/projects/{pid}/read")
        assert response.status_code == 200
        errors = response.json()["errors"]
        assert [e["source_id"] for e in errors] == [gid] and errors[0]["message"]
        github = next(s for s in response.json()["project"]["sources"] if s["id"] == gid)
        assert github["last_error"] == errors[0]["message"]


def test_read_sources_without_readable_text_is_a_400_without_claude(tmp_path):
    gh = FakeGh({f"repos/{REPO}": GhNotFound("Not Found (HTTP 404)")})
    client, services = make_client(tmp_path, gh=gh)
    with client:
        pid = create_project(client)["id"]
        add_github(client, pid)
        response = client.post(f"/api/projects/{pid}/read")
        assert response.status_code == 400 and "Could not read any source" in response.json()["detail"]
    assert services.brain.sessions == []


def test_read_sources_without_sources_is_a_400(tmp_path):
    client, services = make_client(tmp_path)
    with client:
        pid = create_project(client)["id"]
        assert client.post(f"/api/projects/{pid}/read").status_code == 400
        assert client.post("/api/projects/999/read").status_code == 404
    assert services.brain.sessions == []


def test_read_sources_with_claude_down_is_a_502_and_keeps_old_proposals(tmp_path):
    responder = ScriptedResponder()
    client, services = make_client(tmp_path, responder, gh=FakeGh(GH_OK))
    with client:
        pid = create_project(client)["id"]
        add_github(client, pid)
        assert client.post(f"/api/projects/{pid}/read").status_code == 200
        before = client.get("/api/projects").json()[0]["facts"]
        responder.facts_error = True
        response = client.post(f"/api/projects/{pid}/read")
        assert response.status_code == 502 and "facts" in response.json()["detail"]
        assert client.get("/api/projects").json()[0]["facts"] == before
        assert not services.busy


def test_read_sources_while_busy_is_a_409(tmp_path):
    client, services = make_client(tmp_path, gh=FakeGh(GH_OK))
    with client:
        pid = create_project(client)["id"]
        add_github(client, pid)
        services.busy.add(f"project:{pid}")
        assert client.post(f"/api/projects/{pid}/read").status_code == 409


def test_sources_with_dollars_reach_claude_whole_in_the_message(tmp_path):
    client, services = make_client(tmp_path)
    with client:
        pid = create_project(client, contribution="cobra $120k")["id"]
        client.post(f"/api/projects/{pid}/sources", json={"kind": "summary", "summary": "Cobramos $$5 y $120k"})
        assert client.post(f"/api/projects/{pid}/read").status_code == 200
    session = services.brain.sessions[0]
    assert "Cobramos $$5 y $120k" in session.sent[0] and "cobra $120k" in session.system_prompt


def test_manual_fact_is_approved_and_editable(tmp_path):
    with TestClient(make_app(lambda: make_services(tmp_path))) as client:
        pid = create_project(client)["id"]
        added = client.post(f"/api/projects/{pid}/facts", json={"text": "Sirve a 200 nodos"})
        fact = added.json()["facts"][0]
        assert fact["status"] == "approved" and fact["origin"] == "manual"
        edited = client.put(f"/api/projects/{pid}/facts/{fact['id']}", json={"text": "Sirve a 300 nodos"})
        assert edited.json()["facts"][0]["text"] == "Sirve a 300 nodos"
        assert client.put(f"/api/projects/{pid}/facts/999", json={"text": "x"}).status_code == 404
        assert client.post(f"/api/projects/{pid}/facts", json={"text": "  "}).status_code == 422
        assert client.delete(f"/api/projects/{pid}/facts/{fact['id']}").status_code == 204
        assert client.delete(f"/api/projects/{pid}/facts/{fact['id']}").status_code == 404


def test_proposed_fact_is_approved_with_a_put(tmp_path):
    client, _ = make_client(tmp_path, gh=FakeGh(GH_OK))
    with client:
        pid = create_project(client)["id"]
        add_github(client, pid)
        fact = client.post(f"/api/projects/{pid}/read").json()["project"]["facts"][0]
        assert fact["status"] == "proposed"
        done = client.put(f"/api/projects/{pid}/facts/{fact['id']}", json={"text": fact["text"], "status": "approved"})
        assert done.json()["facts"][0]["status"] == "approved"


def test_manual_facts_stop_at_the_project_limit(tmp_path):
    with TestClient(make_app(lambda: make_services(tmp_path))) as client:
        pid = create_project(client)["id"]
        for i in range(60):
            assert client.post(f"/api/projects/{pid}/facts", json={"text": f"Hecho {i}"}).status_code == 200
        assert client.post(f"/api/projects/{pid}/facts", json={"text": "uno más"}).status_code == 400


FOREIGN = [
    ("post", "/api/projects", PROJECT), ("put", "/api/projects/1", PROJECT), ("delete", "/api/projects/1", None),
    ("post", "/api/projects/1/sources", {"kind": "summary", "summary": "x"}),
    ("delete", "/api/projects/1/sources/1", None), ("post", "/api/projects/1/read", None),
    ("post", "/api/projects/1/facts", {"text": "x"}), ("put", "/api/projects/1/facts/1", {"text": "x"}),
    ("delete", "/api/projects/1/facts/1", None),
]


@pytest.mark.parametrize("method,url,body", FOREIGN)
def test_project_endpoints_reject_a_foreign_origin_with_403(tmp_path, method, url, body):
    with TestClient(make_app(lambda: make_services(tmp_path))) as client:
        response = client.request(method, url, json=body, headers={"origin": "http://evil.example"})
        assert response.status_code == 403 and response.json()["detail"] == ORIGIN_REFUSED


# --- Stories ---

TELLING = ("En el servicio, cuando se caía la red, se perdían los cambios. Guardé el catálogo en local y los eventos se "
           "enviaban al volver la conexión.")
ANSWERS = ["Era yo solo", "no lo sé", "Lo haría con colas"]
DRAFT = json.loads(VALID_STORY_DRAFT)


def create_story(client, **changes) -> dict:
    response = client.post("/api/stories", json={"category": "achievement", "project_id": None, "telling": TELLING,
                                                 **changes})
    assert response.status_code == 200, response.text
    return response.json()


def drafted_story(client, **changes) -> dict:
    """A story with its questions answered and Claude's draft, in "review" status."""
    sid = create_story(client, **changes)["id"]
    assert client.post(f"/api/stories/{sid}/questions").status_code == 200
    response = client.post(f"/api/stories/{sid}/draft", json={"answers": ANSWERS})
    assert response.status_code == 200, response.text
    return response.json()


def test_create_story_ask_questions_draft_and_approve(tmp_path):
    client, _ = make_client(tmp_path)
    with client:
        pid = create_project(client)["id"]
        created = create_story(client, project_id=pid, telling=f"  {TELLING}  ")
        assert created["status"] == "draft" and created["telling"] == TELLING and created["draft"] is None
        assert created["category_label"] == "Achievement" and created["project_name"] == "AcmePay"
        assert created["level"] == 1 and created["help"] == "full" and created["ready"] is False
        sid = created["id"]
        asked = client.post(f"/api/stories/{sid}/questions")
        assert asked.status_code == 200
        questions = json.loads(VALID_STORY_QUESTIONS)["questions"]
        assert asked.json()["clarifications"] == [{"question": q, "answer": ""} for q in questions]
        drafted = client.post(f"/api/stories/{sid}/draft", json={"answers": ANSWERS})
        assert drafted.status_code == 200
        story = drafted.json()
        assert story["status"] == "review" and story["title"] == DRAFT["title"]
        assert [c["answer"] for c in story["clarifications"]] == ANSWERS
        assert story["draft"]["english"] == DRAFT["english"] and len(story["draft"]["questions"]) == 6
        approved = client.post(f"/api/stories/{sid}/approve")
        assert approved.status_code == 200
        assert approved.json()["status"] == "approved" and approved.json()["level"] == 1
        assert approved.json()["help"] == "full"
        listed = client.get("/api/stories").json()
        assert [s["id"] for s in listed["stories"]] == [sid]
        assert [c["id"] for c in listed["categories"]] == list(STORY_CATEGORIES)
        assert {c["id"]: c["covered"] for c in listed["categories"]} == {
            key: key == "achievement" for key in STORY_CATEGORIES}
        assert listed["categories"][0]["label"] == "Difficult bug"
        assert client.post("/api/stories/999/questions").status_code == 404
        assert client.post("/api/stories/999/draft", json={"answers": []}).status_code == 404


def test_story_claude_sessions_use_the_coach_model_and_are_closed(tmp_path):
    client, services = make_client(tmp_path)
    with client:
        drafted_story(client)
    questions, draft = services.brain.sessions
    assert questions.system_prompt.startswith("STORY QUESTIONS")
    assert draft.system_prompt.startswith("STORY DRAFT")
    for session in (questions, draft):
        assert session.model == services.settings.coach_model and session.effort == services.settings.coach_effort
        assert session.closed
    assert questions.timeouts == [60.0] and draft.timeouts == [120.0]
    assert TELLING in questions.system_prompt and "(no project)" in questions.system_prompt


def test_draft_gets_the_telling_answers_and_only_approved_facts(tmp_path):
    client, services = make_client(tmp_path)
    with client:
        pid = create_project(client)["id"]
        client.post(f"/api/projects/{pid}/facts", json={"text": "Funciona en 40 tiendas"})
        services.store.add_fact(pid, "Tiene un millón de usuarios", "proposed", "sources")
        drafted_story(client, project_id=pid)
    prompt = services.brain.sessions[-1].system_prompt
    assert TELLING in prompt and "A: no lo sé" in prompt and "A: Era yo solo" in prompt
    assert "- Funciona en 40 tiendas" in prompt and "un millón de usuarios" not in prompt
    assert "How it was built: built with Claude Code (the candidate directed the AI)" in prompt and "Acme" in prompt
    assert "Current draft:\n(none)" in prompt


def test_a_draft_with_a_private_name_is_retried_without_it(tmp_path):
    leaky = json.dumps({**DRAFT, "summary": "I built the sync service for ACME."})
    client, services = make_client(tmp_path, ScriptedResponder(draft_replies=[leaky]))
    with client:
        pid = create_project(client)["id"]
        story = drafted_story(client, project_id=pid)
    assert story["draft"]["summary"] == DRAFT["summary"]
    assert len(services.brain.sessions[-1].sent) == 2  # the initial request and the fix


def test_a_draft_that_keeps_a_private_name_is_a_502_that_names_it(tmp_path):
    leaky = json.dumps({**DRAFT, "summary": "Ana said the nodes had to sync without a network."})
    client, services = make_client(tmp_path, ScriptedResponder(draft_replies=[leaky, leaky]))
    with client:
        pid = create_project(client, private_names=["Ana"])["id"]
        sid = create_story(client, project_id=pid)["id"]
        response = client.post(f"/api/stories/{sid}/draft", json={"answers": []})
        assert response.status_code == 502
        detail = response.json()["detail"]
        assert detail.startswith("Could not prepare the story draft")
        assert 'uses a private name not to say aloud: "Ana".' in detail and "invalid format" not in detail
        assert client.get("/api/stories").json()["stories"][0]["draft"] is None
    assert services.brain.sessions[-1].closed


def test_a_short_private_name_only_blocks_the_whole_word(tmp_path):
    manager = json.dumps({**DRAFT, "summary": "I told the manager that the analytics looked fine."})
    client, services = make_client(tmp_path, ScriptedResponder(draft_replies=[manager]))
    with client:
        pid = create_project(client, private_names=["Ana"])["id"]
        story = drafted_story(client, project_id=pid)
    assert story["draft"]["summary"] == "I told the manager that the analytics looked fine."
    assert len(services.brain.sessions[-1].sent) == 1  # no fix needed


def test_a_draft_with_a_broken_shape_twice_keeps_the_generic_502(tmp_path):
    client, _ = make_client(tmp_path, ScriptedResponder(draft_replies=["nada", "tampoco"]))
    with client:
        sid = create_story(client)["id"]
        response = client.post(f"/api/stories/{sid}/draft", json={"answers": []})
        assert response.status_code == 502
        assert response.json()["detail"] == ("Could not prepare the story draft: The AI engine returned an invalid "
                                             "format twice.")


def test_redo_of_an_approved_story_goes_back_to_review_and_keeps_level(tmp_path):
    client, services = make_client(tmp_path)
    with client:
        sid = drafted_story(client)["id"]
        client.post(f"/api/stories/{sid}/approve")
        for score in (5, 5, 4):  # 1 + 3 + 3 + 2 (level progression)
            services.store.record_story_round(sid, None, DRAFT["questions"][0], score, "full", False)
        for bad in ([], ["  "], ["x"] * 31, ["x" * 2001]):
            assert client.post(f"/api/stories/{sid}/redo", json={"rejected": bad}).status_code == 422
        redone = client.post(f"/api/stories/{sid}/redo", json={"rejected": ["I led the team"]})
        assert redone.status_code == 200
        assert redone.json()["status"] == "review" and redone.json()["level"] == 9
        assert client.post("/api/stories/999/redo", json={"rejected": ["x"]}).status_code == 404
    prompt = services.brain.sessions[-1].system_prompt
    assert "- I led the team" in prompt
    assert DRAFT["english"] in prompt and DRAFT["questions"][0] in prompt
    assert "A: Era yo solo" in prompt


def test_redo_without_a_draft_is_a_400(tmp_path):
    client, services = make_client(tmp_path)
    with client:
        sid = create_story(client)["id"]
        response = client.post(f"/api/stories/{sid}/redo", json={"rejected": ["x"]})
        assert response.status_code == 400 and response.json()["detail"] == "The story does not have a draft yet."
    assert services.brain.sessions == []


def edit_body(story: dict, **changes) -> dict:
    return {"title": story["title"], "category": story["category"], "project_id": story["project_id"],
            "telling": story["telling"], "draft": story["draft"], **changes}


def test_manual_edit_keeps_approved_and_resets_changed_question_counts(tmp_path):
    client, services = make_client(tmp_path)
    with client:
        story = drafted_story(client)
        sid = story["id"]
        client.post(f"/api/stories/{sid}/approve")
        services.store.record_story_round(sid, None, DRAFT["questions"][0], 5, "full", False)
        for question in DRAFT["questions"]:
            services.store.use_story_question(sid, question)
        questions = list(DRAFT["questions"])
        questions[3] = "Tell me about the sync service."
        draft = {**DRAFT, "english": "I cached the catalog locally.", "questions": questions}
        edited = client.put(f"/api/stories/{sid}", json=edit_body(story, title="Mi servicio", category="hard_bug",
                                                                  telling="Otro relato", draft=draft))
        assert edited.status_code == 200, edited.text
        body = edited.json()
        assert body["status"] == "approved" and body["level"] == 4
        assert body["title"] == "Mi servicio" and body["category"] == "hard_bug" and body["telling"] == "Otro relato"
        assert body["draft"]["english"] == "I cached the catalog locally."
        assert services.store.least_used_question(sid) == "Tell me about the sync service."
        only_title = client.put(f"/api/stories/{sid}", json=edit_body(body, title="Otro título", draft=None))
        assert only_title.json()["draft"] == body["draft"] and only_title.json()["title"] == "Otro título"
        assert client.put("/api/stories/999", json=edit_body(body)).status_code == 404


def test_manual_edit_with_an_invalid_draft_is_a_422_with_localized_reason(tmp_path):
    client, _ = make_client(tmp_path)
    with client:
        pid = create_project(client)["id"]
        story = drafted_story(client, project_id=pid)
        sid = story["id"]
        blank = client.put(f"/api/stories/{sid}", json=edit_body(story, title="Nuevo",
                                                                 draft={**DRAFT, "english": "  "}))
        assert blank.status_code == 422 and "English version" in blank.json()["detail"]
        private = client.put(f"/api/stories/{sid}", json=edit_body(story, draft={**DRAFT, "title": "Servicio de Acme"}))
        assert private.status_code == 422 and "Acme" in private.json()["detail"]
        shape = client.put(f"/api/stories/{sid}", json=edit_body(story, draft={**DRAFT, "key_points": "uno"}))
        assert shape.status_code == 422 and "expected shape" in shape.json()["detail"]
        assert client.get("/api/stories").json()["stories"][0]["title"] == story["title"]  # no partial updates


def test_approve_without_draft_is_a_400(tmp_path):
    client, _ = make_client(tmp_path)
    with client:
        sid = create_story(client)["id"]
        response = client.post(f"/api/stories/{sid}/approve")
        assert response.status_code == 400 and response.json()["detail"] == "The story does not have a draft yet."
        assert client.post("/api/stories/999/approve").status_code == 404


def test_story_with_a_project_not_used_in_stories_is_a_400(tmp_path):
    client, _ = make_client(tmp_path)
    with client:
        unused = create_project(client, name="SideLab", use_in_stories=False)["id"]
        used = create_project(client)["id"]
        for project_id in (unused, 999):
            response = client.post("/api/stories", json={"category": "achievement", "project_id": project_id,
                                                         "telling": TELLING})
            assert response.status_code == 400 and "project" in response.json()["detail"]
        story = create_story(client, project_id=used)
        assert client.put(f"/api/stories/{story['id']}", json=edit_body(story, project_id=unused)).status_code == 400
        assert client.get("/api/stories").json()["stories"][0]["project_id"] == used


@pytest.mark.parametrize("changes", [{"telling": "   "}, {"telling": "x" * 20001}, {"category": "otra"}])
def test_story_input_errors_are_422(tmp_path, changes):
    client, _ = make_client(tmp_path)
    with client:
        response = client.post("/api/stories", json={"category": "achievement", "project_id": None,
                                                     "telling": TELLING, **changes})
        assert response.status_code == 422


def test_claude_down_while_drafting_is_a_502_and_keeps_the_story(tmp_path):
    client, services = make_client(tmp_path, ScriptedResponder(draft_error=True))
    with client:
        sid = create_story(client)["id"]
        client.post(f"/api/stories/{sid}/questions")
        response = client.post(f"/api/stories/{sid}/draft", json={"answers": ANSWERS})
        assert response.status_code == 502 and "draft" in response.json()["detail"]
        story = client.get("/api/stories").json()["stories"][0]
        assert story["status"] == "draft" and story["draft"] is None
        assert [c["answer"] for c in story["clarifications"]] == ANSWERS
        assert not services.busy


def test_claude_down_while_asking_is_a_502(tmp_path):
    client, services = make_client(tmp_path, ScriptedResponder(questions_error=True))
    with client:
        sid = create_story(client)["id"]
        response = client.post(f"/api/stories/{sid}/questions")
        assert response.status_code == 502 and "questions" in response.json()["detail"]
        assert client.get("/api/stories").json()["stories"][0]["clarifications"] == []
        assert not services.busy


def test_story_removed_while_drafting_is_a_404(tmp_path):
    scripted = ScriptedResponder()
    removed: list[int] = []

    def responder(system_prompt: str, text: str) -> str:
        if "STORY DRAFT" in system_prompt:
            services.store.remove_story(story_id)
            removed.append(story_id)
        return scripted(system_prompt, text)

    client, services = make_client(tmp_path, responder)
    with client:
        story_id = create_story(client)["id"]
        client.post(f"/api/stories/{story_id}/questions")
        response = client.post(f"/api/stories/{story_id}/draft", json={"answers": ANSWERS})
        assert response.status_code == 404 and removed == [story_id]
        assert client.get("/api/stories").json()["stories"] == []
        assert not services.busy


def test_story_claude_work_while_busy_is_a_409(tmp_path):
    client, services = make_client(tmp_path)
    with client:
        sid = drafted_story(client)["id"]
        services.busy.add(f"story:{sid}")
        for url, body in ((f"/api/stories/{sid}/questions", None), (f"/api/stories/{sid}/draft", {"answers": []}),
                          (f"/api/stories/{sid}/redo", {"rejected": ["x"]})):
            response = client.post(url, json=body)
            assert response.status_code == 409
            assert response.json()["detail"] == "The AI engine is already working on this story."
    assert len(services.brain.sessions) == 2


def test_dollar_signs_in_a_story_do_not_break_the_prompts(tmp_path):
    client, services = make_client(tmp_path)
    with client:
        sid = create_story(client, telling="Cobraba $120k y $$5 por nodo")["id"]
        assert client.post(f"/api/stories/{sid}/questions").status_code == 200
        response = client.post(f"/api/stories/{sid}/draft", json={"answers": ["$120k al año", "$$", "$x"]})
        assert response.status_code == 200
    questions, draft = services.brain.sessions
    assert "Cobraba $120k y $$5 por nodo" in questions.system_prompt
    assert "Cobraba $120k y $$5 por nodo" in draft.system_prompt
    assert "A: $120k al año" in draft.system_prompt and "A: $$" in draft.system_prompt
    assert "A: $x" in draft.system_prompt


def test_delete_story(tmp_path):
    client, _ = make_client(tmp_path)
    with client:
        sid = create_story(client)["id"]
        assert client.delete(f"/api/stories/{sid}").status_code == 204
        assert client.delete(f"/api/stories/{sid}").status_code == 404
        assert client.get("/api/stories").json()["stories"] == []


STORY_BODY = {"category": "achievement", "project_id": None, "telling": "x"}
FOREIGN_STORY = [
    ("post", "/api/stories", STORY_BODY), ("post", "/api/stories/1/questions", None),
    ("post", "/api/stories/1/draft", {"answers": []}), ("put", "/api/stories/1", {**STORY_BODY, "title": "t"}),
    ("post", "/api/stories/1/redo", {"rejected": ["x"]}), ("post", "/api/stories/1/approve", None),
    ("delete", "/api/stories/1", None),
]


@pytest.mark.parametrize("method,url,body", FOREIGN_STORY)
def test_story_endpoints_reject_a_foreign_origin_with_403(tmp_path, method, url, body):
    with TestClient(make_app(lambda: make_services(tmp_path))) as client:
        response = client.request(method, url, json=body, headers={"origin": "http://evil.example"})
        assert response.status_code == 403 and response.json()["detail"] == ORIGIN_REFUSED
