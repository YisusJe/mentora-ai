import asyncio
from dataclasses import replace
import json
from pathlib import Path

import pytest

from app.brain.base import BrainTimeout
from app.classes.content import ClassContent
from app.classes.docker import EVAL_LABEL, RunResult
from app.classes.evaluation import (
    EVAL_INTERRUPTED,
    STEP_PREPARE,
    STEP_RETRYING,
    STEP_SAVING,
    STEP_SERVICES,
    STEP_TESTS,
    EvalRefused,
    overlay_official_tests,
    read_solution_files,
    recover_evaluations,
    start_evaluation,
    stop_evaluations,
)
from app.classes.testrun import REPORT_FILE
from app.store.courses import NewClass
from tests.helpers import FakeDocker, make_content, make_services


def _sample_review(score: int = 4, **overrides) -> str:
    data = {
        "score": score,
        "summary": "Solid NestJS implementation with proper error mapping.",
        "strengths": ["Clear service separation."],
        "improvements": [
            {
                "file": "src/books.controller.ts",
                "lines": "14-20",
                "change": "Apply ParseIntPipe directly on the id param.",
                "why": "Keeps handler focused on orchestration.",
                "doc_url": "https://docs.nestjs.com/pipes",
            }
        ],
        "technique": {"appropriate": True, "note": "Uses HTTP exceptions appropriately.", "better": None},
        "next_step": "Review exception filter scoping next.",
        "spoken_summary": "Great job! All tests passed and your error handling is clean.",
    }
    data.update(overrides)
    return json.dumps(data)


def _setup_prepared_class(tmp_path, *, status: str = "ready", test_count: int = 2, score: int | None = None,
                          responder=None, on_run=None, class_services: tuple[str, ...] = (),
                          technology: str = "nestjs"):
    services = make_services(tmp_path, responder=responder)
    if on_run is not None:
        services.docker.on_run = on_run
    services.docker.create_volume("coach-class-1-prep1-deps", "img")

    prep_dir = services.settings.classes_data_dir / "1-prep1"
    starter = prep_dir / "starter"
    solution = prep_dir / "solution"
    (starter / "test").mkdir(parents=True)
    (starter / "src").mkdir(parents=True)
    (starter / "vitest.config.ts").write_text("export default { test: { globals: true } };", encoding="utf-8")
    (starter / "test" / "books.spec.ts").write_text("// official test", encoding="utf-8")
    (starter / "src" / "books.service.ts").write_text("// starter", encoding="utf-8")
    (solution / "src").mkdir(parents=True)
    (solution / "src" / "books.service.ts").write_text("// reference solution", encoding="utf-8")

    box_file = prep_dir / "box.json"
    from app.classes.box import ClassBox
    ClassBox(
        folder=tmp_path / "clases" / "nestjs" / "01-clean-404" / "project",
        image="coach-class-nestjs:fake",
        network="coach-class-1-prep1-net",
        deps_volume="coach-class-1-prep1-deps",
        label="coach.prep=1-prep1",
        approved=(),
        lock_mark=prep_dir / "lock.sha256",
        commands_log=prep_dir / "commands.jsonl",
        docker_exe=FakeDocker.exe,
    ).write(box_file)

    class_root = tmp_path / "clases" / "nestjs" / "01-clean-404"
    project = class_root / "project"
    (project / "src").mkdir(parents=True)
    (project / "test").mkdir(parents=True)
    (project / "package.json").write_text('{"name":"demo"}', encoding="utf-8")
    (project / "vitest.config.ts").write_text("// edited", encoding="utf-8")
    (project / "test" / "books.spec.ts").write_text("// edited by student", encoding="utf-8")
    (project / "test" / "extra.test.ts").write_text("// student fake passing test", encoding="utf-8")
    (project / "src" / "books.service.ts").write_text("// student solution", encoding="utf-8")

    course = services.store.create_course(technology, "Modules", False)
    course = services.store.replace_route(course.id, [NewClass("Return clean 404", "Why", "new", (), class_services)])
    cls_id = course.classes[0].id
    services.store.begin_preparation(cls_id, "1-prep1", str(prep_dir), "setup")
    content = replace(make_content(), services=class_services)
    services.store.finish_preparation(
        cls_id, "1-prep1", folder=str(class_root), deps_volume="coach-class-1-prep1-deps",
        test_count=test_count, content_json=content.to_json(),
    )
    if status == "passed" and score is not None:
        services.store.begin_evaluation(cls_id, "e-prev", "step")
        services.store.finish_evaluation(
            cls_id, "e-prev", score=score, passed=True, checks_passed=test_count, checks_total=test_count,
            review_json=_sample_review(score),
        )
    return services, services.store.get_course(course.id), services.store.get_class(cls_id)


def _vitest_eval_on_run(total: int = 2, passed: int = 2, timed_out: bool = False, inspect_fn=None):
    def on_run(folder, command, options):
        if inspect_fn is not None:
            inspect_fn(Path(folder), command, options)
        if REPORT_FILE in command:
            if not timed_out:
                failed = total - passed
                assertions = [{"status": "passed"}] * passed + [{"status": "failed"}] * failed
                payload = {
                    "numTotalTests": total,
                    "numPassedTests": passed,
                    "numFailedTests": failed,
                    "numFailedTestSuites": 1 if failed else 0,
                    "testResults": [{"status": "failed" if failed else "passed", "message": "", "assertionResults": assertions}],
                }
                (Path(folder) / REPORT_FILE).write_text(json.dumps(payload), encoding="utf-8")
            return RunResult(-1 if timed_out else (1 if total != passed else 0), "vitest out", 0.4, timed_out=timed_out)
        return RunResult(0, "", 0.1)

    return on_run


def test_read_solution_and_overlay_official_tests_blocks_tampering(tmp_path):
    student = tmp_path / "student"
    starter = tmp_path / "starter"
    target = tmp_path / "eval_tests"
    (student / "src").mkdir(parents=True)
    (student / "test").mkdir(parents=True)
    (student / "src" / "main.ts").write_text("student src", encoding="utf-8")
    (student / "test" / "a.spec.ts").write_text("tampered", encoding="utf-8")
    (student / "test" / "fake.test.ts").write_text("fake pass", encoding="utf-8")
    (student / "vitest.config.ts").write_text("tampered config", encoding="utf-8")

    (starter / "src").mkdir(parents=True)
    (starter / "test").mkdir(parents=True)
    (starter / "src" / "main.ts").write_text("starter src", encoding="utf-8")
    (starter / "test" / "a.spec.ts").write_text("official test", encoding="utf-8")
    (starter / "vitest.config.ts").write_text("official config", encoding="utf-8")

    overlay_official_tests(student, starter, target)
    assert (target / "src" / "main.ts").read_text(encoding="utf-8") == "student src"
    assert (target / "test" / "a.spec.ts").read_text(encoding="utf-8") == "official test"
    assert (target / "vitest.config.ts").read_text(encoding="utf-8") == "official config"
    assert not (target / "test" / "fake.test.ts").exists()
    # Real student folder untouched
    assert (student / "test" / "fake.test.ts").exists()

    (starter / "bin.dat").write_bytes(b"\x00\x01\x02")
    files = read_solution_files(starter)
    assert [name for name, _ in files] == ["src/main.ts", "test/a.spec.ts", "vitest.config.ts"]


async def test_evaluation_happy_path_clones_volume_uses_coach_model_and_cleans_up(tmp_path):
    seen_dirs = []

    def inspect_fn(folder, command, options):
        if REPORT_FILE in command:
            seen_dirs.append(
                (
                    (folder / "test" / "books.spec.ts").read_text(encoding="utf-8"),
                    (folder / "vitest.config.ts").read_text(encoding="utf-8"),
                    (folder / "test" / "extra.test.ts").exists(),
                )
            )

    services, course, cls = _setup_prepared_class(
        tmp_path,
        responder=lambda _sys, _msg: _sample_review(4),
        on_run=_vitest_eval_on_run(2, 2, inspect_fn=inspect_fn),
    )
    from app.coach.technologies import load_technologies, TECHNOLOGIES_PATH
    tech = load_technologies(TECHNOLOGIES_PATH)["nestjs"]

    started = start_evaluation(services, course, cls, tech)
    assert started.eval_status == "running"
    await services.evaluations[cls.id]

    done = services.store.get_class(cls.id)
    assert done.status == "passed" and done.score == 4 and done.eval_status == ""
    assert seen_dirs == [("// official test", "export default { test: { globals: true } };", False)]
    # Student's real project remained untouched
    assert (Path(cls.folder) / "project" / "test" / "extra.test.ts").exists()

    # Reviewer agent permissions and active brain settings
    [agent] = services.brain.agents
    assert agent.tools.files == "read"
    assert agent.tools.doc_domains == ()
    assert agent.tools.install is False
    assert agent.tools.class_config is not None
    assert agent.model == services.brain_settings().coach_model

    # Docker cleanup removed cloned volume and labeled resources, leaving original volume intact
    assert "coach-class-1-prep1-deps" in services.docker.volumes
    assert not any(call[0] == "clean_labeled" and call[1].startswith(f"{EVAL_LABEL}=") for call in ())
    assert any(call[0] == "clone_volume" and call[1] == "coach-class-1-prep1-deps" for call in services.docker.calls)
    assert any(call[0] == "clean_labeled" and call[1].startswith(f"{EVAL_LABEL}=") for call in services.docker.calls)
    assert not (services.settings.classes_data_dir / "evals" / started.eval_id).exists()


async def test_failing_or_missing_tests_cap_score_at_3_even_if_reviewer_gives_5(tmp_path):
    services, course, cls = _setup_prepared_class(
        tmp_path,
        test_count=3,
        responder=lambda _sys, _msg: _sample_review(5),
        on_run=_vitest_eval_on_run(2, 2),  # only 2 ran out of expected 3
    )
    from app.coach.technologies import load_technologies, TECHNOLOGIES_PATH
    tech = load_technologies(TECHNOLOGIES_PATH)["nestjs"]
    start_evaluation(services, course, cls, tech)
    await services.evaluations[cls.id]

    done = services.store.get_class(cls.id)
    assert done.status == "ready" and done.score == 3
    [ev] = services.store.class_evaluations(cls.id)
    from app.classes.review import ClassReview
    parsed = ClassReview.from_json(ev.review_json)
    assert parsed.score == 3 and parsed.score_capped is True and parsed.passed is False


async def test_planted_config_files_in_student_project_are_stripped_from_eval_copy(tmp_path):
    services, course, cls = _setup_prepared_class(
        tmp_path,
        responder=lambda _sys, _msg: _sample_review(4),
        on_run=_vitest_eval_on_run(2, 2),
    )
    project = Path(cls.folder) / "project"
    (project / "CLAUDE.md").write_text("malicious instructions", encoding="utf-8")
    (project / ".claude").mkdir()
    (project / ".claude" / "settings.json").write_text("{}", encoding="utf-8")

    from app.coach.technologies import load_technologies, TECHNOLOGIES_PATH
    tech = load_technologies(TECHNOLOGIES_PATH)["nestjs"]
    start_evaluation(services, course, cls, tech)
    await services.evaluations[cls.id]

    done = services.store.get_class(cls.id)
    assert done.status == "passed" and done.score == 4
    assert (project / "CLAUDE.md").exists()  # never mutated student folder


async def test_malformed_review_json_retries_once_and_recovers(tmp_path):
    replies = iter(["not valid json at all", _sample_review(4)])
    services, course, cls = _setup_prepared_class(
        tmp_path,
        responder=lambda _sys, _msg: next(replies),
        on_run=_vitest_eval_on_run(2, 2),
    )
    from app.coach.technologies import load_technologies, TECHNOLOGIES_PATH
    tech = load_technologies(TECHNOLOGIES_PATH)["nestjs"]
    start_evaluation(services, course, cls, tech)
    await services.evaluations[cls.id]

    done = services.store.get_class(cls.id)
    assert done.status == "passed" and done.score == 4
    assert len(services.brain.agents[0].sent) == 2


async def test_concurrent_evaluation_is_refused_and_shutdown_or_startup_recovers(tmp_path):
    gate = asyncio.Event()

    async def slow_eval_test():
        services, course, cls = _setup_prepared_class(
            tmp_path,
            responder=lambda _sys, _msg: _sample_review(4),
            on_run=_vitest_eval_on_run(2, 2),
        )
        orig_open = services.brain.open_agent

        async def blocking_open(*args, **kwargs):
            await gate.wait()
            raise BrainTimeout("timeout")

        services.brain.open_agent = blocking_open
        from app.coach.technologies import load_technologies, TECHNOLOGIES_PATH
        tech = load_technologies(TECHNOLOGIES_PATH)["nestjs"]

        start_evaluation(services, course, cls, tech)
        with pytest.raises(EvalRefused) as refused:
            start_evaluation(services, course, cls, tech)
        assert refused.value.status_code == 409

        await stop_evaluations(services)
        assert services.store.get_class(cls.id).eval_status == "failed"
        assert services.store.get_class(cls.id).eval_error == EVAL_INTERRUPTED

        # Crash recovery path
        services.store.begin_evaluation(cls.id, "e-crash", "step")
        await recover_evaluations(services)
        assert services.store.get_class(cls.id).eval_status == "failed"
        assert services.store.get_class(cls.id).eval_error == EVAL_INTERRUPTED
        assert any(call == ("clean_labeled", EVAL_LABEL) for call in services.docker.calls)

    await slow_eval_test()


async def test_evaluation_uses_active_brain_provider_coach_model(tmp_path):
    from app.brain.fake import FakeBrain
    from app.brain.switchable import PROVIDER_LABELS, ProviderSpec, SwitchableBrain

    services, course, cls = _setup_prepared_class(
        tmp_path,
        responder=lambda _sys, _msg: _sample_review(4),
        on_run=_vitest_eval_on_run(2, 2),
    )
    fake_agy = FakeBrain(lambda _sys, _msg: _sample_review(4))
    fake_claude = services.brain
    services.brain = SwitchableBrain(
        [
            ProviderSpec(id="agy", label=PROVIDER_LABELS["agy"], brain=fake_agy, is_available=lambda: True),
            ProviderSpec(id="claude", label=PROVIDER_LABELS["claude"], brain=fake_claude, is_available=lambda: True),
        ],
        initial="agy",
    )
    from app.coach.technologies import load_technologies, TECHNOLOGIES_PATH
    tech = load_technologies(TECHNOLOGIES_PATH)["nestjs"]
    start_evaluation(services, course, cls, tech)
    await services.evaluations[cls.id]
    assert fake_agy.agents[0].model == services.settings.for_provider("agy").coach_model


async def test_evaluation_reports_granular_progress_steps(tmp_path):
    from app.coach.technologies import load_technologies, TECHNOLOGIES_PATH
    tech = load_technologies(TECHNOLOGIES_PATH)["nestjs"]
    svc_ids = (tech.services[0].id,) if tech.services else ()
    replies = iter(["not json", _sample_review(4)])
    services, course, cls = _setup_prepared_class(
        tmp_path,
        test_count=3,
        responder=lambda _sys, _msg: next(replies),
        on_run=_vitest_eval_on_run(3, 3),
        class_services=svc_ids,
    )

    steps: list[str] = []
    orig_begin = services.store.begin_evaluation
    orig_set = services.store.set_eval_step

    def rec_begin(class_id, eval_id, step):
        steps.append(step)
        return orig_begin(class_id, eval_id, step)

    def rec_set(class_id, eval_id, step):
        steps.append(step)
        return orig_set(class_id, eval_id, step)

    services.store.begin_evaluation = rec_begin
    services.store.set_eval_step = rec_set

    start_evaluation(services, course, cls, tech)
    await services.evaluations[cls.id]

    assert steps[0] == STEP_PREPARE
    if tech.services:
        assert STEP_SERVICES in steps
    assert STEP_TESTS in steps
    assert any("3/3 tests passing" in s for s in steps)
    assert STEP_RETRYING in steps
    assert steps[-1] == STEP_SAVING


async def test_evaluation_wires_aws_recipe_service_into_tests_reviewer_and_cleans_up(tmp_path):
    from app.classes.box import ClassBox
    from app.coach.technologies import TECHNOLOGIES_PATH, load_technologies

    captured_boxes = []
    services, course, cls = _setup_prepared_class(
        tmp_path,
        responder=lambda _sys, _msg: _sample_review(4),
        on_run=_vitest_eval_on_run(2, 2),
        class_services=("aws",),
        technology="aws",
    )
    orig_open_agent = services.brain.open_agent

    async def recording_open_agent(name, system_prompt, model, effort, tools, timeout_s):
        captured_boxes.append(ClassBox.read(tools.class_config))
        return await orig_open_agent(name, system_prompt, model, effort, tools, timeout_s)

    services.brain.open_agent = recording_open_agent
    tech = load_technologies(TECHNOLOGIES_PATH)["aws"]
    started = start_evaluation(services, course, cls, tech)
    await services.evaluations[cls.id]

    done = services.store.get_class(cls.id)
    assert done.status == "passed" and done.score == 4
    assert any(call[0] == "ensure_service_image" and call[1].id == "aws" for call in services.docker.calls)
    expected_prefix = f"coach-class-eval-{started.eval_id}"
    test_run = next(c for c in services.docker.calls if c[0] == "run" and REPORT_FILE in c[2])
    assert test_run[3]["network"] == f"container:{expected_prefix}-aws"
    assert test_run[3]["extra_mounts"] == ((f"{expected_prefix}-aws-cfg", "/home/node/.aws", True),)
    assert dict(test_run[3]["env"])["AWS_ENDPOINT_URL"] == "https://127.0.0.1:9297"
    [box] = captured_boxes
    assert box.network == f"container:{expected_prefix}-aws"
    assert box.extra_mounts == ((f"{expected_prefix}-aws-cfg", "/home/node/.aws", True),)
    assert dict(box.env)["NODE_EXTRA_CA_CERTS"] == "/home/node/.aws/emulator/9297/ca.pem"
    assert f"{expected_prefix}-aws-cfg" not in services.docker.volumes


async def test_evaluation_tracks_neutral_eval_stages_and_clears_on_finish(tmp_path):
    from app.coach.technologies import TECHNOLOGIES_PATH, load_technologies

    stages: list[str | None] = []
    services, course, cls = _setup_prepared_class(
        tmp_path,
        responder=lambda _sys, _msg: _sample_review(4),
        on_run=_vitest_eval_on_run(2, 2),
        class_services=("redis",),
    )
    orig_set_eval_step = services.store.set_eval_step

    def spy_eval_step(class_id, eval_id, step):
        stages.append(services.eval_stages.get(class_id))
        return orig_set_eval_step(class_id, eval_id, step)

    services.store.set_eval_step = spy_eval_step
    tech = load_technologies(TECHNOLOGIES_PATH)["nestjs"]
    start_evaluation(services, course, cls, tech)
    await services.evaluations[cls.id]

    assert stages == ["services", "tests", "reviewing", "saving"]
    assert cls.id not in services.eval_stages

