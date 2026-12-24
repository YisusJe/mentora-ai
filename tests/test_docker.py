import shutil
import sys

import pytest

from app.classes import docker as dk
from app.classes.docker import DOCKER_DOWN, NO_DOCKER, NOT_AN_EXE, DockerCli, DockerError, ExecResult
from app.coach.technologies import TECHNOLOGIES_PATH, Service, load_technologies


class RecordingDocker(DockerCli):
    def __init__(self, results=None, app_id=None):
        super().__init__(exe=r"C:\Docker\docker.exe", app_id=app_id)
        self.calls, self.results = [], dict(results or {})

    def _exec(self, argv, timeout_s):
        self.calls.append(argv[1:])  # without the exe
        return self.results.get(argv[1], ExecResult(0, "", False))


def test_run_is_hardened_and_sees_only_the_class(tmp_path):
    folder = tmp_path / "clase" / "project"
    (folder / ".vscode").mkdir(parents=True)
    (folder / ".claude").mkdir()
    docker = RecordingDocker()
    docker.run(folder, "npm test", image="img", network="coach-class-net1", label="coach.prep=p1", deps_volume="coach-class-vol1",
               env=(("A", "1"),), timeout_s=30)
    argv = docker.calls[-1]
    for part in ("--rm", "--cap-drop", "ALL", "no-new-privileges", "--pids-limit", "--memory", "node",
                 "coach.prep=p1", dk.CLASS_LABEL, "A=1"):
        assert part in argv
    assert argv[argv.index("--network") + 1] == "coach-class-net1"
    mounts = [argv[i + 1] for i, part in enumerate(argv) if part == "-v"]
    assert mounts == [f"{folder}:/workspace", "coach-class-vol1:/workspace/node_modules"]  # no submounts
    assert argv[-4:] == ["img", "sh", "-lc", "npm test"]
    assert (folder / "node_modules").is_dir()
    assert not any(a.startswith(("HOME=", "PATH=", "USERPROFILE=")) for a in argv)


def test_run_mounts_the_extra_mounts_and_needs_an_existing_absolute_folder(tmp_path):
    docker = RecordingDocker()
    docker.run(tmp_path, "ls", image="img", network="coach-class-n", label=None,
               extra_mounts=((str(tmp_path / "x"), "/x", True), ("/y", "/yy", False)), timeout_s=5)
    argv = docker.calls[-1]
    assert f"{tmp_path / 'x'}:/x:ro" in argv and "/y:/yy" in argv
    assert dk.CLASS_LABEL in argv and "coach.prep" not in " ".join(argv)
    for bad in (tmp_path / "no-existe", "relativa"):
        with pytest.raises(ValueError):
            docker.run(bad, "ls", image="img", network="coach-class-n", label=None, timeout_s=5)


def test_read_only_mounts_the_folder_read_only(tmp_path):
    docker = RecordingDocker()
    docker.run(tmp_path, "ls", image="img", network=dk.INTERNET, label="coach.prep=p1", read_only=True, timeout_s=5)
    argv = docker.calls[-1]
    assert f"{tmp_path}:/workspace:ro" in argv
    assert not (tmp_path / "node_modules").exists()  # not created without a dependency volume


def test_a_command_that_times_out_kills_its_container(tmp_path):
    docker = RecordingDocker({"run": ExecResult(-1, "", True)})
    result = docker.run(tmp_path, "sleep 60", image="img", network="coach-class-n", label=None, timeout_s=1)
    assert result.timed_out
    name = docker.calls[0][docker.calls[0].index("--name") + 1]
    assert name.startswith("coach-class-run-")
    assert docker.calls[-1] == ["kill", name]


def test_status_explains_what_is_wrong(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert DockerCli().status() == NO_DOCKER
    with pytest.raises(DockerError, match="Docker Desktop"):
        _ = DockerCli().exe
    assert RecordingDocker({"info": ExecResult(1, "error", False)}).status() == DOCKER_DOWN
    assert RecordingDocker({"info": ExecResult(-1, "", True)}).status() == DOCKER_DOWN
    assert RecordingDocker({"info": ExecResult(0, "29.7.2", False)}).status() is None


def test_the_exe_is_resolved_once_and_absolute(monkeypatch, tmp_path):
    fake = tmp_path / "docker.exe"
    fake.write_text("")
    monkeypatch.setattr(shutil, "which", lambda name: str(fake))
    docker = DockerCli()
    first = docker.exe
    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert docker.exe == first and first == str(fake.resolve())


@pytest.mark.skipif(sys.platform != "win32", reason="only cmd.exe on Windows executes .cmd files")
def test_a_docker_that_is_not_an_exe_is_never_run(monkeypatch, tmp_path):
    """`shutil.which` also returns `.cmd` or `.bat` (and on Windows checks the working directory first): `cmd.exe` would
    execute those, so they are never used, whether discovered or passed in."""
    shim = tmp_path / "docker.cmd"
    shim.write_text("@echo off\r\n", encoding="ascii")
    monkeypatch.setattr(shutil, "which", lambda name: str(shim))
    found = DockerCli()
    with pytest.raises(DockerError, match=r"\.exe"):
        _ = found.exe
    assert found.status() == NOT_AN_EXE.format(path=str(shim.resolve()))
    launched = []

    class Recording(DockerCli):
        def _exec(self, argv, timeout_s):
            launched.append(argv)
            return ExecResult(0, "", False)

    for docker in (Recording(), Recording(exe=str(shim)), Recording(exe=r"C:\Docker\docker.bat")):
        with pytest.raises(DockerError, match=r"\.exe"):
            docker.run(tmp_path, "true", image="img", network="none", label=None, timeout_s=5)
    assert launched == []
    assert Recording(exe=r"C:\Docker\DOCKER.EXE").exe == r"C:\Docker\DOCKER.EXE"  # case-insensitive extension


def test_the_image_is_built_once_from_the_app_dockerfile():
    nest = load_technologies(TECHNOLOGIES_PATH)["nestjs"]
    docker = RecordingDocker({"image": ExecResult(1, "", False)})
    text = docker.dockerfile(nest)
    assert text.startswith("FROM node:24-bookworm-slim") and "procps" in text
    assert "--no-install-recommends" in text and "rm -rf /var/lib/apt/lists/*" in text
    tag = docker.image_tag(nest)
    assert tag == docker.image_tag(nest) and tag.startswith("coach-class-nestjs:")
    assert docker.ensure_image(nest) == tag
    assert docker.calls[0] == ["image", "inspect", tag] and docker.calls[1][0] == "build"
    assert tag in docker.calls[1] and dk.CLASS_LABEL in docker.calls[1]
    ok = RecordingDocker()
    assert ok.ensure_image(nest) == tag
    assert all(call[0] != "build" for call in ok.calls)


def test_a_failed_build_is_an_error_in_spanish():
    nest = load_technologies(TECHNOLOGIES_PATH)["nestjs"]
    docker = RecordingDocker({"image": ExecResult(1, "", False), "build": ExecResult(1, "sin red", False)})
    with pytest.raises(DockerError, match="Could not build the class image: sin red"):
        docker.ensure_image(nest)


def test_names_and_labels_are_checked(tmp_path):
    docker = RecordingDocker()
    for bad in ("a b", "-x", ""):
        with pytest.raises(ValueError):
            docker.create_network(bad, "coach.prep=p1")
        with pytest.raises(ValueError):
            docker.create_network("net", bad)
        with pytest.raises(ValueError):
            docker.create_volume(bad, "img")
        with pytest.raises(ValueError):
            docker.remove_volume(bad)
        with pytest.raises(ValueError):
            docker.clean_labeled(bad)
        with pytest.raises(ValueError):
            docker.run(tmp_path, "ls", image="img", network=bad, label=None, timeout_s=1)
        with pytest.raises(ValueError):
            docker.run(tmp_path, "ls", image="img", network="coach-class-n", label=bad or "x y", timeout_s=1)
        with pytest.raises(ValueError):
            docker.run(tmp_path, "ls", image="img", network="coach-class-n", label=None, deps_volume=bad, timeout_s=1)
    assert docker.calls == []


def test_only_coach_class_names_are_touched(tmp_path):
    docker = RecordingDocker()
    for foreign in ("redis", "compose-db", "coach-classx", "legacy-class-foo"):
        with pytest.raises(ValueError):
            docker.create_network(foreign, "coach.prep=p1")
        with pytest.raises(ValueError):
            docker.remove_network(foreign)
        with pytest.raises(ValueError):
            docker.create_volume(foreign, "img")
        with pytest.raises(ValueError):
            docker.remove_volume(foreign)
        with pytest.raises(ValueError):
            docker.clone_volume("coach-class-a", foreign, "img")
        with pytest.raises(ValueError):
            docker.clone_volume(foreign, "coach-class-b", "img")
        with pytest.raises(ValueError):
            docker.start_services("coach-class-n", (), "coach.prep=p1", foreign)
        with pytest.raises(ValueError):
            docker.run(tmp_path, "ls", image="img", network=foreign, label=None, timeout_s=1)
        with pytest.raises(ValueError):
            docker.run(tmp_path, "ls", image="img", network="coach-class-n", label=None, deps_volume=foreign, timeout_s=1)
    assert docker.calls == []
    docker.run(tmp_path, "ls", image="img", network="none", label=None, timeout_s=1)
    docker.run(tmp_path, "ls", image="img", network=dk.INTERNET, label=None, timeout_s=1)


def test_helper_containers_have_coach_class_names(tmp_path):
    docker = RecordingDocker({"run": ExecResult(0, "3", False)})
    docker.create_volume("coach-class-v", "img")
    docker.clone_volume("coach-class-v", "coach-class-w", "img")
    docker.export_types(tmp_path, "coach-class-v", "img")
    for call in docker.calls:
        if call[0] == "run":
            assert call[call.index("--name") + 1].startswith("coach-class-helper-")


def test_exec_keeps_only_the_tail_of_a_large_output():
    import sys
    done = DockerCli(exe="x")._exec([sys.executable, "-c", "print('x'*3000000); print('FIN')"], 30)
    assert done.code == 0 and not done.timed_out
    assert len(done.output) == dk.MAX_OUTPUT_CHARS and done.output.endswith("FIN" + chr(10))


def test_exec_never_waits_forever_on_a_pipe_a_child_keeps_open(monkeypatch):
    import sys
    import time
    monkeypatch.setattr(dk, "PIPE_WAIT_S", 1)
    code = ("import subprocess, sys, time; "
            "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(6)']); time.sleep(60)")
    started = time.monotonic()
    done = DockerCli(exe="x")._exec([sys.executable, "-c", code], 1)
    assert done.timed_out and time.monotonic() - started < 5


def test_create_network_is_internal_labeled_and_idempotent():
    docker = RecordingDocker({"network": ExecResult(1, "network with name x already exists", False)})
    docker.create_network("coach-class-net1", "coach.prep=p1")
    argv = docker.calls[0]
    assert argv[:3] == ["network", "create", "--internal"] and "coach.prep=p1" in argv and dk.CLASS_LABEL in argv
    with pytest.raises(DockerError):
        RecordingDocker({"network": ExecResult(1, "boom", False)}).create_network("coach-class-net1", "coach.prep=p1")


def test_services_join_the_network_with_their_alias_and_env():
    docker = RecordingDocker()
    services = (Service("postgres", "postgres:16-alpine", 5432, (("POSTGRES_PASSWORD", "coach"),)),
                Service("redis", "redis:8-alpine", 6379, ()))
    docker.start_services("coach-class-net1", services, "coach.prep=p1", "coach-class-p1")
    first, second = docker.calls
    assert first[:2] == ["run", "-d"] and first[first.index("--name") + 1] == "coach-class-p1-postgres"
    assert first[first.index("--network") + 1] == "coach-class-net1" and first[first.index("--network-alias") + 1] == "postgres"
    assert "POSTGRES_PASSWORD=coach" in first and "coach.prep=p1" in first and dk.CLASS_LABEL in first
    assert first[-1] == "postgres:16-alpine" and second[-1] == "redis:8-alpine" and "-e" not in second


def test_create_volume_labels_both_the_volume_and_the_chown_container():
    docker = RecordingDocker()
    docker.create_volume("coach-class-vol1", "img", "coach.prep=p1")
    volume, chown = docker.calls
    assert volume[:2] == ["volume", "create"] and "coach.prep=p1" in volume and volume[-1] == "coach-class-vol1"
    assert "none" in chown and "node:node" in chown and "coach.prep=p1" in chown and "coach-class-vol1:/deps" in chown
    docker.calls.clear()
    docker.create_volume("coach-class-vol2", "img")
    assert all(dk.CLASS_LABEL in call for call in docker.calls)


def test_clone_volume_uses_no_network():
    docker = RecordingDocker({"run": ExecResult(0, "12\n", False)})
    docker.clone_volume("coach-class-a", "coach-class-b", "img")
    assert docker.calls[0] == ["volume", "rm", "-f", "coach-class-b"] and dk.CLASS_LABEL in docker.calls[1]
    assert "none" in docker.calls[-1] and "coach-class-a:/from:ro" in docker.calls[-1]


def test_clone_volume_can_carry_custom_label():
    from tests.helpers import FakeDocker
    docker = RecordingDocker({"run": ExecResult(0, "12\n", False)})
    docker.clone_volume("coach-class-a", "coach-class-b", "img", label="coach.eval=1-abcd1234")
    assert "label=coach.eval=1-abcd1234" not in docker.calls[1]
    assert "--label" in docker.calls[1] and "coach.eval=1-abcd1234" in docker.calls[1]
    assert "--label" in docker.calls[-1] and "coach.eval=1-abcd1234" in docker.calls[-1]

    fake = FakeDocker()
    fake.create_volume("coach-class-a", "img")
    fake.clone_volume("coach-class-a", "coach-class-b", "img", label="coach.eval=1-abcd1234")
    assert fake.clean_labeled("coach.eval=1-abcd1234") == 1
    assert "coach-class-b" not in fake.volumes and "coach-class-a" in fake.volumes


def test_export_types_returns_the_count(tmp_path):
    docker = RecordingDocker({"run": ExecResult(0, "12\n", False)})
    assert docker.export_types(tmp_path, "coach-class-vol1", "img") == 12
    argv = docker.calls[-1]
    assert "none" in argv and "coach-class-vol1:/deps:ro" in argv and f"{tmp_path / 'node_modules'}:/out" in argv
    with pytest.raises(DockerError):
        RecordingDocker({"run": ExecResult(1, "mal", False)}).export_types(tmp_path, "coach-class-vol1", "img")


def test_clean_labeled_removes_containers_networks_and_volumes():
    class Lister(RecordingDocker):
        def _exec(self, argv, timeout_s):
            self.calls.append(argv[1:])
            if "ls" in argv or argv[1] == "ps":
                kind = "c" if argv[1] == "ps" else argv[1]
                return ExecResult(0, {"c": "c1\nc2\n", "network": "n1\n", "volume": "v1\nv2\nv3\n"}[kind], False)
            return ExecResult(0, "", False)

    docker = Lister()
    assert docker.clean_labeled("coach.prep") == 6
    assert ["rm", "-f", "c1"] in docker.calls and ["network", "rm", "n1"] in docker.calls
    assert ["volume", "rm", "-f", "v3"] in docker.calls
    assert ["ps", "-aq", "--filter", "label=coach.prep", "--filter", "label=coach.class=1"] in docker.calls
    assert all(call[-2:] == ["--filter", "label=coach.class=1"] for call in docker.calls if call[1:2] == ["ls"] or call[0] == "ps")
    kinds = [call[0] for call in docker.calls]
    assert kinds.index("rm") < kinds.index("network") < kinds.index("volume")


def test_labeled_volumes_lists_only_the_apps():
    docker = RecordingDocker({"volume": ExecResult(0, "coach-class-1-0123abcd-deps\ncoach-class-x\n", False)})
    assert docker.labeled_volumes("coach.prep") == ["coach-class-1-0123abcd-deps", "coach-class-x"]
    assert docker.calls[-1] == ["volume", "ls", "-q", "--filter", "label=coach.prep", "--filter", "label=coach.class=1"]
    docker.labeled_volumes("coach.class=1")
    assert docker.calls[-1] == ["volume", "ls", "-q", "--filter", "label=coach.class=1"]
    with pytest.raises(DockerError):  # no response is not "none found"
        RecordingDocker({"volume": ExecResult(1, "down", False)}).labeled_volumes("coach.prep")
    with pytest.raises(ValueError):
        docker.labeled_volumes("label with spaces")


def test_an_app_id_labels_everything_it_creates_and_narrows_the_sweeps(tmp_path):
    mark = "coach.app=0123abcdef45"
    docker = RecordingDocker({"image": ExecResult(1, "", False), "run": ExecResult(0, "3\n", False)},
                             app_id="0123abcdef45")
    docker.ensure_image(load_technologies(TECHNOLOGIES_PATH)["nestjs"])
    docker.create_network("coach-class-net1", "coach.prep=p1")
    docker.start_services("coach-class-net1", [Service("redis", "redis:8-alpine", 6379, ())], "coach.prep=p1",
                          "coach-class-p1")
    docker.create_volume("coach-class-vol1", "img", "coach.prep=p1")
    docker.clone_volume("coach-class-vol1", "coach-class-vol2", "img")
    docker.run(tmp_path, "ls", image="img", network="none", label="coach.prep=p1", timeout_s=5)
    docker.export_types(tmp_path, "coach-class-vol1", "img")
    creating = [call for call in docker.calls if call[0] in ("build", "run") or call[:2] in (
        ["network", "create"], ["volume", "create"])]
    assert len(creating) == 9  # build, network, service, 2 volumes, 2 helpers, run, and types
    for call in creating:
        assert [call[i + 1] for i, arg in enumerate(call) if arg == "--label"].count(mark) == 1, call
        assert dk.CLASS_LABEL in call
    docker.calls.clear()
    docker.clean_labeled("coach.prep")
    docker.labeled_volumes("coach.class=1")
    listings = [call for call in docker.calls if call[0] == "ps" or call[1:2] == ["ls"]]
    assert len(listings) == 4
    for call in listings:
        assert f"label={mark}" in call and f"label={dk.CLASS_LABEL}" in call


def test_the_app_id_is_checked_and_comes_from_the_data_dir(tmp_path):
    for bad in ("", "ABC", "a-b", "a" * 33, 12):
        with pytest.raises(ValueError):
            DockerCli(app_id=bad)
    one, other = dk.app_id_for(tmp_path / "a"), dk.app_id_for(tmp_path / "b")
    assert len(one) == 12 and int(one, 16) >= 0 and one != other
    assert dk.app_id_for(tmp_path / "x" / ".." / "a") == one  # same folder, written differently
    assert DockerCli(app_id=one).app_id == one and DockerCli().app_id is None


class TimedDocker(RecordingDocker):
    def __init__(self, results=None, app_id=None):
        super().__init__(results, app_id)
        self.timeouts = []

    def _exec(self, argv, timeout_s):
        self.timeouts.append(timeout_s)
        return super()._exec(argv, timeout_s)


def test_compose_commands_use_the_dev_profile_and_never_remove_volumes(tmp_path):
    compose = tmp_path / "compose.yaml"
    docker = TimedDocker({"compose": ExecResult(0, "app\ndev\npostgres\n", False)})
    docker.compose_up(compose, "dev")
    docker.compose_stop(compose, "dev")
    docker.compose_down(compose)
    assert docker.compose_logs(compose, "dev", 200) == "app\ndev\npostgres\n"
    assert docker.compose_running(compose, "dev")
    head = ["compose", "-f", str(compose), "--profile", "dev"]
    # Before `down`, list its containers (none here: no anonymous volumes to remove afterward).
    assert docker.calls == [head + ["up", "-d", "dev"], head + ["stop", "dev"], head + ["ps", "-a", "-q"],
                            head + ["down"], head + ["logs", "--no-color", "--tail", "200", "dev"],
                            head + ["ps", "--status", "running", "--services"]]
    assert docker.timeouts[0] == dk.VOLUME_TIMEOUT_S and set(docker.timeouts[1:]) == {dk.QUICK_TIMEOUT_S}
    assert not [call for call in docker.calls if {"-v", "--volumes", "--rmi"} & set(call)]


ANON_1, ANON_2 = "a" * 63 + "1", "b" * 63 + "2"
APP_ID, PG_ID = "c" * 64, "d" * 64
# A named volume that looks anonymous but is not mounted by any container of the project: never touched.
LOOKALIKE = "e" * 64


class ComposeDocker(RecordingDocker):
    """An environment with the terminal (the external dependency volume and a named one) and postgres (an anonymous
    one, like those left by its image's `VOLUME`), plus another anonymous one on the terminal. `down` and `volume rm`
    reply according to `codes`."""

    def __init__(self, codes=None):
        super().__init__()
        self.codes = codes or {}

    def _exec(self, argv, timeout_s):
        args = argv[1:]
        self.calls.append(args)
        if args[0] == "compose" and args[-3:] == ["ps", "-a", "-q"]:
            return ExecResult(0, f'time="2026" level=warning msg="obsolete"\n{APP_ID}\n{PG_ID}\n', False)
        if args[0] == "inspect":
            return ExecResult(0, f"volume=coach-class-9-0123abcd-deps volume=coach-class-9-0123abcd_data "
                                 f"volume={ANON_2} \nvolume={ANON_1} \nError: No such container: {LOOKALIKE}\n",
                              False)
        if args[0] == "compose" and args[-1] == "down":
            return ExecResult(self.codes.get("down", 0), "boom" if self.codes.get("down") else "", False)
        if args[:2] == ["volume", "rm"]:
            return ExecResult(self.codes.get("rm", 0), "volume is in use" if self.codes.get("rm") else "", False)
        return ExecResult(0, "", False)


def test_compose_down_then_removes_only_the_anonymous_volumes_its_containers_mounted(tmp_path):
    """`down` without `-v` leaves service anonymous volumes orphaned (measured 2026-12-03 with postgres:16-alpine, which
    declares `VOLUME`): those mounted by THIS project's containers are recorded before `down` and, after `down`, those
    and only those are removed. Never the dependency volume (external, named), another named volume, or anything
    mentioned in an error even if it looks like an anonymous volume."""
    compose = tmp_path / "compose.yaml"
    docker = ComposeDocker()
    docker.compose_down(compose)
    head = ["compose", "-f", str(compose), "--profile", "dev"]
    assert docker.calls[0] == head + ["ps", "-a", "-q"]
    inspect = docker.calls[1]
    assert inspect[:3] == ["inspect", "--type", "container"] and inspect[-2:] == [APP_ID, PG_ID]
    assert docker.calls[2:] == [head + ["down"], ["volume", "rm", ANON_2], ["volume", "rm", ANON_1]]
    assert not [call for call in docker.calls if {"-v", "--volumes"} & set(call)]


def test_compose_down_without_containers_removes_no_volume(tmp_path):
    compose = tmp_path / "compose.yaml"
    docker = RecordingDocker({"compose": ExecResult(0, "", False)})
    docker.compose_down(compose)
    head = ["compose", "-f", str(compose), "--profile", "dev"]
    assert docker.calls == [head + ["ps", "-a", "-q"], head + ["down"]]


def test_a_failed_down_removes_no_volume(tmp_path):
    docker = ComposeDocker({"down": 1})
    with pytest.raises(DockerError, match="boom"):
        docker.compose_down(tmp_path / "compose.yaml")
    assert not [call for call in docker.calls if call[:2] == ["volume", "rm"]]


def test_a_volume_that_cannot_be_removed_after_down_is_only_logged(tmp_path, caplog):
    """The environment is already stopped: a volume Docker fails to remove (in use) does not turn "Stop environment"
    into an error; it is logged instead."""
    docker = ComposeDocker({"rm": 1})
    with caplog.at_level("WARNING", logger=dk.__name__):
        docker.compose_down(tmp_path / "compose.yaml")
    assert [call for call in docker.calls if call[:2] == ["volume", "rm"]] == [["volume", "rm", ANON_2],
                                                                               ["volume", "rm", ANON_1]]
    assert any(ANON_1 in record.getMessage() for record in caplog.records)


def test_a_failed_up_removes_the_container_it_left_created(tmp_path):
    """An `up` that fails due to a busy port leaves the container created, and starting it afterward does not publish
    its ports (measured with Docker Desktop): it is removed, only if not running (without `-s`) and never with its
    volumes (without `-v`), so the next `up` recreates it. The surfaced error is the `up` error."""
    compose = tmp_path / "compose.yaml"
    docker = RecordingDocker({"compose": ExecResult(1, "Bind for 127.0.0.1:3100 failed: port is already allocated",
                                                    False)})
    with pytest.raises(DockerError, match="port is already allocated"):
        docker.compose_up(compose, "dev")
    head = ["compose", "-f", str(compose), "--profile", "dev"]
    assert docker.calls == [head + ["up", "-d", "dev"], head + ["rm", "-f", "dev"]]


def test_port_taken_knows_what_docker_says_of_a_busy_port():
    for text in ("Bind for 127.0.0.1:3100 failed: port is already allocated",
                 "listen tcp 127.0.0.1:3100: bind: address already in use",
                 "ports are not available: exposing port TCP 127.0.0.1:3100 -> 127.0.0.1:0: listen tcp4 "
                 "127.0.0.1:3100: bind: Solo se permite un uso de cada direcci�n de socket"):
        assert dk.port_taken(DockerError(f"Arrancar dev: {text}")), text
    assert not dk.port_taken(DockerError("Arrancar dev: no space left on device"))


def test_compose_running_reads_the_service_list():
    def running(output):
        return RecordingDocker({"compose": ExecResult(0, output, False)}).compose_running("C:/c.yaml", "dev")

    assert running("app\r\ndev\r\n") and running("dev")
    assert not running("") and not running("app\npostgres\n") and not running("devtools\n")
    assert not running('time="2026" level=warning msg="dev"\napp\n')


@pytest.mark.parametrize("call", [
    lambda d: d.compose_up("C:/c.yaml", "dev"), lambda d: d.compose_stop("C:/c.yaml", "dev"),
    lambda d: d.compose_down("C:/c.yaml"), lambda d: d.compose_logs("C:/c.yaml", "dev", 10),
    lambda d: d.compose_running("C:/c.yaml", "dev"), lambda d: d.stop_other_apps("coach-class-1-0123abcd")])
def test_compose_failures_are_docker_errors_with_the_reason(call):
    docker = RecordingDocker({"compose": ExecResult(1, "Error response from daemon: boom", False),
                              "ps": ExecResult(1, "Error response from daemon: boom", False)}, app_id="0123abcdef45")
    with pytest.raises(DockerError, match="boom"):
        call(docker)
    with pytest.raises(DockerError, match="timed out"):
        call(RecordingDocker({"compose": ExecResult(-1, "", True), "ps": ExecResult(-1, "", True)},
                             app_id="0123abcdef45"))


def test_compose_arguments_are_checked():
    docker = RecordingDocker()
    for bad in ("", "dev; calc", "-d", "DEV"):
        with pytest.raises(ValueError):
            docker.compose_up("C:/c.yaml", bad)
    for tail in (-1, True, "200", 1.5):
        with pytest.raises(ValueError):
            docker.compose_logs("C:/c.yaml", "dev", tail)
    with pytest.raises(ValueError):
        docker.stop_other_apps("other-project")
    assert docker.calls == []


C1, C2, C3, C4 = "0a1b2c3d4e5f", "1a2b3c4d5e6f", "2a3b4c5d6e7f" * 5 + "0123", "3a4b5c6d7e8f"


def test_stop_other_apps_stops_only_the_other_projects_dev_of_this_copy():
    class Listing(RecordingDocker):
        def _exec(self, argv, timeout_s):
            self.calls.append(argv[1:])
            if argv[1] == "ps":
                return ExecResult(0, f"{C1} coach-class-1-0123abcd\n{C2} coach-class-2-89abcdef\n"
                                     f"{C3} coach-class-3-01234567\n{C4}\n", False)
            return ExecResult(0, "", False)

    docker = Listing(app_id="0123abcdef45")
    assert docker.stop_other_apps("coach-class-1-0123abcd") == 3
    listing = docker.calls[0]
    assert listing[0] == "ps" and "-a" not in listing
    filters = [listing[i + 1] for i, arg in enumerate(listing) if arg == "--filter"]
    assert sorted(filters) == sorted(["label=com.docker.compose.service=dev", "label=coach.class=1",
                                      "label=coach.app=0123abcdef45"])
    assert listing[listing.index("--format") + 1] == '{{.ID}} {{.Label "com.docker.compose.project"}}'
    assert docker.calls[1:] == [["stop", C2], ["stop", C3], ["stop", C4]]  # no project: not this one

    class Failing(Listing):
        def _exec(self, argv, timeout_s):
            done = super()._exec(argv, timeout_s)
            return ExecResult(1, "No such container", False) if argv[1] == "stop" else done

    with pytest.raises(DockerError, match="No such container"):
        Failing(app_id="0123abcdef45").stop_other_apps("coach-class-1-0123abcd")
    assert RecordingDocker(app_id="0123abcdef45").stop_other_apps("coach-class-1-0123abcd") == 0


def test_stop_other_apps_stops_only_container_ids_and_ignores_the_other_lines():
    """Docker output mixes stdout and stderr: a warning is never mistaken for a container to stop. Only a 12-to-64-char
    lowercase hex id is valid."""
    noise = ("WARNING: Error loading config file: open C:\\Users\\example\\.docker\\config.json\n"
             'time="2026-12-03T10:00:00Z" level=warning msg="x"\n'
             "Error coach-class-9-00000000\n"
             f"{C1.upper()} coach-class-2-89abcdef\n"  # uppercase: not a Docker id
             f"{C1[:11]} coach-class-2-89abcdef\n"  # 11: too short
             f"{C3}a coach-class-2-89abcdef\n"  # 65: too long
             f"-{C1[1:]} coach-class-2-89abcdef\n"  # an option
             f"{C2} coach-class-2-89abcdef\n")

    class Listing(RecordingDocker):
        def _exec(self, argv, timeout_s):
            self.calls.append(argv[1:])
            return ExecResult(0, noise if argv[1] == "ps" else "", False)

    docker = Listing(app_id="0123abcdef45")
    assert docker.stop_other_apps("coach-class-1-0123abcd") == 1
    assert docker.calls[1:] == [["stop", C2]]


def test_without_an_app_id_no_other_app_is_ever_stopped(caplog):
    """Without `app_id`, there is no way to know which apps belong to this copy: sweeping by `coach.class=1` would stop
    other copies' apps (another branch, the demo). It stops nothing, does not query Docker, and logs a warning."""
    docker = RecordingDocker({"ps": ExecResult(0, "c2 coach-class-2-89abcdef\n", False)})
    with caplog.at_level("WARNING", logger=dk.__name__):
        assert docker.stop_other_apps("coach-class-1-0123abcd") == 0
    assert docker.calls == []
    assert any("app_id" in record.getMessage() or "copia" in record.getMessage() for record in caplog.records)
    with pytest.raises(ValueError):  # the name is still validated
        docker.stop_other_apps("other-project")


def test_service_recipe_image_is_built_once_using_host_arch():
    aws_tech = load_technologies(TECHNOLOGIES_PATH)["aws"]
    svc = aws_tech.services[0]
    docker = RecordingDocker({"info": ExecResult(0, "x86_64\n", False), "image": ExecResult(1, "", False)})
    df = docker.service_dockerfile(svc)
    assert "aws-emulator-x86_64.rpm" in df
    tag = docker.service_image_tag(svc)
    assert tag.startswith("coach-class-svc-aws-emulator:")
    assert docker.ensure_service_image(svc) == tag
    assert ["info", "--format", "{{.Architecture}}"] == docker.calls[0]
    assert ["image", "inspect", tag] == docker.calls[1]
    assert docker.calls[2][0] == "build" and tag in docker.calls[2]

    cached = RecordingDocker({"info": ExecResult(0, "x86_64\n", False)})
    assert cached.ensure_service_image(svc) == tag
    assert all(call[0] != "build" for call in cached.calls)


def test_start_services_returns_started_services_for_plain_and_recipe_services():
    plain_docker = RecordingDocker()
    redis_svc = Service("redis", "redis:8-alpine", 6379, ())
    plain_started = plain_docker.start_services("coach-class-net1", (redis_svc,), "coach.prep=p1", "coach-class-p1")
    assert isinstance(plain_started, dk.StartedServices)
    assert (plain_started.network, plain_started.extra_mounts, plain_started.env) == ("coach-class-net1", (), ())

    class ReadyRecipeDocker(RecordingDocker):
        def _exec(self, argv, timeout_s):
            self.calls.append(argv[1:])
            if argv[1] == "info":
                return ExecResult(0, "x86_64\n", False)
            if argv[1] == "inspect":
                return ExecResult(0, "true\n", False)
            return self.results.get(argv[1], ExecResult(0, "", False))

    aws_svc = load_technologies(TECHNOLOGIES_PATH)["aws"].services[0]
    recipe_docker = ReadyRecipeDocker()
    started = recipe_docker.start_services(
        "coach-class-net1", (aws_svc,), "coach.prep=p1", "coach-class-p1", check_image="coach-class-aws:fake"
    )
    assert started.network == "container:coach-class-p1-aws"
    assert started.extra_mounts == (("coach-class-p1-aws-cfg", "/home/node/.aws", True),)
    assert dict(started.env)["AWS_ENDPOINT_URL"] == "https://127.0.0.1:9297"
    assert "NODE_TLS_REJECT_UNAUTHORIZED" not in dict(started.env)
    assert any(call[:2] == ["volume", "create"] and "coach-class-p1-aws-cfg" in call for call in recipe_docker.calls)
    assert any(
        "1000:1000" in call
        and "coach-class-p1-aws-cfg:/deps" in call
        and "--user" in call
        and call[call.index("--user") + 1] == "0"
        and "--entrypoint" in call
        and call[call.index("--entrypoint") + 1] == ""
        for call in recipe_docker.calls
    )
    run_calls = [c for c in recipe_docker.calls if c[:2] == ["run", "-d"]]
    assert len(run_calls) == 1
    assert "-t" in run_calls[0] and "off" in run_calls[0]
    assert "coach-class-p1-aws-cfg:/home/emulator/.aws" in run_calls[0]


def test_start_services_raises_docker_error_with_logs_if_recipe_exits_or_times_out(monkeypatch):
    monkeypatch.setattr(dk, "SERVICE_READY_POLL_S", 0.0)
    monkeypatch.setattr(dk, "SERVICE_READY_TIMEOUT_S", 0.0)

    class ExitedDocker(RecordingDocker):
        def _exec(self, argv, timeout_s):
            self.calls.append(argv[1:])
            if argv[1] == "info":
                return ExecResult(0, "x86_64\n", False)
            if argv[1] == "inspect":
                return ExecResult(0, "false\n", False)
            if argv[1] == "logs":
                return ExecResult(0, "Permission denied (os error 13)", False)
            return ExecResult(0, "", False)

    aws_svc = load_technologies(TECHNOLOGIES_PATH)["aws"].services[0]
    with pytest.raises(DockerError, match="Permission denied"):
        ExitedDocker().start_services("coach-class-net1", (aws_svc,), "coach.prep=p1", "coach-class-p1")


def test_run_validates_container_network_prefix(tmp_path):
    docker = RecordingDocker()
    docker.run(tmp_path, "ls", image="img", network="container:coach-class-1-aws", label=None, timeout_s=5)
    assert docker.calls[-1][docker.calls[-1].index("--network") + 1] == "container:coach-class-1-aws"
    with pytest.raises(ValueError):
        docker.run(tmp_path, "ls", image="img", network="container:some-other-app", label=None, timeout_s=5)


@pytest.mark.parametrize("kwargs", [
    {"extra_mounts": (("other-vol", "/home/node/.aws", True),)},
    {"extra_mounts": (("../relative", "/home/node/.aws", True),)},
    {"extra_mounts": (("coach-class-1-aws-cfg", "/home/node/.aws", "yes"),)},
    {"extra_mounts": (("coach-class-1-aws-cfg", "relative/path", True),)},
    {"extra_mounts": (("coach-class-1-aws-cfg", "/home/node/.aws:rw", True),)},
    {"extra_mounts": (("coach-class-1-aws-cfg", "/home/node/.aws\nline", True),)},
    {"env": (("bad_key", "1"),)},
    {"env": (("GOOD_KEY", "line1\nline2"),)},
    {"env": (("GOOD_KEY", "a\x00b"),)},
    {"env": (("GOOD_KEY", "x" * 2000),)},
])
def test_run_rejects_unsafe_extra_mounts_and_env(tmp_path, kwargs):
    docker = RecordingDocker()
    with pytest.raises(ValueError):
        docker.run(tmp_path, "ls", image="img", network="coach-class-1-net", label=None, timeout_s=5, **kwargs)
    assert docker.calls == []


def test_wait_service_ready_kills_timed_out_probe_and_logs_on_timeout(monkeypatch):
    monkeypatch.setattr(dk, "SERVICE_READY_POLL_S", 0.0)
    monkeypatch.setattr(dk, "SERVICE_READY_TIMEOUT_S", 0.0)

    class HungProbeDocker(RecordingDocker):
        def _exec(self, argv, timeout_s):
            self.calls.append(argv[1:])
            if argv[1] == "info":
                return ExecResult(0, "x86_64\n", False)
            if argv[1] == "inspect":
                return ExecResult(0, "true\n", False)
            if argv[1] == "run" and "-d" not in argv:
                if "1000:1000" in argv:
                    return ExecResult(0, "", False)
                return ExecResult(1, "", True)
            if argv[1] == "logs":
                return ExecResult(0, "still booting tls cert", False)
            return ExecResult(0, "", False)

    aws_svc = load_technologies(TECHNOLOGIES_PATH)["aws"].services[0]
    docker = HungProbeDocker()
    with pytest.raises(DockerError, match="still booting tls cert"):
        docker.start_services("coach-class-net1", (aws_svc,), "coach.prep=p1", "coach-class-p1", check_image="coach-class-aws:fake")
    assert any(call[0] == "kill" and call[1].startswith("coach-class-helper-") for call in docker.calls)


async def test_docker_problem_prefers_status_spec_without_accessing_status():
    from types import SimpleNamespace
    from app.i18n import warning

    class SpecOnlyDocker:
        def status_spec(self):
            return warning("docker.down")

    services = SimpleNamespace(docker=SpecOnlyDocker(), docker_status=None)
    msg = await dk.docker_problem(services)
    assert msg is not None and "Docker" in msg


