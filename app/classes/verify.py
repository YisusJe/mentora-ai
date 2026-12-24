"""App checks on a prepared class, and its delivery.

Checks are run by the app with its own commands, never by Claude: clean install from lockfile and tests both
without and with the solution. Problems are written in English (they go back to Claude in a fix message); a
`DeliveryError` is read by the user, so it is in Spanish."""
from __future__ import annotations

import json
import shutil
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from app.classes.box import ClassBox
from app.classes.content import CONTENT_FILE, ClassContent
from app.classes.docker import DockerError, RunResult
from app.classes.packages import clean_install, lock_is_ours, manifest_problems, sync_lock
from app.classes.testrun import REPORT_FILE, TestReport, parse_report, report_command
from app.classes.workspace import (
    copy_project, links_in, remove_path, render_compose, render_launcher, write_owned_files,
)
from app.coach.technologies import Technology
from app.i18n import t

TEST_TIMEOUT_S = 300.0
MAX_OUTPUT_SHOWN = 600  # maximum tail of command output returned to Claude
SOLUTION_DIR = Path(".coach") / "solution"
REQUIRED_FILES = ("ACTIVITY.md", "package.json")


@dataclass(frozen=True)
class CheckResult:
    problems: tuple[str, ...]
    test_count: int
    runs: tuple[tuple[str, RunResult], ...]


class DeliveryError(RuntimeError):
    """A failure while delivering the class, with its message localized for the user."""


@dataclass(frozen=True)
class Delivered:
    folder: Path  # the class root: the path stored and opened in VS Code
    deps_volume: str
    compose: Path
    launcher: Path
    types: int


def _failed(result: RunResult) -> bool:
    return result.exit_code != 0 or result.refused or result.timed_out


def _failure(what: str, result: RunResult) -> str:
    if result.timed_out:
        return f"{what} timed out."
    return f"{what} failed (exit code {result.exit_code}):\n{result.output.strip()[-MAX_OUTPUT_SHOWN:]}"


def _missing_files(folder: Path) -> list[str]:
    problems = []
    solution = folder / SOLUTION_DIR
    if not solution.is_dir() or not any(path.is_file() for path in solution.rglob("*")):
        problems.append(f"{SOLUTION_DIR.as_posix()}/ must contain at least one file (the solution).")
    for name in REQUIRED_FILES:
        if not (folder / name).is_file():
            problems.append(f"{name} is missing.")
    return problems


def is_test_path(relative: Path) -> bool:
    """A test file or test helper: anything under `test/` and anything named `*.test.*` or `*.spec.*`.
    Case-insensitive, like Windows."""
    parts = [part.lower() for part in relative.parts]
    return bool(parts) and (parts[0] == "test" or ".test." in parts[-1] or ".spec." in parts[-1])


def _solution_test_files(folder: Path) -> list[str]:
    """Problems when a solution includes test files: if overlaid onto the project, the "with solution" check would
    run different tests than the student receives."""
    solution = folder / SOLUTION_DIR
    if not solution.is_dir():
        return []
    found = sorted(path.relative_to(solution).as_posix() for path in solution.rglob("*")
                   if path.is_file() and is_test_path(path.relative_to(solution)))
    if not found:
        return []
    return [f"{SOLUTION_DIR.as_posix()}/ cannot contain test files, because the tests must be the same with and"
            " without the solution (nothing under test/ and no *.test.* or *.spec.* files). Remove: "
            + ", ".join(f"{SOLUTION_DIR.as_posix()}/{name}" for name in found[:10]) + "."]


def _read_report(technology: Technology, copy: Path, what: str, problems: list[str]) -> TestReport | None:
    try:
        return parse_report(technology.test_runner, (copy / REPORT_FILE).read_text(encoding="utf-8"))
    except OSError:
        problems.append(f"{what}: the test run left no report ({REPORT_FILE}).")
    except ValueError as error:
        problems.append(f"{what}: {error}")
    return None


def verify_environment(box: ClassBox, docker, *, technology: Technology, work_dir: Path, check_volume: str,
                       today: date | None = None) -> CheckResult:
    runs: list[tuple[str, RunResult]] = []
    try:
        problems, count = _check(box, docker, technology, Path(work_dir), check_volume, today, runs)
    finally:
        remove_path(Path(work_dir))
    return CheckResult(tuple(problems), count, tuple(runs))


def _check(box: ClassBox, docker, technology: Technology, work_dir: Path, check_volume: str, today: date | None,
           runs: list[tuple[str, RunResult]]) -> tuple[list[str], int]:
    folder = box.folder
    found = links_in(folder)
    if found:
        return [f"The project has links, which are not allowed: {', '.join(found[:5])}."], 0
    problems = _missing_files(folder)
    test_overlay = _solution_test_files(folder)
    problems += test_overlay
    approved = box.approved_map()
    try:
        manifest = json.loads((folder / "package.json").read_text(encoding="utf-8"))
    except OSError:
        return problems, 0  # without a manifest, cannot install (already reported)
    except ValueError as error:
        return problems + [f"package.json is not valid JSON: {error}"], 0
    found = manifest_problems(manifest, approved)
    if found:
        return problems + found, 0
    if test_overlay:  # solution is not overlaid on top of tests: skip further checks
        return problems, 0
    write_owned_files(folder.parent)  # its ValueError is not for Claude: propagate as-is
    if not lock_is_ours(box):
        synced = sync_lock(box, docker, today)
        runs.append(("lock", synced))
        if _failed(synced):
            return problems + [_failure("Regenerating package-lock.json", synced)], 0
    docker.remove_volume(check_volume)
    # Without the preparation label: if the class is delivered, this becomes the student's volume, and sweeping
    # preparation resources (`clean_labeled`) must never delete it. If not delivered, the preparer deletes it.
    docker.create_volume(check_volume, box.image)
    installed = clean_install(folder, docker, image=box.image, deps_volume=check_volume, label=box.label,
                              approved=approved)
    runs.append(("install", installed))
    if _failed(installed):
        return problems + [_failure("The clean install (npm ci)", installed)], 0
    reports: dict[str, TestReport | None] = {}
    for key, what, overlay in (("starter", "Without the solution", None),
                               ("solution", "With your solution", folder / SOLUTION_DIR)):
        copy = copy_project(folder, work_dir / f"check-{key}",
                            overlay=overlay if overlay is not None and overlay.is_dir() else None)
        ran = docker.run(copy, report_command(technology.test_runner), image=box.image, network=box.network,
                         label=box.label, deps_volume=check_volume, extra_mounts=box.extra_mounts,
                         env=box.env, timeout_s=TEST_TIMEOUT_S)
        runs.append((f"tests-{key}", ran))
        if ran.timed_out:
            problems.append(f"{what}: the tests timed out.")
            reports[key] = None
        else:
            reports[key] = _read_report(technology, copy, what, problems)
    solved, bare = reports["solution"], reports["starter"]
    # A test that neither passes nor fails was skipped (e.g. a failed hook or `skip`): with the solution, all must
    # pass; without it, all must actually run.
    if solved is not None:
        if solved.total < 1:
            problems.append("With your solution there are no tests: the class needs tests.")
        elif solved.passed != solved.total or solved.failed_suites:
            failing = max(solved.total - solved.passed, solved.failed_suites)
            problems.append(f"With your solution, {failing} of {solved.total} tests fail.")
    if bare is not None:
        if (bare.failed_suites or bare.passed + bare.failed != bare.total
                or (solved is not None and bare.total != solved.total)):
            problems.append("Without the solution the test files do not load (a missing export or a compile error):"
                            " the starter must compile and export what the tests import.")
        elif bare.failed < 1:
            problems.append("Without the solution every test passes: the tests must fail on the starter.")
    return problems, solved.total if solved is not None else 0


def deliver(box: ClassBox, docker, *, prep_id: str, technology: Technology, content: ClassContent,
            prep_dir: Path, check_volume: str, service_images: Mapping[str, str] | None = None) -> Delivered:
    folder, root = box.folder, box.folder.parent
    prep_dir = Path(prep_dir)
    try:
        prep_dir.mkdir(parents=True, exist_ok=True)
        for source, name in ((folder / CONTENT_FILE, "class.json"), (folder / SOLUTION_DIR, "solution")):
            if source.exists():
                remove_path(prep_dir / name)
                shutil.move(str(source), str(prep_dir / name))
        remove_path(folder / ".coach")
    except OSError as error:
        raise DeliveryError(t("classes.delivery_move_failed", error=error)) from error
    try:
        copy_project(folder, prep_dir / "starter")
        write_owned_files(root)
    except ValueError as error:
        raise DeliveryError(str(error)) from error
    found = links_in(folder)
    if found:
        raise DeliveryError(t("workspace.project_has_links", links=", ".join(found[:5])))
    services_by_id = {service.id: service for service in technology.services}
    unknown = [name for name in content.services if name not in services_by_id]
    if unknown:
        raise DeliveryError(t("classes.class_unknown_services", services=", ".join(unknown)))
    try:
        types = docker.export_types(folder, check_volume, box.image)
    except DockerError as error:
        raise DeliveryError(str(error)) from error
    chosen_services = [services_by_id[name] for name in content.services]
    try:
        resolved_images = dict(service_images) if service_images is not None else {
            service.id: docker.service_image_tag(service) for service in chosen_services if service.recipe
        }
        compose = prep_dir / "compose.yaml"
        compose.write_text(render_compose(prep_id=prep_id, app_id=getattr(docker, "app_id", None), project=folder,
                                          image=box.image, deps_volume=check_volume, technology=technology,
                                          services=chosen_services, service_images=resolved_images),
                           encoding="utf-8")
        launcher = prep_dir / "terminal.cmd"
        launcher.write_text(render_launcher(docker.exe, compose, technology.ports,
                                           app_from_class=bool(technology.dev_command),
                                           has_ports=bool(technology.ports)),
                            encoding="utf-8", newline="")
    except (OSError, ValueError, DockerError) as error:
        raise DeliveryError(t("classes.delivery_launcher_failed", error=error)) from error
    return Delivered(root, check_volume, compose, launcher, types)
