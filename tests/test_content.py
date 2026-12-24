import json
from dataclasses import replace

import pytest

from app.classes.briefs import fix_message, format_preparer_services, preparer_prompt, preparer_request
from app.classes.content import REQUIREMENT_MAX, ClassContent, Outcome, parse_outcome, read_content
from app.classes.testrun import REPORT_FILE, TestReport, parse_report, report_command
from app.coach.technologies import TECHNOLOGIES_PATH, load_technologies
from app.store.courses import Course, CourseClass, PendingPackage

NEST = load_technologies(TECHNOLOGIES_PATH)["nestjs"]
DOMAINS = list(NEST.doc_domains)
READ = {"https://docs.nestjs.com/guards", "https://docs.nestjs.com/pipes", "https://docs.bullmq.io/guide/queues"}


def section(n=0):
    return {"title": f"Section {n}", "spoken_intro": "We protect routes. It is simple.",
            "body": "Use a guard.\n\n```ts\nclass A {}\n```", "narration": ["We protect routes with a guard."],
            "sources": [{"title": "Guards", "url": "https://docs.nestjs.com/guards"}], "try_it": None}


def valid_content(**changes) -> dict:
    data = {"sections": [section(i) for i in range(3)],
            "activity": {"title": "Roles", "brief": "Protect the route.", "requirements": ["Return 403."],
                         "spoken_brief": "Protect the route by role."},
            "services": []}
    data.update(changes)
    return data


def write(tmp_path, data):
    folder = tmp_path / ".coach"
    folder.mkdir(exist_ok=True)
    (folder / "class.json").write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")


def read(tmp_path, kind="new", services=("redis",)):
    return read_content(tmp_path, kind=kind, services=services, domains=DOMAINS, read=READ)


def test_a_valid_class_reads_back(tmp_path):
    write(tmp_path, valid_content())
    content, problems = read(tmp_path)
    assert problems == [] and isinstance(content, ClassContent)
    assert len(content.sections) == 3 and content.sections[0].try_it is None
    assert ClassContent.from_json(content.to_json()) == content


def mutate(change):
    d = valid_content()
    s0 = d["sections"][0]
    if change == "two sections in a new class":
        d["sections"] = d["sections"][:2]
    elif change == "four sections in a review":
        d["sections"].append(section(3))
    elif change == "backtick in spoken_intro":
        s0["spoken_intro"] = "Use `guard` here."
    elif change == "empty narration":
        s0["narration"] = []
    elif change == "'{' in narration":
        s0["narration"] = ["Say {this}."]
    elif change == "unread source":
        s0["sources"] = [{"title": "x", "url": "https://docs.nestjs.com/other"}]
    elif change == "github.com source":
        s0["sources"] = [{"title": "x", "url": "https://github.com/nestjs/nest"}]
    elif change == "no spoken_brief":
        del d["activity"]["spoken_brief"]
    elif change == "empty requirements":
        d["activity"]["requirements"] = []
    elif change == "services ['kafka']":
        d["services"] = ["kafka"]
    elif change == "try_it 3":
        s0["try_it"] = 3
    return d


@pytest.mark.parametrize("change, problem", [
    ("two sections in a new class", "sections"), ("four sections in a review", "sections"),
    ("backtick in spoken_intro", "spoken_intro"), ("empty narration", "narration"), ("'{' in narration", "narration"),
    ("unread source", "read"), ("github.com source", "allowed"), ("no spoken_brief", "spoken_brief"),
    ("empty requirements", "requirements"), ("services ['kafka']", "services"), ("try_it 3", "try_it"),
])
def test_content_problems(tmp_path, change, problem):
    write(tmp_path, mutate(change))
    kind = "review" if change.startswith("four") else "new"
    content, problems = read(tmp_path, kind=kind)
    assert content is None and any(problem in p for p in problems), problems


def test_a_review_accepts_two_or_three_sections(tmp_path):
    data = valid_content()
    data["sections"] = data["sections"][:2]
    write(tmp_path, data)
    assert read(tmp_path, kind="review")[1] == []


def test_a_missing_or_broken_class_json_is_a_problem(tmp_path):
    content, problems = read(tmp_path)
    assert content is None and problems
    write(tmp_path, "{not json")
    content, problems = read(tmp_path)
    assert content is None and problems
    write(tmp_path, "[1]")
    assert read(tmp_path)[0] is None


def test_hostile_shapes_never_raise(tmp_path):
    for bad in ({"sections": "x", "activity": 3, "services": {}}, {"sections": [1, None, "a"], "activity": []},
                {"sections": [{"narration": "x", "sources": 5}]}, {}):
        write(tmp_path, bad)
        content, problems = read(tmp_path)
        assert content is None and problems


def test_echoed_values_are_truncated(tmp_path):
    data = valid_content(services=["k" * 10_000])
    write(tmp_path, data)
    problems = read(tmp_path)[1]
    assert problems and all(len(p) < 400 for p in problems)


def test_length_limits(tmp_path):
    d = valid_content()
    d["sections"][0]["spoken_intro"] = "a" * 601
    write(tmp_path, d)
    assert any("spoken_intro" in p for p in read(tmp_path)[1])


def test_requirement_length_limit(tmp_path):
    assert REQUIREMENT_MAX == 500
    d = valid_content()
    d["activity"]["requirements"] = ["a" * 310, "b" * 500]
    write(tmp_path, d)
    assert read(tmp_path)[1] == []

    d["activity"]["requirements"] = ["a" * 501]
    write(tmp_path, d)
    problems = read(tmp_path)[1]
    assert any("activity.requirements[0] is too long" in p for p in problems)


APPROVED, DENIED = {"rxjs"}, {"left-pad"}


@pytest.mark.parametrize("reply, kind", [
    ("Work done.\nDONE", "done"), ("BLOCKED: the docs were unreachable", "blocked"),
    ('NEEDS_PACKAGE: {"name": "multer", "why": "file uploads", "docs": null}', "needs_package"),
    ("Done!", "invalid"), ('NEEDS_PACKAGE: {"name": "multer@2", "why": "x", "docs": null}', "invalid"),
    ('NEEDS_PACKAGE: {"name": "rxjs", "why": "x", "docs": null}', "invalid"),
    ('NEEDS_PACKAGE: {"name": "left-pad", "why": "x", "docs": null}', "invalid"),
    ('NEEDS_PACKAGE: {"name": "multer", "why": "x", "docs": "github.com"}', "invalid"),
    ('NEEDS_PACKAGE: {"name": "multer", "why": "", "docs": null}', "invalid"),
    ("BLOCKED:", "invalid"), ("BLOCKED:   ", "invalid"), ("NEEDS_PACKAGE: nope", "invalid"), ("", "invalid"), ("DONE\n\n  \n", "done"),
])
def test_outcomes(reply, kind):
    assert parse_outcome(reply, approved=APPROVED, denied=DENIED).kind == kind


def test_outcome_details():
    out = parse_outcome("BLOCKED: " + "x" * 500, approved=(), denied=())
    assert len(out.reason) == 300
    out = parse_outcome('NEEDS_PACKAGE: {"name": "multer", "why": "uploads", "docs": "docs.multer.dev"}',
                        approved=(), denied=())
    assert out == Outcome("needs_package", package=PendingPackage("multer", "uploads", "docs.multer.dev"))
    assert parse_outcome("Done!", approved=(), denied=()).reason


def test_the_npm_link_is_built_by_the_app():
    out = parse_outcome('NEEDS_PACKAGE: {"name": "@nestjs/x", "why": "w", "docs": null, "url": "https://evil.test"}',
                        approved=(), denied=())
    assert out.package.url == "https://www.npmjs.com/package/@nestjs/x"


def vitest_report(total, passed, failed, failed_suites, files) -> str:
    """A report shaped like Vitest 4's: `files` are `(status, message, [status of each test])`."""
    return json.dumps({"numTotalTests": total, "numPassedTests": passed, "numFailedTests": failed,
                       "numFailedTestSuites": failed_suites,
                       "testResults": [{"status": status, "message": message, "name": f"/workspace/test/{n}.test.ts",
                                        "assertionResults": [{"status": s} for s in tests]}
                                       for n, (status, message, tests) in enumerate(files)]})


def test_vitest_reports():
    assert report_command("vitest") == f"npx vitest run --reporter=json --outputFile={REPORT_FILE}"
    # Measured with Vitest 4 in the class container: `numFailedTestSuites` also counts files and `describe`
    # blocks with failing tests, so it does not indicate which files failed to load.
    failing = vitest_report(2, 0, 2, 2, [("failed", "", ["failed", "failed"])])
    assert parse_report("vitest", failing) == TestReport(2, 0, 2, 0)
    broken = vitest_report(0, 0, 0, 1, [("failed", "Cannot find module '../src/missing'", [])])
    assert parse_report("vitest", broken) == TestReport(0, 0, 0, 1)
    hook = vitest_report(1, 0, 0, 1, [("failed", "setup broke", ["skipped"])])
    assert parse_report("vitest", hook) == TestReport(1, 0, 0, 1)
    # A failing `beforeAll` in a `describe` (e.g. a NestJS module that fails to compile): empty `message`, skipped tests.
    describe_hook = vitest_report(2, 0, 0, 2, [("failed", "", ["skipped", "skipped"])])
    assert parse_report("vitest", describe_hook) == TestReport(2, 0, 0, 1)
    mixed = vitest_report(5, 2, 3, 3, [("failed", "", ["passed", "failed", "failed", "failed"]),
                                       ("failed", "x is not a function", []), ("passed", "", ["passed"])])
    assert parse_report("vitest", mixed) == TestReport(5, 2, 3, 1)
    passing = vitest_report(1, 1, 0, 0, [("passed", "", ["passed"])])
    assert parse_report("vitest", passing) == TestReport(1, 1, 0, 0)
    no_results = json.dumps({"numTotalTests": 1, "numPassedTests": 1, "numFailedTests": 0})
    bad_file = json.dumps({"numTotalTests": 1, "numPassedTests": 1, "numFailedTests": 0,
                           "testResults": [{"status": "passed", "message": ""}]})
    bad_test = json.dumps({"numTotalTests": 1, "numPassedTests": 1, "numFailedTests": 0,
                           "testResults": [{"status": "passed", "message": "", "assertionResults": ["passed"]}]})
    for bad in ("{}", "no", '{"numTotalTests": 1}', '{"numTotalTests": "1", "numPassedTests": 0, '
                '"numFailedTests": 0, "testResults": []}', no_results, bad_file, bad_test):
        with pytest.raises(ValueError):
            parse_report("vitest", bad)
    with pytest.raises(ValueError):
        parse_report("jest", failing)


def course(**more):
    done = CourseClass(2, 1, 1, "Validate input with pipes", "w", "new", (), (), "route", "passed")
    todo = CourseClass(3, 1, 2, "Pending class", "w", "new", (), (), "route", "pending")
    base = dict(id=1, technology="nestjs", knowledge="Sé controllers y TypeORM.", knows_nothing=False, questions=(),
                status="route", classes=(done, todo), created_at="", updated_at="")
    return Course(**{**base, **more})


def test_the_preparer_prompt_renders():
    text = preparer_prompt(NEST, course(), {"@nestjs/common": None, "ioredis": "docs.example.com"}, NEST.services,
                           NEST.doc_domains)
    for needle in ("Sé controllers y TypeORM.", "NEEDS_PACKAGE", "docs.nestjs.com", "redis (host redis, port 6379)",
                   "npx vitest run", "Validate input with pipes", "@nestjs/common", "300"):
        assert needle in text
    assert "7 years" not in text and "React" not in text
    assert "Pending class" not in text and "$" not in text.replace("$$", "")


def test_the_preparer_prompt_documents_class_json_limits():
    text = preparer_prompt(NEST, course(), {}, (), NEST.doc_domains)
    for limit in ("120", "600", "1,500", "4,000", "1 to 10", "300 characters", "20,000", "1,000"):
        assert limit in text
    assert "$" not in text.replace("$$", "")


def test_the_preparer_prompt_starts_the_app_on_the_port_the_class_publishes():
    """The port comes from technologies.yaml, the same one the terminal publishes: on this PC 3000 is busy."""
    text = preparer_prompt(replace(NEST, ports=(4321, 5173)), course(), {}, (), NEST.doc_domains)
    assert "starts the app on port 4321" in text and "3000" not in text


def test_the_preparer_prompt_says_the_class_starts_the_app():
    """The student's app is started by the class in the `dev` service, using the technology's `commands.dev`: never
    the terminal, where a Windows console that stops reading would block `nest start --watch`."""
    text = preparer_prompt(NEST, course(), {}, (), NEST.doc_domains)
    assert "`npm run start:dev` starts the app on port 3100 with reload" in text
    assert "The student starts it from the class in the app, never from the terminal" in text
    assert "http://localhost:3100" in text and "student's terminal publishes" not in text
    other = preparer_prompt(replace(NEST, dev_command="npm run dev -- --watch"), course(), {}, (), NEST.doc_domains)
    assert "`npm run dev -- --watch` starts the app" in other and "start:dev" not in other


def test_the_request_carries_the_class_as_data():
    cls = CourseClass(3, 1, 2, "Protect routes by role", "Guards matter", "review", ("https://docs.nestjs.com/guards",),
                      ("redis",), "route", "pending", denied_packages=("left-pad",))
    text = preparer_request(cls, NEST.services)
    for needle in ("Prepare this class.", "Protect routes by role", "Guards matter", "review",
                   "https://docs.nestjs.com/guards", "redis (host redis, port 6379)",
                   "Do not use these packages (the student said no): left-pad"):
        assert needle in text
    plain = CourseClass(3, 1, 2, "T", "w", "new", (), (), "route", "pending")
    assert "Do not use" not in preparer_request(plain, NEST.services)


def test_fix_message_and_services_format():
    text = fix_message(["a is wrong", "b is wrong"])
    assert text.startswith("The app's checks failed:") and "- a is wrong\n- b is wrong" in text
    assert "NEEDS_PACKAGE" in text and "BLOCKED" in text and "DONE" in text
    assert format_preparer_services(()) == "none"
    assert "postgres (host postgres, port 5432, POSTGRES_PASSWORD=coach)" in format_preparer_services(NEST.services)
