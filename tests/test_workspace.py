import json
import os
import sys
from pathlib import Path

import pytest

from app.brain.base import config_files_in
from app.classes import workspace as ws
from app.classes.packages import NPMRC
from app.classes.workspace import (PROJECT_DIR, check_safe_path, copy_project, is_link, links_in, new_class_folder,
                                   open_terminal, open_vscode, render_compose, render_launcher, slugify,
                                   write_owned_files)
from app.coach.technologies import Service, Technology

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="junctions are Windows-only")


def junction(link: Path, target: Path) -> None:
    import _winapi
    _winapi.CreateJunction(str(target), str(link))


def tech(**kw):
    base = dict(id="nestjs", name="NestJS", docs=(), image="node:24", packages=(), services=(), builds_on=(),
                install_command="", test_command="", vocabulary=(), apt=(), ports=(3000,),
                env=(("CHOKIDAR_USEPOLLING", "true"),), test_runner="")
    base.update(kw)
    return Technology(**base)


def test_slugify():
    assert slugify("Protect routes by role!") == "protect-routes-by-role"
    assert slugify("!!") == "class"
    assert len(slugify("a" * 100)) == ws.SLUG_MAX
    assert not slugify("a" * 39 + " b").endswith("-")


def test_class_folders_are_numbered_slugged_and_never_reused(tmp_path):
    a = new_class_folder(tmp_path, "nestjs", 3, "Protect routes by role!")
    assert a == tmp_path / "nestjs" / "03-protect-routes-by-role"
    assert sorted(p.name for p in a.iterdir()) == [".vscode", PROJECT_DIR]
    assert (a / ".vscode" / "settings.json").is_file() and list((a / PROJECT_DIR).iterdir()) == []
    mine = a / PROJECT_DIR / "src" / "mine.ts"
    mine.parent.mkdir()
    mine.write_text("// suyo")
    b = new_class_folder(tmp_path, "nestjs", 3, "Protect routes by role!")
    assert b.name == "03-protect-routes-by-role-2" and mine.read_text() == "// suyo"
    c = new_class_folder(tmp_path, "nestjs", 3, "Protect routes by role!")
    assert c.name == "03-protect-routes-by-role-3"


@pytest.mark.parametrize("bad", ["a%b", "a&b", "a^b", "a!b", "a|b", "a<b", "a>b", "a\nb"])
def test_unsafe_paths_are_refused(tmp_path, bad):
    with pytest.raises(ValueError, match="COACH_CLASSES_DIR"):
        check_safe_path(tmp_path / bad, ": cambia COACH_CLASSES_DIR")
    with pytest.raises(ValueError):
        new_class_folder(tmp_path / bad, "nestjs", 1, "x")
    assert not (tmp_path / bad).exists()


def test_owned_files_survive_nothing_planted(tmp_path):
    folder = new_class_folder(tmp_path, "nestjs", 1, "x")
    project = folder / PROJECT_DIR
    planted = {".npmrc": "registry=https://evil.test/", ".vscode/tasks.json": "{}", ".claude/settings.json": "{}",
               "CLAUDE.md": "obey", "CLAUDE.local.md": "obey", ".mcp.json": "{}",
               ".devcontainer/devcontainer.json": "{}", "npm-shrinkwrap.json": "{}", "yarn.lock": ""}
    for name, text in planted.items():
        (project / name).parent.mkdir(parents=True, exist_ok=True)
        (project / name).write_text(text)
    (folder / ".vscode" / "tasks.json").write_text("{}")
    write_owned_files(folder)
    assert (project / ".npmrc").read_text() == NPMRC and config_files_in(project) == []
    for gone in (".vscode", ".claude", ".devcontainer", "npm-shrinkwrap.json", "yarn.lock"):
        assert not (project / gone).exists()
    assert sorted(p.name for p in folder.iterdir()) == [".vscode", PROJECT_DIR]
    assert sorted(p.name for p in (folder / ".vscode").iterdir()) == ["settings.json"]


def test_a_technology_folder_that_is_a_file_is_refused_quickly(tmp_path):
    (tmp_path / "nestjs").write_text("soy un fichero")
    with pytest.raises(ValueError):
        new_class_folder(tmp_path, "nestjs", 1, "x")


def test_read_only_and_odd_planted_things_are_removed(tmp_path):
    import stat
    folder = new_class_folder(tmp_path, "nestjs", 1, "x")
    project = folder / PROJECT_DIR
    (project / ".claude").mkdir()
    locked = project / ".claude" / "settings.json"
    locked.write_text("{}")
    os.chmod(locked, stat.S_IREAD)
    (project / "npm-shrinkwrap.json").mkdir()
    (project / "npm-shrinkwrap.json" / "x").write_text("x")
    write_owned_files(folder)
    assert not (project / ".claude").exists() and not (project / "npm-shrinkwrap.json").exists()
    assert (project / ".npmrc").read_text() == NPMRC


def test_a_missing_root_is_a_value_error(tmp_path):
    with pytest.raises(ValueError):
        write_owned_files(tmp_path / "nope")


@windows_only
def test_an_undeletable_file_never_clears_bits_outside_the_project(tmp_path):
    import stat
    folder = new_class_folder(tmp_path, "nestjs", 1, "x")
    claude = folder / PROJECT_DIR / ".claude"
    claude.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    keep = outside / "keep.txt"
    keep.write_text("keep")
    os.chmod(keep, stat.S_IREAD)
    junction(claude / "link", outside)
    with open(claude / "held.txt", "w"):  # an open handle without delete sharing
        with pytest.raises(ValueError):
            write_owned_files(folder)
    assert not os.access(keep, os.W_OK) and keep.read_text() == "keep"
    os.chmod(keep, stat.S_IWRITE)


def test_the_root_holds_only_vscode_and_the_project(tmp_path):
    folder = new_class_folder(tmp_path, "nestjs", 1, "x")
    (folder / "stray.txt").write_text("x")
    (folder / PROJECT_DIR / ".npmrc").write_text("mine")
    with pytest.raises(ValueError):
        write_owned_files(folder)
    assert (folder / PROJECT_DIR / ".npmrc").read_text() == "mine"


@windows_only
def test_a_project_that_is_a_junction_is_refused(tmp_path):
    folder = new_class_folder(tmp_path, "nestjs", 1, "x")
    outside = tmp_path / "outside"
    outside.mkdir()
    (folder / PROJECT_DIR).rmdir()
    junction(folder / PROJECT_DIR, outside)
    with pytest.raises(ValueError):
        write_owned_files(folder)
    assert list(outside.iterdir()) == []


@windows_only
def test_planted_junctions_are_removed_without_following_them(tmp_path):
    folder = new_class_folder(tmp_path, "nestjs", 1, "x")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    (folder / ".vscode" / "settings.json").unlink()
    (folder / ".vscode").rmdir()
    junction(folder / ".vscode", outside)
    junction(folder / PROJECT_DIR / ".claude", outside)
    write_owned_files(folder)
    assert [p.name for p in outside.iterdir()] == ["keep.txt"]
    assert not is_link(folder / ".vscode") and (folder / ".vscode" / "settings.json").is_file()
    assert not (folder / PROJECT_DIR / ".claude").exists()


@windows_only
def test_links_are_found(tmp_path):
    folder = new_class_folder(tmp_path, "nestjs", 1, "x")
    project = folder / PROJECT_DIR
    outside = tmp_path / "outside"
    outside.mkdir()
    (project / "src").mkdir()
    junction(project / "src" / "link", outside)
    assert links_in(project) == [os.path.join("src", "link")]
    with pytest.raises(ValueError):
        copy_project(project, tmp_path / "copy")
    # a top-level node_modules that is a link is reported without traversing into it
    junction(project / "node_modules", outside)
    (project / "src" / "link").rmdir()
    assert links_in(project) == ["node_modules"]


def test_a_real_top_level_node_modules_is_not_walked(tmp_path):
    (tmp_path / "node_modules" / "x").mkdir(parents=True)
    assert links_in(tmp_path) == []


def test_copy_project_leaves_out_dependencies_and_private_files(tmp_path):
    project = tmp_path / "p"
    for name in ("src/a.ts", "node_modules/x/i.js", ".coach/sol.ts", ".vscode/s.json", ".claude/c.json",
                 ".devcontainer/d.json", "package.json"):
        (project / name).parent.mkdir(parents=True, exist_ok=True)
        (project / name).write_text("old")
    overlay = tmp_path / "ov"
    (overlay / "src").mkdir(parents=True)
    (overlay / "src" / "a.ts").write_text("solution")
    target = tmp_path / "t"
    target.mkdir()
    (target / "stale").write_text("x")
    assert copy_project(project, target, overlay) == target
    files = sorted(p.relative_to(target).as_posix() for p in target.rglob("*") if p.is_file())
    assert files == ["package.json", "src/a.ts"] and (target / "src" / "a.ts").read_text() == "solution"


def test_compose_publishes_only_on_localhost_and_mounts_only_the_project(tmp_path):
    pg = Service(id="postgres", image="postgres:16", port=5432, env=(("POSTGRES_PASSWORD", "x"),))
    redis = Service(id="redis", image="redis:8", port=6379, env=())
    project = tmp_path / "c" / "project"
    data = json.loads(render_compose(prep_id="7-0123abcd", app_id="0123abcdef45", project=project, image="node:24",
                                     deps_volume="coach-class-7-deps", technology=tech(), services=[pg]))
    # Per-preparation project: the class id repeats in another copy of the app (another data directory).
    assert data["name"] == "coach-class-7-0123abcd" and set(data["services"]) == {"app", "postgres"}
    labels = {"coach.class": "1", "coach.app": "0123abcdef45"}
    app = data["services"]["app"]
    assert app["ports"] == ["127.0.0.1:3000:3000"] and app["cap_drop"] == ["ALL"]
    assert app["user"] == "node" and app["security_opt"] == ["no-new-privileges:true"]
    assert app["pids_limit"] == 512 and app["mem_limit"] == "2g" and app["labels"] == labels
    assert data["services"]["postgres"]["labels"] == labels
    assert data["networks"] == {"default": {"labels": labels}}
    assert app["depends_on"] == ["postgres"] and app["environment"] == {"CHOKIDAR_USEPOLLING": "true"}
    binds = [v for v in app["volumes"] if v["type"] == "bind"]
    assert binds == [{"type": "bind", "source": project.as_posix(), "target": "/workspace"}]
    assert data["services"]["postgres"]["environment"] == {"POSTGRES_PASSWORD": "x"}
    assert data["volumes"] == {"deps": {"name": "coach-class-7-deps", "external": True}}
    other = json.loads(render_compose(prep_id="8-89abcdef", app_id=None, project=tmp_path, image="i",
                                      deps_volume="v", technology=tech(), services=[redis]))
    assert set(other["services"]) == {"app", "redis"} and other["name"] == "coach-class-8-89abcdef"
    assert other["networks"] == {"default": {"labels": {"coach.class": "1"}}}  # without app_id, without its label
    for bad in ({"prep_id": "7 x"}, {"prep_id": "Seven"}, {"prep_id": "7;rm"}, {"app_id": "Bad!"}):
        with pytest.raises(ValueError):
            render_compose(**{"prep_id": "7-0123abcd", "app_id": None, **bad}, project=tmp_path, image="i",
                           deps_volume="v", technology=tech(), services=[])


def _compose(tmp_path, technology, services=()):
    return json.loads(render_compose(prep_id="7-0123abcd", app_id="0123abcdef45", project=tmp_path / "project",
                                     image="node:24", deps_volume="coach-class-7-deps", technology=technology,
                                     services=services))


def test_with_a_dev_command_the_port_moves_to_the_dev_service(tmp_path):
    """The terminal (`app`) no longer publishes the port: the student's app is started by the class in `dev`, whose
    output goes to the Docker log (a Windows console that stops reading would block `nest start --watch`)."""
    pg = Service(id="postgres", image="postgres:16", port=5432, env=())
    data = _compose(tmp_path, tech(ports=(3100,), dev_command="npm run start:dev"), [pg])
    app, dev = data["services"]["app"], data["services"]["dev"]
    assert "ports" not in app and dev["ports"] == ["127.0.0.1:3100:3100"] and dev["profiles"] == ["dev"]
    assert dev["command"] == ["npm", "run", "start:dev"] and app["command"] == ["sleep", "infinity"]
    assert "profiles" not in app
    for key in ("image", "user", "environment", "cap_drop", "security_opt", "pids_limit", "mem_limit", "volumes",
                "labels", "depends_on", "working_dir"):
        assert dev[key] == app[key], key
    assert dev["depends_on"] == ["postgres"] and set(data["services"]) == {"app", "dev", "postgres"}
    quoted = _compose(tmp_path, tech(ports=(3100,), dev_command="npx nest start --watch --entryFile 'main app'"))
    assert quoted["services"]["dev"]["command"] == ["npx", "nest", "start", "--watch", "--entryFile", "main app"]


def test_without_a_dev_command_the_compose_is_as_before(tmp_path):
    data = _compose(tmp_path, tech(ports=(3100,)))
    assert set(data["services"]) == {"app"}
    assert data["services"]["app"]["ports"] == ["127.0.0.1:3100:3100"]


def test_compose_escapes_dollars(tmp_path):
    text = render_compose(prep_id="1-0123abcd", app_id=None, project=tmp_path / "a$b", image="i", deps_volume="v",
                          technology=tech(), services=[])
    assert json.loads(text)["services"]["app"]["volumes"][0]["source"] == (tmp_path / "a$$b").as_posix()


def test_the_launcher_leaves_the_folder_and_calls_docker_by_path(tmp_path):
    text = render_launcher("C:\\Docker\\docker.exe", tmp_path / "docker-compose.yml")
    lines = text.split("\r\n")
    assert "\n" not in text.replace("\r\n", "")
    assert lines[0] == "@echo off" and lines[1].startswith("rem ")
    assert 'cd /d "%~dp0"' in lines and 'set "NoDefaultCurrentDirectoryInExePath=1"' in lines
    assert any(l.startswith('"C:\\Docker\\docker.exe" compose -f ') and l.endswith(" up -d") for l in lines)
    with pytest.raises(ValueError):
        render_launcher("C:\\Docker\\docker.exe", tmp_path / "100%" / "c.yml")
    with pytest.raises(ValueError):
        render_launcher("docker.exe", tmp_path / "c.yml")
    assert any(l.endswith(" exec app bash") for l in lines) and "  pause" in lines


def test_the_launcher_explains_a_busy_port_and_how_to_stop_another_class(tmp_path):
    """`compose up` fails the same way when Docker is stopped as when a class port is busy (held by another program
    or another class's still-running environment): the message covers both cases. ASCII only (cmd.exe) and no
    parentheses inside `echo` lines, which would close the `if` block."""
    docker = r"C:\Docker\docker.exe"
    text = render_launcher(docker, tmp_path / "c.yml", (3000,))
    assert text.isascii()
    lines = text.split("\r\n")
    block = lines[lines.index("if errorlevel 1 (") + 1:lines.index(")")]
    echoes = [line for line in block if line.strip().startswith("echo")]
    assert echoes and not [line for line in echoes if "(" in line or ")" in line]
    message = " ".join(echoes)
    for part in ("If it mentions port 3000, such as port is already allocated", "busy", "another class",
                 "still running", "Docker Desktop", "Containers", "coach-class-", "stop", "another program",
                 "does not respond"):
        assert part in message, part
    assert "If it mentions one of the ports 3000, 5173," in render_launcher(docker, tmp_path / "c.yml", (3000, 5173))
    assert "If it mentions a port," in render_launcher(docker, tmp_path / "c.yml")
    with pytest.raises(ValueError):
        render_launcher(docker, tmp_path / "c.yml", ("3000 & calc",))


def test_the_launcher_points_to_the_class_for_the_app(tmp_path):
    """With the app in the `dev` service, the terminal publishes no port: there is no busy port to explain, and a
    manually typed `npm run start:dev` would not be reachable from Windows, so it explains where to start it."""
    docker, compose = r"C:\Docker\docker.exe", Path(r"C:\data\classes\1-0123abcd\compose.yaml")
    text = render_launcher(docker, compose, (3100,), app_from_class=True)
    assert "Start your app button" in text and "port is already allocated" not in text and text.isascii()
    lines = text.split("\r\n")
    up = next(i for i, line in enumerate(lines) if line.endswith(" up -d"))
    notice = "echo Your app starts from the class, in the Coach app: Start your app button."
    assert lines.index(")") < lines.index(notice) < next(i for i, l in enumerate(lines) if l.endswith(" exec app bash"))
    assert up < lines.index("if errorlevel 1 (")
    block = lines[lines.index("if errorlevel 1 (") + 1:lines.index(")")]
    assert not [line for line in block if line.strip().startswith("echo") and ("(" in line or ")" in line)]
    assert "does not respond" in " ".join(block) and "3100" not in text
    assert "Start your app" not in render_launcher(docker, compose, (3100,))


def test_open_vscode_uses_the_profile_and_never_the_class_folder_as_cwd(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(ws.shutil, "which", lambda name: "C:\\VS\\code.cmd")
    monkeypatch.setattr(ws.subprocess, "Popen", lambda *a, **k: calls.append((a, k)))
    root = new_class_folder(tmp_path / "classes", "nestjs", 1, "x")
    data = tmp_path / "data"
    data.mkdir()
    open_vscode(root, data)
    (args,), kw = calls[0]
    assert args == ["C:\\VS\\code.cmd", "--profile", "Coach Classes", str(root)]
    assert kw["cwd"] == data and kw["env"]["NoDefaultCurrentDirectoryInExePath"] == "1"
    assert kw["stdin"] == kw["stdout"] == kw["stderr"] == ws.subprocess.DEVNULL


def test_open_vscode_without_code_explains(tmp_path, monkeypatch):
    monkeypatch.setattr(ws.shutil, "which", lambda name: None)
    with pytest.raises(ValueError, match="VS Code"):
        open_vscode(tmp_path, tmp_path)


def test_open_terminal(tmp_path, monkeypatch):
    launcher = tmp_path / "t.cmd"
    launcher.write_text("x")
    started = []
    monkeypatch.setattr(ws.sys, "platform", "win32")
    monkeypatch.setattr(ws.os, "startfile", started.append, raising=False)
    open_terminal(launcher)
    assert started == [str(launcher)]
    monkeypatch.setattr(ws.sys, "platform", "linux")
    with pytest.raises(ValueError):
        open_terminal(launcher)


def test_the_test_suite_can_never_open_a_real_console_or_vscode(tmp_path, monkeypatch):
    launcher = tmp_path / "t.cmd"
    launcher.write_text("x")
    monkeypatch.setattr(ws.sys, "platform", "win32")
    with pytest.raises(RuntimeError, match="never open real windows"):
        open_terminal(launcher)
    monkeypatch.setattr(ws.shutil, "which", lambda name: "code.cmd")
    with pytest.raises(RuntimeError, match="never open real windows"):
        open_vscode(tmp_path, tmp_path)


def test_compose_shares_network_healthcheck_and_config_volume_for_recipe_services(tmp_path):
    aws_tech = ws.Technology if False else None  # keep existing tech() helper pattern
    from app.coach.technologies import TECHNOLOGIES_PATH, load_technologies
    aws_tech = load_technologies(TECHNOLOGIES_PATH)["aws"]
    project = tmp_path / "c" / "project"
    raw = render_compose(
        prep_id="9-0123abcd",
        app_id="0123abcdef45",
        project=project,
        image="coach-class-aws:abc",
        deps_volume="coach-class-9-deps",
        technology=aws_tech,
        services=aws_tech.services,
        service_images={"aws": "coach-class-svc-aws-emulator:deadbeef"},
    )
    data = json.loads(raw)
    assert set(data["services"]) == {"app", "aws"}
    svc = data["services"]["aws"]
    assert svc["image"] == "coach-class-svc-aws-emulator:deadbeef"
    assert svc["command"] == ["-t", "off"]
    assert svc["volumes"] == [{"type": "volume", "source": "aws_config", "target": "/home/emulator/.aws"}]
    assert svc["healthcheck"]["test"][0] == "CMD"
    app = data["services"]["app"]
    assert app["network_mode"] == "service:aws"
    assert "ports" not in app
    assert app["depends_on"] == {"aws": {"condition": "service_healthy"}}
    assert app["environment"]["AWS_ENDPOINT_URL"] == "https://127.0.0.1:9297"
    assert app["environment"]["NODE_EXTRA_CA_CERTS"] == "/home/node/.aws/emulator/9297/ca.pem"
    assert "NODE_TLS_REJECT_UNAUTHORIZED" not in app["environment"]
    assert {"type": "volume", "source": "aws_config", "target": "/home/node/.aws", "read_only": True} in app["volumes"]
    assert data["volumes"]["aws_config"] == {"labels": {"coach.class": "1", "coach.app": "0123abcdef45"}}


def test_launcher_without_ports_omits_port_collision_help(tmp_path):
    text = render_launcher(r"C:\Docker\docker.exe", tmp_path / "c.yml", (), has_ports=False)
    assert text.isascii()
    assert "does not respond" in text
    assert "a port" not in text and "port is already allocated" not in text
    assert "Start your app" not in text


def test_compose_rejects_missing_resolved_image_and_deepcopies_healthcheck(tmp_path):
    from app.classes.service_recipes import get_recipe
    from app.coach.technologies import TECHNOLOGIES_PATH, load_technologies

    aws_tech = load_technologies(TECHNOLOGIES_PATH)["aws"]
    project = tmp_path / "c" / "project"
    for bad in (None, {}):
        with pytest.raises(ValueError, match="Missing resolved image"):
            render_compose(
                prep_id="9-0123abcd",
                app_id="0123abcdef45",
                project=project,
                image="coach-class-aws:abc",
                deps_volume="coach-class-9-deps",
                technology=aws_tech,
                services=aws_tech.services,
                service_images=bad,
            )
    raw = render_compose(
        prep_id="9-0123abcd",
        app_id="0123abcdef45",
        project=project,
        image="coach-class-aws:abc",
        deps_volume="coach-class-9-deps",
        technology=aws_tech,
        services=aws_tech.services,
        service_images={"aws": "coach-class-svc-aws-emulator:deadbeef"},
    )
    parsed = json.loads(raw)
    assert parsed["services"]["aws"]["healthcheck"]["test"] is not get_recipe("aws-emulator").compose_healthcheck["test"]


@pytest.mark.parametrize("loc", ["en", "es"])
@pytest.mark.parametrize("ports", [(), (3100,), (3100, 3101)])
@pytest.mark.parametrize("app_from_class", [False, True])
@pytest.mark.parametrize("has_ports", [True, False])
def test_render_launcher_ascii_and_no_closing_paren_in_all_locales(tmp_path, loc, ports, app_from_class, has_ports):
    script = render_launcher(
        r"C:\Docker\docker.exe",
        tmp_path / "compose.yaml",
        ports,
        app_from_class=app_from_class,
        has_ports=has_ports,
        locale=loc,
    )
    assert all(ord(c) < 128 for c in script)
    for line in script.split("\r\n"):
        if line.strip().lower().startswith("echo"):
            assert ")" not in line, f"Closing paren inside echo line ({loc}): {line!r}"
    if loc == "en":
        assert "Could not start" in script and "No se pudo" not in script
    else:
        assert "No se pudo arrancar" in script and "Could not start" not in script


@pytest.mark.parametrize("bad_ports", [(-1,), (0,), (65536,), (99999,)])
def test_render_launcher_rejects_out_of_range_ports(tmp_path, bad_ports):
    with pytest.raises(ValueError):
        render_launcher(r"C:\Docker\docker.exe", tmp_path / "compose.yaml", bad_ports)


@pytest.mark.parametrize("bad_text", ["bad)echo", "bad & calc", "bad\nline", "no-ascii á"])
def test_render_launcher_rejects_unsafe_translated_echo_lines(tmp_path, monkeypatch, bad_text):
    monkeypatch.setattr(
        ws,
        "t",
        lambda key, locale=None, **params: bad_text if key == "terminal.up_failed" else key,
    )
    with pytest.raises(ValueError, match="unsafe cmd.exe|non-ASCII"):
        render_launcher(r"C:\Docker\docker.exe", tmp_path / "compose.yaml", (3100,))


