import asyncio
import hashlib
import json
import os
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.brain.base import BrainTimeout, BrainUnavailable
from app.brain.fake import FakeBrain
from app.classes import preparation
from app.classes.box import ClassBox
from app.classes.briefs import fix_message
from app.classes.content import ClassContent
from app.classes.courses import COURSE_BUSY
from app.classes.docker import DOCKER_DOWN, DockerError, RunResult
from app.classes.packages import REGISTRY
from app.classes.preparation import (
    BLOCKED, CHECKS_FAILED, INTERRUPTED, MIN_FIX_TIME_S, NO_CLAUDE, NOT_PREPARABLE, OUT_OF_TIME, PREPARE_BUSY,
    PREPARE_KEY, PREPARE_TIMEOUT_S, PREPARER_EFFORT, STARTING, STARTUP_KEY, STEP_SETUP, CommandsLog, PrepareRefused, effective_domains,
    effective_packages, package_docs, recover_preparations, start_preparation, stop_preparations,
)
from app.classes.verify import CheckResult
from app.classes.workspace import PROJECT_DIR
from app.coach.technologies import TECHNOLOGIES_PATH, load_technologies
from app.store.courses import ApprovedPackage, NewClass, PendingPackage
from tests.helpers import ROUTE_READS, FakeDocker, make_app, make_services, vitest_on_run

NEST = load_technologies(TECHNOLOGIES_PATH)["nestjs"]
LOCK = {"lockfileVersion": 3, "packages": {
    "": {"dependencies": {"rxjs": "7.8.2"}},
    "node_modules/rxjs": {"version": "7.8.2", "resolved": f"{REGISTRY}rxjs/-/rxjs-7.8.2.tgz",
                          "integrity": "sha512-AAAA"}}}
DONE = "The class is ready.\nDONE"
PROBLEM = "With your solution, 1 of 5 tests fail."


def class_json(services=("redis",)) -> dict:
    sections = [{"title": f"Section {i}", "spoken_intro": "We protect routes. It is simple.",
                 "body": "Use a guard.\n\n```ts\nclass A {}\n```", "narration": ["We protect routes with a guard."],
                 "sources": [{"title": "Guards", "url": ROUTE_READS[0]}], "try_it": None} for i in range(3)]
    return {"sections": sections,
            "activity": {"title": "Only admins delete", "brief": "Add a guard.", "requirements": ["Admins only."],
                         "spoken_brief": "Add a guard so that only admins can delete."},
            "services": list(services)}


def write_project(project: Path, box: dict) -> None:
    """What a Preparer that did its job properly leaves behind, with the lockfile marked as `install` marks it."""
    (project / ".coach" / "solution" / "src").mkdir(parents=True, exist_ok=True)
    (project / ".coach" / "class.json").write_text(json.dumps(class_json()), encoding="utf-8")
    (project / ".coach" / "solution" / "src" / "a.ts").write_text("export const a = 2", encoding="utf-8")
    (project / "src").mkdir(exist_ok=True)
    (project / "src" / "a.ts").write_text("export const a = 1", encoding="utf-8")
    (project / "test").mkdir(exist_ok=True)
    (project / "test" / "a.test.ts").write_text("test", encoding="utf-8")
    (project / "ACTIVITY.md").write_text("# Only admins delete", encoding="utf-8")
    (project / "package.json").write_text(json.dumps({"name": "c", "dependencies": {"rxjs": "7.8.2"}}),
                                          encoding="utf-8")
    lock = project / "package-lock.json"
    lock.write_text(json.dumps(LOCK), encoding="utf-8")
    Path(box["lock_mark"]).write_text(hashlib.sha256(lock.read_bytes()).hexdigest(), encoding="utf-8")


class Preparer:
    """The Preparer's fake Claude: writes a valid project, appends a command to the log, and replies in order with
    `replies` (an exception is raised)."""

    def __init__(self, *replies) -> None:
        self.replies = list(replies) or [DONE]
        self.brain: FakeBrain | None = None

    def __call__(self, system_prompt: str, text: str) -> str:
        agent = self.brain.agents[-1]
        box = json.loads(Path(agent.tools.class_config).read_text(encoding="utf-8"))
        write_project(Path(agent.tools.workdir), box)
        line = {"tool": "run", "detail": "npx vitest run", "exit_code": 1, "seconds": 2.5, "timed_out": False,
                "refused": False, "output": "1 failed", "at": "2026-12-01T10:00:00+00:00"}
        with open(box["commands_log"], "a", encoding="utf-8") as log:
            log.write(json.dumps(line) + "\n")
        reply = self.replies.pop(0) if self.replies else DONE
        if isinstance(reply, BaseException):
            raise reply
        return reply


def setup(tmp_path, preparer: Preparer | None = None, *, docker=None, services_ids=("redis",), kind="new"):
    preparer = preparer or Preparer()
    services = make_services(tmp_path)
    services.brain = preparer.brain = FakeBrain(preparer, agent_reads=ROUTE_READS)
    if docker is not None:
        services.docker = docker
    store = services.store
    course_id = store.create_course("nestjs", "Sé controllers y TypeORM.", False).id
    course = store.replace_route(course_id, [
        NewClass("Protect routes by role", "Para que solo un admin borre.", kind, (ROUTE_READS[0],), services_ids),
        NewClass("Validate input", "Para no fiarse de nada.", "new", (ROUTE_READS[1],), ())])
    return services, course, course.classes[0]


def checks(monkeypatch, *results):
    """Replaces the app's checks with these results, in order; returns the recorded calls."""
    pending, calls = list(results), []

    def fake(box, docker, **kwargs):
        calls.append((box, kwargs))
        return pending.pop(0)

    monkeypatch.setattr(preparation, "verify_environment", fake)
    return calls


def ok(count=5) -> CheckResult:
    return CheckResult((), count, (("install", RunResult(0, "added 1 package", 3.0)),))


def failing(*problems) -> CheckResult:
    return CheckResult(problems or (PROBLEM,), 5, (("tests-solution", RunResult(1, "1 failed", 4.0)),))


async def prepare(services, course, cls):
    """Prepares the class and waits for it to finish (including releasing the lock)."""
    started = start_preparation(services, course, cls, NEST)
    await services.preparations[cls.id]
    await asyncio.sleep(0)
    return started, services.store.get_class(cls.id)


async def until(condition, timeout_s=5.0):
    deadline = time.monotonic() + timeout_s
    while not condition():
        assert time.monotonic() < deadline, "no llegó a pasar"
        await asyncio.sleep(0.01)


class StuckBrain(FakeBrain):
    """A Claude that logs one command and then never replies."""

    async def open_agent(self, *args, **kwargs):
        agent = await super().open_agent(*args, **kwargs)

        async def stuck(text, timeout_s=None):
            agent.sent.append(text)
            box = json.loads(Path(agent.tools.class_config).read_text(encoding="utf-8"))
            with open(box["commands_log"], "a", encoding="utf-8") as log:
                log.write(json.dumps({"tool": "run", "detail": "ls", "exit_code": 0, "seconds": 0.1,
                                      "timed_out": False, "refused": False, "output": "", "at": "t"}) + "\n")
            await asyncio.Event().wait()

        agent.send = stuck
        return agent


class ThreadCheckingBrain(FakeBrain):
    """Records whether `docs_read` (which reads a file) runs on the event loop thread."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.reads_on_loop: list[bool] = []

    async def open_agent(self, *args, **kwargs):
        agent = await super().open_agent(*args, **kwargs)
        read = agent.docs_read

        def docs_read():
            try:
                asyncio.get_running_loop()
                self.reads_on_loop.append(True)
            except RuntimeError:
                self.reads_on_loop.append(False)
            return read()

        agent.docs_read = docs_read
        return agent


class SlowStatus(FakeDocker):
    """`docker info` that stalls, as when Docker Desktop is starting up."""

    def __init__(self) -> None:
        super().__init__()
        self.gate = threading.Event()

    def status(self):
        self.gate.wait(5)
        return super().status()


def labels(prep_id):
    return f"coach.prep={prep_id}", f"coach-class-{prep_id}-deps"


async def test_a_preparation_ends_ready_with_its_content_and_commands(tmp_path):
    docker = FakeDocker(on_run=vitest_on_run(starter=(5, 2), solution=(5, 0)))
    services, course, cls = setup(tmp_path, docker=docker)
    started, done = await prepare(services, course, cls)
    assert (started.status, started.prep_step) == ("preparing", STEP_SETUP)
    root = tmp_path / "clases" / "nestjs" / "01-protect-routes-by-role"
    project = root / PROJECT_DIR
    prep_dir = Path(done.prep_dir)
    assert prep_dir == (services.settings.classes_data_dir / done.prep_id).absolute()
    assert done.prep_id.startswith(f"{cls.id}-") and len(done.prep_id) == len(f"{cls.id}-") + 8
    assert (done.status, done.prep_error, done.folder, done.test_count) == ("ready", "", str(root), 5)
    label, check = labels(done.prep_id)
    assert done.deps_volume == check
    assert len(ClassContent.from_json(done.content_json).sections) == 3
    commands = services.store.class_commands(cls.id, done.prep_id)
    assert [(c.role, c.tool) for c in commands] == [
        ("preparer", "run"), ("app", "install"), ("app", "tests-starter"), ("app", "tests-solution")]
    assert commands[0].detail == "npx vitest run" and commands[0].exit_code == 1 and commands[1].detail
    # Docker: the image, the network, and only the class's services, all with the preparation label.
    network = f"coach-class-{done.prep_id}-net"
    assert ("ensure_image", NEST) in docker.calls
    assert ("create_network", network, label) in docker.calls
    redis = [s for s in NEST.services if s.id == "redis"]
    assert ("start_services", network, tuple(redis), label, f"coach-class-{done.prep_id}") in docker.calls
    assert ("create_volume", f"coach-class-{done.prep_id}-work", "coach-class-nestjs:fake", label) in docker.calls
    assert docker.calls.count(("clean_labeled", label)) == 2  # before delivery and on completion
    # The verification volume is the student's: without the label, delivered and kept alive.
    assert ("create_volume", check, "coach-class-nestjs:fake", None) in docker.calls
    assert ("export_types", project, check, "coach-class-nestjs:fake") in docker.calls
    created = docker.calls.index(("create_volume", check, "coach-class-nestjs:fake", None))
    assert ("remove_volume", check) not in docker.calls[created:]
    assert check in docker.volumes and f"coach-class-{done.prep_id}-work" not in docker.volumes
    # Each container sees the project or a copy of it, never the class root.
    runs = [Path(call[1]) for call in docker.calls if call[0] == "run"]
    assert runs and all(folder == project or folder.parent == prep_dir / "check" for folder in runs)
    # The Preparer: in the project, with files, commands, install, and the technology's docs.
    agent = services.brain.agents[0]
    assert (agent.name, agent.model, agent.effort) == (f"prepare-{cls.id}", "sonnet", PREPARER_EFFORT)
    assert agent.tools.workdir == project and agent.tools.files == "write" and agent.tools.install
    assert agent.tools.class_config == prep_dir / "box.json" and "docs.nestjs.com" in agent.tools.doc_domains
    assert agent.timeout_s == PREPARE_TIMEOUT_S and agent.timeouts == [PREPARE_TIMEOUT_S]
    assert "Protect routes by role" in agent.sent[0] and "Protect routes by role" not in agent.system_prompt
    assert "Sé controllers y TypeORM." in agent.system_prompt and agent.closed
    box = ClassBox.read(prep_dir / "box.json")
    assert box.folder == project and box.deps_volume == f"coach-class-{done.prep_id}-work" and box.install
    assert ("typescript", "6") in box.approved and box.label == label and box.app_id is None
    assert box.docker_exe == docker.exe  # resolved by the app: the tool server does not look it up
    # Delivered: solution moved out of the project and the root holds only the app's files.
    assert not (project / ".coach").exists() and (prep_dir / "solution" / "src" / "a.ts").is_file()
    assert sorted(p.name for p in root.iterdir()) == [".vscode", "project"]
    assert (prep_dir / "terminal.cmd").is_file()
    assert PREPARE_KEY not in services.busy and cls.id not in services.preparations


async def test_a_second_preparation_is_refused_while_one_runs(tmp_path):
    services, course, cls = setup(tmp_path)
    services.brain = StuckBrain(Preparer(), agent_reads=ROUTE_READS)
    start_preparation(services, course, cls, NEST)
    with pytest.raises(PrepareRefused) as refused:
        start_preparation(services, course, course.classes[1], NEST)
    assert (refused.value.status_code, refused.value.detail) == (409, PREPARE_BUSY)
    assert services.store.get_class(course.classes[1].id).status == "pending"
    await stop_preparations(services)


async def test_a_course_being_rewritten_cannot_prepare(tmp_path):
    services, course, cls = setup(tmp_path)
    services.busy.add(f"course:{course.id}")
    with pytest.raises(PrepareRefused) as refused:
        start_preparation(services, course, cls, NEST)
    assert (refused.value.status_code, refused.value.detail) == (409, COURSE_BUSY)
    assert services.store.get_class(cls.id).status == "pending"
    assert services.preparations == {} and PREPARE_KEY not in services.busy


async def test_a_class_that_is_not_preparable_is_refused(tmp_path, monkeypatch):
    checks(monkeypatch, ok())
    services, course, cls = setup(tmp_path)
    await prepare(services, course, cls)
    with pytest.raises(PrepareRefused) as refused:
        start_preparation(services, course, cls, NEST)
    assert (refused.value.status_code, refused.value.detail) == (400, NOT_PREPARABLE)
    assert PREPARE_KEY not in services.busy and services.preparations == {}


async def test_checks_that_fail_get_a_fix_round(tmp_path, monkeypatch):
    calls = checks(monkeypatch, failing(), ok())
    monkeypatch.setattr(preparation, "WATCH_INTERVAL_S", 0)  # the watcher reads alongside each reply
    preparer = Preparer()
    services, course, cls = setup(tmp_path, preparer)
    services.brain = preparer.brain = ThreadCheckingBrain(preparer, agent_reads=ROUTE_READS)
    _, done = await prepare(services, course, cls)
    assert services.brain.reads_on_loop == [False, False]  # reads tools.jsonl on a thread, off the event loop
    agent = services.brain.agents[0]
    assert len(agent.sent) == 2 and agent.sent[1] == fix_message([PROBLEM])
    assert 0 < agent.timeouts[1] <= PREPARE_TIMEOUT_S  # remainder of the same budget
    assert done.status == "ready" and len(calls) == 2
    box, options = calls[0]
    assert options["check_volume"] == f"coach-class-{done.prep_id}-deps"
    assert options["work_dir"] == Path(done.prep_dir) / "check" and options["technology"] == NEST
    roles = [(c.role, c.tool) for c in services.store.class_commands(cls.id, done.prep_id)]
    assert roles == [("preparer", "run"), ("app", "tests-solution"), ("preparer", "run"), ("app", "install")]


async def test_checks_that_keep_failing_end_in_failed_prep(tmp_path, monkeypatch):
    checks(monkeypatch, failing(), failing(), failing("Without the solution every test passes."))
    docker = FakeDocker()
    services, course, cls = setup(tmp_path, docker=docker)
    _, done = await prepare(services, course, cls)
    assert len(services.brain.agents[0].sent) == 3
    assert done.status == "failed_prep"
    assert done.prep_error == CHECKS_FAILED.format(problems="Without the solution every test passes.")
    assert done.folder == str(tmp_path / "clases" / "nestjs" / "01-protect-routes-by-role")
    label, check = labels(done.prep_id)
    assert docker.calls[-2:] == [("clean_labeled", label), ("remove_volume", check)]
    assert not any(call[0] == "export_types" for call in docker.calls)


async def test_the_reason_of_failed_checks_is_capped(tmp_path, monkeypatch):
    checks(monkeypatch, *[failing("x" * 900, "y" * 900)] * 3)
    services, course, cls = setup(tmp_path)
    _, done = await prepare(services, course, cls)
    assert done.prep_error == CHECKS_FAILED.format(problems=("x" * 900 + "; " + "y" * 900)[:1000])


async def test_invalid_content_and_last_lines_go_back_to_claude(tmp_path, monkeypatch):
    calls = checks(monkeypatch, ok())
    preparer = Preparer("All done, I think.", DONE)
    services, course, cls = setup(tmp_path, preparer, services_ids=())  # the class has no redis
    _, done = await prepare(services, course, cls)
    sent = services.brain.agents[0].sent
    assert len(sent) == 3 and "The last line must be exactly DONE" in sent[1]
    assert "services contains 'redis'" in sent[2]  # content requests a service the class lacks
    assert done.status == "failed_prep" and "services contains 'redis'" in done.prep_error and calls == []


async def test_needs_package_waits_for_approval(tmp_path, monkeypatch):
    calls = checks(monkeypatch)
    docker = FakeDocker()
    preparer = Preparer('Missing one.\nNEEDS_PACKAGE: {"name": "multer", "why": "file uploads", "docs": null}')
    services, course, cls = setup(tmp_path, preparer, docker=docker)
    _, done = await prepare(services, course, cls)
    assert done.status == "needs_approval" and done.pending_package == PendingPackage("multer", "file uploads", None)
    assert done.folder == str(tmp_path / "clases" / "nestjs" / "01-protect-routes-by-role")
    assert services.brain.agents[0].closed and calls == []
    assert not any(call[0] == "export_types" for call in docker.calls)
    assert ("remove_volume", labels(done.prep_id)[1]) in docker.calls


async def test_blocked_ends_in_failed_prep_with_the_reason(tmp_path, monkeypatch):
    checks(monkeypatch)
    services, course, cls = setup(tmp_path, Preparer("BLOCKED: the docs were unreachable"))
    _, done = await prepare(services, course, cls)
    assert done.status == "failed_prep"
    assert done.prep_error == BLOCKED.format(reason="the docs were unreachable")
    assert done.prep_error == "The instructor could not prepare the class: the docs were unreachable"


async def test_running_out_of_time_fails(tmp_path, monkeypatch):
    checks(monkeypatch)
    services, course, cls = setup(tmp_path, Preparer(BrainTimeout("Claude tardó demasiado.")))
    _, done = await prepare(services, course, cls)
    assert done.status == "failed_prep" and done.prep_error == OUT_OF_TIME
    assert OUT_OF_TIME == "Class preparation ran out of time (20 minutes)."


async def test_time_running_out_after_a_failed_check_keeps_its_problems(tmp_path, monkeypatch):
    checks(monkeypatch, failing())
    services, course, cls = setup(tmp_path, Preparer(DONE, BrainTimeout("Claude tardó demasiado.")))
    _, done = await prepare(services, course, cls)
    assert done.prep_error == CHECKS_FAILED.format(problems=PROBLEM)


@pytest.mark.parametrize("budget, sends", [(MIN_FIX_TIME_S - 1, 1), (MIN_FIX_TIME_S + 10, 2)])
async def test_a_fix_round_needs_a_minute_of_claude_time(tmp_path, monkeypatch, budget, sends):
    checks(monkeypatch, failing(), ok())
    monkeypatch.setattr(preparation, "PREPARE_TIMEOUT_S", budget)
    services, course, cls = setup(tmp_path)
    _, done = await prepare(services, course, cls)
    assert len(services.brain.agents[0].sent) == sends  # without time to fix, no more paid turns
    if sends == 1:
        assert (done.status, done.prep_error) == ("failed_prep", CHECKS_FAILED.format(problems=PROBLEM))
    else:
        assert done.status == "ready"


async def test_claude_failing_is_reported(tmp_path, monkeypatch):
    checks(monkeypatch)
    services, course, cls = setup(tmp_path, Preparer(BrainUnavailable("sin sesión")))
    _, done = await prepare(services, course, cls)
    assert done.prep_error == NO_CLAUDE.format(error="sin sesión")


async def test_an_unexpected_error_still_ends_the_preparation(tmp_path, monkeypatch):
    checks(monkeypatch)
    services, course, cls = setup(tmp_path, Preparer(KeyError("boom")))
    _, done = await prepare(services, course, cls)
    assert done.status == "failed_prep" and "KeyError" in done.prep_error
    assert PREPARE_KEY not in services.busy


async def test_shutdown_fails_the_preparation_and_cleans_up(tmp_path, monkeypatch):
    monkeypatch.setattr(preparation, "WATCH_INTERVAL_S", 0.01)
    docker = FakeDocker()
    services, course, cls = setup(tmp_path, docker=docker)
    services.brain = StuckBrain(Preparer(), agent_reads=ROUTE_READS)
    started = start_preparation(services, course, cls, NEST)
    # The watcher saves commands while Claude is working, without waiting until the end.
    await until(lambda: services.store.class_commands(cls.id, started.prep_id))
    assert services.store.get_class(cls.id).status == "preparing"
    await stop_preparations(services)
    await asyncio.sleep(0)
    done = services.store.get_class(cls.id)
    assert (done.status, done.prep_error) == ("failed_prep", INTERRUPTED)
    assert done.folder == str(tmp_path / "clases" / "nestjs" / "01-protect-routes-by-role")
    label, check = labels(started.prep_id)
    assert ("clean_labeled", label) in docker.calls and ("remove_volume", check) in docker.calls
    assert services.brain.agents[0].closed
    assert PREPARE_KEY not in services.busy and services.preparations == {}
    assert len(services.store.class_commands(cls.id, started.prep_id)) == 1  # the final read does not duplicate it


async def test_startup_recovers_interrupted_preparations(tmp_path):
    services, course, cls = setup(tmp_path)
    store, docker = services.store, services.docker
    other = course.classes[1]
    store.begin_preparation(cls.id, f"{cls.id}-0123abcd", "d", STEP_SETUP)
    store.begin_preparation(other.id, f"{other.id}-89abcdef", "d", STEP_SETUP)
    ready_deps = f"coach-class-{other.id}-89abcdef-deps"
    store.finish_preparation(other.id, f"{other.id}-89abcdef", folder="f", deps_volume=ready_deps,
                             test_count=1, content_json="{}")
    interrupted, leaked = f"coach-class-{cls.id}-0123abcd-deps", "coach-class-9-feedbeef-deps"
    docker.volumes.update({
        interrupted: None, ready_deps: None,
        leaked: None,  # from a preparation that failed with Docker stopped at startup: no class uses it
        "coach-class-other-volume": None,  # not named like a check volume: left untouched
        f"coach-class-{cls.id}-0123abcd-work": f"coach.prep={cls.id}-0123abcd"})
    old_run = services.settings.claude_cwd / "agents" / "prepare-1-0123abcd"
    old_run.mkdir(parents=True)
    os.utime(old_run, (0, 0))
    await recover_preparations(services)
    await asyncio.gather(*services.background)
    got = store.get_class(cls.id)
    assert (got.status, got.prep_error) == ("failed_prep", INTERRUPTED)
    assert ("clean_labeled", "coach.prep") in docker.calls and ("labeled_volumes", "coach.class=1") in docker.calls
    assert ("remove_volume", interrupted) in docker.calls and ("remove_volume", leaked) in docker.calls
    # The prepared class's volume (the student's) stays there.
    assert docker.volumes == {ready_deps: None, "coach-class-other-volume": None}
    assert not old_run.exists() and STARTUP_KEY not in services.busy and PREPARE_KEY not in services.busy


@pytest.mark.parametrize("broken", ["docker down", "listing fails"])
async def test_a_startup_sweep_that_cannot_run_removes_nothing_and_frees_the_key(tmp_path, broken):
    docker = FakeDocker(problem=DOCKER_DOWN if broken == "docker down" else None)

    def failing_listing(label):
        raise DockerError("No se pudieron listar los volúmenes: x")

    if broken == "listing fails":
        docker.labeled_volumes = failing_listing
    docker.volumes["coach-class-1-0123abcd-deps"] = None
    services, course, cls = setup(tmp_path, docker=docker)
    services.store.begin_preparation(cls.id, f"{cls.id}-0123abcd", "d", STEP_SETUP)
    await recover_preparations(services)
    await asyncio.gather(*services.background)
    assert services.store.get_class(cls.id).status == "failed_prep"
    assert docker.volumes == {"coach-class-1-0123abcd-deps": None} and STARTUP_KEY not in services.busy
    assert not any(call[0] == "remove_volume" for call in docker.calls)
    if broken == "docker down":
        assert docker.calls == [("status",)]


async def test_the_box_carries_the_app_id_to_the_tool_server(tmp_path, monkeypatch):
    checks(monkeypatch, ok())
    services, course, cls = setup(tmp_path, docker=FakeDocker(app_id="0123abcdef45"))
    _, done = await prepare(services, course, cls)
    assert ClassBox.read(Path(done.prep_dir) / "box.json").app_id == "0123abcdef45"


async def test_a_copy_of_the_app_never_sweeps_another_copys_docker(tmp_path):
    ours = FakeDocker(app_id="aaaaaaaaaaaa")
    theirs = FakeDocker(app_id="bbbbbbbbbbbb", shared=ours)  # another copy of the app, on the same Docker
    theirs.create_volume("coach-class-1-0123abcd-deps", "img")  # from a delivered class of the other copy
    theirs.create_volume("coach-class-2-89abcdef-work", "img", label="coach.prep=2-89abcdef")  # one of their preps
    theirs.create_volume("coach-class-2-89abcdef-deps", "img")
    ours.create_volume("coach-class-3-feedbeef-deps", "img")  # one of ours that was left behind
    ours.create_volume("coach-class-4-0badf00d-work", "img", label="coach.prep=4-0badf00d")
    services, _, _ = setup(tmp_path, docker=ours)
    await recover_preparations(services)
    await asyncio.gather(*services.background)
    assert set(ours.volumes) == {"coach-class-1-0123abcd-deps", "coach-class-2-89abcdef-work",
                                 "coach-class-2-89abcdef-deps"}


async def test_no_preparation_starts_while_the_startup_sweep_runs(tmp_path):
    docker = SlowStatus()
    docker.on_run = vitest_on_run()  # real checks: they create the verification volume
    services, course, cls = setup(tmp_path, docker=docker)
    await recover_preparations(services)  # Docker sweep runs in background, waiting for `docker info`
    with pytest.raises(PrepareRefused) as refused:
        start_preparation(services, course, cls, NEST)
    assert (refused.value.status_code, refused.value.detail) == (409, STARTING)
    assert STARTING == "The app is still checking Docker on startup: try again in a few seconds."
    assert services.store.get_class(cls.id).status == "pending" and PREPARE_KEY not in services.busy
    docker.gate.set()
    await asyncio.gather(*services.background)
    assert STARTUP_KEY not in services.busy
    _, done = await prepare(services, course, cls)  # after the sweep, it proceeds
    assert done.status == "ready" and f"coach-class-{done.prep_id}-deps" in docker.volumes


def test_the_app_recovers_at_startup_and_stops_at_shutdown(tmp_path, monkeypatch):
    services, course, cls = setup(tmp_path)
    services.store.begin_preparation(cls.id, f"{cls.id}-0123abcd", "d", STEP_SETUP)
    stopped = []

    async def stop(services_):
        stopped.append(services_)

    monkeypatch.setattr(main, "stop_preparations", stop)
    with TestClient(make_app(lambda: services)):
        assert services.store.get_class(cls.id).prep_error == INTERRUPTED
        assert stopped == []
    assert stopped == [services]


async def test_a_docker_failure_ends_in_failed_prep_and_cleans_up(tmp_path, monkeypatch):
    checks(monkeypatch)
    docker = FakeDocker()

    def broken(technology):
        docker.calls.append(("ensure_image", technology))
        raise DockerError("No se pudo construir la imagen de las clases: sin red")

    docker.ensure_image = broken
    services, course, cls = setup(tmp_path, docker=docker)
    _, done = await prepare(services, course, cls)
    assert (done.status, done.prep_error, done.folder) == (
        "failed_prep", "No se pudo construir la imagen de las clases: sin red", "")
    label, check = labels(done.prep_id)
    assert ("clean_labeled", label) in docker.calls and ("remove_volume", check) in docker.calls
    assert services.brain.agents == [] and not (tmp_path / "clases").exists()
    assert PREPARE_KEY not in services.busy


async def test_a_class_whose_course_is_gone_fails_with_the_reason(tmp_path, monkeypatch):
    checks(monkeypatch)
    services, course, cls = setup(tmp_path)
    services.store.begin_preparation(cls.id, "p", "d", STEP_SETUP)
    await preparation.run_preparation(services, course.id + 1, cls.id, "p")
    got = services.store.get_class(cls.id)
    assert got.status == "failed_prep" and got.prep_error == preparation.COURSE_GONE
    assert services.docker.calls == [] and services.brain.agents == []


async def test_approved_packages_widen_the_list_and_the_domains(tmp_path, monkeypatch):
    approvals = (ApprovedPackage("multer", "expressjs.com"), ApprovedPackage("left-pad", "github.com"),
                 ApprovedPackage("bullmq", "docs.bullmq.io"))
    packages = effective_packages(NEST, approvals)
    assert packages["multer"] is None and packages["left-pad"] is None and packages["typescript"] == "6"
    assert list(packages)[:len(NEST.packages)] == [p.name for p in NEST.packages]
    domains = effective_domains(NEST, approvals)
    assert domains == (*NEST.doc_domains, "expressjs.com")
    docs = package_docs(NEST, approvals)
    assert (docs["multer"], docs["left-pad"], docs["bullmq"], docs["typescript"]) == (
        "expressjs.com", None, "docs.bullmq.io", None)
    # Inside a preparation: the container, the Preparer, and its prompt.
    checks(monkeypatch, ok())
    services, course, cls = setup(tmp_path)
    for package in approvals:
        services.store.approve_package("nestjs", package.name, package.docs)
    _, done = await prepare(services, course, cls)
    box = ClassBox.read(Path(done.prep_dir) / "box.json")
    assert ("multer", None) in box.approved and ("left-pad", None) in box.approved
    agent = services.brain.agents[0]
    assert "expressjs.com" in agent.tools.doc_domains and "github.com" not in agent.tools.doc_domains
    assert "- multer (docs: expressjs.com)" in agent.system_prompt
    assert "- typescript\n" in agent.system_prompt and "(docs: 6)" not in agent.system_prompt


def test_the_command_log_skips_broken_lines_and_waits_for_partial_ones(tmp_path):
    path = tmp_path / "commands.jsonl"
    reader = CommandsLog(path)
    assert reader.read_new() == ([], 0)  # does not exist yet
    good = {"tool": "install", "detail": "multer", "exit_code": 0, "seconds": 1.0, "timed_out": False,
            "refused": False, "output": "ok", "at": "t"}
    with open(path, "w", encoding="utf-8", newline="\n") as log:
        log.write(json.dumps(good) + "\n" + "{broken\n" + "[1, 2]\n" + json.dumps({**good, "detail": "half"})[:20])
    entries, offset = reader.read_new()
    assert [(e.role, e.tool, e.detail) for e in entries] == [("preparer", "install", "multer")]
    reader.offset = offset
    with open(path, "a", encoding="utf-8", newline="\n") as log:
        log.write(json.dumps({**good, "detail": "half"})[20:] + "\n")
    entries, reader.offset = reader.read_new()
    assert [e.detail for e in entries] == ["half"]
    with open(path, "a", encoding="utf-8", newline="\n") as log:
        log.write(json.dumps({**good, "exit_code": "x", "output": "o" * 9000, "seconds": None}))
    assert reader.read_new()[0] == []  # without newline: may be half-written
    entry = reader.read_new(final=True)[0][0]  # final read takes it anyway
    assert entry.exit_code is None and entry.seconds == 0.0 and len(entry.output) == 500


async def test_preparation_wires_aws_recipe_service_into_box_compose_and_cleans_up(tmp_path, monkeypatch):
    aws_tech = load_technologies(TECHNOLOGIES_PATH)["aws"]
    checks(monkeypatch, ok(4))

    class AwsPreparer(Preparer):
        def __call__(self, system_prompt: str, text: str) -> str:
            reply = super().__call__(system_prompt, text)
            agent = self.brain.agents[-1]
            content = class_json(services=("aws",))
            for sec in content["sections"]:
                sec["sources"] = [{"title": "AWS", "url": "https://docs.aws.amazon.com/s3"}]
            (agent.tools.workdir / ".coach" / "class.json").write_text(json.dumps(content), encoding="utf-8")
            return reply

    docker = FakeDocker()
    preparer = AwsPreparer(DONE)
    services = make_services(tmp_path)
    services.docker = docker
    services.brain = preparer.brain = FakeBrain(preparer, agent_reads=["https://docs.aws.amazon.com/s3"])
    course = services.store.create_course("aws", "", True)
    course = services.store.replace_route(
        course.id, [NewClass("Upload file to S3", "Why", "new", ("https://docs.aws.amazon.com/s3",), ("aws",))]
    )
    cls = course.classes[0]
    start_preparation(services, course, cls, aws_tech)
    await services.preparations[cls.id]
    await asyncio.sleep(0)
    done = services.store.get_class(cls.id)

    assert done.status == "ready"
    assert any(call[0] == "ensure_service_image" and call[1].id == "aws" for call in docker.calls)
    box = ClassBox.read(Path(done.prep_dir) / "box.json")
    assert box.network == f"container:coach-class-{done.prep_id}-aws"
    assert box.extra_mounts == ((f"coach-class-{done.prep_id}-aws-cfg", "/home/node/.aws", True),)
    assert dict(box.env)["AWS_ENDPOINT_URL"] == "https://127.0.0.1:9297"
    compose = json.loads((Path(done.prep_dir) / "compose.yaml").read_text(encoding="utf-8"))
    assert compose["services"]["app"]["network_mode"] == "service:aws"
    assert compose["services"]["aws"]["image"] == docker.service_image_tag(aws_tech.services[0])
    assert f"coach-class-{done.prep_id}-aws-cfg" not in docker.volumes
    assert ("clean_labeled", f"coach.prep={done.prep_id}") in docker.calls
    assert not any(c == ("remove_volume", done.deps_volume) for c in docker.calls)


async def test_preparation_sets_neutral_activity_stages(tmp_path, monkeypatch):
    services, course, cls = setup(tmp_path, Preparer(DONE))
    seen_stages: list[str] = []
    orig_set_prep_step = services.store.set_prep_step

    def spy_step(class_id, prep_id, step):
        act = services.prep_activities.get(class_id)
        if act is not None:
            seen_stages.append(act.stage)
        return orig_set_prep_step(class_id, prep_id, step)

    services.store.set_prep_step = spy_step
    checks(monkeypatch, CheckResult(("bad",), 0, ()), ok(4))

    start_preparation(services, course, cls, NEST)
    await services.preparations[cls.id]
    await asyncio.sleep(0)

    # Capture final stage after delivery; also check stages recorded through set_prep_step.
    # Because spy runs before activity.set_stage inside set_step, final activity stage is "delivering".
    assert services.prep_activities[cls.id].stage == "delivering"
    assert "setup" in seen_stages
    assert "writing" in seen_stages
    assert "checking" in seen_stages
    assert "fixing" in seen_stages

