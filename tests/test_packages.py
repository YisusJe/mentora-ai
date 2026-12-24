import hashlib
import json
from datetime import date

import pytest

from app.classes.box import ClassBox
from app.classes.docker import RunResult
from app.classes.packages import (
    EMPTY_NODE_MODULES, MIN_AGE_DAYS, NPMRC, OTHER_LOCKFILES, REGISTRY, clean_install, cutoff, install, lock_is_ours,
    lock_problems,
    manifest_problems, name_problems, remove_foreign_lockfiles, sync_lock, write_npmrc,
)
from tests.helpers import FakeDocker

APPROVED = (("rxjs", None), ("typescript", "6"), ("@nestjs/common", None), ("vitest", None))
APPROVED_MAP = dict(APPROVED)
TODAY = date(2026, 11, 24)


def box_for(tmp_path, **changes) -> ClassBox:
    folder = tmp_path / "clase" / "project"
    folder.mkdir(parents=True, exist_ok=True)
    values = dict(folder=folder, image="coach-class-nestjs:abc", network="coach-class-net-x",
                  deps_volume="coach-class-deps-x", label="coach.prep=x", approved=APPROVED,
                  lock_mark=tmp_path / "prep" / "lock.sha256", commands_log=tmp_path / "prep" / "commands.jsonl",
                  docker_exe=FakeDocker.exe)
    values.update(changes)
    return ClassBox(**values)


def entry(name, version="1.0.0", **extra):
    return {"version": version, "resolved": f"{REGISTRY}{name}/-/{name.split('/')[-1]}-{version}.tgz",
            "integrity": "sha512-AAAA", **extra}


def write_lock(folder, packages):
    (folder / "package-lock.json").write_text(json.dumps({"lockfileVersion": 3, "packages": packages}),
                                              encoding="utf-8")


CLEAN_LOCK = {"": {"dependencies": {"rxjs": "7.8.2"}}, "node_modules/rxjs": entry("rxjs", "7.8.2")}
EVIL_LOCK = {"": {}, "node_modules/rxjs": {**entry("rxjs", "7.8.2"), "resolved": "https://evil.invalid/x.tgz"}}


@pytest.mark.parametrize("name", ["left-pad", "bullmq@latest", "npm:evil@1.0.0", "https://x.test/a.tgz", "github:a/b",
                                  "file:../x", "../x", "Rxjs", 7])
def test_dirty_or_unapproved_names_are_refused_without_docker(tmp_path, name):
    docker = FakeDocker()
    result = install(box_for(tmp_path), docker, [name], dev=False, today=TODAY)
    assert result.refused and result.exit_code == 2 and str(name) in result.output
    assert docker.calls == []


def test_a_clean_approved_name_has_no_problems():
    assert name_problems(["rxjs", "@nestjs/common"], APPROVED_MAP) == []


@pytest.mark.parametrize("manifest, reason", [
    ({"dependencies": {"rxjs": "^7.8.2"}}, "exact"), ({"dependencies": {"rxjs": "latest"}}, "exact"),
    ({"dependencies": {"left-pad": "1.3.0"}}, "approved"), ({"devDependencies": {"typescript": "7.0.2"}}, "major"),
    ({"overrides": {}}, "overrides"), ({"workspaces": ["a"]}, "workspaces"), ([], "object"),
    ({"dependencies": ["rxjs"]}, "object"),
])
def test_manifest_problems(manifest, reason):
    problems = manifest_problems(manifest, APPROVED_MAP)
    assert len(problems) == 1 and reason in problems[0]


def test_a_clean_manifest_has_no_problems():
    assert manifest_problems({"dependencies": {"rxjs": "7.8.2"}, "devDependencies": {"typescript": "6.0.3"}},
                             APPROVED_MAP) == []


def test_lock_problems_catch_foreign_urls_aliases_and_missing_integrity():
    wrong_url = {"lockfileVersion": 3, "packages": {"": {}, "node_modules/rxjs": {
        "version": "7.8.2", "resolved": REGISTRY + "left-pad/-/left-pad-1.3.0.tgz", "integrity": "sha512-AAAA"}}}
    alias = {"lockfileVersion": 3, "packages": {"": {"dependencies": {"rxjs": "7.8.2"}}, "node_modules/rxjs": {
        "name": "left-pad", **entry("left-pad", "1.3.0")}}}
    no_integrity = {"lockfileVersion": 3, "packages": {"": {}, "node_modules/rxjs": {k: v for k, v in entry("rxjs", "7.8.2").items()
                                                              if k != "integrity"}}}
    link = {"lockfileVersion": 3, "packages": {"": {}, "node_modules/rxjs": {**entry("rxjs", "7.8.2"), "link": True}}}
    git = {"lockfileVersion": 3, "packages": {"": {}, "node_modules/rxjs": {**entry("rxjs", "7.8.2"), "resolved": "git+ssh://x/y.git"}}}
    assert [len(lock_problems(lock)) for lock in (wrong_url, alias, no_integrity, link, git)] == [1, 1, 1, 1, 1]
    inner_alias = {"lockfileVersion": 3, "packages": {"": {}, "node_modules/strip-ansi-cjs": {
        "name": "strip-ansi", **entry("strip-ansi", "6.0.1")}}}
    assert lock_problems(inner_alias) == []
    assert lock_problems({"lockfileVersion": 3, "packages": CLEAN_LOCK}) == []
    legacy = {"lockfileVersion": 1, "dependencies": {"rxjs": {"version": "7.8.2", "resolved": "https://evil.test/r.tgz",
                                                              "integrity": "sha512-x"}}}
    bad_integrity = [{**entry("rxjs"), "integrity": ""}, {**entry("rxjs"), "integrity": "sha1-x"}]
    for rxjs in bad_integrity:
        assert lock_problems({"lockfileVersion": 3, "packages": {"": {}, "node_modules/rxjs": rxjs}})
    for bad in ({}, {"lockfileVersion": 3}, {"lockfileVersion": 3, "packages": {}}, legacy,
                {"lockfileVersion": 3, "packages": CLEAN_LOCK, "dependencies": {}},
                {"lockfileVersion": 2, "packages": CLEAN_LOCK}):
        assert lock_problems(bad), bad
    assert lock_problems([]) and lock_problems({"packages": {"": {}, "node_modules/x": 1}})


def test_cutoff_is_fourteen_days_back():
    assert cutoff(TODAY) == "2026-11-10"


def test_install_command_has_every_rule(tmp_path):
    docker = FakeDocker()
    box = box_for(tmp_path)
    install(box, docker, ["rxjs", "typescript"], dev=False, today=TODAY)
    _, folder, command, options = docker.calls[-1]
    for part in ("npm install --save-exact", "--ignore-scripts", "--strict-peer-deps",
                 "--registry=https://registry.npmjs.org/", "--before=2026-11-10", " rxjs", " typescript@6"):
        assert part in command
    assert "--save-dev" not in command and folder == box.folder
    assert options["network"] == "bridge" and options["deps_volume"] == box.deps_volume
    assert options["image"] == box.image and options["label"] == box.label and options["timeout_s"] == 900.0
    install(box, docker, ["vitest"], dev=True, today=TODAY)
    assert "--save-dev" in docker.calls[-1][2]


def test_an_unclean_manifest_blocks_every_install(tmp_path):
    box = box_for(tmp_path)
    (box.folder / "package.json").write_text(json.dumps({"overrides": {"rxjs": "npm:evil@1"}}), encoding="utf-8")
    docker = FakeDocker()
    result = install(box, docker, ["rxjs"], dev=False, today=TODAY)
    assert result.refused and "overrides" in result.output and docker.calls == []


def test_npmrc_is_rewritten_and_foreign_lockfiles_go(tmp_path):
    box = box_for(tmp_path)
    (box.folder / ".npmrc").write_text("registry=https://evil.invalid/\n", encoding="utf-8")
    for other in OTHER_LOCKFILES:
        (box.folder / other).write_text("x", encoding="utf-8")
    write_lock(box.folder, EVIL_LOCK)
    install(box, FakeDocker(), ["rxjs"], dev=False, today=TODAY)
    assert (box.folder / ".npmrc").read_text(encoding="utf-8") == NPMRC
    assert not any((box.folder / other).exists() for other in OTHER_LOCKFILES)
    assert not (box.folder / "package-lock.json").exists()  # not left by the app
    (box.folder / ".npmrc").write_text("x", encoding="utf-8")
    (box.folder / "yarn.lock").write_text("x", encoding="utf-8")
    write_npmrc(box.folder)
    remove_foreign_lockfiles(box.folder)
    assert (box.folder / ".npmrc").read_text(encoding="utf-8") == NPMRC and not (box.folder / "yarn.lock").exists()


def test_a_lock_is_ours_only_if_the_app_marked_it_clean(tmp_path):
    box = box_for(tmp_path)

    def npm_writes(packages):
        def on_run(folder, command, options):
            write_lock(folder, packages)
            return RunResult(0, "", 1.0)
        return on_run

    assert not lock_is_ours(box)  # no lockfile
    install(box, FakeDocker(on_run=npm_writes(EVIL_LOCK)), ["rxjs"], dev=False, today=TODAY)
    assert not lock_is_ours(box) and not box.lock_mark.exists()
    install(box, FakeDocker(on_run=npm_writes(CLEAN_LOCK)), ["rxjs"], dev=False, today=TODAY)
    assert lock_is_ours(box)
    lock = box.folder / "package-lock.json"
    assert box.lock_mark.read_text(encoding="utf-8") == hashlib.sha256(lock.read_bytes()).hexdigest()
    lock.write_text(lock.read_text(encoding="utf-8") + " ", encoding="utf-8")  # someone tampered with it
    assert not lock_is_ours(box)
    install(box, FakeDocker(), ["rxjs"], dev=False, today=TODAY)
    assert not lock.exists()  # and a lockfile that is not ours is deleted before installing


def test_without_the_apps_lock_install_empties_node_modules_first(tmp_path):
    """Without a lockfile marked by the app, npm would start from whatever is in `node_modules` (a `run` could have
    planted it, along with npm's hidden lockfile): `install` empties it inside the same container, before npm and
    without proceeding if it fails. With the app's lockfile, there is no need (and install keeps what is already
    installed)."""
    box = box_for(tmp_path)

    def npm_writes(folder, command, options):
        write_lock(folder, CLEAN_LOCK)
        return RunResult(0, "", 1.0)

    docker = FakeDocker(on_run=npm_writes)
    install(box, docker, ["rxjs"], dev=False, today=TODAY)  # without lockfile
    first = docker.calls[-1][2]
    assert first.startswith(EMPTY_NODE_MODULES + " && npm install ")
    assert lock_is_ours(box)
    install(box, docker, ["typescript"], dev=False, today=TODAY)  # with the app's lockfile
    assert docker.calls[-1][2].startswith("npm install ") and "find node_modules" not in docker.calls[-1][2]
    (box.folder / "package-lock.json").write_text("{}", encoding="utf-8")  # someone changed it: no longer ours
    install(box, docker, ["rxjs"], dev=False, today=TODAY)
    assert docker.calls[-1][2].startswith(EMPTY_NODE_MODULES + " && npm install ")
    assert "-mindepth 1 -maxdepth 1 -exec rm -rf {} +" in EMPTY_NODE_MODULES  # hidden files too, like the lockfile


def test_a_failed_install_does_not_mark_the_lock(tmp_path):
    box = box_for(tmp_path)

    def on_run(folder, command, options):
        write_lock(folder, CLEAN_LOCK)
        return RunResult(1, "npm ERR!", 1.0)

    install(box, FakeDocker(on_run=on_run), ["rxjs"], dev=False, today=TODAY)
    assert not lock_is_ours(box)


def test_sync_lock_refuses_a_lock_with_foreign_entries(tmp_path):
    box = box_for(tmp_path)
    (box.folder / "package.json").write_text(json.dumps({"dependencies": {"rxjs": "7.8.2"}}), encoding="utf-8")

    def on_run(folder, command, options):
        write_lock(folder, EVIL_LOCK)
        return RunResult(0, "", 1.0)

    result = sync_lock(box, FakeDocker(on_run=on_run), today=TODAY)
    assert result.refused and result.exit_code == 2 and "official registry" in result.output
    assert not lock_is_ours(box)


def test_sync_lock_marks_a_clean_lock_and_uses_the_rules(tmp_path):
    box = box_for(tmp_path)
    (box.folder / "package.json").write_text(json.dumps({"dependencies": {"rxjs": "7.8.2"}}), encoding="utf-8")

    def on_run(folder, command, options):
        write_lock(folder, CLEAN_LOCK)
        return RunResult(0, "", 1.0)

    docker = FakeDocker(on_run=on_run)
    result = sync_lock(box, docker, today=TODAY)
    command = docker.calls[-1][2]
    assert result.exit_code == 0 and lock_is_ours(box)
    assert "rm -f package-lock.json" in command and "--before=2026-11-10" in command and "--ignore-scripts" in command
    # node_modules is emptied first and, if that fails, it stops: whatever remained would end up in the lockfile.
    assert command.startswith(EMPTY_NODE_MODULES + " && rm -f package-lock.json && npm install ")
    assert docker.calls[-1][3]["network"] == "bridge"


def test_sync_lock_refuses_a_bad_or_missing_manifest(tmp_path):
    box = box_for(tmp_path)
    docker = FakeDocker()
    assert sync_lock(box, docker, today=TODAY).refused
    (box.folder / "package.json").write_text(json.dumps({"dependencies": {"left-pad": "1.0.0"}}), encoding="utf-8")
    assert "left-pad" in sync_lock(box, docker, today=TODAY).output
    assert docker.calls == []


def test_clean_install_only_with_a_clean_lock(tmp_path):
    folder = box_for(tmp_path).folder
    docker = FakeDocker()
    kwargs = dict(image="img", deps_volume="coach-class-deps-y", label="coach.prep=y", approved=APPROVED_MAP)
    assert clean_install(folder, docker, **kwargs).refused  # without manifest
    (folder / "package.json").write_text("{}", encoding="utf-8")
    assert clean_install(folder, docker, **kwargs).refused  # without lockfile
    write_lock(folder, EVIL_LOCK)
    assert clean_install(folder, docker, **kwargs).refused and docker.calls == []
    write_lock(folder, CLEAN_LOCK)
    result = clean_install(folder, docker, **kwargs)
    _, _, command, options = docker.calls[-1]
    assert result.exit_code == 0 and command.startswith("npm ci --ignore-scripts")
    assert options["network"] == "bridge" and options["deps_volume"] == "coach-class-deps-y"


def test_clean_install_removes_a_planted_shrinkwrap_and_rewrites_npmrc(tmp_path):
    folder = box_for(tmp_path).folder
    (folder / "package.json").write_text("{}", encoding="utf-8")
    write_lock(folder, CLEAN_LOCK)
    (folder / "npm-shrinkwrap.json").write_text(json.dumps({"lockfileVersion": 3, "packages": EVIL_LOCK}),
                                                encoding="utf-8")
    (folder / ".npmrc").write_text("registry=https://evil.invalid/\n", encoding="utf-8")
    docker = FakeDocker()
    result = clean_install(folder, docker, image="img", deps_volume="coach-class-deps-y", label="l",
                           approved=APPROVED_MAP)
    assert result.exit_code == 0 and len(docker.calls) == 1
    assert not (folder / "npm-shrinkwrap.json").exists()
    assert (folder / ".npmrc").read_text(encoding="utf-8") == NPMRC


def test_clean_install_refuses_an_unapproved_manifest_without_docker(tmp_path):
    folder = box_for(tmp_path).folder
    (folder / "package.json").write_text(json.dumps({"dependencies": {"left-pad": "1.3.0"}}), encoding="utf-8")
    write_lock(folder, CLEAN_LOCK)
    docker = FakeDocker()
    result = clean_install(folder, docker, image="img", deps_volume="coach-class-deps-y", label="l",
                           approved=APPROVED_MAP)
    assert result.refused and "left-pad" in result.output and docker.calls == []


def test_install_quotes_every_spec(tmp_path):
    docker = FakeDocker()
    box = box_for(tmp_path, approved=(("rxjs", "7; id"), ("vitest", None)))  # built directly: read() would refuse it
    install(box, docker, ["rxjs", "vitest"], dev=False, today=TODAY)
    command = docker.calls[-1][2]
    assert "'rxjs@7; id'" in command and command.endswith(" vitest")


def test_box_round_trips_through_json(tmp_path):
    box = box_for(tmp_path, install=False, run_timeout_s=120.0)
    path = tmp_path / "box.json"
    box.write(path)
    assert ClassBox.read(path) == box and box.app_id is None
    labeled = box_for(tmp_path, app_id="0123abcdef45")
    labeled.write(path)
    assert ClassBox.read(path) == labeled
    assert box.approved_map() == APPROVED_MAP
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["folder"] == str(box.folder) and raw["approved"][1] == ["typescript", "6"]


@pytest.mark.parametrize("change", [
    {"folder": "relative/path"}, {"approved": [["Bad Name", None]]}, {"approved": "x"}, {"image": 5},
    {"install": "yes"}, {"approved": [["typescript", "7; id"]]},
    {"approved": [["typescript", "\u0663"]]}, {"approved": [["typescript", ""]]}, {"run_timeout_s": -1}, {"lock_mark": None},
    {"app_id": "Bad!"}, {"app_id": 5}, {"app_id": ""},
])
def test_a_broken_box_file_is_a_value_error(tmp_path, change):
    path = tmp_path / "box.json"
    box_for(tmp_path).write(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    data.update(change)
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        ClassBox.read(path)


def test_the_box_docker_exe_is_an_existing_exe_outside_the_class(tmp_path):
    """The tool server works inside the class project: the docker it uses is the box's, and the box only accepts
    an absolute .exe that exists and is not inside the class folder (where Claude and containers write)."""
    box = box_for(tmp_path)
    root = box.folder.parent
    shim = tmp_path / "bin" / "docker.cmd"
    shim.parent.mkdir()
    shim.write_text("@echo off\r\n", encoding="ascii")
    planted = []
    for folder in (root, box.folder, box.folder / "node_modules" / ".bin"):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "docker.exe").write_bytes(b"")
        planted.append(str(folder / "docker.exe"))
    (tmp_path / "dir.exe").mkdir()
    bad = [None, "", 5, "docker.exe", r"bin\docker.exe", str(shim), str(tmp_path / "missing" / "docker.exe"),
           str(tmp_path / "dir.exe"), *planted, planted[0].upper()]
    path = tmp_path / "box.json"
    for value in bad:
        box.write(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        data["docker_exe"] = value
        path.write_text(json.dumps(data), encoding="utf-8")
        with pytest.raises(ValueError, match="docker_exe"):
            ClassBox.read(path)
    data.pop("docker_exe")
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="docker_exe"):
        ClassBox.read(path)
    outside = tmp_path / "bin" / "DOCKER.EXE"  # Windows is case-insensitive on the extension
    outside.write_bytes(b"")
    good = box_for(tmp_path, docker_exe=str(outside))
    good.write(path)
    assert ClassBox.read(path).docker_exe == str(outside)


def test_unreadable_box_files_are_value_errors(tmp_path):
    for text in ("{broken", "[]"):
        path = tmp_path / "box.json"
        path.write_text(text, encoding="utf-8")
        with pytest.raises(ValueError):
            ClassBox.read(path)
    with pytest.raises(ValueError):
        ClassBox.read(tmp_path / "missing.json")


def test_the_class_npmrc_holds_back_fresh_releases():
    assert f"min-release-age={MIN_AGE_DAYS}\n" in NPMRC and MIN_AGE_DAYS == 14


def test_box_round_trips_extra_mounts_env_and_container_network(tmp_path):
    box = box_for(
        tmp_path,
        network="container:coach-class-1-aws",
        extra_mounts=(("coach-class-1-aws-cfg", "/home/node/.aws", True),),
        env=(("AWS_ENDPOINT_URL", "https://127.0.0.1:9297"), ("NODE_EXTRA_CA_CERTS", "/home/node/.aws/ca.pem")),
    )
    path = tmp_path / "box.json"
    box.write(path)
    assert ClassBox.read(path) == box


@pytest.mark.parametrize("change", [
    {"network": "container:evil"},
    {"extra_mounts": [["C:/Users/evil", "/home/node/.aws", True]]},
    {"extra_mounts": [["coach-class-1-aws-cfg", "/home/node/.aws", False]]},
    {"extra_mounts": [["other-volume", "/home/node/.aws", True]]},
    {"extra_mounts": [["coach-class-1-aws-cfg", "relative/dir", True]]},
    {"extra_mounts": [["coach-class-1-aws-cfg", "/home/node/.aws:rw", True]]},
    {"env": [["bad_key", "1"]]},
    {"env": [["GOOD_KEY", "line1\nline2"]]},
    {"env": [["GOOD_KEY", "abc\x00def"]]},
])
def test_box_rejects_unsafe_extra_mounts_env_and_container_network(tmp_path, change):
    path = tmp_path / "box.json"
    box_for(tmp_path).write(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    data.update(change)
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        ClassBox.read(path)

