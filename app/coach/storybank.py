"""Story bank: requests sent to Claude about projects and stories."""
from __future__ import annotations

import json
from collections.abc import Sequence

from app.brain.base import Brain
from app.coach.oneshot import ask_json
from app.coach.prompts import render
from app.coach.stories import (
    BUILT_WITH, DRAFT_TIMEOUT_S, FACTS_PER_READ, FACTS_TIMEOUT_S, FIX_FACTS_MESSAGE, FIX_STORY_DRAFT_MESSAGE,
    FIX_STORY_QUESTIONS_MESSAGE, NONE_TEXT, QUESTIONS_TIMEOUT_S, STORY_CATEGORIES, STORY_DRAFT_REQUEST,
    STORY_QUESTIONS_REQUEST, StoryDraft, StoryParseError, facts_request, format_clarifications,
    format_project_for_story, parse_facts, parse_story_draft, parse_story_questions,
)
from app.config import Settings
from app.i18n import language_name, t
from app.store.db import Project, Story

NOTHING_REJECTED = "(none)"


async def propose_facts(settings: Settings, brain: Brain, project: Project, sources_text: str) -> tuple[str, ...]:
    """Asks the AI engine (Coach model, separate session) for facts from the sources. Raises localized ValueError."""
    approved = [f.text for f in project.facts if f.status == "approved"]
    prompt = render(
        "project_facts", language=language_name(), project_name=project.name,
        stack=project.stack.strip() or NONE_TEXT,
        built_with=BUILT_WITH[project.built_with].prompt if project.built_with in BUILT_WITH else project.built_with,
        contribution=project.contribution.strip() or NONE_TEXT,
        private_names=", ".join(project.private_names) or NONE_TEXT,
        approved_facts="\n".join(f"- {t}" for t in approved) or NONE_TEXT, count=str(FACTS_PER_READ))
    return await ask_json(
        brain, prompt, settings.coach_model, settings.coach_effort, facts_request(sources_text), FIX_FACTS_MESSAGE,
        lambda raw: parse_facts(raw, known=approved, private_names=project.private_names), StoryParseError,
        FACTS_TIMEOUT_S, t("stories.propose_facts_failed"))


def _category_text(category_id: str) -> str:
    category = STORY_CATEGORIES.get(category_id)
    return category.english if category else category_id


async def ask_story_questions(settings: Settings, brain: Brain, story: Story,
                              project: Project | None) -> tuple[str, ...]:
    """Asks the AI engine (Coach model, separate session) for questions about what is missing from the telling.
    Raises localized ValueError."""
    prompt = render("story_questions", language=language_name(), category=_category_text(story.category),
                    project=format_project_for_story(project), telling=story.telling)
    return await ask_json(
        brain, prompt, settings.coach_model, settings.coach_effort, STORY_QUESTIONS_REQUEST,
        FIX_STORY_QUESTIONS_MESSAGE, parse_story_questions, StoryParseError, QUESTIONS_TIMEOUT_S,
        t("stories.ask_questions_failed"))


async def write_story_draft(settings: Settings, brain: Brain, story: Story, project: Project | None,
                            rejected: Sequence[str] = ()) -> StoryDraft:
    """Asks the AI engine (Coach model, separate session) for the draft from the telling, answers, and approved facts;
    with `rejected` (what the student did not actually do), revises the current draft. A draft using a private name
    is rejected and requested again. Raises localized ValueError."""
    current = json.dumps(story.draft, ensure_ascii=False, indent=1) if story.draft else NONE_TEXT
    prompt = render(
        "story_draft", level=settings.level, language=language_name(), category=_category_text(story.category),
        project=format_project_for_story(project), telling=story.telling,
        clarifications=format_clarifications(story.clarifications), current_draft=current,
        rejected="\n".join(f"- {' '.join(text.split())}" for text in rejected) or NOTHING_REJECTED)
    private_names = project.private_names if project else ()
    return await ask_json(
        brain, prompt, settings.coach_model, settings.coach_effort, STORY_DRAFT_REQUEST, FIX_STORY_DRAFT_MESSAGE,
        lambda raw: parse_story_draft(raw, private_names), StoryParseError, DRAFT_TIMEOUT_S,
        t("stories.write_draft_failed"))
