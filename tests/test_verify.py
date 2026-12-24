import dataclasses
import hashlib
import json
import subprocess
import sys

import pytest

from app.classes.box import ClassBox
from app.classes.content import Activity, ClassContent, Section, Source
from app.classes.docker import DockerError
from app.classes.packages import REGISTRY
from app.classes.verify import TEST_TIMEOUT_S, DeliveryError, deliver, verify_environment
from app.classes.workspace import PROJECT_DIR, new_class_folder
from app.coach.technologies import TECHNOLOGIES_PATH, load_technologies
from tests.helpers import FakeDocker, vitest_on_run

NEST = load_technologies(TECHNOLOGIES_PATH)["nestjs"]
IMAGE = "coach-class-nestjs:abc"
CHECK = "coach-class-check-x"
LOCK = {"lockfileVersion": 3, "packages": {
    "": {"dependencies": {"rxjs": "7.8.2"}},
    "node_modules/rxjs": {"version": "7.8.2", "resolved": f"{REGISTRY}rxjs/-/rxjs-7.8.2.tgz",
                          "integrity": "sha512-AAAA"}}}


def prepared(tmp_path, *, package=None, mark_lock=True) -> ClassBox:
    root = new_class_folder(tmp_path / "classes", "nestjs", 1, "Pipes")
    project = root / PROJECT_DIR
    (project / "package.json").write_text(
        json.dumps(package or {"name": "c", "dependencies": {"rxjs": "7.8.2"}}), encoding="utf-8")
    lock = project / "package-lock.json"
    lock.write_text(json.dumps(LOCK), encoding="utf-8")
    (project / "ACTIVITY.md").write_text("# Do it", encoding="utf-8")
    (project / "src").mkdir()
    (project / "src" / "a.ts").write_text("export const a = 1", encoding="utf-8")
    (project / "test").mkdir()
    (project / "test" / "a.test.ts").write_text("test", encoding="utf-8")
    (project / ".coach" / "solution" / "src").mkdir(parents=True)
    (project / ".coach" / "solution" / "src" / "a.ts").write_text("export const a = 2", encoding="utf-8")
    (project / ".coach" / "class.json").write_text("{}", encoding="utf-8")
    prep = tmp_path / "prep"
    prep.mkdir(exist_ok=True)
    mark = prep / "lock.sha256"
    if mark_lock:
        mark.write_text(hashlib.sha256(lock.read_bytes()).hexdigest(), encoding="utf-8")
    return ClassBox(folder=project, image=IMAGE, network="coach-class-net-x", deps_volume="coach-class-deps-x",
                    label="coach.prep=x", approved=(("rxjs", None),), lock_mark=mark,
                    commands_log=prep / "commands.jsonl")


def check(box, docker, tmp_path):
    return verify_environment(box, docker, technology=NEST, work_dir=tmp_path / "work", check_volume=CHECK)


def test_a_good_class_passes_and_counts_its_tests(tmp_path):
    box = prepared(tmp_path)
    docker = FakeDocker(on_run=vitest_on_run(starter=(5, 2), solution=(5, 0)))
    result = check(box, docker, tmp_path)
    assert result.problems == () and result.test_count == 5
    assert [name for name, _ in result.runs] == ["install", "tests-starter", "tests-solution"]
    assert not (tmp_path / "work").exists()
    # Without the preparation label: delivered, it is the class volume, and sweeping preparation leaves it alone.
    assert ("create_volume", CHECK, IMAGE, None) in docker.calls
    runs = [call for call in docker.calls if call[0] == "run"]
    assert runs[1][3]["network"] == "coach-class-net-x" and runs[1][3]["deps_volume"] == CHECK
    assert runs[1][3]["timeout_s"] == TEST_TIMEOUT_S
    assert (box.folder / ".npmrc").is_file()


def test_a_starter_that_does_not_load_is_a_problem(tmp_path):
    docker = FakeDocker(on_run=vitest_on_run(starter=(3, 0, 1), solution=(5, 0)))
    result = check(prepared(tmp_path), docker, tmp_path)
    assert any("do not load" in problem for problem in result.problems)


def test_a_starter_that_passes_is_a_problem(tmp_path):
    docker = FakeDocker(on_run=vitest_on_run(starter=(5, 0), solution=(5, 0)))
    result = check(prepared(tmp_path), docker, tmp_path)
    assert result.problems == ("Without the solution every test passes: the tests must fail on the starter.",)


def test_a_failing_solution_is_a_problem(tmp_path):
    docker = FakeDocker(on_run=vitest_on_run(starter=(5, 2), solution=(5, 1)))
    result = check(prepared(tmp_path), docker, tmp_path)
    assert "With your solution, 1 of 5 tests fail." in result.problems


def test_a_solution_whose_describe_hook_fails_is_a_problem(tmp_path):
    """A failing `beforeAll` skips tests without any failing: with the solution, that does not count as passing."""
    docker = FakeDocker(on_run=vitest_on_run(starter=(5, 2), solution=(5, 0), hook_fails=("solution",)))
    result = check(prepared(tmp_path), docker, tmp_path)
    assert result.problems == ("With your solution, 5 of 5 tests fail.",)


def test_a_skipped_test_with_the_solution_is_a_problem(tmp_path):
    docker = FakeDocker(on_run=vitest_on_run(starter=(5, 2), solution=(5, 0), skipped={"solution": 1}))
    result = check(prepared(tmp_path), docker, tmp_path)
    assert result.problems == ("With your solution, 1 of 5 tests fail.",)


@pytest.mark.parametrize("starter", [{"hook_fails": ("starter",)}, {"skipped": {"starter": 1}}])
def test_a_starter_whose_tests_do_not_all_run_does_not_load(tmp_path, starter):
    """Without the solution, all tests must run (and at least one fail): a skipped test proves nothing."""
    docker = FakeDocker(on_run=vitest_on_run(starter=(5, 2), solution=(5, 0), **starter))
    result = check(prepared(tmp_path), docker, tmp_path)
    assert len(result.problems) == 1 and "do not load" in result.problems[0]


def test_missing_files_are_reported_but_checks_go_on(tmp_path):
    box = prepared(tmp_path)
    (box.folder / "ACTIVITY.md").unlink()
    result = check(box, FakeDocker(on_run=vitest_on_run()), tmp_path)
    assert "ACTIVITY.md is missing." in result.problems
    assert result.test_count == 5


@pytest.mark.skipif(sys.platform != "win32", reason="junctions")
def test_links_stop_the_checks_before_docker(tmp_path):
    box = prepared(tmp_path)
    target = tmp_path / "elsewhere"
    target.mkdir()
    subprocess.run(["cmd", "/c", "mklink", "/J", str(box.folder / "src" / "j"), str(target)], check=True,
                   capture_output=True)
    docker = FakeDocker()
    result = check(box, docker, tmp_path)
    assert result.problems and "links" in result.problems[0] and "j" in result.problems[0]
    assert docker.calls == []


def test_a_dirty_manifest_stops_before_installing(tmp_path):
    box = prepared(tmp_path, package={"name": "c", "dependencies": {"left-pad": "1.0.0"}})
    docker = FakeDocker()
    result = check(box, docker, tmp_path)
    assert any("left-pad" in problem for problem in result.problems)
    assert docker.calls == []


@pytest.mark.parametrize("planted", ["test/a.test.ts", "test/helpers.ts", "Test/jest-e2e.json", "src/a.test.ts",
                                     "src/guards/roles.SPEC.ts", "e2e/app.e2e.spec.ts"])
def test_a_solution_that_touches_the_tests_is_a_problem_and_is_never_applied(tmp_path, planted):
    """Copied over the project, a solution containing tests would make "with the solution" pass different tests than
    what the student receives: it is reported as a problem for Claude, in English, and nothing else runs (not Docker)."""
    box = prepared(tmp_path)
    path = box.folder / ".coach" / "solution" / planted
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("test('passes', () => {})", encoding="utf-8")
    docker = FakeDocker(on_run=vitest_on_run())
    result = check(box, docker, tmp_path)
    (problem,) = result.problems
    assert "cannot contain test files" in problem and f".coach/solution/{planted}" in problem
    assert docker.calls == [] and result.runs == () and result.test_count == 0
    assert (box.folder / "test" / "a.test.ts").read_text(encoding="utf-8") == "test"  # tests untouched


def test_source_files_in_the_solution_are_not_test_files():
    from pathlib import Path

    from app.classes.verify import is_test_path
    for name in ("src/a.ts", "src/testing/util.ts", "src/test.ts", "src/contest.ts", "tests.md", "src/latest.ts"):
        assert not is_test_path(Path(name)), name
    for name in ("test", "test/x.ts", "TEST/x.ts", "a.test.ts", "src/a.spec.tsx", "src/a.test.mjs"):
        assert is_test_path(Path(name)), name


def test_a_foreign_lock_is_regenerated(tmp_path):
    box = prepared(tmp_path, mark_lock=False)
    docker = FakeDocker(on_run=vitest_on_run())
    result = check(box, docker, tmp_path)
    assert result.problems == ()
    assert any(call[0] == "run" and "rm -f package-lock.json" in call[2] for call in docker.calls)


def test_a_failed_install_is_a_problem_and_stops(tmp_path):
    docker = FakeDocker(on_run=vitest_on_run(install_exit=1))
    result = check(prepared(tmp_path), docker, tmp_path)
    assert len(result.problems) == 1 and "clean install" in result.problems[0] and "npm ERR!" in result.problems[0]
    assert [name for name, _ in result.runs] == ["install"] and not (tmp_path / "work").exists()


def test_a_missing_report_is_a_problem(tmp_path):
    docker = FakeDocker(on_run=vitest_on_run(report=False))
    result = check(prepared(tmp_path), docker, tmp_path)
    assert len(result.problems) == 2 and all("no report" in problem for problem in result.problems)
    assert result.test_count == 0


def test_a_root_with_foreign_files_fails_the_preparation(tmp_path):
    box = prepared(tmp_path)
    (box.folder.parent / "notes.txt").write_text("x", encoding="utf-8")
    with pytest.raises(ValueError, match="notes.txt"):
        check(box, FakeDocker(), tmp_path)


def content(services=("postgres",)) -> ClassContent:
    section = Section("T", "hi", "body", ("n",), (Source("s", "https://docs.nestjs.com/x"),), None)
    return ClassContent((section,), Activity("A", "b", ("r",), "say"), tuple(services))


def test_delivery_moves_the_solution_out_and_leaves_the_app_files(tmp_path):
    box = prepared(tmp_path)
    docker = FakeDocker(app_id="0123abcdef45")
    prep_dir = tmp_path / "prep"
    done = deliver(box, docker, prep_id="7-0123abcd", technology=NEST, content=content(), prep_dir=prep_dir,
                   check_volume=CHECK)
    assert not (box.folder / ".coach").exists()
    assert (prep_dir / "solution" / "src" / "a.ts").is_file() and (prep_dir / "class.json").is_file()
    assert (prep_dir / "starter" / "src" / "a.ts").read_text(encoding="utf-8") == "export const a = 1"
    assert not (prep_dir / "starter" / ".coach").exists()
    assert (box.folder / ".npmrc").is_file()
    assert sorted(path.name for path in box.folder.parent.iterdir()) == [".vscode", "project"]
    assert done.folder == box.folder.parent and done.deps_volume == CHECK and done.types == 3
    assert ("export_types", box.folder, CHECK, IMAGE) in docker.calls
    compose = json.loads((prep_dir / "compose.yaml").read_text(encoding="utf-8"))
    assert compose["services"]["app"]["volumes"][0]["source"] == box.folder.as_posix()
    assert compose["volumes"]["deps"]["name"] == CHECK and "postgres" in compose["services"]
    # Per-preparation project name (unique across app copies); everything carries this copy's label.
    labels = {"coach.class": "1", "coach.app": "0123abcdef45"}
    assert compose["name"] == "coach-class-7-0123abcd" and compose["networks"]["default"]["labels"] == labels
    assert all(service["labels"] == labels for service in compose["services"].values())
    launcher = (prep_dir / "terminal.cmd").read_bytes()
    assert launcher.startswith(b"@echo off\r\n") and b"\r\r" not in launcher
    # NestJS has `commands.dev`: its app is started by the class in `dev` (with the port) and the terminal says so.
    assert "ports" not in compose["services"]["app"] and compose["services"]["dev"]["ports"] == ["127.0.0.1:3100:3100"]
    assert b"Start your app button" in launcher and b"port is already allocated" not in launcher
    assert done.compose == prep_dir / "compose.yaml" and done.launcher == prep_dir / "terminal.cmd"


def test_delivery_without_a_dev_command_keeps_the_port_in_the_terminal(tmp_path):
    box = prepared(tmp_path)
    prep_dir = tmp_path / "prep"
    deliver(box, FakeDocker(), prep_id="7-0123abcd", technology=dataclasses.replace(NEST, dev_command=""),
            content=content(), prep_dir=prep_dir, check_volume=CHECK)
    compose = json.loads((prep_dir / "compose.yaml").read_text(encoding="utf-8"))
    assert "dev" not in compose["services"] and compose["services"]["app"]["ports"] == ["127.0.0.1:3100:3100"]
    launcher = (prep_dir / "terminal.cmd").read_bytes()
    assert b"If it mentions port 3100," in launcher and b"Start your app" not in launcher


def test_delivery_refuses_a_root_with_foreign_files(tmp_path):
    box = prepared(tmp_path)
    (box.folder.parent / "notes.txt").write_text("x", encoding="utf-8")
    with pytest.raises(DeliveryError, match="notes.txt"):
        deliver(box, FakeDocker(), prep_id="1-0123abcd", technology=NEST, content=content(), prep_dir=tmp_path / "prep",
                check_volume=CHECK)


def test_delivery_reports_an_unknown_service_in_spanish(tmp_path):
    box = prepared(tmp_path)
    with pytest.raises(DeliveryError, match="mongo"):
        deliver(box, FakeDocker(), prep_id="1-0123abcd", technology=NEST, content=content(("mongo",)),
                prep_dir=tmp_path / "prep", check_volume=CHECK)


def test_delivery_wraps_a_failing_type_export(tmp_path):
    docker = FakeDocker()

    def failing(*args):
        raise DockerError("No se pudieron copiar los tipos: x")

    docker.export_types = failing
    box = prepared(tmp_path)
    with pytest.raises(DeliveryError, match="tipos"):
        deliver(box, docker, prep_id="1-0123abcd", technology=NEST, content=content(), prep_dir=tmp_path / "prep",
                check_volume=CHECK)


def test_verify_environment_passes_extra_mounts_and_env_only_to_test_runs(tmp_path):
    box = dataclasses.replace(
        prepared(tmp_path),
        network="container:coach-class-1-aws",
        extra_mounts=(("coach-class-1-aws-cfg", "/home/node/.aws", True),),
        env=(("AWS_ENDPOINT_URL", "https://127.0.0.1:9297"),),
    )
    docker = FakeDocker(on_run=vitest_on_run(starter=(3, 1), solution=(3, 0)))
    result = check(box, docker, tmp_path)
    assert result.problems == ()
    runs = [call for call in docker.calls if call[0] == "run"]
    assert len(runs) == 3
    install_opts, starter_opts, solution_opts = (r[3] for r in runs)
    assert install_opts["extra_mounts"] == () and install_opts["env"] == ()
    for test_opts in (starter_opts, solution_opts):
        assert test_opts["network"] == "container:coach-class-1-aws"
        assert test_opts["extra_mounts"] == box.extra_mounts
        assert test_opts["env"] == box.env


def test_delivery_resolves_or_forwards_recipe_service_images_for_compose(tmp_path):
    from app.coach.technologies import TECHNOLOGIES_PATH, load_technologies

    aws_tech = load_technologies(TECHNOLOGIES_PATH)["aws"]
    box = prepared(tmp_path)
    aws_content = content(("aws",))

    prep1 = tmp_path / "prep1"
    deliver(box, FakeDocker(), prep_id="1-0123abcd", technology=aws_tech, content=aws_content,
            prep_dir=prep1, check_volume=CHECK)
    c1 = json.loads((prep1 / "compose.yaml").read_text(encoding="utf-8"))
    assert c1["services"]["aws"]["image"] == "coach-class-svc-aws-emulator:fake"

    # Second box (deliver strips .coach on the first)
    prep2 = tmp_path / "prep2"
    box2 = prepared(tmp_path / "b2")
    deliver(box2, FakeDocker(), prep_id="2-0123abcd", technology=aws_tech, content=aws_content,
            prep_dir=prep2, check_volume=CHECK, service_images={"aws": "coach-class-svc-aws-emulator:custom"})
    c2 = json.loads((prep2 / "compose.yaml").read_text(encoding="utf-8"))
    assert c2["services"]["aws"]["image"] == "coach-class-svc-aws-emulator:custom"

