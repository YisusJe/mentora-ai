"""End-to-end background preparation of a class.

Only one at a time across the whole app (`PREPARE_KEY` in `Services.busy`). Sets up Docker (image, internal network,
class services, and work volume), runs the Preparer (Claude with files in `<class>/project` and app commands), runs
the app's verification checks with up to `MAX_FIX_ROUNDS` fix attempts, and delivers the class. Everything ends in a
class status: `ready`, `needs_approval`, or `failed_prep` with a reason in Spanish.

Docker: preparation resources carry `coach.prep=<prep_id>` and are swept on completion. The check volume
(`coach-class-<prep_id>-deps`) does not carry it because upon delivery it becomes the student's volume: it is
deleted manually if the class does not end `ready` and, on startup, if no class references it (left behind because
the app closed mid-run or Docker was unresponsive).
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import time
import uuid
from collections.abc import Sequence
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from app.brain.agent_cli import AGENT_RUN_MAX_AGE_S, sweep_agent_runs
from app.brain.base import AgentTools, BrainError, BrainTimeout
from app.classes.activity import ActivityLog, format_command_output, tail_tools_jsonl
from app.classes.box import ClassBox
from app.classes.briefs import fix_message, preparer_prompt, preparer_request
from app.classes.content import parse_outcome, read_content
from app.classes.docker import CLASS_LABEL, EVAL_LABEL, PREFIX, PREP_LABEL, DockerError, RunResult
from app.classes.tool_server import LOGGED_OUTPUT_CHARS, MAX_COMMAND_CHARS
from app.classes.verify import DeliveryError, deliver, verify_environment
from app.classes.workspace import PROJECT_DIR, new_class_folder
from app.coach import technologies
from app.coach.technologies import PACKAGE_RE, Technology, clean_domain
from app.i18n import DEFAULT_LOCALE, t, use_locale
from app.store.courses import ApprovedPackage, CommandEntry, Course, CourseClass

if TYPE_CHECKING:
    from app.main import Services

log = logging.getLogger(__name__)

# Twice the longest measured preparation, rounded to the minute, and never below 1200 s while there are so few
# measurements: C0 runs took 256 and 379 s; the first C1b run (2026-12-01, "Protect routes by role" with sonnet), 297 s
# (264 in Claude); and with agy (2026-12-14, "Protect routes by role"), ~756 s on the first turn, leaving ~24 s (< MIN_FIX_TIME_S)
# with no margin for a fix. This covers total agent time including fixes; app checks do not count against it.
PREPARE_TIMEOUT_S = 1200.0
PREPARER_EFFORT = "medium"
MAX_FIX_ROUNDS = 2
MIN_FIX_TIME_S = 60.0  # a fix is only requested if Claude has at least this much time left
STARTUP_KEY = "prepare:startup"  # while the startup Docker sweep is still running
PREPARE_KEY = "prepare"
WATCH_INTERVAL_S = 2.0
SHUTDOWN_WAIT_S = 30.0
PROBLEMS_SHOWN_MAX = 1000
# Check volume name: `coach-class-<prep_id>-deps`, with `prep_id` = `<class>-<8 hex>`.
CHECK_VOLUME_RE = re.compile(rf"^{PREFIX}-[0-9]+-[0-9a-f]{{8}}-deps\Z")

STEP_SETUP = t("prep.step_setup", locale=DEFAULT_LOCALE)
STEP_WRITING = t("prep.step_writing", locale=DEFAULT_LOCALE)
STEP_CHECKING = t("prep.step_checking", locale=DEFAULT_LOCALE)
STEP_FIXING = t("prep.step_fixing", locale=DEFAULT_LOCALE)
STEP_DELIVERING = t("prep.step_delivering", locale=DEFAULT_LOCALE)

PREPARE_BUSY = t("prep.busy", locale=DEFAULT_LOCALE)
NOT_PREPARABLE = t("prep.not_preparable", locale=DEFAULT_LOCALE)
STARTING = t("prep.starting", locale=DEFAULT_LOCALE)
INTERRUPTED = t("prep.interrupted", locale=DEFAULT_LOCALE)
OUT_OF_TIME = t("prep.out_of_time", locale=DEFAULT_LOCALE, minutes=round(PREPARE_TIMEOUT_S / 60))
CHECKS_FAILED = t("prep.checks_failed", locale=DEFAULT_LOCALE)
BLOCKED = t("prep.blocked", locale=DEFAULT_LOCALE)
NO_CLAUDE = t("prep.ai_error", locale=DEFAULT_LOCALE)
COURSE_GONE = t("classes.course_gone", locale=DEFAULT_LOCALE)
TECHNOLOGY_GONE = t("classes.technology_gone", locale=DEFAULT_LOCALE)
NO_PREP_DIR = t("prep.no_prep_dir", locale=DEFAULT_LOCALE)
UNEXPECTED = t("prep.unexpected", locale=DEFAULT_LOCALE)

# What the app ran during its checks (`CheckResult.runs`), as shown in the commands log.
APP_RUN_KEYS: dict[str, str] = {
    "lock": "prep.run_lock",
    "install": "prep.run_install",
    "tests-starter": "prep.run_tests_starter",
    "tests-solution": "prep.run_tests_solution",
}
APP_RUNS = {k: t(v, locale=DEFAULT_LOCALE) for k, v in APP_RUN_KEYS.items()}


def app_run_label(name: str, *, locale: str | None = None) -> str:
    """Translate an app verification command label using an explicit literal key map."""
    key = APP_RUN_KEYS.get(name)
    return t(key, locale=locale) if key else name


class PrepareRefused(Exception):
    """Cannot start preparation: HTTP status code and localized reason."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _domain_or_none(value: object) -> str | None:
    try:
        return clean_domain(value)
    except ValueError:
        return None


def effective_packages(technology: Technology, approvals: Sequence[ApprovedPackage]) -> dict[str, str | None]:
    """Installable packages with their major version: from YAML plus student-approved ones (without major version)."""
    packages = {package.name: package.major for package in technology.packages}
    for approved in approvals:
        if PACKAGE_RE.match(approved.name):
            packages.setdefault(approved.name, None)
    return packages


def effective_domains(technology: Technology, approvals: Sequence[ApprovedPackage]) -> tuple[str, ...]:
    """Documentation domains: the technology's plus clean domains from approved packages."""
    found = list(technology.doc_domains)
    for approved in approvals:
        domain = _domain_or_none(approved.docs) if approved.docs else None
        if domain and domain not in found:
            found.append(domain)
    return tuple(found)


def package_docs(technology: Technology, approvals: Sequence[ApprovedPackage]) -> dict[str, str | None]:
    """Same packages as `effective_packages`, mapped to their docs domain (or `None`): read by the Preparer prompt."""
    docs = {package.name: package.docs for package in technology.packages}
    for approved in approvals:
        if PACKAGE_RE.match(approved.name) and approved.name not in docs:
            docs[approved.name] = _domain_or_none(approved.docs) if approved.docs else None
    return docs


def check_volume_name(prep_id: str) -> str:
    return f"{PREFIX}-{prep_id}-deps"


def _checks_failed(problems: Sequence[str]) -> str:
    return t("prep.checks_failed", problems="; ".join(problems)[:PROBLEMS_SHOWN_MAX])


def check_not_busy(services: Services, course_id: int) -> None:
    """Raise `PrepareRefused` (409) if the startup sweep, another preparation, or a course AI request is active."""
    if STARTUP_KEY in services.busy:
        raise PrepareRefused(409, t("prep.starting"))
    if PREPARE_KEY in services.busy:
        raise PrepareRefused(409, t("prep.busy"))
    if f"course:{course_id}" in services.busy:
        raise PrepareRefused(409, t("classes.busy"))


def start_preparation(services: Services, course: Course, cls: CourseClass, technology: Technology) -> CourseClass:
    """Mark the class as `preparing` and start `run_preparation` in the background; raises `PrepareRefused` if unable.
    No `await` occurs between checking busy keys and claiming our own key: nothing can slip in between. While the
    startup sweep is running (`STARTUP_KEY`), none can start or the sweep would delete its resources.
    `technology` is the course's technology already verified by the caller; the task reloads the file on startup."""
    check_not_busy(services, course.id)
    prep_id = f"{cls.id}-{uuid.uuid4().hex[:8]}"
    prep_dir = (services.settings.classes_data_dir / prep_id).absolute()
    started = services.store.begin_preparation(cls.id, prep_id, str(prep_dir), t("prep.step_setup"))
    if started is None:
        raise PrepareRefused(400, t("prep.not_preparable"))
    try:
        prep_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        reason = t("prep.no_prep_dir", error=exc)
        services.store.fail_preparation(cls.id, prep_id, reason)
        raise PrepareRefused(500, reason) from exc
    services.busy.add(PREPARE_KEY)
    task = asyncio.create_task(run_preparation(services, course.id, cls.id, prep_id))
    services.preparations[cls.id] = task

    def finished(_task: asyncio.Task) -> None:
        services.busy.discard(PREPARE_KEY)
        if services.preparations.get(cls.id) is task:
            del services.preparations[cls.id]

    task.add_done_callback(finished)
    return started


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _text(value: object, limit: int, *, tail: bool = False) -> str:
    text = value if isinstance(value, str) else ""
    return text[-limit:] if tail else text[:limit]


def _seconds(value: object) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def _preparer_entry(raw: bytes, role: str = "preparer") -> CommandEntry | None:
    """One line from `commands.jsonl` (written by the app's tool server); returns `None` if malformed."""
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):  # ValueError also covers UnicodeDecodeError
        return None
    if not isinstance(data, dict):
        return None
    exit_code = data.get("exit_code")
    if isinstance(exit_code, bool) or not isinstance(exit_code, int):
        exit_code = None
    return CommandEntry(role, _text(data.get("tool"), 40), _text(data.get("detail"), MAX_COMMAND_CHARS),
                        exit_code, _seconds(data.get("seconds")), data.get("timed_out") is True,
                        data.get("refused") is True, _text(data.get("output"), LOGGED_OUTPUT_CHARS, tail=True),
                        _text(data.get("at"), 40))


class CommandsLog:
    """New lines from `commands.jsonl`, without re-reading already saved ones. A line missing its trailing newline may
    be partial: leave it for the next read, except on the final pass (`final`)."""

    def __init__(self, path: Path, role: str = "preparer") -> None:
        self.path = Path(path)
        self.role = role
        self.offset = 0
        self.lock = asyncio.Lock()  # watcher and post-reply saver never read the same range simultaneously

    def read_new(self, final: bool = False) -> tuple[list[CommandEntry], int]:
        """New entries and the new read offset. Does not advance `offset`: the caller saving them does."""
        try:
            with open(self.path, "rb") as file:
                file.seek(self.offset)
                data = file.read()
        except FileNotFoundError:
            return [], self.offset
        consumed = data.rfind(b"\n") + 1
        lines = data[:consumed].splitlines()
        if final and consumed < len(data):
            lines.append(data[consumed:])
            consumed = len(data)
        entries = [entry for line in lines if line.strip() and (entry := _preparer_entry(line.strip(), self.role))]
        return entries, self.offset + consumed


async def _save_commands(services: Services, class_id: int, prep_id: str, commands: CommandsLog,
                         final: bool = False, activity: ActivityLog | None = None) -> None:
    async with commands.lock:
        entries, offset = await asyncio.to_thread(commands.read_new, final)
        if entries:
            services.store.add_class_commands(class_id, prep_id, entries)
            if activity is not None:
                for entry in entries:
                    for line in format_command_output(entry):
                        activity.add_indented(line)
        commands.offset = offset  # no `await` since read: if cancelled earlier, nothing is saved twice


async def _watch(services: Services, class_id: int, prep_id: str, commands: CommandsLog,
                 activity: ActivityLog | None = None, tools_log: Path | None = None) -> None:
    """Persist the Preparer's commands while it works so they are visible without waiting for completion."""
    tools_offset = 0
    while True:
        await asyncio.sleep(WATCH_INTERVAL_S)
        try:
            if tools_log is not None and activity is not None:
                tools_offset = await asyncio.to_thread(tail_tools_jsonl, tools_log, tools_offset, activity)
            await _save_commands(services, class_id, prep_id, commands, activity=activity)
        except Exception:
            log.exception("Could not save commands for preparation %s", prep_id)


def _app_entries(runs: Sequence[tuple[str, RunResult]]) -> list[CommandEntry]:
    return [CommandEntry("app", name, app_run_label(name), result.exit_code, round(result.seconds, 1),
                         result.timed_out, result.refused, result.output[-LOGGED_OUTPUT_CHARS:], _now())
            for name, result in runs]


def _load(services: Services, course_id: int, class_id: int) -> tuple[Course, CourseClass, Technology] | str:
    """Course, class, and technology, or the reason one of them is missing."""
    course = services.store.get_course(course_id)
    if course is None:
        return t("classes.course_gone")
    cls = next((c for c in course.classes if c.id == class_id), None)
    if cls is None:
        return t("prep.not_preparable")
    try:
        technology = technologies.load_technologies(technologies.TECHNOLOGIES_PATH).get(course.technology)
    except ValueError as exc:
        return str(exc)
    return (course, cls, technology) if technology is not None else t("classes.technology_gone")


async def run_preparation(services: Services, course_id: int, class_id: int, prep_id: str) -> None:
    """Prepare the class end-to-end. Never raises, except `CancelledError` (app shutting down), which marks the class
    `failed_prep` with `prep.interrupted` before re-raising: every path ends in a class status. Unexpected errors are
    logged with traceback and mark the class `failed_prep` with a generic reason."""
    store, docker, settings = services.store, services.docker, services.settings
    activity = ActivityLog(kind="prepare", stage="setup")
    services.prep_activities[class_id] = activity
    label = f"{PREP_LABEL}={prep_id}"
    check_volume = check_volume_name(prep_id)
    folder: Path | None = None
    agent = None
    commands: CommandsLog | None = None
    watcher: asyncio.Task | None = None
    tools_log: Path | None = None
    used_docker = ready = False
    problems: list[str] = []  # last problems reported to the AI engine

    def set_step(stage: str, step: str) -> None:
        store.set_prep_step(class_id, prep_id, step)
        activity.set_stage(stage)
        activity.add(f"{t('classes.activity_step_tag')} {step}")

    def fail(reason: str) -> None:
        activity.add(t("prep.error_prefix", reason=reason))
        try:
            store.fail_preparation(class_id, prep_id, reason, folder=str(folder) if folder else "")
        except Exception:
            log.exception("Could not record failure for preparation %s", prep_id)

    def _capture_ctx():
        return docker.capture_output(activity.add) if hasattr(docker, "capture_output") else nullcontext()

    try:
        loaded = _load(services, course_id, class_id)
        if isinstance(loaded, str):
            fail(loaded)
            return
        course, cls, technology = loaded
        prep_dir = Path(cls.prep_dir)
        approvals = store.approved_packages(technology.id)
        packages = effective_packages(technology, approvals)
        domains = effective_domains(technology, approvals)
        class_services = [service for service in technology.services if service.id in cls.services]

        # --- container and services
        used_docker = True
        activity.add(f"{t('classes.activity_step_tag')} {t('prep.step_setup')}")
        with _capture_ctx():
            activity.add(t("prep.docker_base_image", image=technology.image))
            image = await asyncio.to_thread(docker.ensure_image, technology)
            service_images: dict[str, str] = {}
            for service in class_services:
                if service.recipe:
                    activity.add(t("prep.docker_service_image", service=service.id))
                    service_images[service.id] = await asyncio.to_thread(docker.ensure_service_image, service)
            folder = await asyncio.to_thread(new_class_folder, settings.classes_dir, technology.id, cls.position,
                                             cls.title)
            project = folder / PROJECT_DIR
            network = f"{PREFIX}-{prep_id}-net"
            activity.add(t("prep.docker_network_start"))
            await asyncio.to_thread(docker.create_network, network, label)
            started = await asyncio.to_thread(
                docker.start_services, network, class_services, label, f"{PREFIX}-{prep_id}",
                service_images=service_images, check_image=image,
            )
            work_volume = f"{PREFIX}-{prep_id}-work"
            await asyncio.to_thread(docker.create_volume, work_volume, image, label=label)
        activity.add(t("prep.docker_env_ready"))
        # docker.exe is resolved by the app here (working dir is not the class folder), and the tool server uses it:
        # launched inside `project/`, looking it up by name could hit a planted docker.cmd.
        box = ClassBox(project, image, started.network, work_volume, label, approved=tuple(packages.items()),
                       lock_mark=prep_dir / "lock.sha256", commands_log=prep_dir / "commands.jsonl", install=True,
                       app_id=getattr(docker, "app_id", None), docker_exe=docker.exe,
                       extra_mounts=started.extra_mounts, env=started.env)
        await asyncio.to_thread(box.write, prep_dir / "box.json")

        # --- AI engine writes the class
        set_step("writing", t("prep.step_writing"))
        agent = await services.brain.open_agent(
            f"prepare-{class_id}", preparer_prompt(technology, course, package_docs(technology, approvals),
                                                   class_services, domains),
            services.brain_settings().coach_model, PREPARER_EFFORT,
            AgentTools(domains, workdir=project, files="write", class_config=prep_dir / "box.json", install=True),
            PREPARE_TIMEOUT_S)
        if hasattr(agent, "set_event_listener"):
            agent.set_event_listener(activity.record_agent_event)
        tools_log = getattr(agent, "log_path", None)
        commands = CommandsLog(box.commands_log)
        watcher = asyncio.create_task(_watch(services, class_id, prep_id, commands, activity=activity,
                                             tools_log=tools_log))
        spent = 0.0  # elapsed agent time, including fixes

        async def ask(text: str) -> str:
            nonlocal spent
            started = time.monotonic()
            try:
                reply = await agent.send(text, timeout_s=PREPARE_TIMEOUT_S - spent)
            finally:
                spent += time.monotonic() - started
            try:  # commands executed are logged before app checks so they appear in order
                await _save_commands(services, class_id, prep_id, commands, activity=activity)
            except Exception:
                log.exception("Could not save commands for preparation %s", prep_id)
            return reply

        reply = await ask(preparer_request(cls, class_services))
        fixes = 0
        while True:
            outcome = parse_outcome(reply, approved=packages.keys(), denied=cls.denied_packages)
            if outcome.kind == "needs_package":
                activity.add(t("prep.package_request", tag=t("classes.activity_package_tag"),
                               package=outcome.package.name))
                store.ask_package(class_id, prep_id, outcome.package, folder=str(folder))
                return
            if outcome.kind == "blocked":
                fail(t("prep.blocked", reason=outcome.reason))
                return
            if outcome.kind == "invalid":
                problems = [outcome.reason]
            else:
                read = await asyncio.to_thread(agent.docs_read)  # reads the agent's log from disk
                content, problems = await asyncio.to_thread(
                    read_content, project, kind=cls.kind, services=cls.services, domains=domains, read=read)
                if not problems:
                    set_step("checking", t("prep.step_checking"))
                    with _capture_ctx():
                        checked = await asyncio.to_thread(
                            verify_environment, box, docker, technology=technology, work_dir=prep_dir / "check",
                            check_volume=check_volume)
                    if checked.runs:
                        app_entries = _app_entries(checked.runs)
                        store.add_class_commands(class_id, prep_id, app_entries)
                        for entry in app_entries:
                            for line in format_command_output(entry):
                                activity.add_indented(line)
                    problems = list(checked.problems)
                    if not problems:
                        break
            if fixes >= MAX_FIX_ROUNDS or PREPARE_TIMEOUT_S - spent < MIN_FIX_TIME_S:  # avoid a wasted paid turn
                fail(_checks_failed(problems))
                return
            fixes += 1
            activity.add(t("prep.fix_attempt", attempt=fixes, problem=problems[0][:140]))
            set_step("fixing", t("prep.step_fixing"))
            reply = await ask(fix_message(problems))

        # --- delivery: before this, the agent can no longer touch anything
        await agent.close()
        await asyncio.to_thread(docker.clean_labeled, label)
        set_step("delivering", t("prep.step_delivering"))
        delivered = await asyncio.to_thread(deliver, box, docker, prep_id=prep_id, technology=technology,
                                            content=content, prep_dir=prep_dir, check_volume=check_volume,
                                            service_images=service_images)
        ready = store.finish_preparation(
            class_id, prep_id, folder=str(delivered.folder), deps_volume=delivered.deps_volume,
            test_count=checked.test_count, content_json=content.to_json()) is not None
        if ready:
            activity.add(t("prep.ready_at", folder=delivered.folder))
    except asyncio.CancelledError:
        fail(t("prep.interrupted"))
        raise
    except BrainTimeout:
        fail(_checks_failed(problems) if problems else t("prep.out_of_time", minutes=round(PREPARE_TIMEOUT_S / 60)))
    except BrainError as exc:
        fail(t("prep.ai_error", error=exc))
    except (DockerError, DeliveryError, ValueError, OSError) as exc:
        fail(str(exc) or type(exc).__name__)
    except Exception as exc:
        log.exception("Preparation %s failed unexpectedly", prep_id)
        fail(t("prep.unexpected", kind=type(exc).__name__))
    finally:
        await _clean_up(services, class_id, prep_id, label, check_volume, watcher, commands, agent,
                        used_docker=used_docker, ready=ready, activity=activity, tools_log=tools_log)
        activity.finish()


async def _clean_up(services: Services, class_id: int, prep_id: str, label: str, check_volume: str,
                    watcher: asyncio.Task | None, commands: CommandsLog | None, agent, *, used_docker: bool,
                    ready: bool, activity: ActivityLog | None = None, tools_log: Path | None = None) -> None:
    """Stop the watcher (after a final read), close Claude, and sweep Docker. Each step runs even if another fails."""
    if watcher is not None:
        watcher.cancel()
        await asyncio.wait({watcher})
    steps = []
    if commands is not None:
        steps.append(("save final commands", lambda: _save_commands(services, class_id, prep_id, commands,
                                                                    final=True, activity=activity)))
    if tools_log is not None and activity is not None:
        steps.append(("read docs log", lambda: asyncio.to_thread(tail_tools_jsonl, tools_log, 0, activity)))
    if agent is not None:
        steps.append(("close agent", agent.close))
    if used_docker:
        # After closing the agent: also kill containers partially launched by an orphaned tool server
        # (on Windows, killing the agent does not kill its child processes).
        steps.append(("sweep Docker", lambda: asyncio.to_thread(services.docker.clean_labeled, label)))
        if not ready:
            steps.append(("remove check volume",
                          lambda: asyncio.to_thread(services.docker.remove_volume, check_volume)))
    for what, step in steps:
        try:
            await step()
        except Exception:
            log.exception("Preparation %s: failed to %s", prep_id, what)


async def _sweep_docker(services: Services) -> None:
    """When Docker is running, delete leftovers from preparations: labeled resources and check volumes not referenced by
    any class (they lack the label: see module docstring). With the app's `app_id`, only inspects this copy's
    resources: another copy sharing Docker is untouched. Always releases `STARTUP_KEY`."""
    docker = services.docker
    try:
        if await asyncio.to_thread(docker.status) is not None:
            return
        await asyncio.to_thread(docker.clean_labeled, PREP_LABEL)
        await asyncio.to_thread(docker.clean_labeled, EVAL_LABEL)
        volumes = await asyncio.to_thread(docker.labeled_volumes, CLASS_LABEL)
        used = services.store.referenced_deps_volumes()
        for name in volumes:
            if not CHECK_VOLUME_RE.match(name) or name in used:
                continue
            try:
                await asyncio.to_thread(docker.remove_volume, name)
            except Exception:
                log.exception("Could not remove check volume %s", name)
    except Exception:
        log.exception("Could not sweep Docker on startup")
    finally:
        services.busy.discard(STARTUP_KEY)


def _sweep_old_subdirs(root: Path, max_age_s: float = AGENT_RUN_MAX_AGE_S) -> int:
    """Delete subfolders of `root` older than `max_age_s` without touching standalone files or symlinks."""
    root = Path(root)
    if not root.is_dir():
        return 0
    removed = 0
    now = time.time()
    for child in root.iterdir():
        try:
            if child.is_symlink() or not child.is_dir() or now - child.stat().st_mtime <= max_age_s:
                continue
            shutil.rmtree(child)
            removed += 1
        except OSError as exc:
            log.warning("Could not delete old folder %s: %s", child, exc)
    return removed


async def recover_preparations(services: Services) -> None:
    """On startup: fail interrupted preparations using the saved profile locale (fallback 'en'), clean old AI engine
    folders, and in the background (so startup is not delayed when Docker is down), sweep Docker leftovers. While that
    sweep runs, `STARTUP_KEY` is held: a new preparation cannot start (409) and lose its resources in the sweep."""
    profile = services.store.get_profile()
    locale = (profile.language if profile is not None else None) or DEFAULT_LOCALE
    with use_locale(locale):
        failed = services.store.fail_interrupted_preparations(t("prep.interrupted"))
    if failed:
        log.warning("%s class preparations were interrupted when the app closed.", failed)
    for what, sweep in (
        ("Claude agent runs", lambda: sweep_agent_runs(services.settings.claude_cwd / "agents")),
        ("Antigravity agent runs", lambda: sweep_agent_runs(services.settings.agy_cwd / "agents")),
        ("OpenAI agent runs", lambda: sweep_agent_runs(services.settings.openai_cwd / "agents")),
        ("orphaned Antigravity sessions", lambda: _sweep_old_subdirs(services.settings.agy_cwd / "sessions")),
    ):
        try:
            await asyncio.to_thread(sweep)
        except Exception:
            log.exception("Could not sweep old folders for %s", what)
    services.busy.add(STARTUP_KEY)  # no `await` until creating the task, which releases it on completion
    task = asyncio.create_task(_sweep_docker(services))
    services.background.add(task)
    task.add_done_callback(services.background.discard)


async def stop_preparations(services: Services) -> None:
    """On shutdown: cancel running preparations and wait up to `SHUTDOWN_WAIT_S`."""
    tasks = [task for task in services.preparations.values() if not task.done()]
    for task in tasks:
        task.cancel()
    if tasks:
        _, pending = await asyncio.wait(tasks, timeout=SHUTDOWN_WAIT_S)
        if pending:
            log.warning("%s preparations did not finish closing in time.", len(pending))
