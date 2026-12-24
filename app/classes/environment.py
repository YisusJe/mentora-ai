"""The environment of a prepared class: the compose file and terminal launcher, rewritten from the source of truth
before each use, plus the student's app output (the `dev` service).

They are always regenerated from stored state (the class, its `box.json`, and the technology), never from the class
folder: this way a class prepared before `dev` existed still gets the current compose setup. None of this touches
Docker."""
from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from app.classes.box import ClassBox
from app.classes.content import ClassContent
from app.classes.workspace import render_compose, render_launcher
from app.coach.technologies import Technology
from app.i18n import DEFAULT_LOCALE, t
from app.store.courses import CourseClass

ENV_GONE = t("classes.env_gone", locale=DEFAULT_LOCALE)
CONTENT_UNREADABLE = t("classes.content_unreadable", locale=DEFAULT_LOCALE)
UNKNOWN_SERVICES = t("classes.class_unknown_services", locale=DEFAULT_LOCALE)
WRITE_FAILED = t("classes.env_write_failed", locale=DEFAULT_LOCALE)
BOX_FILE = "box.json"
COMPOSE_FILE = "compose.yaml"
LAUNCHER_FILE = "terminal.cmd"
LOG_LINES = 200
LOG_LINE_MAX = 500

# Terminal escape sequences: colors (`ESC [ ... m`), screen clears, titles (`ESC ] ... BEL`), and two-character
# sequences (`ESC c`). Apps write them even when stdout is not a TTY.
ANSI_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?|[0-~])")
# Prefix on each `compose logs` line: container (`dev-1`), alignment spaces, and pipe.
PREFIX_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]*-\d+\s*\| ?")


class EnvironmentGone(ValueError):
    """Preparation files needed to build the environment are missing or damaged."""


@dataclass(frozen=True)
class Environment:
    compose: Path
    launcher: Path
    project: str  # compose project name, `coach-class-<prep_id>`
    has_app: bool  # technology has `commands.dev`: its app is started from the class, in `dev`


def _write_if_changed(path: Path, text: str) -> None:
    """Write only when the file changes: the terminal may be executing the launcher, and `cmd.exe` reads it by byte
    offset while running (writing different content at the same offset would execute something else)."""
    data = text.encode("utf-8")
    try:
        if path.read_bytes() == data:
            return
    except OSError:
        pass  # does not exist or cannot be read: write it
    path.write_bytes(data)


def write_environment(cls: CourseClass, technology: Technology, docker, *,
                      service_images: Mapping[str, str] | None = None) -> Environment:
    """Rewrite `compose.yaml` and `terminal.cmd` in the preparation folder as delivery does, using the image and
    project from its `box.json`, the class volume, and the services from its content.

    Raises `EnvironmentGone` if `box.json` is missing or unreadable; `ValueError` if class content or services do not
    match the technology or the files cannot be written."""
    prep_dir = Path(cls.prep_dir) if cls.prep_dir else None
    box_path = prep_dir / BOX_FILE if prep_dir is not None else Path(BOX_FILE)
    if prep_dir is None or not prep_dir.is_absolute() or not cls.prep_id:
        raise EnvironmentGone(t("classes.env_gone", path=box_path))
    try:
        box = ClassBox.read(box_path)
    except ValueError as error:
        raise EnvironmentGone(t("classes.env_gone", path=box_path)) from error
    try:
        content = ClassContent.from_json(cls.content_json)
    except ValueError as error:
        raise ValueError(t("classes.content_unreadable", error=error)) from error
    by_id = {service.id: service for service in technology.services}
    unknown = [name for name in content.services if name not in by_id]
    if unknown:
        raise ValueError(t("classes.class_unknown_services", services=", ".join(unknown)))
    chosen = [by_id[name] for name in content.services]
    resolved_images = dict(service_images) if service_images is not None else {
        service.id: docker.service_image_tag(service) for service in chosen if service.recipe
    }
    compose, launcher = prep_dir / COMPOSE_FILE, prep_dir / LAUNCHER_FILE
    compose_text = render_compose(prep_id=cls.prep_id, app_id=getattr(docker, "app_id", None), project=box.folder,
                                  image=box.image, deps_volume=cls.deps_volume, technology=technology,
                                  services=chosen, service_images=resolved_images)
    has_app = bool(technology.dev_command)
    launcher_text = render_launcher(docker.exe, compose, technology.ports, app_from_class=has_app,
                                    has_ports=bool(technology.ports))
    try:
        _write_if_changed(compose, compose_text)
        _write_if_changed(launcher, launcher_text)
    except OSError as error:
        raise ValueError(t("classes.env_write_failed", error=error)) from error
    return Environment(compose=compose, launcher=launcher, project=json.loads(compose_text)["name"], has_app=has_app)


def app_log(raw: str, limit: int = LOG_LINES) -> list[str]:
    """`compose logs` output formatted for the student: without color codes or the `dev-1  | ` prefix, keeping the
    last `limit` lines each capped at `LOG_LINE_MAX` characters."""
    if limit <= 0:
        return []
    lines = [PREFIX_RE.sub("", ANSI_RE.sub("", line), count=1)[:LOG_LINE_MAX] for line in raw.splitlines()]
    return lines[-limit:]
