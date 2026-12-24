"""A class's environment: the compose file and launcher that the app rewrites from scratch, and its app output."""
import json
import os
from dataclasses import replace
from pathlib import Path

import pytest

from app.classes.box import ClassBox
from app.classes.environment import (
    ENV_GONE, LOG_LINE_MAX, LOG_LINES, Environment, EnvironmentGone, app_log, write_environment,
)
from app.classes.workspace import render_compose, render_launcher
from app.coach.technologies import TECHNOLOGIES_PATH, load_technologies
from app.store.courses import CourseClass
from tests.helpers import FakeDocker, make_content

NEST = load_technologies(TECHNOLOGIES_PATH)["nestjs"]
PREP_ID = "1-0123abcd"
APP_ID = "0123abcdef45"
IMAGE = "coach-class-nestjs:abc"


def ready(tmp_path, services=("redis",), **changes) -> CourseClass:
    """A ready class, with its preparation folder and its `box.json` as left by delivery."""
    root = tmp_path / "clases" / "nestjs" / "01-x"
    (root / "project").mkdir(parents=True)
    prep_dir = tmp_path / "data" / "classes" / PREP_ID
    prep_dir.mkdir(parents=True)
    ClassBox(folder=root / "project", image=IMAGE, network=f"coach-class-{PREP_ID}-net",
             deps_volume=f"coach-class-{PREP_ID}-work", label=f"coach.prep={PREP_ID}", approved=(),
             lock_mark=prep_dir / "lock.sha256", commands_log=prep_dir / "commands.jsonl",
             docker_exe=FakeDocker.exe).write(prep_dir / "box.json")
    content = replace(make_content(), services=tuple(services))
    cls = CourseClass(1, 1, 1, "Protect routes by role", "w", "new", (), tuple(services), "route", "ready",
                      prep_id=PREP_ID, prep_dir=str(prep_dir), folder=str(root),
                      deps_volume=f"coach-class-{PREP_ID}-deps", content_json=content.to_json())
    return replace(cls, **changes)


def expected_files(cls, technology, docker, services):
    """The exact files written by delivery: the compose file and launcher from `render_compose` and `render_launcher`."""
    prep_dir = Path(cls.prep_dir)
    compose = render_compose(prep_id=PREP_ID, app_id=docker.app_id, project=ClassBox.read(prep_dir / "box.json").folder,
                             image=IMAGE, deps_volume=cls.deps_volume, technology=technology, services=services)
    launcher = render_launcher(docker.exe, prep_dir / "compose.yaml", technology.ports,
                               app_from_class=bool(technology.dev_command))
    return compose, launcher


def written(env):
    return env.compose.read_text(encoding="utf-8"), env.launcher.read_bytes().decode("ascii")


def test_write_environment_rewrites_both_files_from_the_base(tmp_path):
    """A class prepared earlier: its compose published the port on `app` and had no `dev`. Rewritten completely,
    using the image from its `box.json`, its volume, and the services from its content."""
    cls = ready(tmp_path)
    docker = FakeDocker(app_id=APP_ID)
    redis = next(s for s in NEST.services if s.id == "redis")
    old = render_compose(prep_id=PREP_ID, app_id=APP_ID, project=tmp_path, image=IMAGE, deps_volume=cls.deps_volume,
                         technology=replace(NEST, dev_command=""), services=[redis])
    compose, launcher = (tmp_path / "data" / "classes" / PREP_ID / name for name in ("compose.yaml", "terminal.cmd"))
    compose.write_text(old, encoding="utf-8")
    launcher.write_text(render_launcher(docker.exe, compose, NEST.ports), encoding="utf-8", newline="")
    assert "ports" in json.loads(old)["services"]["app"]

    env = write_environment(cls, NEST, docker)

    assert env == Environment(compose=compose, launcher=launcher, project=f"coach-class-{PREP_ID}", has_app=True)
    data = json.loads(compose.read_text(encoding="utf-8"))
    app, dev = data["services"]["app"], data["services"]["dev"]
    assert "ports" not in app and dev["ports"] == ["127.0.0.1:3100:3100"] and dev["image"] == IMAGE
    assert set(data["services"]) == {"app", "dev", "redis"} and data["name"] == env.project
    assert data["volumes"]["deps"]["name"] == cls.deps_volume and app["labels"]["coach.app"] == APP_ID
    assert app["volumes"][0]["source"] == (tmp_path / "clases" / "nestjs" / "01-x" / "project").as_posix()
    _, text = written(env)
    assert "Start your app button" in text and "port is already allocated" not in text
    assert written(env) == expected_files(cls, NEST, docker, [redis])


def test_without_a_dev_command_there_is_no_app_and_the_terminal_keeps_the_port(tmp_path):
    cls = ready(tmp_path, services=())
    docker = FakeDocker()
    plain = replace(NEST, dev_command="")
    env = write_environment(cls, plain, docker)
    assert not env.has_app
    data = json.loads(env.compose.read_text(encoding="utf-8"))
    assert set(data["services"]) == {"app"} and data["services"]["app"]["ports"] == ["127.0.0.1:3100:3100"]
    assert "port is already allocated" in written(env)[1]
    assert written(env) == expected_files(cls, plain, docker, [])


def test_files_that_already_say_the_same_are_not_touched(tmp_path):
    """The terminal may be running the launcher: cmd.exe reads it line by line while running, so a file is only
    written when its contents change."""
    cls = ready(tmp_path)
    env = write_environment(cls, NEST, FakeDocker())
    for path in (env.compose, env.launcher):
        os.utime(path, ns=(1_000_000_000, 1_000_000_000))
    again = write_environment(cls, NEST, FakeDocker())
    assert again == env
    assert [os.stat(path).st_mtime_ns for path in (env.compose, env.launcher)] == [1_000_000_000] * 2
    write_environment(cls, NEST, FakeDocker(app_id=APP_ID))  # another copy of the app: another label
    assert os.stat(env.compose).st_mtime_ns != 1_000_000_000 and os.stat(env.launcher).st_mtime_ns == 1_000_000_000


def test_without_box_json_the_environment_is_gone_with_its_path(tmp_path):
    cls = ready(tmp_path)
    box = tmp_path / "data" / "classes" / PREP_ID / "box.json"
    box.unlink()
    with pytest.raises(EnvironmentGone) as gone:
        write_environment(cls, NEST, FakeDocker())
    assert str(gone.value) == ENV_GONE.format(path=box) and str(box) in str(gone.value)
    assert not (box.parent / "compose.yaml").exists() and not (box.parent / "terminal.cmd").exists()
    box.write_text("{roto", encoding="utf-8")
    with pytest.raises(EnvironmentGone):
        write_environment(cls, NEST, FakeDocker())


@pytest.mark.parametrize("prep_dir", ["", "relative/prep"])
def test_a_class_without_an_absolute_prep_dir_has_no_environment(tmp_path, prep_dir):
    with pytest.raises(EnvironmentGone):
        write_environment(ready(tmp_path, prep_dir=prep_dir), NEST, FakeDocker())


def test_broken_content_or_a_service_the_technology_lost_is_a_value_error(tmp_path):
    cls = ready(tmp_path)
    with pytest.raises(ValueError) as broken:
        write_environment(replace(cls, content_json="no es json"), NEST, FakeDocker())
    assert not isinstance(broken.value, EnvironmentGone)
    with pytest.raises(ValueError, match="redis") as lost:
        write_environment(cls, replace(NEST, services=()), FakeDocker())
    assert not isinstance(lost.value, EnvironmentGone)
    assert not (tmp_path / "data" / "classes" / PREP_ID / "compose.yaml").exists()


def test_app_log_strips_colors_and_the_compose_prefix_and_keeps_the_last_lines():
    raw = "\n".join(f"dev-1  | \x1b[32m[Nest] line {n}\x1b[39m" for n in range(250)) + "\n"
    lines = app_log(raw)
    assert len(lines) == LOG_LINES == 200
    assert lines[0] == "[Nest] line 50" and lines[-1] == "[Nest] line 249"
    assert app_log("dev-1  | a\ndev-1  | \ndev-1  | b\n") == ["a", "", "b"]
    assert app_log("") == [] and app_log("dev-1  | x\n", limit=0) == []
    assert app_log("dev-1  | one\r\ndev-1  | two\rdev-1  | three") == ["one", "two", "three"]
    assert app_log("\x1b[2J\x1b[3J\x1b[Hdev-1  | \x1b]0;title\x07ok\x1bc") == ["ok"]
    assert app_log("dev-1  | " + "x" * 2000) == ["x" * LOG_LINE_MAX]
    assert app_log("plain line without prefix") == ["plain line without prefix"]


def test_write_environment_resolves_recipe_service_tags_and_no_port_launcher(tmp_path):
    aws_tech = load_technologies(TECHNOLOGIES_PATH)["aws"]
    cls = ready(tmp_path, services=("aws",))
    docker = FakeDocker(app_id=APP_ID)
    env = write_environment(cls, aws_tech, docker)
    assert not env.has_app
    data = json.loads(env.compose.read_text(encoding="utf-8"))
    assert data["services"]["aws"]["image"] == "coach-class-svc-aws-emulator:fake"
    assert data["services"]["app"]["network_mode"] == "service:aws"
    launcher = env.launcher.read_bytes().decode("ascii")
    assert "port is already allocated" not in launcher and "de un puerto" not in launcher
