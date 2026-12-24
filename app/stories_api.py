"""Story bank REST API: projects (details, sources, facts, and reading sources) and stories
(telling them, Claude's questions and draft, redo, edit, and approve)."""
from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Literal

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field, StringConstraints

from app.coach.stories import (
    MAX_FACTS_PER_PROJECT, QUESTIONS_MAX, STORY_CATEGORIES, STORY_TELLING_MAX, StoryDraft, built_with_label,
    help_tier, normalize_private_names, story_category_label, validate_draft,
)
from app.coach.storybank import ask_story_questions, propose_facts, write_story_draft
from app.i18n import DEFAULT_LOCALE, t
from app.origin import busy_key, require_origin
from app.projects.reader import gather_sources, join_sources, normalize_repo
from app.store.db import Clarification, Project, Story

if TYPE_CHECKING:
    from app.main import Services

router = APIRouter()
MAX_SOURCES_PER_PROJECT = 8
PRIVATE_NAMES_MAX = 30
PRIVATE_NAME_CHARS = 100
TEXT_MAX = 20000
PROJECT_NOT_FOUND = t("stories.project_not_found", locale=DEFAULT_LOCALE)
SOURCE_NOT_FOUND = t("stories.source_not_found", locale=DEFAULT_LOCALE)
FACT_NOT_FOUND = t("stories.fact_not_found", locale=DEFAULT_LOCALE)
STORY_NOT_FOUND = t("stories.story_not_found", locale=DEFAULT_LOCALE)
STORY_PROJECT_INVALID = t("stories.story_project_invalid", locale=DEFAULT_LOCALE)
STORY_BUSY = t("stories.story_busy", locale=DEFAULT_LOCALE)
NO_DRAFT = t("stories.no_draft", locale=DEFAULT_LOCALE)
STORY_TITLE_MAX = 200
STORY_ANSWER_MAX = 2000
REJECTED_MAX = 30


class ProjectIn(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    stack: Annotated[str, Field(max_length=500)] = ""
    built_with: Literal["by_hand", "claude_code", "vibe_coding"]
    contribution: Annotated[str, Field(max_length=TEXT_MAX)] = ""
    use_in_stories: bool = True
    private_names: list[Annotated[str, Field(max_length=PRIVATE_NAME_CHARS)]] = Field(
        default_factory=list, max_length=PRIVATE_NAMES_MAX)


class SourceIn(BaseModel):
    kind: Literal["github", "folder", "summary"]
    location: Annotated[str, Field(max_length=500)] = ""
    summary: Annotated[str, Field(max_length=TEXT_MAX)] = ""


class FactIn(BaseModel):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    status: Literal["proposed", "approved"] = "approved"


def project_json(project: Project) -> dict:
    data = asdict(project)
    data["private_names"] = list(project.private_names)
    data["built_with_label"] = built_with_label(project.built_with)
    return data


def _services(request: Request) -> Services:
    return request.app.state.services


def _project_or_404(request: Request, project_id: int) -> Project:
    project = _services(request).store.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail=t("stories.project_not_found"))
    return project


def _fresh_json(request: Request, project_id: int) -> dict:
    return project_json(_project_or_404(request, project_id))


@router.get("/api/projects")
async def list_projects(request: Request) -> list[dict]:
    return [project_json(p) for p in _services(request).store.list_projects()]


@router.post("/api/projects")
async def create_project(body: ProjectIn, request: Request) -> dict:
    require_origin(request)
    project = _services(request).store.create_project(
        body.name, body.stack.strip(), body.built_with, body.contribution.strip(), body.use_in_stories,
        normalize_private_names(body.private_names))
    return project_json(project)


@router.put("/api/projects/{project_id}")
async def update_project(project_id: int, body: ProjectIn, request: Request) -> dict:
    require_origin(request)
    project = _services(request).store.update_project(
        project_id, body.name, body.stack.strip(), body.built_with, body.contribution.strip(), body.use_in_stories,
        normalize_private_names(body.private_names))
    if project is None:
        raise HTTPException(status_code=404, detail=t("stories.project_not_found"))
    return project_json(project)


@router.delete("/api/projects/{project_id}", status_code=204)
async def delete_project(project_id: int, request: Request) -> Response:
    require_origin(request)
    _project_or_404(request, project_id)
    _services(request).store.remove_project(project_id)
    return Response(status_code=204)


@router.post("/api/projects/{project_id}/sources")
async def add_source(project_id: int, body: SourceIn, request: Request) -> dict:
    require_origin(request)
    project = _project_or_404(request, project_id)
    if len(project.sources) >= MAX_SOURCES_PER_PROJECT:
        raise HTTPException(status_code=400,
                            detail=t("stories.too_many_sources", max_sources=MAX_SOURCES_PER_PROJECT))
    location, summary = body.location.strip(), ""
    if body.kind == "github":
        try:
            location = normalize_repo(location)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    elif body.kind == "folder":
        path = Path(location)
        if not location or not path.is_absolute() or not path.is_dir():
            raise HTTPException(status_code=400, detail=t("stories.folder_missing", location=location))
    else:
        summary, location = body.summary.strip(), ""
        if not summary:
            raise HTTPException(status_code=400, detail=t("stories.summary_required"))
    _services(request).store.add_source(project_id, body.kind, location, summary)
    return _fresh_json(request, project_id)


@router.delete("/api/projects/{project_id}/sources/{source_id}", status_code=204)
async def delete_source(project_id: int, source_id: int, request: Request) -> Response:
    require_origin(request)
    if not _services(request).store.remove_source(project_id, source_id):
        raise HTTPException(status_code=404, detail=t("stories.source_not_found"))
    return Response(status_code=204)


@router.post("/api/projects/{project_id}/read")
async def read_sources(project_id: int, request: Request) -> dict:
    """Read the sources and ask the AI engine for (proposed) facts; approved ones are left untouched. One failing source does not
    prevent reading the others; if none yields text, the AI engine is not called."""
    require_origin(request)
    services = _services(request)
    project = _project_or_404(request, project_id)
    if not project.sources:
        raise HTTPException(status_code=400, detail=t("stories.no_sources_to_read"))
    with busy_key(services, f"project:{project_id}", t("stories.project_busy")):
        texts = await asyncio.to_thread(gather_sources, project.sources, services.gh)
        for item in texts:
            services.store.set_source_read(item.source_id, item.error)
        errors = [{"source_id": t_item.source_id, "message": t_item.error} for t_item in texts if t_item.error]
        if not any(t_item.text for t_item in texts):
            raise HTTPException(status_code=400,
                                detail=t("stories.no_readable_sources",
                                         errors=" ".join(e["message"] for e in errors)))
        try:
            facts = await propose_facts(services.brain_settings(), services.brain, project, join_sources(texts))
        except ValueError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        if services.store.get_project(project_id) is None:  # deleted while the AI engine was writing
            raise HTTPException(status_code=404, detail=t("stories.project_not_found"))
        services.store.replace_proposed_facts(project_id, facts)
        return {"project": _fresh_json(request, project_id), "errors": errors}


@router.post("/api/projects/{project_id}/facts")
async def add_fact(project_id: int, body: FactIn, request: Request) -> dict:
    require_origin(request)
    project = _project_or_404(request, project_id)
    if len(project.facts) >= MAX_FACTS_PER_PROJECT:
        raise HTTPException(status_code=400, detail=t("stories.too_many_facts", max_facts=MAX_FACTS_PER_PROJECT))
    _services(request).store.add_fact(project_id, body.text, "approved", "manual")
    return _fresh_json(request, project_id)


@router.put("/api/projects/{project_id}/facts/{fact_id}")
async def update_fact(project_id: int, fact_id: int, body: FactIn, request: Request) -> dict:
    require_origin(request)
    if _services(request).store.update_fact(project_id, fact_id, body.text, body.status) is None:
        raise HTTPException(status_code=404, detail=t("stories.fact_not_found"))
    return _fresh_json(request, project_id)


@router.delete("/api/projects/{project_id}/facts/{fact_id}", status_code=204)
async def delete_fact(project_id: int, fact_id: int, request: Request) -> Response:
    require_origin(request)
    if not _services(request).store.remove_fact(project_id, fact_id):
        raise HTTPException(status_code=404, detail=t("stories.fact_not_found"))
    return Response(status_code=204)


# --- Stories ---

CategoryId = Literal[tuple(STORY_CATEGORIES)]  # keys of STORY_CATEGORIES
Telling = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=STORY_TELLING_MAX)]


class StoryIn(BaseModel):
    category: CategoryId
    project_id: int | None = None
    telling: Telling


class StoryEditIn(StoryIn):
    title: Annotated[str, StringConstraints(strip_whitespace=True, max_length=STORY_TITLE_MAX)]
    draft: dict | None = None  # None: draft is left untouched


class AnswersIn(BaseModel):
    answers: list[Annotated[str, Field(max_length=STORY_ANSWER_MAX)]] = Field(
        default_factory=list, max_length=QUESTIONS_MAX)


RejectedText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=STORY_ANSWER_MAX)]


class RedoIn(BaseModel):
    rejected: list[RejectedText] = Field(min_length=1, max_length=REJECTED_MAX)  # items marked "I did not do this"


def story_json(story: Story, projects: dict[int, Project]) -> dict:
    data = asdict(story)
    project = projects.get(story.project_id) if story.project_id is not None else None
    data.update(category_label=story_category_label(story.category),
                project_name=project.name if project else None, ready=story.ready, help=help_tier(story.level),
                clarifications=[{"question": c.question, "answer": c.answer} for c in story.clarifications])
    return data


def _story_out(services: Services, story: Story) -> dict:
    project = _linked_project(services, story.project_id)
    return story_json(story, {project.id: project} if project else {})


def _story_or_404(services: Services, story_id: int) -> Story:
    story = services.store.get_story(story_id)
    if story is None:
        raise HTTPException(status_code=404, detail=t("stories.story_not_found"))
    return story


def _saved(story: Story | None) -> Story:
    """What the store returns on save: None if the story is gone (deleted while the AI engine was writing), in which
    case nothing was saved."""
    if story is None:
        raise HTTPException(status_code=404, detail=t("stories.story_not_found"))
    return story


def _linked_project(services: Services, project_id: int | None) -> Project | None:
    """The story's project, even if no longer used in stories: its private names still apply."""
    return services.store.get_project(project_id) if project_id is not None else None


def _check_story_project(services: Services, project_id: int | None) -> None:
    """A story can only be linked to a project that exists and is used in stories."""
    project = _linked_project(services, project_id)
    if project_id is not None and (project is None or not project.use_in_stories):
        raise HTTPException(status_code=400, detail=t("stories.story_project_invalid"))


def _claude_working(services: Services, story_id: int):
    """At most one AI engine request at a time per story; the second returns 409."""
    return busy_key(services, f"story:{story_id}", t("stories.story_busy"))


async def _draft_or_502(services: Services, story: Story, rejected: Sequence[str] = ()) -> StoryDraft:
    try:
        return await write_story_draft(services.brain_settings(), services.brain, story,
                                       _linked_project(services, story.project_id), rejected)
    except ValueError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/api/stories")
async def list_stories(request: Request) -> dict:
    services = _services(request)
    stories = services.store.list_stories()
    projects = {p.id: p for p in services.store.list_projects()}
    covered = {s.category for s in stories if s.status == "approved"}
    return {"stories": [story_json(s, projects) for s in stories],
            "categories": [{"id": c.id, "label": story_category_label(c.id), "covered": c.id in covered}
                           for c in STORY_CATEGORIES.values()]}


@router.post("/api/stories")
async def create_story(body: StoryIn, request: Request) -> dict:
    require_origin(request)
    services = _services(request)
    _check_story_project(services, body.project_id)
    return _story_out(services, services.store.create_story(body.category, body.project_id, body.telling))


@router.post("/api/stories/{story_id}/questions")
async def ask_questions(story_id: int, request: Request) -> dict:
    """Claude asks what is missing from the account; questions are saved unanswered."""
    require_origin(request)
    services = _services(request)
    story = _story_or_404(services, story_id)
    with _claude_working(services, story_id):
        try:
            questions = await ask_story_questions(services.brain_settings(), services.brain, story,
                                                  _linked_project(services, story.project_id))
        except ValueError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        saved = _saved(services.store.set_story_clarifications(story_id, [Clarification(q) for q in questions]))
    return _story_out(services, saved)


@router.post("/api/stories/{story_id}/draft")
async def draft_story(story_id: int, body: AnswersIn, request: Request) -> dict:
    """Save the answers (by position) and ask Claude for the draft, which enters "review" status. If Claude fails, the
    answers are already saved."""
    require_origin(request)
    services = _services(request)
    story = _story_or_404(services, story_id)
    with _claude_working(services, story_id):
        answers = [answer.strip() for answer in body.answers]
        clarifications = [Clarification(c.question, answers[i] if i < len(answers) else "")
                          for i, c in enumerate(story.clarifications)]
        story = _saved(services.store.set_story_clarifications(story_id, clarifications))
        draft = await _draft_or_502(services, story)
        saved = _saved(services.store.set_story_draft(story_id, draft.model_dump(), "review"))
    return _story_out(services, saved)


@router.put("/api/stories/{story_id}")
async def edit_story(story_id: int, body: StoryEditIn, request: Request) -> dict:
    """Manual edit: does not require re-approval (status is preserved) and level does not change."""
    require_origin(request)
    services = _services(request)
    story = _story_or_404(services, story_id)
    if body.project_id != story.project_id:  # the existing one remains valid even if no longer used in stories
        _check_story_project(services, body.project_id)
    draft = None
    if body.draft is not None:
        project = _linked_project(services, body.project_id)
        try:
            draft = validate_draft(body.draft, project.private_names if project else ())
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    edited = services.store.edit_story(story_id, body.title, body.category, body.project_id, body.telling)
    if draft is not None:
        edited = services.store.set_story_draft(story_id, draft.model_dump(), story.status)
    return _story_out(services, _saved(edited))


@router.post("/api/stories/{story_id}/redo")
async def redo_story(story_id: int, body: RedoIn, request: Request) -> dict:
    """"I did not do this": Claude redoes the draft without those items and sets status back to "review", even if it was
    already approved (an unreviewed rewrite could slip in facts). The level is preserved."""
    require_origin(request)
    services = _services(request)
    story = _story_or_404(services, story_id)
    if story.draft is None:
        raise HTTPException(status_code=400, detail=t("stories.no_draft"))
    with _claude_working(services, story_id):
        draft = await _draft_or_502(services, story, body.rejected)
        saved = _saved(services.store.set_story_draft(story_id, draft.model_dump(), "review"))
    return _story_out(services, saved)


@router.post("/api/stories/{story_id}/approve")
async def approve_story(story_id: int, request: Request) -> dict:
    require_origin(request)
    services = _services(request)
    if _story_or_404(services, story_id).draft is None:
        raise HTTPException(status_code=400, detail=t("stories.no_draft"))
    return _story_out(services, _saved(services.store.approve_story(story_id)))


@router.delete("/api/stories/{story_id}", status_code=204)
async def delete_story(story_id: int, request: Request) -> Response:
    require_origin(request)
    services = _services(request)
    _story_or_404(services, story_id)
    services.store.remove_story(story_id)
    return Response(status_code=204)
