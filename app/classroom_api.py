"""REST API for the class with the instructor: narration for each part, read from the saved class content, and its environment:
the student's app (the `dev` service in its compose) and stopping the whole environment."""
from __future__ import annotations

import asyncio
import base64
import re
from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, HTTPException, Query, Request, Response

from app.classes.content import ClassContent
from app.classes.docker import DEV_PROFILE, DockerError, docker_problem, port_taken
from app.classes.environment import LOG_LINES, Environment, app_log
from app.classes.teaching import app_url, speech_parts
from app.classes_api import CLASS_NOT_FOUND
from app.coach.modes import CLASS_CONTENT_BROKEN
from app.coach.technologies import Technology
from app.i18n import DEFAULT_LOCALE, t
from app.model_errors import AUDIO_FAILED, model_failure
from app.origin import busy_key, require_origin
from app.prepare_api import (
    NOT_READY, OPENABLE_STATUSES, _course_and_technology, _require_docker, environment_or_error,
)
from app.store.courses import CourseClass

if TYPE_CHECKING:
    from app.main import Services

router = APIRouter()
PART_NOT_FOUND = t("classroom.part_not_found", locale=DEFAULT_LOCALE)
NO_APP = t("classroom.no_app", locale=DEFAULT_LOCALE)
PORT_BUSY = t("classroom.port_busy", locale=DEFAULT_LOCALE)
APP_START_FAILED = t("classroom.app_start_failed", locale=DEFAULT_LOCALE)
ENV_BUSY = t("classroom.env_busy", locale=DEFAULT_LOCALE)
TERMINAL = "app"  # the student's terminal service


def _ready_class(services: Services, class_id: int) -> CourseClass:
    cls = services.store.get_class(class_id)
    if cls is None:
        raise HTTPException(status_code=404, detail=t("classes.class_not_found"))
    if cls.status not in OPENABLE_STATUSES:
        raise HTTPException(status_code=400, detail=t("classes.not_ready"))
    return cls


@router.get("/api/classes/{class_id}/speech")
async def class_speech(class_id: int, request: Request, section: Annotated[int, Query(ge=0)],
                       index: Annotated[int, Query(ge=0)]) -> dict:
    """The instructor speaks a part of the class: the text always comes from the saved content, never from the browser. Index 0 of
    a section is its introduction and the following ones are its paragraphs; the section after the last is the activity."""
    services: Services = request.app.state.services
    cls = _ready_class(services, class_id)
    try:
        content = ClassContent.from_json(cls.content_json)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=t("modes.class_content_broken")) from exc
    try:
        parts = speech_parts(content, section)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=t("classroom.part_not_found")) from exc
    if index >= len(parts):
        raise HTTPException(status_code=404, detail=t("classroom.part_not_found"))
    text = parts[index]
    try:
        speech = await asyncio.to_thread(services.tts.synthesize_timed, text, None, None)
    except Exception as exc:
        raise model_failure(AUDIO_FAILED, exc) from exc
    return {"mime": "audio/wav", "text": text, "audio_b64": base64.b64encode(speech.wav).decode("ascii"),
            "visemes": [list(segment) for segment in speech.visemes]}


# --- the student's app and its environment ---

async def _environment(services: Services, class_id: int) -> tuple[Environment, Technology]:
    """The ready class, Docker running, and its compose and launcher rewritten from scratch."""
    cls = _ready_class(services, class_id)
    _, technology = _course_and_technology(services, cls)
    await _require_docker(services)
    return environment_or_error(services, cls, technology), technology


async def _docker_failure(services: Services, error: DockerError, detail: str | None = None,
                          technology: Technology | None = None) -> HTTPException:
    """What a route returns when Docker fails. It is queried again immediately (and cached): the cached "responds"
    status can be up to 30 s old, and the panel polls for the app every 2 s, so it is almost always present. If
    Docker does not respond, 503 with its reason; if it responds, 409 on a busy port (with `technology`, when
    starting) and 502 with Docker's reason otherwise."""
    if problem := await docker_problem(services, fresh=True):
        return HTTPException(status_code=503, detail=problem)
    if technology is not None and (port := _busy_port(error, technology)) is not None:
        return HTTPException(status_code=409, detail=t("classroom.port_busy", port=port))
    return HTTPException(status_code=502, detail=detail if detail is not None else str(error))


async def _app_state(services: Services, env: Environment, technology: Technology) -> dict:
    """Whether the app is running, where it opens, and the last lines of its output (whatever remains if it already stopped)."""
    if not env.has_app:
        return {"running": False, "url": None, "log": []}
    docker = services.docker
    running = await asyncio.to_thread(docker.compose_running, env.compose, DEV_PROFILE)
    raw = await asyncio.to_thread(docker.compose_logs, env.compose, DEV_PROFILE, LOG_LINES)
    return {"running": running, "url": app_url(technology), "log": app_log(raw)}


def _busy_port(error: DockerError, technology: Technology) -> str | None:
    """The port Docker reports as busy (or the technology's ports if it does not say which); `None` if the failure is something else."""
    if not port_taken(error):
        return None
    named = [port for port in technology.ports if re.search(rf":{port}(?!\d)", str(error))]
    return str(named[0]) if named else ", ".join(str(port) for port in technology.ports)


async def _start_dev(docker, env: Environment) -> None:
    """`up -d dev`. If the port is busy and this class's terminal (`app`) is running, it may be one from before
    C1c, which published it: `up -d dev` does not touch it. `up -d app` recreates it with the rewritten compose, without
    the port (the open terminal closes), and tries again with a new `dev` (`compose_up` removed the one it left
    created); if that was not it, that `up` changes nothing and the port stays busy (measured on 2026-12-03 with Docker
    Desktop and compose 5.4)."""
    try:
        await asyncio.to_thread(docker.compose_up, env.compose, DEV_PROFILE)
    except DockerError as error:
        if not port_taken(error) or not await asyncio.to_thread(docker.compose_running, env.compose, TERMINAL):
            raise
        await asyncio.to_thread(docker.compose_up, env.compose, TERMINAL)
        await asyncio.to_thread(docker.compose_up, env.compose, DEV_PROFILE)


@router.get("/api/classes/{class_id}/app")
async def app_status(class_id: int, request: Request) -> dict:
    services: Services = request.app.state.services
    env, technology = await _environment(services, class_id)
    try:
        return await _app_state(services, env, technology)
    except DockerError as exc:
        raise await _docker_failure(services, exc) from exc


@router.post("/api/classes/{class_id}/app/start")
async def app_start(class_id: int, request: Request) -> dict:
    """Start the student's app in the `dev` service. First stops other classes from this copy of the app: all of them
    publish their technology's ports."""
    require_origin(request)
    services: Services = request.app.state.services
    with busy_key(services, f"env:{class_id}", t("classroom.env_busy")):
        env, technology = await _environment(services, class_id)
        if not env.has_app:
            raise HTTPException(status_code=400, detail=t("classroom.no_app"))
        try:
            await asyncio.to_thread(services.docker.stop_other_apps, env.project)
            await _start_dev(services.docker, env)
            return await _app_state(services, env, technology)
        except DockerError as exc:
            raise await _docker_failure(services, exc, t("classroom.app_start_failed", reason=exc),
                                        technology) from exc


@router.post("/api/classes/{class_id}/app/stop")
async def app_stop(class_id: int, request: Request) -> dict:
    require_origin(request)
    services: Services = request.app.state.services
    with busy_key(services, f"env:{class_id}", t("classroom.env_busy")):
        env, technology = await _environment(services, class_id)
        try:
            if env.has_app:
                await asyncio.to_thread(services.docker.compose_stop, env.compose, DEV_PROFILE)
            return await _app_state(services, env, technology)
        except DockerError as exc:
            raise await _docker_failure(services, exc) from exc


@router.post("/api/classes/{class_id}/environment/stop", status_code=204)
async def environment_stop(class_id: int, request: Request) -> Response:
    """Stop the entire environment (the terminal, the app, and the class services): `compose down`, which never deletes
    the student's dependency volume."""
    require_origin(request)
    services: Services = request.app.state.services
    with busy_key(services, f"env:{class_id}", t("classroom.env_busy")):
        env, _ = await _environment(services, class_id)
        try:
            await asyncio.to_thread(services.docker.compose_down, env.compose)
        except DockerError as exc:
            raise await _docker_failure(services, exc) from exc
    return Response(status_code=204)
