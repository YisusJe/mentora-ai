"""What a class session extracts from class content: what the instructor says, each section's tag, what goes into
the prompt, and the browser `class` event. Pure logic, no I/O."""
from __future__ import annotations

import re
from collections.abc import Sequence

from app.classes.content import Activity, ClassContent
from app.coach.technologies import Technology
from app.store.courses import CourseClass

CLASS_PROMPT_MAX = 60_000
ASK_MAX = 2000
OMITTED = "(body omitted: the class is too long)"

_FENCE = re.compile(r"```.*?(?:```|\Z)", re.DOTALL)
_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s*", re.MULTILINE)
_EMPHASIS = re.compile(r"\*+|(?<![A-Za-z0-9])_+|_+(?![A-Za-z0-9])")


def speech_parts(content: ClassContent, section: int) -> tuple[str, ...]:
    """What the instructor says in a section (the intro and its narration) or, in the activity, its brief."""
    count = len(content.sections)
    if section == count:
        return (content.activity.spoken_brief,)
    if not 0 <= section < count:
        raise ValueError(f"Section {section} does not exist.")
    s = content.sections[section]
    return (s.spoken_intro, *s.narration)


def section_tag(titles: Sequence[str], section: int) -> str:
    """Tag sent to the instructor: `[SECTION k/N: title]` or `[ACTIVITY]`. A title can never close the tag."""
    if section == len(titles):
        return "[ACTIVITY]"
    if not 0 <= section < len(titles):
        raise ValueError(f"Section {section} does not exist.")
    title = " ".join(titles[section].replace("]", ")").replace("[", "(").split())
    return f"[SECTION {section + 1}/{len(titles)}: {title}]"


def prompt_sections(content: ClassContent, limit: int = CLASS_PROMPT_MAX) -> str:
    """Numbered sections with their full body as long as total size stays within `limit`; from the first one that
    does not fit, only the title and `OMITTED`."""
    blocks: list[str] = []
    used = 0
    full = True
    for n, s in enumerate(content.sections, 1):
        urls = "\n".join(f"   source: {x.url}" for x in s.sources)
        if full and used + len(s.body) <= limit:
            used += len(s.body)
            body = s.body
        else:
            full = False
            body = OMITTED
        blocks.append(f"{n}. {s.title}\n{body}" + (f"\n{urls}" if urls else ""))
    return "\n\n".join(blocks)


def prompt_activity(activity: Activity) -> str:
    requirements = "\n".join(f"- {r}" for r in activity.requirements)
    return f"{activity.title}\n{activity.brief}\nRequirements:\n{requirements}"


def speakable(text: str) -> str:
    """Explanation text stripped of code and markdown syntax, ready for the instructor to say aloud."""
    text = _FENCE.sub(" ", text)
    text = text.replace("`", "")
    text = _LINK.sub(r"\1", text)
    text = _HEADING.sub("", text)
    text = _EMPHASIS.sub("", text)
    return " ".join(text.split())


def app_url(technology: Technology) -> str | None:
    return f"http://localhost:{technology.ports[0]}" if technology.ports else None


def class_event(cls: CourseClass, technology: Technology, content: ClassContent, *,
                eval_stage: str | None = None) -> dict:
    """Browser `class` event payload: what the panel displays (without intro or narration)."""
    count = len(content.sections)
    return {
        "type": "class", "class_id": cls.id, "title": cls.title,
        "technology": technology.id, "technology_name": technology.name,
        "section": max(0, min(cls.section, count)),
        "sections": [{"title": s.title, "body": s.body,
                      "sources": [{"title": x.title, "url": x.url} for x in s.sources],
                      "try_it": s.try_it, "parts": 1 + len(s.narration)} for s in content.sections],
        "activity": {"title": content.activity.title, "brief": content.activity.brief,
                     "requirements": list(content.activity.requirements)},
        "app_url": app_url(technology), "has_app": bool(technology.dev_command),
        "status": cls.status, "score": cls.score, "eval_status": cls.eval_status,
        "eval_step": cls.eval_step, "eval_stage": eval_stage, "eval_error": cls.eval_error,
    }
