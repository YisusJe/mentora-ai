"""Background evaluation of a class (phase C1d).

One evaluation at a time per class (`eval:<class_id>` in `Services.busy`). Always works on a disposable copy of
`<class>/project` and a disposable clone of the dependencies volume: the student's real folder is never touched or
contaminated. First runs the official tests by overlaying the test and config files saved in `prep_dir/starter/`,
then launches the Reviewer (`Brain.open_agent` using the Coach model, read-only, `run` with no internet and no web).
All temporary files and containers/volumes (`coach.eval=<eval_id>`) are swept on completion.
"""
from __future__ import annotations

import asyncio
import logging
import shutil
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from app.brain.agent_cli import sweep_agent_runs
from app.brain.base import CONFIG_FILES, AgentTools, BrainError, BrainTimeout
from app.classes.box import ClassBox
from app.classes.briefs import REVIEWER_RUN_TIMEOUT_S, reviewer_prompt, reviewer_request
from app.classes.content import ClassContent
from app.classes.docker import EVAL_LABEL, PREFIX, DockerError
from app.classes.preparation import (
    COURSE_GONE,
    NO_CLAUDE,
    SHUTDOWN_WAIT_S,
    STARTING,
    STARTUP_KEY,
    TECHNOLOGY_GONE,
    CommandsLog,
    _save_commands,
    _sweep_old_subdirs,
    _watch,
    effective_domains,
)
from app.classes.review import ChecksResult, parse_review, review_fix_message
from app.classes.testrun import REPORT_FILE, TestReport, parse_report, report_command
from app.classes.tool_server import LOGGED_OUTPUT_CHARS
from app.classes.verify import TEST_TIMEOUT_S, is_test_path
from app.classes.workspace import PROJECT_DIR, copy_project, is_link, links_in, remove_path
from app.coach import technologies
from app.coach.technologies import Technology
from app.i18n import DEFAULT_LOCALE, t, use_locale
from app.store.courses import CommandEntry, Course, CourseClass

if TYPE_CHECKING:
    from app.main import Services

log = logging.getLogger(__name__)

EVAL_TIMEOUT_S = 360.0
EVAL_EFFORT = "medium"
MAX_REVIEW_RETRIES = 1
EVAL_RUN_TIMEOUT_S = float(REVIEWER_RUN_TIMEOUT_S)
MIN_RETRY_TIME_S = 30.0
SOLUTION_FILES_MAX = 40
SOLUTION_FILE_MAX_BYTES = 100_000

STEP_PREPARE = t("eval.step_prepare", locale=DEFAULT_LOCALE)
STEP_SERVICES = t("eval.step_services", locale=DEFAULT_LOCALE)
STEP_TESTS = t("eval.step_tests", locale=DEFAULT_LOCALE)
STEP_REVIEWING = t("eval.step_reviewing", locale=DEFAULT_LOCALE)
STEP_RETRYING = t("eval.step_retrying", locale=DEFAULT_LOCALE)
STEP_SAVING = t("eval.step_saving", locale=DEFAULT_LOCALE)


def _reviewing_step(checks: ChecksResult) -> str:
    base = t("eval.step_reviewing")
    if checks.total > 0:
        return t("eval.step_reviewing_counts", base=base, passed=checks.passed, total=checks.total)
    return t("eval.step_reviewing_failures", base=base)


EVAL_BUSY = t("eval.busy", locale=DEFAULT_LOCALE)
NOT_EVALUABLE = t("eval.not_evaluable", locale=DEFAULT_LOCALE)
FOLDER_MISSING = t("eval.folder_missing", locale=DEFAULT_LOCALE)
ENV_MISSING = t("eval.env_missing", locale=DEFAULT_LOCALE)
CONTENT_DAMAGED = t("eval.content_damaged", locale=DEFAULT_LOCALE)
EVAL_INTERRUPTED = t("eval.interrupted", locale=DEFAULT_LOCALE)
OUT_OF_TIME = t("eval.out_of_time", locale=DEFAULT_LOCALE, minutes=round(EVAL_TIMEOUT_S / 60))
UNEXPECTED = t("eval.unexpected", locale=DEFAULT_LOCALE)


class EvalRefused(Exception):
    """Evaluation cannot start: HTTP status code and localized reason."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def eval_busy_key(class_id: int) -> str:
    return f"eval:{class_id}"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _is_runner_config(relative: Path) -> bool:
    """Test/TS configuration files restored by the app from `starter/`."""
    if len(relative.parts) != 1:
        return False
    name = relative.name.lower()
    return (
        name.startswith("vitest.config.")
        or name.startswith("vite.config.")
        or name == "tsconfig.json"
        or (name.startswith("tsconfig.") and name.endswith(".json"))
    )


def _strip_agent_configs(project_dir: Path) -> None:
    """Remove AI configuration files only on the disposable copy so a student's `CLAUDE.md` does not interfere."""
    for name in (*CONFIG_FILES, ".claude", ".agents", ".agent"):
        remove_path(project_dir / name)


def read_solution_files(solution_dir: Path) -> list[tuple[str, str]]:
    """Read text files from the reference solution, sorted by POSIX relative path."""
    root = Path(solution_dir)
    if not root.is_dir():
        raise ValueError(t("eval.solution_missing_dir", root=root))
    if found := links_in(root):
        raise ValueError(t("eval.solution_links", links=", ".join(found[:5])))
    files: list[tuple[str, str]] = []
    candidates = sorted((p for p in root.rglob("*") if p.is_file()), key=lambda p: p.relative_to(root).as_posix())
    for path in candidates:
        if is_link(path):
            raise ValueError(t("eval.solution_single_link", name=path.name))
        raw = path.read_bytes()
        if b"\x00" in raw[:1024]:
            continue
        if len(raw) > SOLUTION_FILE_MAX_BYTES:
            raw = raw[:SOLUTION_FILE_MAX_BYTES]
        files.append((path.relative_to(root).as_posix(), raw.decode("utf-8", errors="replace")))
        if len(files) >= SOLUTION_FILES_MAX:
            break
    if not files:
        raise ValueError(t("eval.solution_empty"))
    return files


def overlay_official_tests(student_copy: Path, starter_dir: Path, target: Path) -> Path:
    """Copy student code to `target`, delete its tests, and overlay tests and configs from `starter_dir`."""
    starter = Path(starter_dir)
    if not starter.is_dir():
        raise ValueError(t("eval.starter_missing", starter=starter))
    if found := links_in(starter):
        raise ValueError(t("eval.starter_links", links=", ".join(found[:5])))
    copy_project(Path(student_copy), Path(target))
    target_root = Path(target)
    for path in sorted(target_root.rglob("*"), reverse=True):
        if not path.exists():
            continue
        rel = path.relative_to(target_root)
        if path.is_file() and is_test_path(rel):
            remove_path(path)
    for src in sorted((p for p in starter.rglob("*") if p.is_file()), key=lambda p: p.relative_to(starter).as_posix()):
        rel = src.relative_to(starter)
        if is_test_path(rel) or _is_runner_config(rel):
            dest = target_root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
    return target_root


def _eval_volume_name(eval_id: str) -> str:
    return f"{PREFIX}-eval-{eval_id}-deps"


def _validate_eval_prereqs(cls: CourseClass) -> tuple[Path, Path, ClassBox, Path, Path]:
    if cls.status not in ("ready", "passed"):
        raise EvalRefused(400, t("eval.not_evaluable"))
    try:
        ClassContent.from_json(cls.content_json)
    except ValueError as exc:
        raise EvalRefused(400, t("eval.content_damaged")) from exc
    project_folder = Path(cls.folder) / PROJECT_DIR if cls.folder else Path(PROJECT_DIR)
    if not cls.folder or not project_folder.is_dir():
        raise EvalRefused(410, t("eval.folder_missing", folder=cls.folder or project_folder))
    prep_dir = Path(cls.prep_dir) if cls.prep_dir else None
    box_path = prep_dir / "box.json" if prep_dir is not None else Path("box.json")
    if prep_dir is None or not prep_dir.is_absolute() or not box_path.is_file():
        raise EvalRefused(410, t("eval.env_missing", path=box_path))
    try:
        box = ClassBox.read(box_path)
    except ValueError as exc:
        raise EvalRefused(410, t("eval.env_missing", path=box_path)) from exc
    starter_dir = prep_dir / "starter"
    solution_dir = prep_dir / "solution"
    if not starter_dir.is_dir():
        raise EvalRefused(410, t("eval.env_missing", path=starter_dir))
    if not solution_dir.is_dir():
        raise EvalRefused(410, t("eval.env_missing", path=solution_dir))
    return project_folder, box_path, box, starter_dir, solution_dir


def start_evaluation(services: Services, course: Course, cls: CourseClass, technology: Technology) -> CourseClass:
    """Start the background evaluation (`eval_status='running'`); raises `EvalRefused` if it cannot start."""
    key = eval_busy_key(cls.id)
    if STARTUP_KEY in services.busy:
        raise EvalRefused(409, t("prep.starting"))
    if key in services.busy:
        raise EvalRefused(409, t("eval.busy"))
    _validate_eval_prereqs(cls)
    eval_id = f"{cls.id}-{uuid.uuid4().hex[:8]}"
    started = services.store.begin_evaluation(cls.id, eval_id, t("eval.step_prepare"))
    if started is None:
        raise EvalRefused(409, t("eval.busy"))
    services.busy.add(key)
    services.eval_stages[cls.id] = "prepare"
    task = asyncio.create_task(run_evaluation(services, course.id, cls.id, eval_id))
    services.evaluations[cls.id] = task

    def finished(_task: asyncio.Task) -> None:
        services.busy.discard(key)
        if services.evaluations.get(cls.id) is task:
            del services.evaluations[cls.id]
            services.eval_stages.pop(cls.id, None)

    task.add_done_callback(finished)
    return started


def _load(services: Services, course_id: int, class_id: int) -> tuple[Course, CourseClass, Technology] | str:
    course = services.store.get_course(course_id)
    if course is None:
        return t("classes.course_gone")
    cls = next((c for c in course.classes if c.id == class_id), None)
    if cls is None:
        return t("eval.not_evaluable")
    try:
        technology = technologies.load_technologies(technologies.TECHNOLOGIES_PATH).get(course.technology)
    except ValueError as exc:
        return str(exc)
    return (course, cls, technology) if technology is not None else t("classes.technology_gone")


def _build_checks(expected_count: int, technology: Technology, ran, tests_dir: Path) -> ChecksResult:
    expected = max(expected_count, 1)
    report: TestReport | None = None
    error: str | None = None
    if ran.timed_out:
        error = "The official test run timed out."
    else:
        try:
            report = parse_report(technology.test_runner, (tests_dir / REPORT_FILE).read_text(encoding="utf-8"))
        except OSError:
            error = f"The official test run left no report ({REPORT_FILE})."
        except ValueError as exc:
            error = str(exc)
    if report is None:
        return ChecksResult(expected=expected, total=0, passed=0, failed=0, failed_suites=0,
                            all_passed=False, error=error, output=ran.output)
    if report.failed_suites > 0 or report.passed + report.failed != report.total:
        error = error or "Some test suites failed or tests were skipped."
    elif report.total < expected:
        error = error or f"Expected at least {expected} tests, but only {report.total} ran."
    elif report.failed > 0:
        error = error or f"{report.failed} test(s) failed."
    all_passed = (
        not ran.timed_out
        and report.failed_suites == 0
        and report.failed == 0
        and report.passed == report.total
        and report.total >= expected
    )
    return ChecksResult(
        expected=expected,
        total=report.total,
        passed=report.passed,
        failed=report.failed,
        failed_suites=report.failed_suites,
        all_passed=all_passed,
        error=error,
        output=ran.output,
    )


async def run_evaluation(services: Services, course_id: int, class_id: int, eval_id: str) -> None:
    store, docker, settings = services.store, services.docker, services.settings
    label = f"{EVAL_LABEL}={eval_id}"
    eval_dir = (settings.classes_data_dir / "evals" / eval_id).absolute()
    agent = None
    commands: CommandsLog | None = None
    watcher: asyncio.Task | None = None
    used_docker = False

    def fail(reason: str) -> None:
        try:
            store.fail_evaluation(class_id, eval_id, reason)
        except Exception:
            log.exception("Could not record failure for evaluation %s", eval_id)

    def set_stage(stage: str, step: str) -> None:
        services.eval_stages[class_id] = stage
        store.set_eval_step(class_id, eval_id, step)

    services.eval_stages[class_id] = "prepare"
    try:
        loaded = _load(services, course_id, class_id)
        if isinstance(loaded, str):
            fail(loaded)
            return
        course, cls, technology = loaded
        project_folder, _, prep_box, starter_dir, solution_dir = _validate_eval_prereqs(cls)
        content = ClassContent.from_json(cls.content_json)
        allowed_domains = effective_domains(technology, store.approved_packages(technology.id))
        solution_files = await asyncio.to_thread(read_solution_files, solution_dir)

        eval_dir.mkdir(parents=True, exist_ok=True)
        eval_project = eval_dir / "project"
        await asyncio.to_thread(copy_project, project_folder, eval_project)
        await asyncio.to_thread(_strip_agent_configs, eval_project)
        eval_tests_project = eval_dir / "tests-project"
        await asyncio.to_thread(overlay_official_tests, eval_project, starter_dir, eval_tests_project)

        used_docker = True
        image = prep_box.image
        eval_volume: str | None = None
        if cls.deps_volume:
            eval_volume = _eval_volume_name(eval_id)
            await asyncio.to_thread(docker.clone_volume, cls.deps_volume, eval_volume, image, label)

        network = f"{PREFIX}-eval-{eval_id}-net"
        await asyncio.to_thread(docker.create_network, network, label)
        by_id = {service.id: service for service in technology.services}
        unknown = [name for name in content.services if name not in by_id]
        if unknown:
            raise ValueError(t("classes.class_unknown_services", services=", ".join(unknown)))
        class_services = [by_id[name] for name in content.services]
        if class_services:
            set_stage("services", t("eval.step_services"))
        service_images = {
            service.id: await asyncio.to_thread(docker.ensure_service_image, service)
            for service in class_services if service.recipe
        }
        started = await asyncio.to_thread(
            docker.start_services, network, class_services, label, f"{PREFIX}-eval-{eval_id}",
            service_images=service_images, check_image=image,
        )

        # --- Step 1: official tests (anti-cheat)
        set_stage("tests", t("eval.step_tests"))
        ran = await asyncio.to_thread(
            docker.run, eval_tests_project, report_command(technology.test_runner),
            image=image, network=started.network, label=label, deps_volume=eval_volume,
            extra_mounts=started.extra_mounts, env=started.env, timeout_s=TEST_TIMEOUT_S,
        )
        store.add_class_commands(class_id, eval_id, [
            CommandEntry("app", "tests", t("eval.official_tests_detail"), ran.exit_code,
                         round(ran.seconds, 1), ran.timed_out, ran.refused, ran.output[-LOGGED_OUTPUT_CHARS:], _now()),
        ])
        checks = _build_checks(cls.test_count, technology, ran, eval_tests_project)

        # --- Step 2: Reviewer (Coach model, read-only on the student copy, no web)
        set_stage("reviewing", _reviewing_step(checks))
        commands_path = eval_dir / "commands.jsonl"
        eval_box_path = eval_dir / "box.json"
        eval_box = ClassBox(
            folder=eval_project, image=image, network=started.network, deps_volume=eval_volume or prep_box.deps_volume,
            label=label, approved=(), lock_mark=eval_dir / "lock.sha256", commands_log=commands_path,
            install=False, run_timeout_s=EVAL_RUN_TIMEOUT_S, app_id=docker.app_id, docker_exe=docker.exe,
            extra_mounts=started.extra_mounts, env=started.env,
        )
        eval_box.write(eval_box_path)

        commands = CommandsLog(commands_path, role="reviewer")
        watcher = asyncio.create_task(_watch(services, class_id, eval_id, commands))
        brain_settings = services.brain_settings()
        tools = AgentTools(doc_domains=(), workdir=eval_project, files="read", class_config=eval_box_path, install=False)
        agent = await services.brain.open_agent(
            f"review-{cls.id}",
            reviewer_prompt(technology, course, cls, technology.services),
            brain_settings.coach_model,
            brain_settings.coach_effort,
            tools,
            EVAL_TIMEOUT_S,
        )

        started_at = time.monotonic()
        spent = 0.0

        async def ask(message: str) -> str:
            nonlocal spent
            left = EVAL_TIMEOUT_S - spent
            if left <= 0:
                raise BrainTimeout(t("eval.out_of_time", minutes=round(EVAL_TIMEOUT_S / 60)))
            before = time.monotonic()
            try:
                return await agent.send(message, timeout_s=left)
            finally:
                spent += time.monotonic() - before

        reply = await ask(reviewer_request(content, checks, solution_files))
        await _save_commands(services, class_id, eval_id, commands)

        review = None
        last_error: ValueError | None = None
        for attempt in range(MAX_REVIEW_RETRIES + 1):
            try:
                review = parse_review(reply, checks, allowed_domains)
                break
            except ValueError as exc:
                last_error = exc
                if attempt >= MAX_REVIEW_RETRIES or EVAL_TIMEOUT_S - spent < MIN_RETRY_TIME_S:
                    raise
                set_stage("retrying", t("eval.step_retrying"))
                reply = await ask(review_fix_message(str(exc)))
                await _save_commands(services, class_id, eval_id, commands)
        if review is None and last_error is not None:
            raise last_error
        assert review is not None

        set_stage("saving", t("eval.step_saving"))
        store.finish_evaluation(
            class_id,
            eval_id,
            score=review.score,
            passed=review.passed,
            checks_passed=checks.passed,
            checks_total=checks.total,
            review_json=review.to_json(),
        )
        _ = started_at
    except asyncio.CancelledError:
        fail(t("eval.interrupted"))
        raise
    except EvalRefused as exc:
        fail(exc.detail)
    except BrainTimeout:
        fail(t("eval.out_of_time", minutes=round(EVAL_TIMEOUT_S / 60)))
    except BrainError as exc:
        fail(t("prep.ai_error", error=exc))
    except (DockerError, ValueError, OSError) as exc:
        fail(str(exc) or type(exc).__name__)
    except Exception as exc:
        log.exception("Evaluation %s failed unexpectedly", eval_id)
        fail(t("eval.unexpected", kind=type(exc).__name__))
    finally:
        services.eval_stages.pop(class_id, None)
        if watcher is not None:
            watcher.cancel()
            await asyncio.wait({watcher})
        if commands is not None:
            try:
                await _save_commands(services, class_id, eval_id, commands, final=True)
            except Exception:
                log.exception("Evaluation %s: could not save final commands", eval_id)
        if agent is not None:
            try:
                await agent.close()
            except Exception:
                log.exception("Evaluation %s: could not close Reviewer", eval_id)
        if used_docker:
            try:
                await asyncio.to_thread(docker.clean_labeled, label)
            except Exception:
                log.exception("Evaluation %s: could not sweep Docker", eval_id)
        try:
            await asyncio.to_thread(remove_path, eval_dir)
        except Exception:
            log.exception("Evaluation %s: could not delete %s", eval_id, eval_dir)


async def recover_evaluations(services: Services) -> None:
    """On startup: fail interrupted evaluations using the saved profile locale (fallback 'en') and sweep leftovers."""
    profile = services.store.get_profile()
    locale = (profile.language if profile is not None else None) or DEFAULT_LOCALE
    with use_locale(locale):
        interrupted = services.store.fail_interrupted_evaluations(t("eval.interrupted"))
    if interrupted:
        log.warning("%s class evaluations were interrupted when the app closed.", interrupted)
    for what, sweep in (
        ("temporary evaluations", lambda: remove_path(services.settings.classes_data_dir / "evals")
         if (services.settings.classes_data_dir / "evals").exists() else None),
        ("old Antigravity agent runs", lambda: sweep_agent_runs(services.settings.agy_cwd / "agents")),
        ("old Claude agent runs", lambda: _sweep_old_subdirs(services.settings.claude_cwd / "agents")),
        ("old OpenAI agent runs", lambda: sweep_agent_runs(services.settings.openai_cwd / "agents")),
    ):
        try:
            await asyncio.to_thread(sweep)
        except Exception:
            log.exception("Could not sweep %s", what)
    try:
        if await asyncio.to_thread(services.docker.status) is None:
            await asyncio.to_thread(services.docker.clean_labeled, EVAL_LABEL)
    except Exception:
        log.exception("Could not sweep Docker for evaluations on startup")


async def stop_evaluations(services: Services) -> None:
    """On shutdown: cancel running evaluations and wait up to `SHUTDOWN_WAIT_S`."""
    tasks = [task for task in services.evaluations.values() if not task.done()]
    for task in tasks:
        task.cancel()
    if tasks:
        _, pending = await asyncio.wait(tasks, timeout=SHUTDOWN_WAIT_S)
        if pending:
            log.warning("%s evaluations did not finish closing in time.", len(pending))
    profile = services.store.get_profile()
    locale = (profile.language if profile is not None else None) or DEFAULT_LOCALE
    with use_locale(locale):
        services.store.fail_interrupted_evaluations(t("eval.interrupted"))
