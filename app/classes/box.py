"""What a container needs from a class preparation, stored in a file read by the tool server."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from app.classes.docker import CONTAINER_NET_PREFIX, checked_app_id, prefixed_name
from app.coach.technologies import ENV_KEY_RE, ENV_VALUE_MAX, PACKAGE_RE

MAJOR_RE = re.compile(r"[0-9]+\Z", re.ASCII)  # ASCII digits only: the major reaches a shell command
RUN_TIMEOUT_S = 300.0  # timeout before `run` kills a command (seconds)


def _inside(path: Path, root: Path) -> bool:
    """Whether `path` is inside `root`, as written or with symlinks resolved. If indeterminate, returns True (fail
    closed)."""
    try:
        return path.is_relative_to(root) or Path(os.path.realpath(path)).is_relative_to(os.path.realpath(root))
    except (OSError, ValueError):
        return True


@dataclass(frozen=True)
class ClassBox:
    folder: Path  # <class>/project: the only directory containers see, mounted at /workspace
    image: str
    network: str
    deps_volume: str
    label: str
    approved: tuple[tuple[str, str | None], ...]
    lock_mark: Path
    commands_log: Path
    install: bool = True
    run_timeout_s: float = RUN_TIMEOUT_S
    app_id: str | None = None  # this app copy's id: anything launched by the tool server carries its label
    # The docker.exe resolved by the app: the tool server runs inside the class folder and must never look it up
    # by name (which would find a planted docker.cmd there). `read` enforces this.
    docker_exe: str | None = None
    extra_mounts: tuple[tuple[str, str, bool], ...] = ()
    env: tuple[tuple[str, str], ...] = ()

    def approved_map(self) -> dict[str, str | None]:
        return dict(self.approved)

    def write(self, path: Path) -> None:
        data = {"folder": str(self.folder), "image": self.image, "network": self.network,
                "deps_volume": self.deps_volume, "label": self.label,
                "approved": [[name, major] for name, major in self.approved],
                "lock_mark": str(self.lock_mark), "commands_log": str(self.commands_log),
                "install": self.install, "run_timeout_s": self.run_timeout_s, "app_id": self.app_id,
                "docker_exe": self.docker_exe,
                "extra_mounts": [[src, dst, ro] for src, dst, ro in self.extra_mounts],
                "env": [[k, v] for k, v in self.env]}
        Path(path).write_text(json.dumps(data, ensure_ascii=True, indent=2), encoding="utf-8")

    @classmethod
    def read(cls, path: Path) -> "ClassBox":
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise ValueError(f"Cannot read the box file: {error}") from error
        if not isinstance(data, dict):
            raise ValueError("The box file is not an object.")
        for key in ("folder", "image", "network", "deps_volume", "label", "lock_mark", "commands_log", "docker_exe"):
            if not isinstance(data.get(key), str) or not data[key]:
                raise ValueError(f"The box file lacks a valid '{key}'.")
        approved = data.get("approved")
        if not isinstance(approved, list):
            raise ValueError("The box file lacks 'approved'.")
        pairs = []
        for item in approved:
            if (not isinstance(item, list) or len(item) != 2 or not isinstance(item[0], str)
                    or not PACKAGE_RE.match(item[0])
                    or not (item[1] is None or (isinstance(item[1], str) and MAJOR_RE.match(item[1])))):
                raise ValueError(f"Bad approved package entry: {item!r}")
            pairs.append((item[0], item[1]))
        install, timeout = data.get("install", True), data.get("run_timeout_s", RUN_TIMEOUT_S)
        if not isinstance(install, bool):
            raise ValueError("'install' must be true or false.")
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
            raise ValueError("'run_timeout_s' must be a positive number.")
        app_id = data.get("app_id")
        try:
            checked_app_id(app_id)
        except ValueError:
            raise ValueError("'app_id' must be a short lowercase id or null.") from None
        folder = Path(data["folder"])
        if not folder.is_absolute():
            raise ValueError("'folder' must be an absolute path.")
        docker_exe = Path(data["docker_exe"])
        if not docker_exe.is_absolute() or docker_exe.suffix.lower() != ".exe" or not docker_exe.is_file():
            raise ValueError("'docker_exe' must be the absolute path of an existing .exe file.")
        if _inside(docker_exe, folder.parent):
            raise ValueError("'docker_exe' cannot be inside the class folder.")
        network = data["network"]
        if network.startswith(CONTAINER_NET_PREFIX):
            prefixed_name(network.removeprefix(CONTAINER_NET_PREFIX), "Container")
        else:
            prefixed_name(network, "Network")
        raw_mounts = data.get("extra_mounts", [])
        if not isinstance(raw_mounts, list):
            raise ValueError("'extra_mounts' must be a list.")
        extra_mounts: list[tuple[str, str, bool]] = []
        for entry in raw_mounts:
            if (not isinstance(entry, list) or len(entry) != 3 or not isinstance(entry[0], str)
                    or not isinstance(entry[1], str) or entry[2] is not True):
                raise ValueError(f"Bad extra_mount entry: {entry!r}")
            prefixed_name(entry[0], "Mount volume")
            if not entry[1].startswith("/") or any(c in entry[1] for c in (":", "\n", "\r", "\x00")):
                raise ValueError(f"Bad extra_mount target: {entry[1]!r}")
            extra_mounts.append((entry[0], entry[1], True))
        raw_env = data.get("env", [])
        if not isinstance(raw_env, list):
            raise ValueError("'env' must be a list.")
        env_pairs: list[tuple[str, str]] = []
        for entry in raw_env:
            if not isinstance(entry, list) or len(entry) != 2 or not isinstance(entry[0], str) or not isinstance(entry[1], str):
                raise ValueError(f"Bad env entry: {entry!r}")
            if (not ENV_KEY_RE.match(entry[0]) or len(entry[1]) > ENV_VALUE_MAX
                    or any(c in entry[1] for c in ("\n", "\r", "\x00"))):
                raise ValueError(f"Bad env variable: {entry[0]!r}")
            env_pairs.append((entry[0], entry[1]))
        return cls(folder=folder, image=data["image"], network=network, deps_volume=data["deps_volume"],
                   label=data["label"], approved=tuple(pairs), lock_mark=Path(data["lock_mark"]),
                   commands_log=Path(data["commands_log"]), install=install, run_timeout_s=float(timeout),
                   app_id=app_id, docker_exe=data["docker_exe"],
                   extra_mounts=tuple(extra_mounts), env=tuple(env_pairs))
