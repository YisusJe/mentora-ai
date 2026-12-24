"""REST API for programming courses: technologies, starting a course, instructor questions, route, requesting a
single class, and removing or reordering classes."""
from __future__ import annotations

from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field, StringConstraints, model_validator

from app.classes import planner
from app.classes.activity import ActivityLog
from app.classes.courses import (
    ANSWER_MAX, COURSE_BUSY, KNOWLEDGE_MAX, MAX_CLASSES_PER_COURSE, REQUEST_MAX, kind_label, status_label,
)
from app.classes.docker import docker_problem
from app.coach import technologies
from app.coach.technologies import Technology
from app.i18n import DEFAULT_LOCALE, t
from app.origin import busy_key, require_origin
from app.store.courses import Course, CourseClass, CourseQuestion

if TYPE_CHECKING:
    from app.main import Services

router = APIRouter()
COURSE_NOT_FOUND = t("classes.course_not_found", locale=DEFAULT_LOCALE)
CLASS_NOT_FOUND = t("classes.class_not_found", locale=DEFAULT_LOCALE)
TECHNOLOGY_GONE = t("classes.technology_gone", locale=DEFAULT_LOCALE)


class StartIn(BaseModel):
    technology: Annotated[str, Field(max_length=100)]
    knowledge: Annotated[str, StringConstraints(strip_whitespace=True, max_length=KNOWLEDGE_MAX)] = ""
    knows_nothing: bool = False

    @model_validator(mode="after")
    def _knowledge_or_nothing(self) -> StartIn:
        if not self.knowledge and not self.knows_nothing:
            raise ValueError(t("classes.knowledge_or_nothing"))
        return self


class AnswersIn(BaseModel):
    answers: list[Annotated[str, Field(max_length=ANSWER_MAX)]] = Field(default_factory=list)


class ClassRequestIn(BaseModel):
    request: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=REQUEST_MAX)]


class OrderIn(BaseModel):
    class_ids: list[int]


def class_json(c: CourseClass, *, eval_stage: str | None = None) -> dict:
    return {"id": c.id, "position": c.position, "title": c.title, "why": c.why, "kind": c.kind,
            "kind_label": kind_label(c.kind), "doc_urls": list(c.doc_urls),
            "services": list(c.services), "origin": c.origin, "status": c.status,
            "status_label": status_label(c.status), "prep_step": c.prep_step,
            "prep_error": c.prep_error,
            "pending_package": ({"name": c.pending_package.name, "url": c.pending_package.url,
                                 "why": c.pending_package.why, "docs": c.pending_package.docs}
                                if c.pending_package else None),
            "folder": c.folder, "test_count": c.test_count,
            "score": c.score, "eval_status": c.eval_status, "eval_step": c.eval_step,
            "eval_stage": eval_stage, "eval_error": c.eval_error}


def course_json(course: Course, technology: Technology, *, eval_stages: dict[int, str] | None = None) -> dict:
    stages = eval_stages or {}
    return {
        "id": course.id, "technology": course.technology, "technology_name": technology.name,
        "knowledge": course.knowledge, "knows_nothing": course.knows_nothing, "status": course.status,
        "questions": [{"question": q.question, "answer": q.answer} for q in course.questions],
        "passed": sum(1 for c in course.classes if c.status == "passed"), "total": len(course.classes),
        "classes": [class_json(c, eval_stage=stages.get(c.id)) for c in course.classes],
    }


def _services(request: Request) -> Services:
    return request.app.state.services


def _technologies() -> dict[str, Technology]:
    """Technologies from the file, read on each request (the path is looked up on the module at call time)."""
    try:
        return technologies.load_technologies(technologies.TECHNOLOGIES_PATH)
    except ValueError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


def _course_or_404(request: Request, course_id: int) -> Course:
    course = _services(request).store.get_course(course_id)
    if course is None:
        raise HTTPException(status_code=404, detail=t("classes.course_not_found"))
    return course


def _technology_of(course: Course) -> Technology:
    technology = _technologies().get(course.technology)
    if technology is None:
        raise HTTPException(status_code=400, detail=t("classes.technology_gone"))
    return technology


def _or_404(course: Course | None) -> Course:
    """The course returned by the store after an update; `None` means it was deleted while the AI engine was writing."""
    if course is None:
        raise HTTPException(status_code=404, detail=t("classes.course_not_found"))
    return course


def _claude_busy(services: Services, course_id: int):
    """At most one AI request at a time per course (409 for the second); the key is always released."""
    return busy_key(services, f"course:{course_id}", t("classes.busy"))


def _empty_activity() -> dict:
    return {"active": False, "kind": "", "stage": "", "docs_read": 0, "elapsed_s": 0, "lines": []}


@router.get("/api/courses/{course_id}/activity")
async def get_course_activity(course_id: int, request: Request) -> dict:
    _course_or_404(request, course_id)
    act = _services(request).course_activities.get(course_id)
    return act.snapshot() if act is not None else _empty_activity()


@router.get("/api/technologies")
async def list_technologies(request: Request) -> dict:
    services = _services(request)
    store = services.store
    result = []
    for tech in _technologies().values():
        course = store.course_for(tech.id)
        result.append({"id": tech.id, "name": tech.name, "docs": list(tech.docs),
                       "services": [s.id for s in tech.services],
                       "course": course_json(course, tech, eval_stages=services.eval_stages) if course else None})
    return {"technologies": result, "docker": await docker_problem(services)}


@router.post("/api/courses")
async def create_course(body: StartIn, request: Request) -> dict:
    require_origin(request)
    technology = _technologies().get(body.technology)
    if technology is None:
        raise HTTPException(status_code=400, detail=t("classes.technology_not_found", technology=body.technology))
    services = _services(request)
    course = services.store.create_course(body.technology, body.knowledge, body.knows_nothing)
    if course is None:
        raise HTTPException(status_code=409, detail=t("classes.course_exists"))
    return course_json(course, technology, eval_stages=services.eval_stages)


@router.post("/api/courses/{course_id}/questions")
async def ask_questions(course_id: int, request: Request) -> dict:
    """The AI engine asks the initial questions; they are saved unanswered."""
    require_origin(request)
    services = _services(request)
    course = _course_or_404(request, course_id)
    technology = _technology_of(course)
    if course.knows_nothing:
        raise HTTPException(status_code=400, detail=t("classes.knows_nothing_no_questions"))
    if course.classes:
        raise HTTPException(status_code=400, detail=t("classes.course_has_classes_no_questions"))
    with _claude_busy(services, course_id):
        activity = ActivityLog(kind="questions", stage="writing")
        services.course_activities[course_id] = activity
        try:
            try:
                questions = await planner.ask_start_questions(
                    services.brain_settings(), services.brain, technology, _technologies(), course,
                    profile=services.store.get_profile(), activity=activity)
            except ValueError as exc:
                raise HTTPException(status_code=502, detail=str(exc)) from exc
            activity.set_stage("saving")
            saved = _or_404(services.store.set_course_questions(
                course_id, [CourseQuestion(question) for question in questions]))
            return course_json(saved, technology, eval_stages=services.eval_stages)
        finally:
            activity.finish()


@router.post("/api/courses/{course_id}/route")
async def propose_route(course_id: int, body: AnswersIn, request: Request) -> dict:
    """Save the answers (even if the AI engine fails later) and propose the route; replaces pending classes."""
    require_origin(request)
    services = _services(request)
    course = _course_or_404(request, course_id)
    technology = _technology_of(course)
    if not course.knows_nothing and not course.questions:
        raise HTTPException(status_code=400, detail=t("classes.answer_questions_first"))
    if any(c.status != "pending" for c in course.classes):
        raise HTTPException(status_code=400, detail=t("classes.route_locked"))
    if len(body.answers) > len(course.questions):
        raise HTTPException(status_code=422, detail=t("classes.too_many_answers"))
    with _claude_busy(services, course_id):
        activity = ActivityLog(kind="route", stage="init")
        services.course_activities[course_id] = activity
        try:
            if course.questions:
                answers = [*(a.strip() for a in body.answers), *[""] * (len(course.questions) - len(body.answers))]
                course = _or_404(services.store.save_course_answers(
                    course_id, [CourseQuestion(q.question, a) for q, a in zip(course.questions, answers, strict=True)]))
            try:
                classes = await planner.write_route(services.brain_settings(), services.brain, technology,
                                                    _technologies(), course, profile=services.store.get_profile(),
                                                    activity=activity)
            except ValueError as exc:
                raise HTTPException(status_code=502, detail=str(exc)) from exc
            activity.set_stage("saving")
            try:
                course = services.store.replace_route(course_id, classes)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return course_json(_or_404(course), technology, eval_stages=services.eval_stages)
        finally:
            activity.finish()


@router.post("/api/courses/{course_id}/classes")
async def request_class(course_id: int, body: ClassRequestIn, request: Request) -> dict:
    """Request a single class: appended at the end, or explains what is missing (and nothing is added)."""
    require_origin(request)
    services = _services(request)
    course = _course_or_404(request, course_id)
    technology = _technology_of(course)
    if course.status != "route":
        raise HTTPException(status_code=400, detail=t("classes.route_required"))
    if len(course.classes) >= MAX_CLASSES_PER_COURSE:
        raise HTTPException(status_code=400, detail=t("classes.too_many_classes", limit=MAX_CLASSES_PER_COURSE))
    with _claude_busy(services, course_id):
        activity = ActivityLog(kind="single_class", stage="init")
        services.course_activities[course_id] = activity
        try:
            try:
                result = await planner.write_single_class(
                    services.brain_settings(), services.brain, technology, course, body.request,
                    profile=services.store.get_profile(), activity=activity)
            except ValueError as exc:
                raise HTTPException(status_code=502, detail=str(exc)) from exc
            if isinstance(result, str):
                return {"course": course_json(_or_404(services.store.get_course(course_id)), technology,
                                              eval_stages=services.eval_stages),
                        "missing": result}
            activity.set_stage("saving")
            try:
                course = services.store.add_class(course_id, result, MAX_CLASSES_PER_COURSE)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return {"course": course_json(_or_404(course), technology, eval_stages=services.eval_stages),
                    "missing": None}
        finally:
            activity.finish()


@router.delete("/api/courses/{course_id}/classes/{class_id}", status_code=204)
async def delete_class(course_id: int, class_id: int, request: Request) -> Response:
    require_origin(request)
    _course_or_404(request, course_id)
    services = _services(request)
    removed = services.store.remove_class(course_id, class_id)
    if removed is None:
        raise HTTPException(status_code=404, detail=t("classes.class_not_found"))
    if not removed:
        raise HTTPException(status_code=400, detail=t("classes.class_not_removable"))
    services.prep_activities.pop(class_id, None)
    return Response(status_code=204)


@router.put("/api/courses/{course_id}/order")
async def reorder(course_id: int, body: OrderIn, request: Request) -> dict:
    require_origin(request)
    course = _course_or_404(request, course_id)
    technology = _technology_of(course)
    services = _services(request)
    try:
        updated = services.store.reorder_classes(course_id, body.class_ids)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return course_json(_or_404(updated), technology, eval_stages=services.eval_stages)


@router.delete("/api/courses/{course_id}", status_code=204)
async def delete_course(course_id: int, request: Request) -> Response:
    require_origin(request)
    _course_or_404(request, course_id)
    services = _services(request)
    removed = services.store.remove_course(course_id)
    if removed is None:
        raise HTTPException(status_code=404, detail=t("classes.course_not_found"))
    if not removed:
        raise HTTPException(status_code=400, detail=t("classes.course_not_removable"))
    services.course_activities.pop(course_id, None)
    return Response(status_code=204)
