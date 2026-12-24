"""REST API for preparing a class: prepare it, decide on a package, and open VS Code or its terminal."""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, StrictBool

from app.classes.box import ClassBox
from app.classes.docker import DockerError, docker_problem
from app.classes.environment import BOX_FILE, ENV_GONE, Environment, EnvironmentGone, write_environment
from app.classes.preparation import (
    PrepareRefused, check_not_busy, start_preparation,
)
from app.classes.review import ClassReview
from app.classes.workspace import open_terminal, open_vscode
from app.classes_api import CLASS_NOT_FOUND, TECHNOLOGY_GONE, _technologies, class_json
from app.coach.technologies import Technology
from app.i18n import DEFAULT_LOCALE, t
from app.origin import require_origin
from app.store.courses import ClassEvaluation, CourseClass

if TYPE_CHECKING:
    from app.main import Services

router = APIRouter()
NOT_READY = t("classes.not_ready", locale=DEFAULT_LOCALE)
NOT_WAITING = t("classes.not_waiting_package", locale=DEFAULT_LOCALE)
WAITING_FOR_DECISION = t("classes.waiting_package", locale=DEFAULT_LOCALE)
OS_ERROR = t("classes.open_failed", locale=DEFAULT_LOCALE)
FOLDER_GONE = t("classes.folder_gone", locale=DEFAULT_LOCALE)
OPENABLE_STATUSES = ("ready", "passed")


class PackageIn(BaseModel):
    approve: StrictBool


def _services(request: Request) -> Services:
    return request.app.state.services


def evaluation_json(ev: ClassEvaluation) -> dict:
    try:
        review = ClassReview.from_json(ev.review_json).to_dict()
    except ValueError:
        review = None
    return {
        "id": ev.id,
        "score": ev.score,
        "passed": ev.passed,
        "checks_passed": ev.checks_passed,
        "checks_total": ev.checks_total,
        "review": review,
        "created_at": ev.created_at,
    }


def class_detail(cls: CourseClass, commands, evaluations=(), activity: dict | None = None, *,
                 eval_stage: str | None = None) -> dict:
    return {**class_json(cls, eval_stage=eval_stage), "course_id": cls.course_id,
            "commands": [{"role": c.role, "tool": c.tool, "detail": c.detail, "exit_code": c.exit_code,
                          "seconds": c.seconds, "timed_out": c.timed_out, "refused": c.refused, "at": c.at}
                         for c in commands],
            "evaluations": [evaluation_json(ev) for ev in evaluations],
            "activity": activity}


def _detail(services: Services, cls: CourseClass) -> dict:
    commands = services.store.all_class_commands(cls.id, cls.prep_id, cls.eval_id) if (cls.prep_id or cls.eval_id) else []
    evaluations = services.store.class_evaluations(cls.id)
    act = services.prep_activities.get(cls.id)
    return class_detail(cls, commands, evaluations, act.snapshot() if act is not None else None,
                        eval_stage=services.eval_stages.get(cls.id))


def _class_or_404(services: Services, class_id: int) -> CourseClass:
    cls = services.store.get_class(class_id)
    if cls is None:
        raise HTTPException(status_code=404, detail=t("classes.class_not_found"))
    return cls


def _course_and_technology(services: Services, cls: CourseClass):
    course = services.store.get_course(cls.course_id)
    if course is None:
        raise HTTPException(status_code=404, detail=t("classes.class_not_found"))
    technology = _technologies().get(course.technology)
    if technology is None:
        raise HTTPException(status_code=400, detail=t("classes.technology_gone"))
    return course, technology


async def _require_docker(services: Services) -> None:
    if problem := await docker_problem(services, fresh_if_problem=True):
        raise HTTPException(status_code=503, detail=problem)


def _start(services: Services, course, cls: CourseClass, technology: Technology) -> Response:
    try:
        started = start_preparation(services, course, cls, technology)
    except PrepareRefused as refused:
        raise HTTPException(status_code=refused.status_code, detail=refused.detail) from refused
    return JSONResponse(_detail(services, started), status_code=202)


@router.get("/api/classes/{class_id}")
async def get_class(class_id: int, request: Request) -> dict:
    services = _services(request)
    return _detail(services, _class_or_404(services, class_id))


@router.post("/api/classes/{class_id}/prepare")
async def prepare_class(class_id: int, request: Request) -> Response:
    require_origin(request)
    services = _services(request)
    cls = _class_or_404(services, class_id)
    if cls.status == "needs_approval":
        raise HTTPException(status_code=400, detail=t("classes.waiting_package"))
    course, technology = _course_and_technology(services, cls)
    await _require_docker(services)
    return _start(services, course, cls, technology)


@router.post("/api/classes/{class_id}/package")
async def decide_package(class_id: int, body: PackageIn, request: Request) -> Response:
    """Approve or reject the package the instructor requested and re-prepare. Everything is checked before saving the decision."""
    require_origin(request)
    services = _services(request)
    cls = _class_or_404(services, class_id)
    package = cls.pending_package
    if cls.status != "needs_approval" or package is None:
        raise HTTPException(status_code=400, detail=t("classes.not_waiting_package"))
    course, technology = _course_and_technology(services, cls)
    await _require_docker(services)
    # While Docker was responding, the class may have been deleted or changed: re-read before deciding anything.
    cls = _class_or_404(services, class_id)
    package = cls.pending_package
    if cls.status != "needs_approval" or package is None:
        raise HTTPException(status_code=400, detail=t("classes.not_waiting_package"))
    try:
        check_not_busy(services, course.id)
    except PrepareRefused as refused:
        raise HTTPException(status_code=refused.status_code, detail=refused.detail) from refused
    if body.approve:
        services.store.approve_package(course.technology, package.name, package.docs)
    else:
        if services.store.deny_package(cls.id, package.name) is None:
            raise HTTPException(status_code=404, detail=t("classes.class_not_found"))
    return _start(services, course, cls, technology)


def _openable(services: Services, class_id: int) -> CourseClass:
    cls = _class_or_404(services, class_id)
    if cls.status not in OPENABLE_STATUSES:
        raise HTTPException(status_code=400, detail=t("classes.not_ready"))
    if not cls.folder or not Path(cls.folder).is_dir():
        raise HTTPException(status_code=410, detail=t("classes.folder_gone", folder=cls.folder))
    return cls


@router.post("/api/classes/{class_id}/vscode", status_code=204)
async def vscode(class_id: int, request: Request) -> Response:
    require_origin(request)
    services = _services(request)
    cls = _openable(services, class_id)
    try:
        open_vscode(Path(cls.folder), cwd=services.settings.data_dir)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=400, detail=t("classes.open_failed", error=exc)) from exc
    return Response(status_code=204)


def environment_or_error(services: Services, cls: CourseClass, technology: Technology, *,
                         service_images: dict[str, str] | None = None) -> Environment:
    """The class compose and launcher, rewritten from scratch (a class prepared before C1c receives the current
    ones). 410 if the preparation files are missing; 400 if they cannot be written."""
    try:
        return write_environment(cls, technology, services.docker, service_images=service_images)
    except EnvironmentGone as exc:
        raise HTTPException(status_code=410, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except DockerError as exc:  # docker.exe not found
        raise HTTPException(status_code=503, detail=str(exc)) from exc


async def _ensure_recipe_images(services: Services, cls: CourseClass, technology: Technology) -> dict[str, str] | None:
    from app.classes.content import ClassContent
    try:
        content = ClassContent.from_json(cls.content_json)
    except ValueError:
        return None
    by_id = {service.id: service for service in technology.services}
    images: dict[str, str] = {}
    for name in content.services:
        service = by_id.get(name)
        if service is not None and service.recipe:
            images[service.id] = await asyncio.to_thread(services.docker.ensure_service_image, service)
    return images


@router.post("/api/classes/{class_id}/terminal", status_code=204)
async def terminal(class_id: int, request: Request) -> Response:
    require_origin(request)
    services = _services(request)
    cls = _openable(services, class_id)
    _, technology = _course_and_technology(services, cls)
    await _require_docker(services)
    prep_dir = Path(cls.prep_dir) if cls.prep_dir else None
    box_path = (prep_dir / BOX_FILE) if prep_dir is not None else Path(BOX_FILE)
    if prep_dir is None or not prep_dir.is_absolute() or not cls.prep_id:
        raise HTTPException(status_code=410, detail=t("classes.env_gone", path=box_path))
    try:
        ClassBox.read(box_path)
    except ValueError as exc:
        raise HTTPException(status_code=410, detail=t("classes.env_gone", path=box_path)) from exc
    try:
        service_images = await _ensure_recipe_images(services, cls, technology)
    except DockerError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    launcher = environment_or_error(services, cls, technology, service_images=service_images).launcher
    try:
        open_terminal(launcher)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=400, detail=t("classes.open_failed", error=exc)) from exc
    return Response(status_code=204)
