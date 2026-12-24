"""A class folder and what the app writes outside it.

The class root contains only `.vscode/settings.json` (the app's template) and `project/`. VS Code opens the root;
containers, the Preparer, and the student terminal only see `project/`. Nothing inside the class folder is executed on
Windows, and a folder where the user could write is never deleted or reused."""
from __future__ import annotations

import copy
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path, PureWindowsPath

from app.brain.base import CONFIG_FILES
from app.classes.docker import checked_app_id
from app.classes.packages import OTHER_LOCKFILES, write_npmrc
from app.classes.service_recipes import get_recipe
from app.coach.technologies import Service, Technology
from app.i18n import DEFAULT_LOCALE, t

PROJECT_DIR = "project"
VSCODE_PROFILE = "Coach Classes"
UNSAFE_PATH_CHARS = '"%!^&|<>'
SLUG_MAX = 40
PROJECT_EXCLUDES = ("node_modules", ".coach", ".vscode", ".claude", ".devcontainer")
NO_VSCODE = t("workspace.no_vscode", locale=DEFAULT_LOCALE)
SETTINGS_TEMPLATE = Path(__file__).parent / "templates" / "vscode-settings.json"
CREATE_NO_WINDOW = 0x08000000
COMPOSE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}\Z")  # what compose accepts as a project name
# Files obeyed by Windows, VS Code, or Claude if someone plants them inside the project.
PLANTED = (".vscode", ".devcontainer", ".claude", *CONFIG_FILES)


def slugify(title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower())[:SLUG_MAX].strip("-")
    return slug or "class"


def check_safe_path(path: Path | str, hint: str = "") -> Path:
    text = str(path)
    if any(char in text for char in UNSAFE_PATH_CHARS) or "\n" in text or "\r" in text:
        raise ValueError(t("workspace.unsafe_path", path=text, hint=hint))
    return Path(path)


def is_link(path: Path) -> bool:
    """A link of any kind. Links created by a Linux container inside a Windows folder are reparse points that
    `is_symlink()` does not recognize (and Windows does not follow, though another container will)."""
    try:
        attributes = getattr(os.lstat(path), "st_file_attributes", 0)
    except OSError:
        return True  # cannot even inspect it: treat as a link
    return bool(attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)) or path.is_symlink() \
        or path.is_junction()


def links_in(folder: Path) -> list[str]:
    """Links in the project, without descending into them or into top-level `node_modules`."""
    found = []
    if os.path.lexists(folder / "node_modules") and is_link(folder / "node_modules"):  # a link: do not descend, but report it
        found.append("node_modules")
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if d != "node_modules" or Path(root) != folder]
        for name in [*dirs, *files]:
            if is_link(Path(root) / name):
                found.append(str((Path(root) / name).relative_to(folder)))
        dirs[:] = [d for d in dirs if not is_link(Path(root) / d)]
    return found


def remove_path(path: Path) -> None:
    """Remove a file, folder, or link. A link is removed without following it, and the read-only flag is cleared only
    on the specific item that refuses deletion, never via a recursive sweep."""
    if not os.path.lexists(path):
        return
    if is_link(path):
        try:
            os.unlink(path)
        except OSError:
            os.rmdir(path)  # a Windows junction
        return
    if path.is_dir():
        for child in list(path.iterdir()):
            remove_path(child)
        _delete(path, os.rmdir)
    else:
        _delete(path, os.unlink)


def _delete(path: Path, delete) -> None:
    try:
        delete(path)
    except PermissionError:  # read-only: clear the flag on this item and retry once
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        delete(path)


def new_class_folder(classes_dir: Path, technology_id: str, position: int, title: str) -> Path:
    hint = t("workspace.classes_dir_hint")
    base = Path(os.path.abspath(classes_dir))
    check_safe_path(base, hint)
    parent = base / technology_id
    try:
        parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:  # e.g. one of the parent folders exists as a file
        raise ValueError(t("workspace.mkdir_failed", parent=parent, error=exc.strerror or exc)) from exc
    name = f"{position:02d}-{slugify(title)}"
    number = 1
    while True:
        root = parent / (name if number == 1 else f"{name}-{number}")
        check_safe_path(root, hint)
        try:
            root.mkdir()
            break
        except FileExistsError:
            number += 1
    (root / ".vscode").mkdir()
    shutil.copyfile(SETTINGS_TEMPLATE, root / ".vscode" / "settings.json")
    (root / PROJECT_DIR).mkdir()
    return root


def write_owned_files(root: Path) -> None:
    """Files that control npm, VS Code, and Claude are written by the app, never by the container or Claude."""
    project = root / PROJECT_DIR
    try:
        extra = sorted(child.name for child in root.iterdir() if child.name not in (".vscode", PROJECT_DIR))
        if extra:
            raise ValueError(t("workspace.extra_root_items", project=PROJECT_DIR, items=", ".join(extra)))
        if not project.exists() or is_link(project) or not project.is_dir():
            raise ValueError(t("workspace.project_not_dir", project=PROJECT_DIR))
        for name in (*PLANTED, ".npmrc", *OTHER_LOCKFILES):  # before touching anything in the root
            remove_path(project / name)
        remove_path(root / ".vscode")
        (root / ".vscode").mkdir()
        shutil.copyfile(SETTINGS_TEMPLATE, root / ".vscode" / "settings.json")
        write_npmrc(project)
    except OSError as exc:
        raise ValueError(t("workspace.owned_files_failed", error=exc)) from exc


def copy_project(folder: Path, target: Path, overlay: Path | None = None) -> Path:
    found = links_in(folder)
    if found:
        raise ValueError(t("workspace.project_has_links", links=", ".join(found[:5])))
    try:
        remove_path(target)
        shutil.copytree(folder, target, ignore=shutil.ignore_patterns(*PROJECT_EXCLUDES))
        if overlay is not None:
            shutil.copytree(overlay, target, dirs_exist_ok=True)
    except (OSError, shutil.Error) as exc:
        raise ValueError(t("workspace.copy_failed", error=exc)) from exc
    return target


def render_compose(*, prep_id: str, app_id: str | None, project: Path, image: str, deps_volume: str,
                   technology: Technology, services: Iterable[Service],
                   service_images: Mapping[str, str] | None = None) -> str:
    """Compose definition for the student environment. Its project is named after the preparation
    (`coach-class-<prep_id>`), not the class: class ids repeat across app copies (each data directory), so another copy
    with the same class would otherwise hijack this project. Its services and network carry `coach.class=1` and, with
    `app_id`, this copy's label.

    With `commands.dev` in the technology, the student's app is started by the class in the `dev` service (profile
    `dev`: only starts when requested), matching `app` but with that command and ports, while `app` (the terminal)
    publishes no ports. That sends app output to Docker logs, which never block; in the Windows console, stopping
    reading used to cause `nest start --watch` to hang waiting to write."""
    name = f"coach-class-{prep_id}"
    if not COMPOSE_NAME_RE.match(name):
        raise ValueError(f"Invalid compose project name: {name!r}")
    services = list(services)
    resolved_images = dict(service_images or {})
    label = {"coach.class": "1"}
    if checked_app_id(app_id) is not None:
        label["coach.app"] = app_id
    ports = [f"127.0.0.1:{port}:{port}" for port in technology.ports]

    service_defs: dict[str, dict] = {}
    top_volumes: dict[str, dict] = {"deps": {"name": deps_volume, "external": True}}
    extra_volumes: list[dict] = []
    extra_env: dict[str, str] = {}
    depends_map: dict[str, dict] = {}
    shared_service_id: str | None = None
    any_healthcheck = False
    for s in services:
        if not s.recipe:
            service_defs[s.id] = {"image": s.image, "environment": dict(s.env), "labels": label}
            depends_map[s.id] = {"condition": "service_started"}
            continue
        recipe = get_recipe(s.recipe)
        svc_image = resolved_images.get(s.id, s.image)
        if not svc_image:
            raise ValueError(f"Missing resolved image for service '{s.id}'.")
        svc_def: dict = {
            "image": svc_image,
            "environment": dict(s.env),
            "labels": label,
        }
        if recipe.command:
            svc_def["command"] = list(recipe.command)
        if recipe.config_dir:
            cfg_name = f"{s.id}_config"
            svc_def["volumes"] = [{"type": "volume", "source": cfg_name, "target": recipe.config_dir}]
            top_volumes[cfg_name] = {"labels": label}
            if recipe.client_mount:
                extra_volumes.append({"type": "volume", "source": cfg_name, "target": recipe.client_mount, "read_only": True})
        if recipe.compose_healthcheck:
            svc_def["healthcheck"] = copy.deepcopy(recipe.compose_healthcheck)
            depends_map[s.id] = {"condition": "service_healthy"}
            any_healthcheck = True
        else:
            depends_map[s.id] = {"condition": "service_started"}
        if recipe.share_network:
            shared_service_id = s.id
        extra_env.update(recipe.client_env)
        service_defs[s.id] = svc_def

    app: dict = {
        "image": image, "user": "node", "command": ["sleep", "infinity"], "working_dir": "/workspace",
        "environment": {**dict(technology.env), **extra_env},
        "labels": label, "cap_drop": ["ALL"], "security_opt": ["no-new-privileges:true"],
        "pids_limit": 512, "mem_limit": "2g",
        "depends_on": depends_map if any_healthcheck else [s.id for s in services],
        "volumes": [{"type": "bind", "source": project.as_posix(), "target": "/workspace"},
                    {"type": "volume", "source": "deps", "target": "/workspace/node_modules"},
                    *extra_volumes],
    }
    if shared_service_id is not None:
        app["network_mode"] = f"service:{shared_service_id}"
        roles = {"app": app}
    else:
        roles = {"app": app if technology.dev_command else {**app, "ports": ports}}
        if technology.dev_command:
            roles["dev"] = {**app, "command": shlex.split(technology.dev_command), "ports": ports, "profiles": ["dev"]}
    data: dict = {
        "name": name,
        "services": {**roles, **service_defs},
        "networks": {"default": {"labels": label}},
        "volumes": top_volumes,
    }
    return json.dumps(data, indent=2).replace("$", "$$")  # compose interpolates variables


_UNSAFE_ECHO_CHARS = set("()%!^&|<>\r\n")


def _safe_echo(text: str) -> str:
    """Ensure translated launcher comments/echo lines are strictly ASCII and free of cmd.exe metacharacters."""
    if not text.isascii() or any(char in _UNSAFE_ECHO_CHARS for char in text):
        raise ValueError("Launcher message contains non-ASCII characters or unsafe cmd.exe metacharacters.")
    return text


def _ports_text(ports: Sequence[int], *, locale: str | None = None) -> str:
    if any(isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535 for port in ports):
        raise ValueError(t("workspace.ports_not_numbers", locale=locale))
    if len(ports) == 1:
        return t("terminal.port_one", locale=locale, port=ports[0])
    if ports:
        return t("terminal.port_many", locale=locale, ports=", ".join(str(port) for port in ports))
    return t("terminal.port_generic", locale=locale)


def render_launcher(docker_exe: str, compose: Path, ports: Sequence[int] = (), *,
                    app_from_class: bool = False, has_ports: bool = True,
                    locale: str | None = None) -> str:
    """Runs on Windows, so it changes out of the class folder, disables executable lookup in the working directory, and
    invokes docker by its absolute path. If `compose up` fails, explains the common causes: Docker stopped or a class
    port taken (by another program or another class's environment, which stays running until stopped in Docker
    Desktop). ASCII-only and no parentheses inside `echo`: a `)` would close the `if` block.

    With `app_from_class` (the technology has `commands.dev`), the app is started by the class in the `dev` service
    and the terminal publishes no ports: there is no busy port to explain, and it reminds where the app is started
    (one started manually in the terminal runs, but is unreachable from Windows)."""
    if not PureWindowsPath(docker_exe).is_absolute():
        raise ValueError(t("workspace.docker_exe_not_abs", locale=locale))
    check_safe_path(docker_exe)
    check_safe_path(compose)
    busy = _safe_echo(_ports_text(ports, locale=locale))
    port_help = [] if (app_from_class or not has_ports) else [
        f"  echo {_safe_echo(t('terminal.port_help_1', locale=locale, busy=busy))}",
        f"  echo {_safe_echo(t('terminal.port_help_2', locale=locale))}",
        f"  echo {_safe_echo(t('terminal.port_help_3', locale=locale))}",
        f"  echo {_safe_echo(t('terminal.port_help_4', locale=locale))}",
    ]
    notice = [f"echo {_safe_echo(t('terminal.app_from_class_notice', locale=locale))}"] \
        if app_from_class else []
    lines = [
        "@echo off",
        _safe_echo(t("terminal.rem", locale=locale)),
        'cd /d "%~dp0"',
        'set "NoDefaultCurrentDirectoryInExePath=1"',
        f'"{docker_exe}" compose -f "{compose}" up -d',
        "if errorlevel 1 (",
        "  echo.",
        f"  echo {_safe_echo(t('terminal.up_failed', locale=locale))}",
        *port_help,
        f"  echo {_safe_echo(t('terminal.docker_help_1', locale=locale))}",
        f"  echo {_safe_echo(t('terminal.docker_help_2', locale=locale))}",
        "  pause",
        "  exit /b 1",
        ")",
        *notice,
        f'"{docker_exe}" compose -f "{compose}" exec app bash',
    ]
    return "\r\n".join(lines) + "\r\n"


def open_vscode(folder: Path, cwd: Path) -> None:
    """Open the class root (the one holding `.vscode/`) in its profile. The process never starts inside it."""
    code = shutil.which("code")
    if code is None:
        raise ValueError(t("workspace.no_vscode"))
    check_safe_path(folder)
    subprocess.Popen([code, "--profile", VSCODE_PROFILE, str(folder)], cwd=cwd,
                     env={**os.environ, "NoDefaultCurrentDirectoryInExePath": "1"},
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", CREATE_NO_WINDOW),
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def open_terminal(launcher: Path) -> None:
    if sys.platform != "win32":
        raise ValueError(t("workspace.terminal_windows_only"))
    check_safe_path(launcher)
    os.startfile(str(launcher))
