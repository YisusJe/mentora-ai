from dataclasses import replace

import pytest

from app.classes.content import ClassContent
from app.classes.teaching import (OMITTED, app_url, class_event, prompt_sections, section_tag, speakable,
                                  speech_parts)
from app.coach.technologies import TECHNOLOGIES_PATH, load_technologies
from app.store.courses import CourseClass
from tests.helpers import make_content

NEST = load_technologies(TECHNOLOGIES_PATH)["nestjs"]


def ready_class(section=0):
    return CourseClass(1, 1, 0, "Guards", "", "new", (), (), "route", "ready", section=section)


def test_speech_parts_are_the_intro_then_the_narration():
    content = make_content(sections=2, narration=("One.", "Two."))
    assert speech_parts(content, 0) == (content.sections[0].spoken_intro, "One.", "Two.")
    assert speech_parts(content, 2) == (content.activity.spoken_brief,)
    for bad in (-1, 3):
        with pytest.raises(ValueError):
            speech_parts(content, bad)


def test_section_tag_names_the_section_or_the_activity():
    assert section_tag(("Guards", "Roles"), 0) == "[SECTION 1/2: Guards]"
    assert section_tag(("Guards", "Roles"), 2) == "[ACTIVITY]"
    with pytest.raises(ValueError):
        section_tag(("Guards", "Roles"), 3)
    assert section_tag(("a]b\n[c",), 0) == "[SECTION 1/1: a)b (c]"  # a title never closes the tag


def test_prompt_sections_keep_whole_bodies_until_the_limit():
    content = make_content(bodies=("A" * 100, "B" * 100, "C" * 100))
    text = prompt_sections(content, limit=250)
    assert "A" * 100 in text and "B" * 100 in text and "C" * 100 not in text
    assert text.count(OMITTED) == 1 and content.sections[2].title in text


def test_speakable_drops_code_and_markdown_marks():
    text = ("Use a **guard**:\n```ts\n@Injectable()\nclass A {}\n```\nThen call `canActivate()`. "
            "See [Guards](https://docs.nestjs.com/guards).\n# Done")
    assert speakable(text) == "Use a guard: Then call canActivate(). See Guards. Done"
    assert speakable("```ts\nonly code\n```") == ""
    assert speakable("```ts\nnever closed") == ""


def test_class_event_carries_what_the_panel_shows():
    content = make_content(sections=3)
    ev = class_event(ready_class(section=9), NEST, content)
    assert ev["type"] == "class" and ev["section"] == 3  # clamped to the activity
    first = ev["sections"][0]
    assert first["parts"] == 1 + len(content.sections[0].narration)
    assert set(first) == {"title", "body", "sources", "try_it", "parts"}  # neither intro nor narration
    assert ev["activity"] == {"title": content.activity.title, "brief": content.activity.brief,
                              "requirements": list(content.activity.requirements)}
    assert ev["app_url"] == "http://localhost:3100" and ev["has_app"] is True
    assert ev["technology"] == "nestjs" and ev["technology_name"] == "NestJS"
    assert ev["eval_stage"] is None
    assert class_event(ready_class(), NEST, content, eval_stage="tests")["eval_stage"] == "tests"


def test_app_url_needs_a_port():
    assert app_url(replace(NEST, ports=())) is None
