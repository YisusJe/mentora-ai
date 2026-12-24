import logging
import types
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.classes.workspace as workspace
from app import prepare_api
from app.classes.box import ClassBox
from app.store.courses import NewClass
from tests.helpers import FakeDocker, make_content


@pytest.fixture(autouse=True)
def _demo_openers_never_leak(monkeypatch):
    """build_app replaces the openers of app.prepare_api for the whole process: monkeypatch puts the real ones back
    after each test, so no other test runs with the demo's."""
    for name in ("open_vscode", "open_terminal"):
        monkeypatch.setattr(prepare_api, name, getattr(prepare_api, name))


def test_demo_app_serves_the_page_and_reports_health(tmp_path):
    from scripts.demo_server import build_app
    with TestClient(build_app(tmp_path), base_url="http://localhost") as client:
        assert client.get("/").status_code == 200
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/profile").json()["name"] == ""


def test_main_passes_the_data_dir_to_build_app(tmp_path, monkeypatch):
    import uvicorn
    from scripts import demo_server
    built, served = [], []
    monkeypatch.setattr(demo_server, "build_app", lambda data_dir: built.append(data_dir) or "the app")
    monkeypatch.setattr(uvicorn, "run", lambda app, host, port: served.append((app, host, port)))
    demo_server.main(["--data-dir", str(tmp_path / "checks"), "--port", "8123"])
    demo_server.main([])
    assert built == [tmp_path / "checks", demo_server.DEMO_DIR]
    assert served == [("the app", "127.0.0.1", 8123), ("the app", "127.0.0.1", 8001)]


def test_the_demo_opens_neither_vs_code_nor_a_console(tmp_path, monkeypatch, caplog):
    """«Open in VS Code» and «Open the terminal» of a ready class answer as usual, but only log what they would open:
    neither os.startfile nor subprocess is reached."""
    from scripts.demo_server import build_app
    reached = []
    monkeypatch.setattr(workspace.os, "startfile", lambda *args, **kwargs: reached.append(("startfile", args)),
                        raising=False)
    monkeypatch.setattr(workspace, "subprocess", types.SimpleNamespace(
        Popen=lambda *args, **kwargs: reached.append(("Popen", args)), DEVNULL=-3))
    caplog.set_level(logging.INFO, logger="demo_server")
    with TestClient(build_app(tmp_path / "demo"), base_url="http://localhost") as client:
        store = client.app.state.services.store
        course = store.create_course("nestjs", "Modules", False)
        store.replace_route(course.id, [NewClass("Upload files", "", "new", (), ())])
        class_id = store.get_course(course.id).classes[0].id
        folder, prep_dir = tmp_path / "upload-files", tmp_path / "prep"
        (folder / "project").mkdir(parents=True)
        prep_dir.mkdir()
        (prep_dir / "terminal.cmd").write_text("@echo off\r\n", encoding="utf-8")
        # The terminal rewrites the class environment from box.json first, as a delivered class has it.
        ClassBox(folder=folder / "project", image="coach-class-nestjs:demo", network="coach-class-1-prep-net",
                 deps_volume="coach-class-1-prep-work", label="coach.prep=1-prep", approved=(),
                 lock_mark=prep_dir / "lock.sha256", commands_log=prep_dir / "commands.jsonl",
                 docker_exe=FakeDocker.exe).write(prep_dir / "box.json")
        store.begin_preparation(class_id, "1-prep", str(prep_dir), "setup")
        store.finish_preparation(class_id, "1-prep", folder=str(folder), deps_volume="coach-class-1-prep-deps",
                                 test_count=1, content_json=make_content().to_json())
        assert client.post(f"/api/classes/{class_id}/vscode").status_code == 204
        assert client.post(f"/api/classes/{class_id}/terminal").status_code == 204
    assert reached == []
    messages = [record.getMessage() for record in caplog.records if record.name == "demo_server"]
    assert messages == [f"Demo: VS Code would open {folder} (nothing is opened).",
                        f"Demo: the class terminal would open with {Path(prep_dir) / 'terminal.cmd'} "
                        "(nothing is opened)."]


def _seed_module():
    """scripts/browser-checks/seed_classes.py (its folder has a hyphen: it is loaded by its path)."""
    import importlib.util
    path = Path(__file__).resolve().parents[1] / "scripts" / "browser-checks" / "seed_classes.py"
    spec = importlib.util.spec_from_file_location("seed_classes", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_seeded_ready_class_is_a_whole_class_the_demo_can_teach(tmp_path):
    """The ready class of seed_classes.py (what class-session-check.mjs opens) has content the preparation would
    accept, and its box.json: the demo answers its narration, its app and its session."""
    from app.classes.content import CONTENT_FILE, read_content
    from app.coach.technologies import TECHNOLOGIES_PATH, load_technologies
    from scripts.demo_server import build_app
    seed = _seed_module()
    nest = load_technologies(TECHNOLOGIES_PATH)["nestjs"]
    sources = {s.url for section in seed.CONTENT.sections for s in section.sources}
    project = tmp_path / "check"
    (project / CONTENT_FILE).parent.mkdir(parents=True)
    (project / CONTENT_FILE).write_text(seed.CONTENT.to_json(), encoding="utf-8")
    content, problems = read_content(project, kind="new", services=[s.id for s in nest.services],
                                     domains=nest.doc_domains, read=sources)
    assert problems == [] and content == seed.CONTENT
    assert any("```" in s.body for s in content.sections)
    assert all(url.startswith("https://docs.nestjs.com/") for url in sources)

    data_dir = tmp_path / "demo"
    with TestClient(build_app(data_dir), base_url="http://localhost") as client:
        ready = seed.seed(data_dir)["Upload files"]
        assert client.get(f"/api/classes/{ready}/speech", params={"section": 0, "index": 1}).status_code == 200
        app_state = client.get(f"/api/classes/{ready}/app")
        assert app_state.status_code == 200, app_state.text
        assert app_state.json() == {"running": False, "url": "http://localhost:3100", "log": []}
        with client.websocket_connect("ws://localhost/ws/session") as ws:  # the demo's hosts are production's
            ws.send_json({"type": "start", "mode": "class", "class": {"id": ready}})
            event = ws.receive_json()
    assert event["type"] == "class" and event["title"] == "Upload files" and len(event["sections"]) == 3
    box = ClassBox.read(data_dir / "classes" / "prep" / f"seed-{ready}" / "box.json")
    assert box.folder == data_dir / "clases" / "nestjs-upload-files" / "project"


def test_demo_app_exposes_and_persists_brain_provider(tmp_path):
    from app.brain.switchable import PROVIDER_LABELS
    from app.store.db import Store
    from scripts.demo_server import build_app

    demo_dir = tmp_path / "data" / "demo"
    with TestClient(build_app(demo_dir), base_url="http://localhost") as client:
        got = client.get("/api/brain")
        assert got.status_code == 200
        assert got.json() == {
            "provider": "agy",
            "providers": [
                {"id": "agy", "label": PROVIDER_LABELS["agy"], "available": True},
                {"id": "claude", "label": PROVIDER_LABELS["claude"], "available": True},
                {"id": "openai", "label": PROVIDER_LABELS["openai"], "available": True},
            ],
        }
        switched = client.put("/api/brain", json={"provider": "claude"})
        assert switched.status_code == 200
        assert switched.json()["provider"] == "claude"

    assert (demo_dir / "app.db").is_file()
    assert Store(demo_dir / "app.db", demo_dir / "audio").get_brain_provider() == "claude"
    with TestClient(build_app(demo_dir), base_url="http://localhost") as reopened:
        assert reopened.get("/api/brain").json()["provider"] == "claude"
