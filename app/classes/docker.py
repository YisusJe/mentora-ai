"""Docker via its CLI: the only place in the app that talks to Docker.

Class code is untrusted, so everything runs inside disposable, hardened containers (no capabilities, no new
privileges, as `node`) that only see the class folder. No internet except when the caller requests `network=INTERNET`.
Everything created carries the `coach.class=1` label (and its preparation label, if any) so it can be cleaned by
label without ever touching resources that do not belong to the app. With `app_id`, it also carries
`coach.app=<app_id>` for this app copy (its data folder), and sweeps only touch its own resources: another copy
sharing Docker (another branch in a different folder, the demo) never deletes this copy's resources."""
from __future__ import annotations

import asyncio
import codecs
import hashlib
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from app.classes.service_recipes import get_recipe, normalize_arch
from app.coach.technologies import ENV_KEY_RE, ENV_VALUE_MAX
from app.i18n import DEFAULT_LOCALE, WarningSpec, render_warning, t, warning

log = logging.getLogger(__name__)

PREFIX = "coach-class"
WORKDIR = "/workspace"
MAX_OUTPUT_CHARS = 20_000
MAX_OUTPUT_BYTES = MAX_OUTPUT_CHARS * 4  # bytes kept before decoding
PIPE_WAIT_S = 10  # max wait after killing the client or after it exits
INTERNET = "bridge"  # the network with internet access; all others are internal
PREP_LABEL = "coach.prep"
EVAL_LABEL = "coach.eval"
CLASS_LABEL = "coach.class=1"
APP_LABEL = "coach.app"
APP_ID_RE = re.compile(r"^[a-z0-9]{1,32}\Z")
NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.=-]{0,127}\Z")
SERVICE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}\Z")  # a student compose service
# Docker output mixes stdout and stderr: from a listing, keep only what matches a container id (short or full) or an
# anonymous volume name (Docker names those with 64 hex chars); never a warning message.
CONTAINER_ID_RE = re.compile(r"^[0-9a-f]{12,64}\Z")
ANONYMOUS_VOLUME_RE = re.compile(r"^[0-9a-f]{64}\Z")
DEV_PROFILE = "dev"  # profile and service for the student's app
COMPOSE_PROJECT = "com.docker.compose.project"
COMPOSE_SERVICE = "com.docker.compose.service"
# What Docker reports for a taken port: by another container, by Linux, and when held by a Windows program,
# Docker Desktop (followed by the Windows error in the system language; measured on 2026-12-03).
PORT_TAKEN = ("port is already allocated", "address already in use", "ports are not available")
HARDENING = ("--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--pids-limit", "512", "--memory", "2g")
NO_DOCKER = t("docker.missing", locale=DEFAULT_LOCALE)
DOCKER_DOWN = t("docker.down", locale=DEFAULT_LOCALE)
NOT_AN_EXE = t("docker.not_an_exe", locale=DEFAULT_LOCALE)
# Without this env var, Windows (and `shutil.which`) look up an executable by name in the working directory before
# searching PATH: a `docker.cmd` planted in a class folder would run on the host PC. Set on every subprocess the app
# launches with a working directory where a class can write.
NO_CWD_LOOKUP = "NoDefaultCurrentDirectoryInExePath"

STATUS_TIMEOUT_S = 10
QUICK_TIMEOUT_S = 120
BUILD_TIMEOUT_S = 900
VOLUME_TIMEOUT_S = 300
TYPES_TIMEOUT_S = 900
KILL_WAIT_S = 30
SERVICE_READY_TIMEOUT_S = 25.0
SERVICE_READY_POLL_S = 0.25
CONTAINER_NET_PREFIX = "container:"

# Only type definitions (`.d.ts`) and `package.json` files: nothing executable reaches the Windows folder.
TYPES_COMMAND = ("find /out -mindepth 1 -delete; cd /deps && find . -type f"
                 r" \( -name '*.d.ts' -o -name '*.d.mts' -o -name '*.d.cts' -o -name package.json \) -print0"
                 " | tar -cf - --null -T - | tar -xf - --no-same-owner -C /out && find /out -type f | wc -l")


class DockerError(RuntimeError):
    """A Docker failure, with its message localized for the user."""


@dataclass(frozen=True)
class RunResult:
    exit_code: int
    output: str
    seconds: float
    timed_out: bool = False
    refused: bool = False


@dataclass(frozen=True)
class ExecResult:
    code: int
    output: str
    timed_out: bool


@dataclass(frozen=True)
class StartedServices:
    network: str
    extra_mounts: tuple[tuple[str, str, bool], ...] = ()
    env: tuple[tuple[str, str], ...] = ()


def checked_name(value: str, what: str) -> str:
    """A volume, network, or label name; if it does not match `NAME_RE`, it never reaches Docker."""
    if not isinstance(value, str) or not NAME_RE.match(value):
        raise ValueError(f"Invalid {what}: {value!r}")
    return value


def prefixed_name(value: str, what: str) -> str:
    """Everything the app creates in Docker starts with `coach-class`; anything else is not ours."""
    checked_name(value, what)
    if not value.startswith(f"{PREFIX}-"):
        raise ValueError(f"{what} must start with {PREFIX}-: {value!r}")
    return value


def checked_run_network(value: str) -> str:
    """Accepts `bridge`, `none`, `coach-class-` networks, or `container:coach-class-` namespaces."""
    if value in (INTERNET, "none"):
        return value
    if isinstance(value, str) and value.startswith(CONTAINER_NET_PREFIX):
        target = value.removeprefix(CONTAINER_NET_PREFIX)
        prefixed_name(target, "container")
        return value
    return prefixed_name(value, "network")


def port_taken(error: DockerError) -> bool:
    """Whether Docker failed because a published port is already in use."""
    return any(taken in str(error) for taken in PORT_TAKEN)


def checked_service(value: str) -> str:
    """A compose service name; never a CLI flag (`-d`) or anything else."""
    if not isinstance(value, str) or not SERVICE_RE.match(value):
        raise ValueError(f"Invalid service: {value!r}")
    return value


def _helper_name() -> str:
    return f"{PREFIX}-helper-{uuid.uuid4().hex[:8]}"


def checked_app_id(value: object) -> str | None:
    """`None` or an app copy identifier: short ASCII lowercase letters and digits."""
    if value is not None and (not isinstance(value, str) or not APP_ID_RE.match(value)):
        raise ValueError(f"Invalid app identifier: {value!r}")
    return value


def app_id_for(data_dir: Path) -> str:
    """The identifier of the app copy storing its data in `data_dir`: the same directory written in any form
    produces the same id."""
    path = os.path.normcase(str(Path(data_dir).resolve()))
    return hashlib.sha256(path.encode("utf-8")).hexdigest()[:12]


class DockerCli:
    def __init__(self, exe: str | None = None, app_id: str | None = None) -> None:
        self._exe = exe
        self.app_id = checked_app_id(app_id)
        self._arch: str | None = None
        self._output_listener: Callable[[str], None] | None = None

    @contextmanager
    def capture_output(self, listener: Callable[[str], None] | None):
        """Stream live lines from `docker build`/`run`/`pull` while the context block is active."""
        previous = self._output_listener
        self._output_listener = listener
        try:
            yield
        finally:
            self._output_listener = previous

    def _marks(self) -> list[str]:
        """Labels applied to everything the app creates: the base app label and, with `app_id`, this copy's label."""
        return [CLASS_LABEL] + ([f"{APP_LABEL}={self.app_id}"] if self.app_id else [])

    def _labels(self, label: str | None = None) -> list[str]:
        args = [arg for mark in self._marks() for arg in ("--label", mark)]
        if label is not None:
            args += ["--label", checked_name(label, "label")]
        return args

    def _filters(self, label: str) -> list[str]:
        """Filters for a listing query: the given label plus the app labels (and this copy's label), all at once."""
        marks = dict.fromkeys((checked_name(label, "label"), *self._marks()))
        return [arg for mark in marks for arg in ("--filter", f"label={mark}")]

    def _exe_or_warning(self) -> tuple[str | None, WarningSpec | None]:
        if self._exe is None:
            found = shutil.which("docker")
            if not found:
                return None, warning("docker.missing")
            self._exe = str(Path(found).resolve())
        if sys.platform == "win32" and not self._exe.lower().endswith(".exe"):
            return None, warning("docker.not_an_exe", path=self._exe)
        return self._exe, None

    @property
    def exe(self) -> str:
        """Absolute path to `docker`. On Windows, only an `.exe`: anything else (a `.cmd` or `.bat`) would be run by
        `cmd.exe`, and `shutil.which` finds those too."""
        resolved, problem = self._exe_or_warning()
        if problem is not None:
            raise DockerError(render_warning(problem))
        assert resolved is not None
        return resolved

    def _exec(self, argv: list[str], timeout_s: float) -> ExecResult:
        """The only place that spawns processes (and the seam tests mock). Output is read on a thread keeping only the
        tail: an infinite `console.log` in a class cannot exhaust the app's memory."""
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        try:
            proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, creationflags=flags, cwd=Path.home())
        except OSError as error:
            raise DockerError(t("docker.launch_failed", error=error)) from error
        tail = bytearray()
        listener = self._output_listener if (len(argv) > 1 and argv[1] in ("build", "run", "pull")) else None

        def read() -> None:
            decoder = codecs.getincrementaldecoder("utf-8")("replace") if listener is not None else None
            line_buf = ""
            while chunk := proc.stdout.read(65536):
                tail.extend(chunk)
                if len(tail) > MAX_OUTPUT_BYTES:
                    del tail[:len(tail) - MAX_OUTPUT_BYTES]
                if decoder is not None and listener is not None:
                    text_chunk = decoder.decode(chunk).replace("\r\n", "\n").replace("\r", "\n")
                    line_buf += text_chunk
                    while "\n" in line_buf:
                        line, line_buf = line_buf.split("\n", 1)
                        if line.strip():
                            try:
                                listener(line)
                            except Exception:
                                pass
            if decoder is not None and listener is not None:
                line_buf += decoder.decode(b"", final=True).replace("\r\n", "\n").replace("\r", "\n")
                for rest in line_buf.splitlines():
                    if rest.strip():
                        try:
                            listener(rest)
                        except Exception:
                            pass

        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        timed_out = False
        try:
            proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            proc.kill()
            try:
                proc.wait(timeout=PIPE_WAIT_S)
            except subprocess.TimeoutExpired:
                log.warning("Docker client did not exit after being killed.")
        # A child process of the client (buildx) may keep the pipe open: never wait indefinitely.
        reader.join(PIPE_WAIT_S)
        code = proc.returncode if proc.returncode is not None else -1
        text = bytes(tail).decode("utf-8", errors="replace").replace(chr(13) + chr(10), chr(10))[-MAX_OUTPUT_CHARS:]
        return ExecResult(-1 if timed_out else code, text, timed_out)

    def _docker(self, *args: str, timeout_s: float = QUICK_TIMEOUT_S) -> ExecResult:
        return self._exec([self.exe, *args], timeout_s)

    def _must(self, what: str, *args: str, timeout_s: float = QUICK_TIMEOUT_S) -> ExecResult:
        done = self._docker(*args, timeout_s=timeout_s)
        if done.code != 0:
            reason = t("docker.timed_out") if done.timed_out else done.output.strip()[-300:]
            raise DockerError(t("docker.must_error", what=what, reason=reason))
        return done

    def status_spec(self) -> WarningSpec | None:
        """`None` if Docker responds; otherwise a locale-neutral `WarningSpec` describing what is wrong."""
        _, problem = self._exe_or_warning()
        if problem is not None:
            return problem
        try:
            done = self._docker("info", "--format", "{{.ServerVersion}}", timeout_s=STATUS_TIMEOUT_S)
        except DockerError:
            return warning("docker.down")
        return None if done.code == 0 and not done.timed_out else warning("docker.down")

    def status(self) -> str | None:
        """`None` if Docker responds; otherwise what is wrong in the active locale."""
        spec = self.status_spec()
        return None if spec is None else render_warning(spec)

    # --- image ---

    def dockerfile(self, technology) -> str:
        text = f"FROM {technology.image}\n"
        if technology.apt:
            text += ("RUN apt-get update && apt-get install -y --no-install-recommends "
                     f"{' '.join(technology.apt)} && rm -rf /var/lib/apt/lists/*\n")
        return text

    def image_tag(self, technology) -> str:
        digest = hashlib.sha256(self.dockerfile(technology).encode("utf-8")).hexdigest()[:12]
        return f"{PREFIX}-{technology.id}:{digest}"

    def ensure_image(self, technology) -> str:
        """The technology image, built by the app (never by Claude) if it does not exist yet."""
        tag = self.image_tag(technology)
        if self._docker("image", "inspect", tag).code == 0:
            return tag
        with tempfile.TemporaryDirectory(prefix="coach-build-") as build:
            (Path(build) / "Dockerfile").write_text(self.dockerfile(technology), encoding="utf-8")
            built = self._docker("build", "-q", "-t", tag, *self._labels(), build, timeout_s=BUILD_TIMEOUT_S)
        if built.code != 0:
            reason = t("docker.timed_out") if built.timed_out else built.output.strip()[-300:]
            raise DockerError(t("docker.build_class_image_failed", reason=reason))
        return tag

    def host_arch(self) -> str:
        """Normalized Docker daemon architecture (`x86_64` or `aarch64`), cached per instance."""
        if self._arch is None:
            raw = self._must(t("docker.host_arch_failed"), "info", "--format", "{{.Architecture}}",
                             timeout_s=STATUS_TIMEOUT_S).output.strip()
            self._arch = normalize_arch(raw)
        return self._arch

    def service_dockerfile(self, service) -> str:
        return get_recipe(service.recipe).dockerfile(self.host_arch())

    def service_image_tag(self, service) -> str:
        digest = hashlib.sha256(self.service_dockerfile(service).encode("utf-8")).hexdigest()[:12]
        return f"{PREFIX}-svc-{service.recipe}:{digest}"

    def ensure_service_image(self, service) -> str:
        """Build and cache a service recipe image if it does not exist yet."""
        tag = self.service_image_tag(service)
        if self._docker("image", "inspect", tag).code == 0:
            return tag
        with tempfile.TemporaryDirectory(prefix="coach-svc-build-") as build:
            (Path(build) / "Dockerfile").write_text(self.service_dockerfile(service), encoding="utf-8")
            built = self._docker("build", "-q", "-t", tag, *self._labels(), build, timeout_s=BUILD_TIMEOUT_S)
        if built.code != 0:
            reason = t("docker.timed_out") if built.timed_out else built.output.strip()[-300:]
            raise DockerError(t("docker.build_service_image_failed", service=service.id, reason=reason))
        return tag

    # --- networks and services ---

    def create_network(self, name: str, label: str) -> None:
        """An internal network: containers can talk to each other and have no internet access."""
        prefixed_name(name, "network")
        done = self._docker("network", "create", "--internal", *self._labels(label), name)
        if done.code != 0 and "already exists" not in done.output:
            raise DockerError(t("docker.network_create_failed", reason=done.output.strip()[-300:]))

    def remove_network(self, name: str) -> None:
        self._docker("network", "rm", prefixed_name(name, "network"))

    def _container_logs_tail(self, container: str) -> str:
        logged = self._docker("logs", "--tail", "40", container, timeout_s=STATUS_TIMEOUT_S)
        return logged.output.strip()[-400:] or t("docker.no_output")

    def _wait_service_ready(self, container: str, service_id: str, recipe, label: str,
                            cfg_vol: str | None, check_image: str | None) -> None:
        deadline = time.monotonic() + SERVICE_READY_TIMEOUT_S
        ca_path = next((v for k, v in recipe.client_env if k == "NODE_EXTRA_CA_CERTS"), "")
        while True:
            state = self._docker("inspect", "--format", "{{.State.Running}}", container, timeout_s=STATUS_TIMEOUT_S)
            if state.code != 0 or state.output.strip().lower() != "true":
                raise DockerError(
                    t("docker.service_stopped", service=service_id, logs=self._container_logs_tail(container)))
            if check_image and recipe.health_url and cfg_vol and recipe.client_mount and ca_path:
                helper = _helper_name()
                probe_cmd = (f"fetch({recipe.health_url!r}).then(r => process.exit(r.ok ? 0 : 1))"
                             ".catch(() => process.exit(1))")
                probe = self._docker(
                    "run", "--rm", "--name", helper, "--user", "node", *HARDENING, *self._labels(label),
                    "--network", f"{CONTAINER_NET_PREFIX}{container}",
                    "-v", f"{cfg_vol}:{recipe.client_mount}:ro",
                    "-e", f"NODE_EXTRA_CA_CERTS={ca_path}",
                    check_image, "node", "-e", probe_cmd, timeout_s=STATUS_TIMEOUT_S,
                )
                if probe.timed_out:
                    self._exec([self.exe, "kill", helper], KILL_WAIT_S)
            else:
                test_cmd = recipe.compose_healthcheck.get("test", [])
                if len(test_cmd) > 1 and test_cmd[0] == "CMD-SHELL":
                    cmd_args = ["sh", "-c", *test_cmd[1:]]
                elif len(test_cmd) > 1 and test_cmd[0] == "CMD":
                    cmd_args = list(test_cmd[1:])
                else:
                    cmd_args = ["true"]
                probe = self._docker("exec", container, *cmd_args, timeout_s=STATUS_TIMEOUT_S)
            if probe.code == 0 and not probe.timed_out:
                return
            if time.monotonic() >= deadline:
                raise DockerError(
                    t("docker.service_not_ready", service=service_id, logs=self._container_logs_tail(container))
                )
            if SERVICE_READY_POLL_S > 0:
                time.sleep(SERVICE_READY_POLL_S)

    def start_services(self, network: str, services: Iterable, label: str, prefix: str, *,
                       service_images: Mapping[str, str] | None = None,
                       check_image: str | None = None) -> StartedServices:
        prefixed_name(network, "network")
        prefixed_name(prefix, "prefix")
        out_network = network
        extra_mounts: list[tuple[str, str, bool]] = []
        extra_env: list[tuple[str, str]] = []
        resolved_images = dict(service_images or {})
        for service in services:
            container = f"{prefix}-{service.id}"
            env = [arg for key, value in service.env for arg in ("-e", f"{key}={value}")]
            recipe_name = getattr(service, "recipe", "")
            if not recipe_name:
                self._must(t("docker.start_service_failed", service=service.id), "run", "-d", "--name", container,
                           "--network", network, "--network-alias", service.id, *self._labels(label), *env,
                           service.image)
                continue
            recipe = get_recipe(recipe_name)
            svc_image = resolved_images.get(service.id) or self.ensure_service_image(service)
            cfg_vol: str | None = None
            vol_args: list[str] = []
            if recipe.config_dir:
                cfg_vol = f"{prefix}-{service.id}-cfg"
                self._create_owned_volume(cfg_vol, svc_image, label=label, owner="1000:1000")
                vol_args = ["-v", f"{cfg_vol}:{recipe.config_dir}"]
            self._must(t("docker.start_service_failed", service=service.id), "run", "-d", "--name", container,
                       "--network", network, "--network-alias", service.id, *self._labels(label), *env,
                       *vol_args, svc_image, *recipe.command)
            self._wait_service_ready(container, service.id, recipe, label, cfg_vol, check_image)
            if recipe.share_network:
                out_network = f"{CONTAINER_NET_PREFIX}{container}"
            if cfg_vol and recipe.client_mount:
                extra_mounts.append((cfg_vol, recipe.client_mount, True))
            extra_env.extend(recipe.client_env)
        return StartedServices(network=out_network, extra_mounts=tuple(extra_mounts), env=tuple(extra_env))

    # --- volumes ---

    def _create_owned_volume(self, name: str, image: str, label: str | None = None, owner: str = "node:node") -> None:
        prefixed_name(name, "volume")
        labels = self._labels(label)
        self._must(t("docker.create_volume_failed"), "volume", "create", *labels, name)
        self._must(t("docker.prepare_volume_failed"), "run", "--rm", "--name", _helper_name(), "--network", "none",
                   "--user", "0", "--entrypoint", "", "--cap-drop", "ALL", "--cap-add", "CHOWN",
                   "--security-opt", "no-new-privileges", *labels,
                   "-v", f"{name}:/deps", image, "chown", owner, "/deps")

    def create_volume(self, name: str, image: str, label: str | None = None) -> None:
        """Create the volume and set `node` as its owner (Docker creates it owned by root)."""
        self._create_owned_volume(name, image, label=label, owner="node:node")

    def clone_volume(self, source: str, target: str, image: str, label: str | None = None) -> None:
        """Copy `source` into a new volume, `target`."""
        prefixed_name(source, "volume")
        prefixed_name(target, "volume")
        labels = self._labels(label)
        self._docker("volume", "rm", "-f", target)
        self._must(t("docker.create_volume_failed"), "volume", "create", *labels, target)
        self._must(t("docker.copy_volume_failed"), "run", "--rm", "--name", _helper_name(), "--network", "none",
                   "--cap-drop", "ALL", "--cap-add", "CHOWN", "--cap-add", "DAC_OVERRIDE", "--cap-add", "FOWNER",
                   "--security-opt", "no-new-privileges", *labels,
                   "-v", f"{source}:/from:ro", "-v", f"{target}:/to", image,
                   "sh", "-c", "cp -a /from/. /to/ && chown node:node /to", timeout_s=VOLUME_TIMEOUT_S)

    def remove_volume(self, name: str) -> None:
        self._docker("volume", "rm", "-f", prefixed_name(name, "volume"))

    # --- run ---

    def run(self, folder: Path, command: str, *, image: str, network: str, label: str | None,
            deps_volume: str | None = None, read_only: bool = False,
            extra_mounts: Sequence[tuple[str, str, bool]] = (), env: Iterable[tuple[str, str]] = (),
            timeout_s: float) -> RunResult:
        """Run `command` (sh) in a fresh container that only sees `folder`: a class project folder (or a copy of it),
        never the class root. The caller guarantees this; nothing else is mounted here."""
        folder = Path(folder)
        if not folder.is_absolute() or not folder.is_dir():
            raise ValueError(f"Class folder must be absolute and exist: {folder}")
        checked_run_network(network)
        labels = self._labels(label)
        if deps_volume is not None:
            prefixed_name(deps_volume, "volume")
        validated_mounts: list[tuple[str, str, bool]] = []
        for path, target, mount_read_only in extra_mounts:
            if not isinstance(path, str) or not path or any(c in path for c in ("\n", "\r", "\x00")):
                raise ValueError(f"Invalid mount source: {path!r}")
            if not Path(path).is_absolute() and not path.startswith("/"):
                prefixed_name(path, "volume")
            if not isinstance(mount_read_only, bool):
                raise ValueError(f"Invalid mount read-only flag: {mount_read_only!r}")
            if not isinstance(target, str) or not target.startswith("/") or any(c in target for c in (":", "\n", "\r", "\x00")):
                raise ValueError(f"Invalid mount target: {target!r}")
            validated_mounts.append((path, target, mount_read_only))
        validated_env: list[tuple[str, str]] = []
        for key, value in env:
            if not isinstance(key, str) or not ENV_KEY_RE.match(key):
                raise ValueError(f"Invalid environment variable: {key!r}")
            if (not isinstance(value, str) or len(value) > ENV_VALUE_MAX
                    or any(c in value for c in ("\n", "\r", "\x00"))):
                raise ValueError(f"Invalid environment value for {key!r}")
            validated_env.append((key, value))
        name = f"{PREFIX}-run-{uuid.uuid4().hex[:8]}"
        argv = [self.exe, "run", "--rm", "--name", name, "--user", "node", *HARDENING, *labels,
                "--network", network, "-v", f"{folder}:{WORKDIR}{':ro' if read_only else ''}"]
        if deps_volume is not None:
            # The mount point must exist: on a read-only folder Docker cannot create it.
            (folder / "node_modules").mkdir(exist_ok=True)
            argv += ["-v", f"{deps_volume}:{WORKDIR}/node_modules"]
        for path, target, mount_read_only in validated_mounts:
            argv += ["-v", f"{path}:{target}{':ro' if mount_read_only else ''}"]
        for key, value in validated_env:
            argv += ["-e", f"{key}={value}"]
        argv += ["-w", WORKDIR, image, "sh", "-lc", command]
        started = time.monotonic()
        done = self._exec(argv, timeout_s)
        if done.timed_out:
            # Killing only the `docker` client would leave the container running.
            self._exec([self.exe, "kill", name], KILL_WAIT_S)
        return RunResult(done.code, done.output, time.monotonic() - started, done.timed_out)

    def labeled_volumes(self, label: str) -> list[str]:
        """App volumes (`coach.class=1` and, with `app_id`, from this copy) carrying that label. Raises `DockerError` if
        Docker does not reply: an empty list would falsely imply none exist."""
        filters = self._filters(label)
        return self._must(t("docker.list_volumes_failed"), "volume", "ls", "-q", *filters).output.split()

    def clean_labeled(self, label: str) -> int:
        """Remove containers, networks, and volumes with that label (bare `coach.prep` matches all preparations).
        Returns how many items were removed."""
        filters = self._filters(label)
        removed = 0
        for listing, removal in ((("ps", "-aq"), ("rm", "-f")),
                                 (("network", "ls", "-q"), ("network", "rm")),
                                 (("volume", "ls", "-q"), ("volume", "rm", "-f"))):
            listed = self._docker(*listing, *filters)
            ids = listed.output.split() if listed.code == 0 else []
            for item in ids:
                if self._docker(*removal, item).code == 0:
                    removed += 1
                else:
                    log.warning("Could not remove %s (%s)", item, label)
        return removed

    # --- student environment (its compose file, in `data/classes/<prep_id>/`) ---

    def _compose(self, what: str, compose: Path, *args: str, timeout_s: float = QUICK_TIMEOUT_S) -> ExecResult:
        """`docker compose` with the `dev` profile always active so `down` and `ps` also see the app service."""
        return self._must(what, "compose", "-f", str(compose), "--profile", DEV_PROFILE, *args, timeout_s=timeout_s)

    def compose_up(self, compose: Path, service: str) -> None:
        """Start that service (and the class services it depends on). May pull their images.

        If it fails, remove the container it left behind: when a port is taken by another container, a container
        created that way and started later fails to publish its ports (measured on 2026-12-03 with Docker Desktop and
        compose 5.4). `rm -f` without `-s` only removes stopped containers, and without `-v`, never touches volumes."""
        try:
            self._compose(t("docker.compose_up_failed", service=service), compose, "up", "-d", checked_service(service),
                          timeout_s=VOLUME_TIMEOUT_S)
        except DockerError:
            self._docker("compose", "-f", str(compose), "--profile", DEV_PROFILE, "rm", "-f", service)
            raise

    def compose_stop(self, compose: Path, service: str) -> None:
        self._compose(t("docker.compose_stop_failed", service=service), compose, "stop", checked_service(service))

    def compose_down(self, compose: Path) -> None:
        """Stop and remove the environment's containers and network. Never `-v`: the deps volume belongs to the student.

        Without `-v`, `down` leaves behind anonymous volumes mounted by its containers (from an image's `VOLUME`
        directive, such as `postgres:16-alpine`; measured on 2026-12-03 with Docker Desktop and compose 5.4), and each
        "Stop environment" followed by a start would leak another one. So before `down`, inspect the containers of THIS
        project (`compose ps -a -q`) for mounts whose name is an anonymous volume (64 hex chars: never the external named
        deps volume or another named volume), and remove those one by one after `down`. Any that Docker fails to remove
        (still in use) is only logged: the environment is already stopped."""
        down_label = t("docker.compose_down_failed")
        containers = self._compose(down_label, compose, "ps", "-a", "-q").output.split()
        anonymous = self._anonymous_volumes([c for c in containers if CONTAINER_ID_RE.match(c)])
        self._compose(down_label, compose, "down")
        for volume in anonymous:
            removed = self._docker("volume", "rm", volume)
            if removed.code != 0:
                log.warning("Could not remove anonymous volume %s from the environment: %s", volume,
                            removed.output.strip()[-300:])

    def _anonymous_volumes(self, containers: list[str]) -> list[str]:
        """Anonymous volumes mounted by those containers, deduplicated and in order. Docker warnings for missing
        containers (mixed into the same output) lack the `volume=` prefix, so they never count."""
        if not containers:
            return []
        listed = self._docker("inspect", "--type", "container", "--format",
                              '{{range .Mounts}}{{if eq .Type "volume"}}volume={{.Name}} {{end}}{{end}}', *containers)
        names = [word.removeprefix("volume=") for word in listed.output.split() if word.startswith("volume=")]
        return list(dict.fromkeys(name for name in names if ANONYMOUS_VOLUME_RE.match(name)))

    def compose_logs(self, compose: Path, service: str, tail: int) -> str:
        """Last `tail` lines of the service's output (even if no longer running), with compose prefixes."""
        if isinstance(tail, bool) or not isinstance(tail, int) or tail < 0:
            raise ValueError(f"Invalid line count: {tail!r}")
        return self._compose(t("docker.compose_logs_failed", service=service), compose, "logs", "--no-color",
                             "--tail", str(tail), checked_service(service)).output

    def compose_running(self, compose: Path, service: str) -> bool:
        checked_service(service)
        listed = self._compose(t("docker.compose_running_failed", service=service), compose, "ps", "--status",
                               "running", "--services")
        return service in (line.strip() for line in listed.output.splitlines())

    def stop_other_apps(self, keep_project: str) -> int:
        """Stop the app (`dev` service) of the other classes in this app copy: all share the technology's ports, so only
        one can run at a time. Returns how many were stopped.

        Without `app_id`, we cannot tell which containers belong to this copy (`coach.class=1` would also match another
        branch or the demo): stop none, do not query Docker, and log a warning."""
        prefixed_name(keep_project, "project")
        if self.app_id is None:
            log.warning("Without app_id, other classes' apps are not stopped: it is unknown which belong to this copy.")
            return 0
        listed = self._must(t("docker.find_other_apps_failed"), "ps", *self._filters(f"{COMPOSE_SERVICE}={DEV_PROFILE}"),
                            "--format", f'{{{{.ID}}}} {{{{.Label "{COMPOSE_PROJECT}"}}}}')
        stopped = 0
        for line in listed.output.splitlines():
            container, _, project = line.strip().partition(" ")
            if not CONTAINER_ID_RE.match(container):  # a Docker warning (in the same output), not a container
                continue
            if project.strip() != keep_project:
                target = project.strip() or container
                self._must(t("docker.stop_other_app_failed", target=target), "stop", container)
                stopped += 1
        return stopped

    def export_types(self, folder: Path, deps_volume: str, image: str) -> int:
        """Copy only type definitions and `package.json` files into the Windows folder's `node_modules` for the editor."""
        prefixed_name(deps_volume, "volume")
        target = Path(folder) / "node_modules"
        target.mkdir(exist_ok=True)
        # As root: Docker created `node_modules` (the mount point) owned by root. No network and no capabilities
        # other than reading and writing files owned by other users.
        done = self._docker("run", "--rm", "--name", _helper_name(), "--network", "none", "--cap-drop", "ALL",
                            "--cap-add", "DAC_OVERRIDE",
                            "--cap-add", "FOWNER", "--security-opt", "no-new-privileges", *self._labels(),
                            "-v", f"{deps_volume}:/deps:ro", "-v", f"{target}:/out", image, "sh", "-c",
                            TYPES_COMMAND, timeout_s=TYPES_TIMEOUT_S)
        if done.code != 0:
            raise DockerError(t("docker.export_types_failed", reason=done.output.strip()[-300:]))
        try:
            return int(done.output.split()[-1])
        except (IndexError, ValueError) as error:
            raise DockerError(t("docker.export_types_bad_response")) from error


DOCKER_STATUS_TTL_S = 30.0


async def docker_problem(services, *, fresh_if_problem: bool = False, fresh: bool = False) -> str | None:
    """What is wrong with Docker (`None` if responsive), rendered in the active locale.

    `services.docker_status` caches `(monotonic_timestamp, WarningSpec | str | None)` for `DOCKER_STATUS_TTL_S`
    seconds so switching request locale never serves a stale translated string. With `fresh_if_problem`, a cached
    problem is re-queried; with `fresh`, it always queries."""
    cached = services.docker_status
    now = time.monotonic()
    if (not fresh and cached is not None and now - cached[0] < DOCKER_STATUS_TTL_S
            and not (fresh_if_problem and cached[1])):
        return None if cached[1] is None else render_warning(cached[1])
    status_fn = getattr(services.docker, "status_spec", None) or services.docker.status
    problem = await asyncio.to_thread(status_fn)
    services.docker_status = (time.monotonic(), problem)
    return None if problem is None else render_warning(problem)
