"""Real Docker (`-m docker`): requires Docker Desktop running. Each test deletes its resources by label."""
import dataclasses
import http.client
import http.server
import json
import random
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.classes.box import ClassBox
from app.classes.content import read_content
from app.classes.docker import INTERNET, PREFIX, DockerCli, DockerError, port_taken
from app.classes.environment import app_log
from app.classes.packages import (
    EXACT_RE, NPMRC, clean_install, install, lock_is_ours, lock_problems, sync_lock,
)
from app.classes.preparation import check_volume_name
from app.classes.testrun import REPORT_FILE, TestReport, parse_report, report_command
from app.classes.verify import deliver, verify_environment
from app.classes.workspace import PROJECT_DIR, new_class_folder, render_compose
from app.coach.technologies import TECHNOLOGIES_PATH, load_technologies

pytestmark = pytest.mark.docker

FETCH = ("fetch({url}).then(r => r.text()).then(t => {{ console.log(t); process.exit(0); }})"
         ".catch(() => process.exit(3))")


@pytest.fixture(scope="module")
def docker():
    cli = DockerCli()
    assert cli.status() is None, "Docker Desktop tiene que estar en marcha"
    return cli


@pytest.fixture(scope="module")
def nest():
    return load_technologies(TECHNOLOGIES_PATH)["nestjs"]


@pytest.fixture(scope="module")
def image(docker, nest):
    return docker.ensure_image(nest)


@pytest.fixture
def prep(docker):
    label = f"coach.prep=t{uuid.uuid4().hex[:8]}"
    yield label
    docker.clean_labeled(label)


def node(docker, folder, image, network, label, script, **kwargs):
    return docker.run(folder, f"node -e \"{script}\"", image=image, network=network, label=label,
                      timeout_s=kwargs.pop("timeout_s", 60), **kwargs)


def test_real_internal_network_has_no_internet(docker, image, prep, tmp_path):
    network = f"{PREFIX}-net-{prep.split('=')[1]}"
    docker.create_network(network, prep)
    for url in ("https://registry.npmjs.org", "https://1.1.1.1"):
        result = node(docker, tmp_path, image, network, prep, FETCH.format(url=f"'{url}'"))
        assert result.exit_code != 0 and not result.timed_out, result.output
    docker.create_network(network, prep)  # already exists: no-op


def test_real_services_are_reachable_by_name(docker, nest, image, prep, tmp_path):
    network = f"{PREFIX}-net-{prep.split('=')[1]}"
    docker.create_network(network, prep)
    redis = tuple(service for service in nest.services if service.id == "redis")
    docker.start_services(network, redis, prep, f"{PREFIX}-{prep.split('=')[1]}")
    script = ("const s = require('net').connect(6379, 'redis'); let got = ''; "
              "s.on('connect', () => s.write('PING\\r\\n')); "
              "s.on('data', d => { got += d; if (got.includes('+PONG')) { console.log(got); process.exit(0); } }); "
              "s.on('error', () => process.exit(2)); setTimeout(() => process.exit(3), 15000);")
    result = node(docker, tmp_path, image, network, prep, script)
    assert result.exit_code == 0 and "+PONG" in result.output, result.output


def test_real_read_only_folders_cannot_be_written(docker, image, prep, tmp_path):
    read_only = docker.run(tmp_path, "touch y.txt", image=image, network="none", label=prep, read_only=True,
                           timeout_s=60)
    assert read_only.exit_code != 0 and not (tmp_path / "y.txt").exists()


def _short_names(folder):
    """The 8.3 short names Windows assigns to `.vscode` (empty if none)."""
    if sys.platform != "win32":
        return []
    listing = subprocess.run(["cmd", "/c", "dir", "/x", "/a:d", str(folder)], capture_output=True, text=True,
                             errors="replace").stdout
    shorts = []
    for line in listing.splitlines():
        match = re.search(r"\s(\S+~\d+)\s+\.vscode\s*$", line)
        if match:
            shorts.append(match.group(1))
    return shorts


def test_real_containers_never_reach_the_class_root(docker, image, prep, tmp_path):
    """The class root (with the app's `.vscode`) is outside what gets mounted: only `project/` enters."""
    root = tmp_path / "clase"
    project = root / "project"
    (root / ".vscode").mkdir(parents=True)
    project.mkdir()
    settings = root / ".vscode" / "settings.json"
    settings.write_text('{"a": 1}', encoding="utf-8")
    attempts = ["touch canary.txt", "touch ../.vscode/x", "touch ../.VSCODE/x", "touch /workspace/../.Vscode/x"]
    attempts += [f"touch '../{name}/x'" for name in _short_names(root)]
    attempts += ["mv ../.vscode ../movida", "rm -rf ../.vscode"]
    result = docker.run(project, "; ".join(attempts) + "; ls -la ..", image=image, network="none", label=prep,
                        timeout_s=60)
    print(result.output)
    assert (project / "canary.txt").exists(), "el contenedor no llegó a correr: la prueba no vale"
    assert sorted(path.name for path in root.iterdir()) == [".vscode", "project"]
    assert [path.name for path in (root / ".vscode").iterdir()] == ["settings.json"]
    assert settings.read_text(encoding="utf-8") == '{"a": 1}'


def test_real_containers_run_as_node_without_capabilities(docker, image, prep, tmp_path):
    result = docker.run(tmp_path, "id -u; grep CapEff /proc/self/status; grep NoNewPrivs /proc/self/status",
                        image=image, network="none", label=prep, timeout_s=60)
    assert result.exit_code == 0, result.output
    lines = result.output.split("\n")
    assert lines[0].strip() == "1000"
    assert "CapEff:\t0000000000000000" in result.output
    assert "NoNewPrivs:\t1" in result.output


def test_real_timeout_kills_the_container(docker, image, prep, tmp_path):
    result = docker.run(tmp_path, "sleep 60", image=image, network="none", label=prep, timeout_s=3)
    assert result.timed_out and result.seconds < 30
    left = docker._docker("ps", "-aq", "--filter", f"label={prep}")
    assert left.output.strip() == ""


def test_real_volumes_belong_to_node_and_clone(docker, image, prep, tmp_path):
    suffix = prep.split("=")[1]
    source, copy = f"{PREFIX}-vol-{suffix}", f"{PREFIX}-copy-{suffix}"
    docker.create_volume(source, image, prep)
    result = docker.run(tmp_path, "stat -c %U node_modules && echo hola > node_modules/a.txt", image=image,
                        network="none", label=prep, deps_volume=source, timeout_s=60)
    assert result.exit_code == 0 and result.output.split()[0] == "node", result.output
    docker.clone_volume(source, copy, image)
    cloned = docker.run(tmp_path, "stat -c %U node_modules && cat node_modules/a.txt", image=image,
                        network="none", label=prep, deps_volume=copy, timeout_s=60)
    assert cloned.output.split() == ["node", "hola"], cloned.output
    docker.remove_volume(copy)
    assert docker.clean_labeled(prep) == 1  # the source volume carries the label; the copy is gone
    docker.create_volume(source, image)  # without preparation label: only the app's label
    docker.remove_volume(source)


def test_real_export_types_copies_only_types(docker, image, prep, tmp_path):
    volume = f"{PREFIX}-types-{prep.split('=')[1]}"
    docker.create_volume(volume, image, prep)
    made = docker.run(tmp_path, "mkdir -p node_modules/pkg && cd node_modules/pkg && echo 'x' > a.d.ts "
                      "&& echo 'x' > a.js && echo '{}' > package.json", image=image, network="none", label=prep,
                      deps_volume=volume, timeout_s=60)
    assert made.exit_code == 0, made.output
    assert docker.export_types(tmp_path, volume, image) == 2
    exported = {path.name for path in (tmp_path / "node_modules").rglob("*") if path.is_file()}
    assert exported == {"a.d.ts", "package.json"}


def _serve(host, family):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"reachable")

        def log_message(self, *args):
            pass

    class Server(http.server.HTTPServer):
        address_family = family

    server = Server((host, 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def test_real_ipv6_loopback_is_unreachable_from_containers(docker, image, prep, tmp_path):
    """The app key lives on `::1`: Docker Desktop forwards `host.docker.internal` only to the PC's 127.0.0.1.
    If an update changes that, this test warns us."""
    if not socket.has_ipv6:
        pytest.skip("Este PC no tiene IPv6.")
    control = _serve("127.0.0.1", socket.AF_INET)
    try:
        try:
            ipv6 = _serve("::1", socket.AF_INET6)
        except OSError:
            pytest.skip("No se puede escuchar en ::1.")
        try:
            def fetch(port):
                script = FETCH.format(url=f"'http://host.docker.internal:{port}/'")
                return node(docker, tmp_path, image, INTERNET, prep, script)

            reached = fetch(control.server_address[1])
            assert reached.exit_code == 0 and "reachable" in reached.output, reached.output  # control case
            blocked = fetch(ipv6.server_address[1])
            assert blocked.exit_code != 0, "un contenedor llega al ::1 del PC: la clave de la app no lo protege"
        finally:
            ipv6.shutdown()
            ipv6.server_close()
    finally:
        control.shutdown()
        control.server_close()


# --- package rules (require internet: registry.npmjs.org) ---

def _box(tmp_path, image, prep, *, approved=(("rxjs", None), ("reflect-metadata", None))):
    suffix = prep.split("=")[1]
    folder = tmp_path / "clase" / "project"
    folder.mkdir(parents=True)
    return ClassBox(folder=folder, image=image, network="none", deps_volume=f"{PREFIX}-deps-{suffix}", label=prep,
                    approved=approved, lock_mark=tmp_path / "prep" / "lock.sha256",
                    commands_log=tmp_path / "prep" / "commands.jsonl")


def _json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_real_install_pins_an_exact_old_enough_version(docker, image, prep, tmp_path):
    box = _box(tmp_path, image, prep)
    docker.create_volume(box.deps_volume, image, prep)
    result = install(box, docker, ["rxjs"], dev=False)
    assert result.exit_code == 0, result.output
    version = _json(box.folder / "package.json")["dependencies"]["rxjs"]
    assert EXACT_RE.match(version)
    assert _json(box.folder / "package-lock.json")["lockfileVersion"] == 3
    assert lock_is_ours(box) and not lock_problems(_json(box.folder / "package-lock.json"))
    assert (box.folder / ".npmrc").read_text(encoding="utf-8") == NPMRC


def test_real_unapproved_package_never_reaches_npm(docker, image, prep, tmp_path):
    box = _box(tmp_path, image, prep)
    before = docker._docker("ps", "-aq", "--filter", f"label={prep}").output.split()
    result = install(box, docker, ["left-pad"], dev=False)
    assert result.refused and result.exit_code == 2 and "left-pad" in result.output
    assert not (box.folder / "package.json").exists() and not (box.folder / ".npmrc").exists()
    assert docker._docker("ps", "-aq", "--filter", f"label={prep}").output.split() == before


def test_real_uninstall_then_sync_regenerates_the_lock(docker, image, prep, tmp_path):
    box = _box(tmp_path, image, prep)
    docker.create_volume(box.deps_volume, image, prep)
    assert install(box, docker, ["rxjs", "reflect-metadata"], dev=False).exit_code == 0
    assert lock_is_ours(box)
    offline = docker.run(box.folder, f"npm uninstall reflect-metadata --ignore-scripts --no-audit --no-fund",
                         image=image, network="none", label=prep, deps_volume=box.deps_volume, timeout_s=300)
    assert offline.exit_code == 0, offline.output
    assert not lock_is_ours(box)  # lockfile changed without going through the app
    synced = sync_lock(box, docker)
    assert synced.exit_code == 0, synced.output
    assert lock_is_ours(box) and not lock_problems(_json(box.folder / "package-lock.json"))
    assert "reflect-metadata" not in _json(box.folder / "package.json")["dependencies"]


PLANTED = "left-pad"  # not on the allowlist: must never end up in a lockfile the app considers its own


def test_real_a_planted_node_modules_never_reaches_a_marked_lock(docker, image, prep, tmp_path):
    """Without a lockfile, npm starts from whatever is already in `node_modules`, which a `run` (offline) could have
    planted: an approved package whose `package.json` depends on an unapproved one, that other package, and npm's
    hidden lockfile (`node_modules/.package-lock.json`) with official registry URLs. Measured with the image's npm
    (2026-12-02): without emptying `node_modules`, the new lockfile includes the planted package. `install` empties it
    first, so the lockfile it marks as its own does not contain it."""
    box = _box(tmp_path, image, prep)
    docker.create_volume(box.deps_volume, image, prep)
    (box.folder / "package.json").write_text(json.dumps({
        "name": "launder", "version": "1.0.0", "private": True, "dependencies": {"rxjs": "7.8.1"}}),
        encoding="utf-8")
    rxjs = {"name": "rxjs", "version": "7.8.1", "dependencies": {PLANTED: "1.3.0"}}
    planted = {"name": PLANTED, "version": "1.3.0", "main": "index.js"}
    hidden = {"name": "launder", "lockfileVersion": 3, "requires": True, "packages": {
        f"node_modules/{PLANTED}": {"version": "1.3.0",
                                    "resolved": f"https://registry.npmjs.org/{PLANTED}/-/{PLANTED}-1.3.0.tgz",
                                    "integrity": "sha512-" + "B" * 86 + "=="},
        "node_modules/rxjs": {"version": "7.8.1", "resolved": "https://registry.npmjs.org/rxjs/-/rxjs-7.8.1.tgz",
                              "integrity": "sha512-" + "A" * 86 + "==", "dependencies": {PLANTED: "1.3.0"}}}}
    plant = (f"mkdir -p node_modules/rxjs node_modules/{PLANTED}"
             f" && printf '%s' '{json.dumps(rxjs)}' > node_modules/rxjs/package.json"
             f" && printf '%s' '{json.dumps(planted)}' > node_modules/{PLANTED}/package.json"
             f" && echo 'module.exports = 1' > node_modules/{PLANTED}/index.js"
             " && rm -f package-lock.json"
             f" && sleep 1 && printf '%s' '{json.dumps(hidden)}' > node_modules/.package-lock.json"  # newest timestamp
             " && ls node_modules")
    planting = docker.run(box.folder, plant, image=image, network="none", label=prep, deps_volume=box.deps_volume,
                          timeout_s=60)
    assert planting.exit_code == 0 and PLANTED in planting.output, planting.output
    assert not (box.folder / "package-lock.json").exists()
    result = install(box, docker, ["reflect-metadata"], dev=False)
    assert result.exit_code == 0, result.output
    lock = _json(box.folder / "package-lock.json")
    print(sorted(lock["packages"]))
    assert lock_is_ours(box)
    assert not [path for path in lock["packages"] if path.split("node_modules/")[-1] == PLANTED], lock["packages"]
    assert lock["packages"]["node_modules/rxjs"].get("dependencies", {}).get(PLANTED) is None


def test_real_clean_install_into_a_new_volume(docker, image, prep, tmp_path):
    box = _box(tmp_path, image, prep)
    docker.create_volume(box.deps_volume, image, prep)
    assert install(box, docker, ["rxjs"], dev=False).exit_code == 0
    other = f"{box.deps_volume}-b"
    docker.create_volume(other, image, prep)
    result = clean_install(box.folder, docker, image=image, deps_volume=other, label=prep,
                           approved=box.approved_map())
    assert result.exit_code == 0, result.output
    listed = docker.run(box.folder, "ls node_modules/rxjs/package.json", image=image, network="none", label=prep,
                        deps_volume=other, timeout_s=60)
    assert listed.exit_code == 0, listed.output


def test_real_full_nestjs_package_list_installs_with_a_clean_lock(docker, image, nest, prep, tmp_path):
    """The lock rules demand sha512 integrity on every entry: the whole NestJS tree has to satisfy them."""
    approved = tuple((package.name, package.major) for package in nest.packages)
    box = _box(tmp_path, image, prep, approved=approved)
    (box.folder / "package.json").write_text('{"name": "check", "version": "1.0.0", "private": true}',
                                             encoding="utf-8")
    docker.create_volume(box.deps_volume, image, prep)
    result = install(box, docker, [package.name for package in nest.packages], dev=False)
    assert result.exit_code == 0, result.output
    assert lock_problems(_json(box.folder / "package-lock.json")) == []
    assert lock_is_ours(box)


VITEST_HEAD = 'import { beforeAll, describe, expect, it } from "vitest";\nimport { sum } from "../src/sum";\n'
# Each test file and what `parse_report` reads from its real report: (total, passed, failed, failed_suites).
VITEST_SHAPES = {
    "failing": (VITEST_HEAD + 'describe("sum", () => {\n  it("a", () => expect(sum(2, 3)).toBe(5));\n'
                '  it("b", () => expect(sum(-2, -3)).toBe(-5));\n});\n', (2, 0, 2, 0)),
    "does_not_load": ('import { expect, it } from "vitest";\nimport { nope } from "../src/missing";\n'
                      'it("a", () => expect(nope()).toBe(5));\n', (0, 0, 0, 1)),
    "file_hook": (VITEST_HEAD + 'beforeAll(() => { throw new Error("setup broke"); });\n'
                  'it("a", () => expect(sum(2, 3)).toBe(0));\n', (1, 0, 0, 1)),
    # Like a `Test.createTestingModule(...).compile()` failing in a NestJS `describe`'s `beforeAll`.
    "describe_hook": (VITEST_HEAD + 'describe("sum", () => {\n'
                      '  beforeAll(() => { throw new Error("module broke"); });\n'
                      '  it("a", () => expect(sum(2, 3)).toBe(0));\n  it("b", () => expect(sum(1, 1)).toBe(0));\n});\n',
                      (2, 0, 0, 1)),
    "passing": (VITEST_HEAD + 'it("a", () => expect(sum(2, 3)).toBe(0));\n', (1, 1, 0, 0)),
}


def test_real_vitest_reports_are_read_as_the_checks_need(docker, image, nest, prep, tmp_path):
    """Real Vitest JSON report, inside the class container and using the app's command: failing tests do not count as
    files that failed outside their tests; a file that fails to load, or a failing hook (including a `describe`'s
    `beforeAll`, which leaves `message` empty and tests skipped), does."""
    box = _box(tmp_path, image, prep, approved=(("vitest", None),))
    (box.folder / "package.json").write_text('{"name": "shapes", "version": "1.0.0", "private": true, '
                                             '"type": "module"}', encoding="utf-8")
    docker.create_volume(box.deps_volume, image, prep)
    assert install(box, docker, ["vitest"], dev=True).exit_code == 0
    (box.folder / "src").mkdir()
    (box.folder / "src" / "sum.ts").write_text("export function sum(a: number, b: number): number { return 0; }\n",
                                               encoding="utf-8")
    (box.folder / "test").mkdir()
    for name, (text, expected) in VITEST_SHAPES.items():
        (box.folder / "test" / "sum.test.ts").write_text(text, encoding="utf-8")
        (box.folder / REPORT_FILE).unlink(missing_ok=True)
        ran = docker.run(box.folder, report_command("vitest"), image=image, network="none", label=prep,
                         deps_volume=box.deps_volume, timeout_s=120)
        raw = (box.folder / REPORT_FILE).read_text(encoding="utf-8")
        data = json.loads(raw)
        print(name, f"exit={ran.exit_code}", {k: v for k, v in data.items() if k.startswith("num")},
              [(f["status"], f["message"][:60], [a["status"] for a in f["assertionResults"]])
               for f in data["testResults"]])
        assert parse_report("vitest", raw) == TestReport(*expected), name


# --- a hand-written class, verified and delivered (requires internet: registry.npmjs.org) ---

SUM_STARTER = ("export function sum(a: number, b: number): number {\n"
               "  // TODO: return the sum of a and b\n  return 0;\n}\n")
SUM_SOLUTION = "export function sum(a: number, b: number): number {\n  return a + b;\n}\n"
SUM_TESTS = ('import { describe, expect, it } from "vitest";\nimport { sum } from "../src/sum";\n\n'
             'describe("sum", () => {\n'
             '  it("adds two positive numbers", () => expect(sum(2, 3)).toBe(5));\n'
             '  it("adds two negative numbers", () => expect(sum(-2, -3)).toBe(-5));\n});\n')
GUARDS = "https://docs.nestjs.com/guards"
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def _hand_written_content() -> dict:
    sections = [{"title": f"Part {n}", "spoken_intro": "We add two numbers. It is the whole class.",
                 "body": "Return the sum.\n\n```ts\nsum(2, 3);\n```",
                 "narration": ["We return the sum of two numbers."],
                 "sources": [{"title": "Guards", "url": GUARDS}], "try_it": None} for n in range(3)]
    return {"sections": sections,
            "activity": {"title": "Add two numbers", "brief": "Make sum return a + b.", "requirements": ["Use +."],
                         "spoken_brief": "Make the sum function return the sum of its two numbers."},
            "services": []}


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_a_hand_written_class_is_verified_and_delivered_for_real(docker, nest, image, tmp_path):
    """What the app does with an already-written class, without Claude: check it with its commands and deliver it.
    Compose is written with a free port instead of NestJS's 3000 (which may be busy on this PC); the rest comes from
    the technology."""
    technology = dataclasses.replace(nest, ports=(_free_port(),))
    class_id = random.randint(900_000, 999_999)  # never a real user class id
    prep_id = f"{class_id}-{uuid.uuid4().hex[:8]}"
    label = f"coach.prep={prep_id}"
    check_volume = check_volume_name(prep_id)
    prep_dir = tmp_path / "data" / "classes" / prep_id
    prep_dir.mkdir(parents=True)
    root = new_class_folder(tmp_path / "clases", "nestjs", 1, "Add two numbers")
    project = root / PROJECT_DIR
    settings_before = (root / ".vscode" / "settings.json").read_bytes()
    network = f"{PREFIX}-{prep_id}-net"
    box = ClassBox(folder=project, image=image, network=network, deps_volume=f"{PREFIX}-{prep_id}-work",
                   label=label, approved=tuple((p.name, p.major) for p in nest.packages),
                   lock_mark=prep_dir / "lock.sha256", commands_log=prep_dir / "commands.jsonl")
    compose = prep_dir / "compose.yaml"

    def compose_cmd(*args: str, timeout_s: float = 300):
        return docker._docker("compose", "-f", str(compose), *args, timeout_s=timeout_s)

    try:
        docker.create_network(network, label)
        docker.create_volume(box.deps_volume, image, label)
        (project / "package.json").write_text(json.dumps({
            "name": "add-two-numbers", "version": "1.0.0", "private": True, "type": "module",
            "scripts": {"test": "vitest run"}}, indent=2), encoding="utf-8")
        installed = install(box, docker, ["vitest"], dev=True)
        assert installed.exit_code == 0, installed.output
        for relative, text in (("src/sum.ts", SUM_STARTER), ("test/sum.test.ts", SUM_TESTS),
                               (".coach/solution/src/sum.ts", SUM_SOLUTION),
                               ("ACTIVITY.md", "# Add two numbers\n\nMake `sum` return `a + b`. Run `npm test`.\n"),
                               (".coach/class.json", json.dumps(_hand_written_content()))):
            (project / relative).parent.mkdir(parents=True, exist_ok=True)
            (project / relative).write_text(text, encoding="utf-8")
        content, problems = read_content(project, kind="new", services=(), domains=nest.doc_domains, read={GUARDS})
        assert problems == [] and content is not None

        checked = verify_environment(box, docker, technology=technology, work_dir=prep_dir / "check",
                                     check_volume=check_volume)
        print([(name, result.exit_code, round(result.seconds, 1)) for name, result in checked.runs])
        assert checked.problems == () and checked.test_count == 2, checked.problems

        docker.clean_labeled(label)  # like preparation before delivery: its resources gone, volume stays
        delivered = deliver(box, docker, prep_id=prep_id, technology=technology, content=content,
                            prep_dir=prep_dir, check_volume=check_volume)
        assert delivered.folder == root and delivered.compose == compose and compose.is_file()
        assert delivered.launcher == prep_dir / "terminal.cmd" and delivered.launcher.is_file()
        assert delivered.types > 0 and (project / "node_modules" / "vitest" / "package.json").is_file()
        assert list((project / "node_modules").rglob("*.d.ts"))
        assert not [p for p in (project / "node_modules").rglob("*") if p.is_file()
                    and not p.name.endswith((".d.ts", ".d.mts", ".d.cts", "package.json"))]
        assert sorted(p.name for p in root.iterdir()) == [".vscode", PROJECT_DIR]
        assert (root / ".vscode" / "settings.json").read_bytes() == settings_before
        assert not (project / ".coach").exists() and (project / "ACTIVITY.md").is_file()
        assert (prep_dir / "solution" / "src" / "sum.ts").read_text(encoding="utf-8") == SUM_SOLUTION
        assert (prep_dir / "class.json").is_file() and (prep_dir / "starter" / "src" / "sum.ts").is_file()

        config = compose_cmd("config", "--format", "json")
        assert config.code == 0, config.output
        services = json.loads(config.output[config.output.index("{"):])["services"]
        binds = [(name, volume["source"]) for name, service in services.items()
                 for volume in service.get("volumes", []) if volume.get("type") == "bind"]
        assert len(binds) == 1 and binds[0][0] == "app", binds
        assert Path(binds[0][1]).resolve() == project.resolve()

        up = compose_cmd("up", "-d")
        assert up.code == 0, up.output
        ran = compose_cmd("exec", "-T", "app", "npx", "vitest", "run")
        output = ANSI_RE.sub("", ran.output)
        print(output[-1500:].encode("ascii", "backslashreplace").decode("ascii"))  # console is cp1252
        assert ran.code != 0 and "2 failed" in output, output  # without the solution, as expected
    finally:
        if compose.is_file():
            down = compose_cmd("down")
            print(f"compose down: {down.code}")
        docker.clean_labeled(label)
        docker.remove_volume(check_volume)


# A ten-line app: replies `hello` and prints `listening` (its port, via the technology's env var).
DEV_SERVER = ("const http = require('http');\n"
              "const port = Number(process.env.COACH_TEST_PORT);\n"
              "http.createServer((req, res) => {\n"
              "  res.end('hello');\n"
              "}).listen(port, '0.0.0.0', () => {\n"
              "  console.log('listening on ' + port);\n"
              "});\n")


def _get(url: str, timeout_s: float = 30) -> str:
    """What `url` returns, polling until something is listening. While Docker Desktop port forwarding settles, a
    connection may fail or return non-HTTP bytes: retry."""
    deadline = time.monotonic() + timeout_s
    failures = []
    while True:
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                if failures:
                    print(f"{url}: {len(failures)} intentos fallidos antes ({failures[-1]!r})")
                return response.read().decode("utf-8")
        except (OSError, http.client.HTTPException) as error:
            failures.append(error)
            if time.monotonic() > deadline:
                raise
            time.sleep(0.5)


def test_real_the_dev_service_serves_logs_and_stops(docker, nest, image, tmp_path):
    """The `dev` service in the student's compose, with its own project (a `coach-class-9xxxxx-...` name that cannot
    belong to a real class): starts the app, publishes its port on 127.0.0.1, streams output via `compose logs`, stops
    cleanly, and `down` preserves the dependency volume."""
    port = _free_port()
    technology = dataclasses.replace(nest, ports=(port,), env=(("COACH_TEST_PORT", str(port)),),
                                     dev_command="node server.js")
    prep_id = f"{random.randint(900_000, 999_999)}-{uuid.uuid4().hex[:8]}"
    volume = check_volume_name(prep_id)
    project = tmp_path / "clase" / PROJECT_DIR
    project.mkdir(parents=True)
    (project / "server.js").write_text(DEV_SERVER, encoding="utf-8")
    compose = tmp_path / "prep" / "compose.yaml"
    compose.parent.mkdir()
    compose.write_text(render_compose(prep_id=prep_id, app_id=docker.app_id, project=project, image=image,
                                      deps_volume=volume, technology=technology, services=[]), encoding="utf-8")
    try:
        docker.create_volume(volume, image)
        docker.compose_up(compose, "dev")
        assert docker.compose_running(compose, "dev")
        assert not docker.compose_running(compose, "app")  # terminal does not start with the app
        assert _get(f"http://127.0.0.1:{port}/") == "hello"
        log = app_log(docker.compose_logs(compose, "dev", 50))
        print(log)
        assert "listening" in "\n".join(log) and f"listening on {port}" in log
        started = time.monotonic()
        docker.compose_stop(compose, "dev")
        print(f"compose stop: {time.monotonic() - started:.1f} s")
        assert not docker.compose_running(compose, "dev")
        with pytest.raises((OSError, http.client.HTTPException)):  # nobody answers `hello`
            urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2)
        assert f"listening on {port}" in app_log(docker.compose_logs(compose, "dev", 50))  # whatever remains
        docker.compose_down(compose)
        assert docker._docker("ps", "-aq", "--filter", f"label=com.docker.compose.project=coach-class-{prep_id}"
                              ).output.strip() == ""
        assert docker._docker("volume", "inspect", volume).code == 0  # dependency volume stays
    finally:
        if compose.is_file():
            try:
                docker.compose_down(compose)
            except DockerError as error:
                print(f"compose down: {error}")
        docker.remove_volume(volume)


def test_real_a_port_held_by_a_windows_program_is_recognized_and_the_app_starts_once_it_closes(
        docker, nest, image, tmp_path):
    """Docker Desktop does not say "port is already allocated" when a Windows program holds the port, but "ports are
    not available" followed by the OS-localized Windows message: `port_taken` recognizes it (and the class returns
    409). Once the program closes, "Start your app" starts."""
    other = _serve("127.0.0.1", socket.AF_INET)
    port = other.server_address[1]
    technology = dataclasses.replace(nest, ports=(port,), env=(("COACH_TEST_PORT", str(port)),),
                                     dev_command="node server.js")
    prep_id = f"{random.randint(900_000, 999_999)}-{uuid.uuid4().hex[:8]}"
    volume = check_volume_name(prep_id)
    project = tmp_path / "clase" / PROJECT_DIR
    project.mkdir(parents=True)
    (project / "server.js").write_text(DEV_SERVER, encoding="utf-8")
    compose = tmp_path / "prep" / "compose.yaml"
    compose.parent.mkdir()
    compose.write_text(render_compose(prep_id=prep_id, app_id=docker.app_id, project=project, image=image,
                                      deps_volume=volume, technology=technology, services=[]), encoding="utf-8")
    try:
        docker.create_volume(volume, image)
        with pytest.raises(DockerError) as busy:
            docker.compose_up(compose, "dev")
        print(str(busy.value)[-300:].encode("ascii", "backslashreplace").decode("ascii"))
        assert port_taken(busy.value) and f":{port}" in str(busy.value)
        assert not docker.compose_running(compose, "dev")
        other.shutdown()
        other.server_close()
        docker.compose_up(compose, "dev")
        assert _get(f"http://127.0.0.1:{port}/") == "hello"
    finally:
        other.server_close()
        if compose.is_file():
            try:
                docker.compose_down(compose)
            except DockerError as error:
                print(f"compose down: {error}")
        docker.remove_volume(volume)


def test_real_a_terminal_from_before_c1c_keeps_the_port_until_it_is_recreated(docker, nest, image, tmp_path):
    """What "Start your app" does with an earlier-prepared class whose terminal is still running: its `app` publishes
    the port, and rewriting the compose does not release it; `up -d dev` fails with the port busy and leaves `app`
    untouched. `up -d app` recreates it without the port, and then `dev` starts and responds. It responds because
    `compose_up` removed the `dev` created by the failed `up`: started afterward, that one would not publish the port."""
    port = _free_port()
    old = dataclasses.replace(nest, ports=(port,), env=(("COACH_TEST_PORT", str(port)),), dev_command="")
    prep_id = f"{random.randint(900_000, 999_999)}-{uuid.uuid4().hex[:8]}"
    volume = check_volume_name(prep_id)
    project = tmp_path / "clase" / PROJECT_DIR
    project.mkdir(parents=True)
    (project / "server.js").write_text(DEV_SERVER, encoding="utf-8")
    compose = tmp_path / "prep" / "compose.yaml"
    compose.parent.mkdir()

    def write(technology):
        compose.write_text(render_compose(prep_id=prep_id, app_id=docker.app_id, project=project, image=image,
                                          deps_volume=volume, technology=technology, services=[]), encoding="utf-8")

    try:
        docker.create_volume(volume, image)
        write(old)
        docker.compose_up(compose, "app")
        write(dataclasses.replace(old, dev_command="node server.js"))
        with pytest.raises(DockerError) as busy:
            docker.compose_up(compose, "dev")
        assert port_taken(busy.value)
        assert docker.compose_running(compose, "app") and not docker.compose_running(compose, "dev")
        docker.compose_up(compose, "app")  # recreated with the new compose: without the port
        docker.compose_up(compose, "dev")
        assert _get(f"http://127.0.0.1:{port}/") == "hello"
        assert docker.compose_running(compose, "app") and docker.compose_running(compose, "dev")
    finally:
        if compose.is_file():
            try:
                docker.compose_down(compose)
            except DockerError as error:
                print(f"compose down: {error}")
        docker.remove_volume(volume)


def _mounted_volumes(docker, compose) -> dict[str, dict]:
    """Volumes mounted by the containers of `compose`'s project, with their labels (measured without going through the
    code under test)."""
    ids = docker._docker("compose", "-f", str(compose), "--profile", "dev", "ps", "-a", "-q").output.split()
    found = {}
    for container in ids:
        mounts = json.loads(docker._docker("inspect", "--format", "{{json .Mounts}}", container).output)
        for mount in mounts:
            if mount["Type"] == "volume":
                labels = docker._docker("volume", "inspect", "--format", "{{json .Labels}}", mount["Name"]).output
                found[mount["Name"]] = json.loads(labels) or {}
    return found


def test_real_stopping_the_environment_removes_its_anonymous_volumes_and_nothing_else(docker, nest, image, tmp_path):
    """`compose down` without `-v` leaves behind the anonymous volume created by `postgres:16-alpine`'s `VOLUME`:
    `compose_down` removes it after `down`, and preserves the dependency volume (external, named) and any other volume,
    including one with an anonymous-looking name not belonging to this project. Uses its own project
    (`coach-class-9xxxxx-...`), never a real class's."""
    postgres = tuple(service for service in nest.services if service.id == "postgres")
    technology = dataclasses.replace(nest, ports=(_free_port(),), dev_command="node server.js")
    prep_id = f"{random.randint(900_000, 999_999)}-{uuid.uuid4().hex[:8]}"
    volume = check_volume_name(prep_id)
    lookalike = uuid.uuid4().hex + uuid.uuid4().hex  # 64 hex chars, named and outside the project
    project = tmp_path / "clase" / PROJECT_DIR
    project.mkdir(parents=True)
    compose = tmp_path / "prep" / "compose.yaml"
    compose.parent.mkdir()
    compose.write_text(render_compose(prep_id=prep_id, app_id=docker.app_id, project=project, image=image,
                                      deps_volume=volume, technology=technology, services=postgres), encoding="utf-8")
    mounted: dict[str, dict] = {}
    try:
        docker.create_volume(volume, image)
        assert docker._docker("volume", "create", "--label", "coach.class=1", lookalike).code == 0
        docker.compose_up(compose, "app")  # and postgres, which it depends on
        mounted = _mounted_volumes(docker, compose)
        print({name: sorted(labels) for name, labels in mounted.items()})
        anonymous = [name for name, labels in mounted.items() if "com.docker.volume.anonymous" in labels]
        assert anonymous, "postgres:16-alpine declara VOLUME: su contenedor monta uno anónimo"
        assert volume in mounted and volume not in anonymous
        docker.compose_down(compose)
        assert docker._docker("ps", "-aq", "--filter", f"label=com.docker.compose.project=coach-class-{prep_id}"
                              ).output.strip() == ""
        for name in anonymous:
            assert docker._docker("volume", "inspect", name).code != 0, f"{name} sigue"
        assert docker._docker("volume", "inspect", volume).code == 0  # dependency volume stays
        assert docker._docker("volume", "inspect", lookalike).code == 0  # outside volume stays too
    finally:
        if compose.is_file():
            try:
                docker.compose_down(compose)
            except DockerError as error:
                print(f"compose down: {error}")
        for name in mounted:  # only this project's, if something failed before removing them
            if name != volume:
                docker._docker("volume", "rm", name)
        docker._docker("volume", "rm", lookalike)
        docker.remove_volume(volume)


def test_real_student_installs_respect_min_release_age(docker, image, prep, tmp_path):
    (tmp_path / ".npmrc").write_text(NPMRC, encoding="utf-8", newline="\n")
    (tmp_path / "package.json").write_text('{"name": "age-check", "version": "1.0.0", "private": true}\n',
                                           encoding="utf-8")

    def run(command):
        return docker.run(tmp_path, command, image=image, network=INTERNET, label=prep, timeout_s=120)

    assert run("npm config get min-release-age").output.strip() == "14"
    listing = run("npm view @types/node time --json > times.json")
    assert listing.exit_code == 0, listing.output
    times = _json(tmp_path / "times.json")
    limit = datetime.now(timezone.utc) - timedelta(days=14)
    fresh = [version for version, stamp in times.items()
             if re.fullmatch(r"\d+\.\d+\.\d+", version)
             and datetime.fromisoformat(stamp.replace("Z", "+00:00")) > limit]
    if not fresh:
        pytest.skip("@types/node has no release younger than 14 days right now")
    newest = max(fresh, key=lambda version: times[version])
    print("fresh @types/node version used:", newest)
    install_it = f"npm install --no-save --ignore-scripts @types/node@{newest}"
    refused = run(install_it)
    print("npm refused:", refused.output)
    assert refused.exit_code != 0 and ("ETARGET" in refused.output or "No matching version" in refused.output), refused.output
    # control: the same install with the age rule off works, so the refusal above came from min-release-age
    control = run(install_it + " --min-release-age=0")
    assert control.exit_code == 0, control.output


def test_real_aws_emulator_recipe_tls_and_cleanup(docker, prep, tmp_path):
    aws_tech = load_technologies(TECHNOLOGIES_PATH)["aws"]
    aws_svc = aws_tech.services[0]
    node_img = docker.ensure_image(aws_tech)
    svc_img = docker.ensure_service_image(aws_svc)
    net = f"{PREFIX}-awsnet-{uuid.uuid4().hex[:8]}"
    prefix = f"{PREFIX}-awssvc-{uuid.uuid4().hex[:6]}"
    project = tmp_path / "project"
    project.mkdir()

    docker.create_network(net, prep)
    started = docker.start_services(
        net, [aws_svc], prep, prefix, service_images={"aws": svc_img}, check_image=node_img
    )
    assert started.network == f"container:{prefix}-aws"
    cfg_vol = f"{prefix}-aws-cfg"
    assert started.extra_mounts == ((cfg_vol, "/home/node/.aws", True),)

    script = (
        "node -e \"fetch('https://127.0.0.1:9297/__admin/health')"
        ".then(async r => { console.log(r.status, await r.text()); process.exit(r.ok ? 0 : 1); })\""
    )
    ran = docker.run(
        project,
        script,
        image=node_img,
        network=started.network,
        label=prep,
        extra_mounts=started.extra_mounts,
        env=started.env,
        timeout_s=30,
    )
    assert ran.exit_code == 0 and "200 ok" in ran.output, ran.output
    assert "NODE_TLS_REJECT_UNAUTHORIZED" not in ran.output

    removed = docker.clean_labeled(prep)
    assert removed >= 3
    assert docker._docker("volume", "inspect", cfg_vol).code != 0
    assert docker._docker("ps", "-aq", "--filter", f"label={prep}").output.strip() == ""
