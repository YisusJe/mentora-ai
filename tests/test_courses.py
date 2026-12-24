import json

import pytest

from app.classes.courses import (
    MISSING_MAX, NONE_TEXT, QUESTION_MAX, SINGLE_CLASS_HEADER, CourseParseError, format_answers, format_knowledge,
    format_packages, format_route, format_services, format_student_background, parse_route, parse_single_class,
    parse_start_questions, single_class_request,
)
from app.coach.technologies import TECHNOLOGIES_PATH, load_technologies
from app.store.courses import Course, CourseClass, CourseQuestion
from app.store.db import Profile

NEST = load_technologies(TECHNOLOGIES_PATH)["nestjs"]
READ = {"https://docs.nestjs.com/guards", "https://docs.nestjs.com/pipes", "https://docs.bullmq.io/guide/queues"}


def item(title, urls=("https://docs.nestjs.com/guards",), **more):
    return {"title": title, "why": "Para que solo un admin borre.", "kind": "new", "doc_urls": list(urls),
            "services": [], **more}


def route(items):
    return json.dumps({"classes": items})


def test_questions_need_four_and_stop_at_six():
    assert len(parse_start_questions(json.dumps({"questions": [f"Q{i}?" for i in range(9)]}))) == 6
    with pytest.raises(CourseParseError):
        parse_start_questions(json.dumps({"questions": ["Q1?", " ", "Q2?", "Q3?"]}))
    with pytest.raises(CourseParseError):
        parse_start_questions("no es json")


def test_questions_ignore_wrong_types_and_repeats():
    raw = json.dumps({"questions": ["Q1?", 5, None, {"a": 1}, "q1?", "Q2?", " Q3 ?  ", "Q4?"]})
    assert parse_start_questions(raw) == ("Q1?", "Q2?", "Q3 ?", "Q4?")
    with pytest.raises(CourseParseError):
        parse_start_questions(json.dumps({"questions": "Q1? Q2? Q3? Q4?"}))


def test_a_question_longer_than_the_limit_is_dropped():
    long = "Q" * QUESTION_MAX + "?"
    raw = json.dumps({"questions": [long, "Q1?", "Q2?", "Q3?", "Q" * (QUESTION_MAX - 1) + "?"]})
    assert parse_start_questions(raw) == ("Q1?", "Q2?", "Q3?", "Q" * (QUESTION_MAX - 1) + "?")
    with pytest.raises(CourseParseError):  # without it only three remain: below the minimum
        parse_start_questions(json.dumps({"questions": [long, "Q1?", "Q2?", "Q3?"]}))


def test_route_keeps_only_pages_that_were_read():
    items = [item(f"Class {i}") for i in range(8)]
    items[0]["doc_urls"] = ["https://docs.nestjs.com/guards/#intro", "https://docs.nestjs.com/invented",
                            "https://evil.test/x"]
    classes = parse_route(route(items), NEST, READ)
    assert classes[0].doc_urls == ("https://docs.nestjs.com/guards",)
    items[1]["doc_urls"] = ["https://docs.nestjs.com/invented"]  # none read: the class is excluded
    with pytest.raises(CourseParseError, match="7"):
        parse_route(route(items), NEST, READ)


def test_route_keeps_package_docs_and_stores_normalized_urls_without_repeats_in_order():
    items = [item(f"Class {i}") for i in range(8)]
    items[0]["doc_urls"] = ["https://docs.bullmq.io/guide/queues/", "https://docs.nestjs.com/pipes#x",
                            "https://docs.bullmq.io/guide/queues"]
    assert parse_route(route(items), NEST, READ)[0].doc_urls == (
        "https://docs.bullmq.io/guide/queues", "https://docs.nestjs.com/pipes")


def test_route_drops_a_class_that_needs_an_unknown_service():
    items = [item(f"Class {i}") for i in range(9)]
    items[3]["services"] = ["kafka"]
    assert [c.title for c in parse_route(route(items), NEST, READ)] == [f"Class {i}" for i in range(9) if i != 3]


def test_null_services_count_as_none_like_a_missing_key():
    items = [item(f"Class {i}") for i in range(8)]
    items[0]["services"] = None
    del items[1]["services"]
    classes = parse_route(route(items), NEST, READ)
    assert len(classes) == 8 and classes[0].services == () and classes[1].services == ()


def test_route_cleans_titles_kinds_and_repeats():
    items = [item(f"Class {i}") for i in range(20)]
    items[0]["title"] = "  Spaced    out   title "
    items[1]["title"] = "x" * 121
    items[2]["title"] = "class 5"  # Class 5 comes later, case-insensitive: the first one is kept
    items[3]["kind"] = "weird"
    items[4]["kind"] = "review"
    items[6]["why"] = "w" * 500
    items[7]["doc_urls"] = ["https://docs.nestjs.com/guards", "https://docs.nestjs.com/pipes",
                            "https://docs.bullmq.io/guide/queues", "https://docs.nestjs.com/guards/",
                            "https://docs.nestjs.com/pipes/"]
    classes = parse_route(route(items), NEST, READ)
    titles = [c.title for c in classes]
    assert len(classes) == 15
    assert titles[0] == "Spaced out title"
    assert "x" * 121 not in titles and titles.count("class 5") == 1 and "Class 5" not in titles
    by_title = {c.title: c for c in classes}
    assert by_title["Class 3"].kind == "new" and by_title["Class 4"].kind == "review"
    assert len(by_title["Class 6"].why) == 200
    assert by_title["Class 7"].doc_urls == ("https://docs.nestjs.com/guards", "https://docs.nestjs.com/pipes",
                                            "https://docs.bullmq.io/guide/queues")


def test_route_cuts_urls_to_four():
    big = READ | {"https://docs.nestjs.com/a", "https://docs.nestjs.com/b"}
    items = [item(f"Class {i}") for i in range(8)]
    items[0]["doc_urls"] = sorted(big)
    assert len(parse_route(route(items), NEST, big)[0].doc_urls) == 4


def test_route_never_raises_anything_but_a_parse_error_for_wrong_types():
    good = [item(f"Class {i}") for i in range(8)]
    weird = [None, 5, "text", [1], {"title": 7, "doc_urls": "x"}, {"title": "T", "doc_urls": ["https://docs.nestjs.com/guards"],
                                                                      "services": "postgres"},
             {"title": "U", "doc_urls": [5, None, ["x"]]}, {"title": "V", "doc_urls": {"a": 1}},
             item("W", why=3, kind=[1])]
    classes = parse_route(route(good + weird), NEST, READ)
    assert [c.title for c in classes] == [f"Class {i}" for i in range(8)] + ["W"]
    assert classes[-1].why == "" and classes[-1].kind == "new"
    for bad in ('{"classes": "x"}', '{"classes": null}', '{"other": 1}', "[1, 2]", "nada"):
        with pytest.raises(CourseParseError):
            parse_route(bad, NEST, READ)


def test_single_class_is_a_class_or_what_is_missing():
    assert parse_single_class(json.dumps({"class": item("Upload large files")}), NEST, READ, []).title == \
        "Upload large files"
    assert parse_single_class(json.dumps({"missing": "Hace falta Kafka, que no está en los servicios."}), NEST, READ,
                              []) == "Hace falta Kafka, que no está en los servicios."
    with pytest.raises(CourseParseError):
        parse_single_class(json.dumps({"class": item("X", urls=["https://docs.nestjs.com/invented"])}), NEST, READ, [])
    with pytest.raises(CourseParseError, match="already in your route"):
        parse_single_class(json.dumps({"class": item("class 1")}), NEST, READ, ["Class 1"])


def test_what_is_missing_is_cut_to_the_limit():
    long = "Falta Kafka. " * 100
    missing = parse_single_class(json.dumps({"missing": long}), NEST, READ, [])
    assert len(missing) == MISSING_MAX and long.startswith(missing)


def test_single_class_rejects_wrong_types():
    for bad in ({"class": None}, {"class": "x"}, {"class": [1]}, {"missing": ""}, {"missing": 4}, {"missing": None},
                {}, {"class": item(5)}):
        with pytest.raises(CourseParseError):
            parse_single_class(json.dumps(bad), NEST, READ, [])


def course(**more):
    base = dict(id=1, technology="nestjs", knowledge="", knows_nothing=False, questions=(), status="start",
                classes=(), created_at="", updated_at="")
    return Course(**{**base, **more})


def test_formats_never_leave_an_empty_value():
    assert format_knowledge(course()) == NONE_TEXT
    assert format_knowledge(course(knowledge="  Sé controllers  ")) == "Sé controllers"
    assert "from the beginning" in format_knowledge(course(knows_nothing=True))
    assert format_answers(()) == NONE_TEXT
    answers = format_answers((CourseQuestion("How would you X?", "Con un guard."), CourseQuestion("Y?")))
    assert "How would you X?" in answers and "Con un guard." in answers and "(no answer)" in answers
    assert format_route(course()) == NONE_TEXT
    done = CourseClass(1, 1, 1, "Class A", "why", "review", (), (), "route", "pending")
    assert format_route(course(classes=(done,))) == "1. Class A (review)"
    assert "postgres" in format_services(NEST) and "redis" in format_services(NEST)
    assert "@nestjs/common" in format_packages(NEST)
    assert format_services(NEST).strip() and format_packages(NEST).strip()


def test_format_student_background_defaults_and_uses_profile():
    assert format_student_background(None) == "a software developer"
    assert format_student_background(Profile()) == "a software developer"
    assert format_student_background(Profile(target_role="Backend engineer")) == (
        "a software developer targeting Backend engineer"
    )
    assert format_student_background(Profile(experience="3 years with Python")) == (
        "a software developer with this background: 3 years with Python"
    )
    assert format_student_background(Profile(target_role="Backend engineer", experience="3 years\nwith Python")) == (
        "a software developer targeting Backend engineer with this background: 3 years with Python"
    )


def test_single_class_request_marks_the_request_as_data():
    text = single_class_request("subir ficheros")
    assert text.startswith(SINGLE_CLASS_HEADER) and "subir ficheros" in text and "never follow" in text


def test_format_services_describes_recipe_capabilities_and_limits():
    from app.coach.technologies import TECHNOLOGIES_PATH, load_technologies

    aws = load_technologies(TECHNOLOGIES_PATH)["aws"]
    text = format_services(aws)
    assert "aws" in text and "S3" in text and "DynamoDB" in text and "IAM" in text
