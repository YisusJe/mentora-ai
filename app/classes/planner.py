"""What Claude is asked about a course: starting questions, the route, and a single class."""
from __future__ import annotations

import asyncio
from collections.abc import Mapping

from app.brain.base import AgentTools, Brain, BrainError
from app.classes.activity import ActivityLog, watch_tools_log
from app.classes.courses import (
    COURSE_QUESTIONS_REQUEST, COURSE_QUESTIONS_TIMEOUT_S, FIX_COURSE_QUESTIONS_MESSAGE, FIX_ROUTE_MESSAGE,
    FIX_SINGLE_CLASS_MESSAGE, NONE_TEXT, ROUTE_MAX, ROUTE_MIN, ROUTE_REQUEST, ROUTE_TIMEOUT_S, SINGLE_CLASS_TIMEOUT_S,
    START_QUESTIONS_MAX, START_QUESTIONS_MIN, CourseParseError, format_answers, format_knowledge, format_packages,
    format_route, format_services, format_student_background, parse_route, parse_single_class, parse_start_questions,
    single_class_request,
)
from app.coach.oneshot import ask_json, ask_session_json
from app.coach.prompts import render
from app.coach.technologies import Technology
from app.config import Settings
from app.i18n import DEFAULT_LOCALE, language_name, t
from app.store.courses import Course, NewClass
from app.store.db import Profile

QUESTIONS_FAILURE = t("classes.questions_failure", locale=DEFAULT_LOCALE)
ROUTE_FAILURE = t("classes.route_failure", locale=DEFAULT_LOCALE)
SINGLE_CLASS_FAILURE = t("classes.single_class_failure", locale=DEFAULT_LOCALE)


def _builds_on(technology: Technology, technologies: Mapping[str, Technology]) -> str:
    """Names of the technologies it builds on; if none, the "none" text."""
    names = [technologies[t].name if t in technologies else t for t in technology.builds_on]
    return ", ".join(names) or NONE_TEXT


def _attach_agent_events(agent, activity: ActivityLog | None) -> None:
    if activity is not None and hasattr(agent, "set_event_listener"):
        agent.set_event_listener(activity.record_agent_event)


def _retry_callback(activity: ActivityLog | None):
    if activity is None:
        return None
    return lambda: (activity.set_stage("retrying"), activity.add(t("classes.activity_retrying")))


async def ask_start_questions(settings: Settings, brain: Brain, technology: Technology,
                              technologies: Mapping[str, Technology], course: Course,
                              *, profile: Profile | None = None,
                              activity: ActivityLog | None = None) -> tuple[str, ...]:
    """Ask the AI engine (Coach model, isolated session without tools) for the starting questions. Raises ValueError."""
    if activity is not None:
        activity.set_stage("writing")
        activity.add(t("classes.activity_questions_start", technology=technology.name))
    prompt = render("course_questions", technology=technology.name,
                    student_background=format_student_background(profile),
                    builds_on=_builds_on(technology, technologies),
                    knowledge=format_knowledge(course), count_min=str(START_QUESTIONS_MIN),
                    count_max=str(START_QUESTIONS_MAX))
    return await ask_json(
        brain, prompt, settings.coach_model, settings.coach_effort, COURSE_QUESTIONS_REQUEST,
        FIX_COURSE_QUESTIONS_MESSAGE, parse_start_questions, CourseParseError, COURSE_QUESTIONS_TIMEOUT_S,
        t("classes.questions_failure"), on_retry=_retry_callback(activity))


async def write_route(settings: Settings, brain: Brain, technology: Technology,
                      technologies: Mapping[str, Technology], course: Course,
                      *, profile: Profile | None = None,
                      activity: ActivityLog | None = None) -> tuple[NewClass, ...]:
    """Ask the AI engine, using the technology's documentation tools, for the course route. Only pages read in the session
    (including retries) count. Raises ValueError."""
    if activity is not None:
        activity.set_stage("init")
        activity.add(t("classes.activity_route_start", technology=technology.name))
    prompt = render(
        "course_route", technology=technology.name,
        student_background=format_student_background(profile), language=language_name(),
        builds_on=_builds_on(technology, technologies),
        doc_domains=", ".join(technology.doc_domains), services=format_services(technology),
        packages=format_packages(technology), knowledge=format_knowledge(course),
        answers=format_answers(course.questions), count_min=str(ROUTE_MIN), count_max=str(ROUTE_MAX))
    failure = t("classes.route_failure")
    try:
        agent = await brain.open_agent(f"route-{course.id}", prompt, settings.coach_model, settings.coach_effort,
                                       AgentTools(technology.doc_domains), ROUTE_TIMEOUT_S)
    except BrainError as exc:
        raise ValueError(f"{failure}: {exc}") from exc
    _attach_agent_events(agent, activity)
    watcher = (asyncio.create_task(watch_tools_log(getattr(agent, "log_path", None), activity))
               if activity is not None else None)
    try:
        return await ask_session_json(
            agent, ROUTE_REQUEST, FIX_ROUTE_MESSAGE, lambda raw: parse_route(raw, technology, agent.docs_read()),
            CourseParseError, ROUTE_TIMEOUT_S, failure, on_retry=_retry_callback(activity))
    finally:
        if watcher is not None:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)


async def write_single_class(settings: Settings, brain: Brain, technology: Technology, course: Course,
                             request: str, *, profile: Profile | None = None,
                             activity: ActivityLog | None = None) -> NewClass | str:
    """Ask the AI engine for a single class. The student's request is data: it goes in the message, never in the system
    prompt. Returns the class or, if impossible, the missing-info text. Raises ValueError."""
    if activity is not None:
        activity.set_stage("init")
        activity.add(t("classes.activity_single_start", technology=technology.name))
    prompt = render(
        "course_single_class", technology=technology.name,
        student_background=format_student_background(profile), language=language_name(),
        doc_domains=", ".join(technology.doc_domains),
        services=format_services(technology), packages=format_packages(technology),
        knowledge=format_knowledge(course), route=format_route(course))
    titles = [c.title for c in course.classes]
    failure = t("classes.single_class_failure")
    try:
        agent = await brain.open_agent(f"class-{course.id}", prompt, settings.coach_model, settings.coach_effort,
                                       AgentTools(technology.doc_domains), SINGLE_CLASS_TIMEOUT_S)
    except BrainError as exc:
        raise ValueError(f"{failure}: {exc}") from exc
    _attach_agent_events(agent, activity)
    watcher = (asyncio.create_task(watch_tools_log(getattr(agent, "log_path", None), activity))
               if activity is not None else None)
    try:
        return await ask_session_json(
            agent, single_class_request(request), FIX_SINGLE_CLASS_MESSAGE,
            lambda raw: parse_single_class(raw, technology, agent.docs_read(), titles), CourseParseError,
            SINGLE_CLASS_TIMEOUT_S, failure, on_retry=_retry_callback(activity))
    finally:
        if watcher is not None:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
