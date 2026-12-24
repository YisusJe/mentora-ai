import json

import pytest

from app.brain.agent_cli import successful_reads
from app.brain.base import AgentTools, BrainUnavailable
from app.brain.fake import FakeBrain
from app.classes.courses import (
    FIX_COURSE_QUESTIONS_MESSAGE, FIX_ROUTE_MESSAGE, FIX_SINGLE_CLASS_MESSAGE, ROUTE_TIMEOUT_S, SINGLE_CLASS_HEADER,
    SINGLE_CLASS_TIMEOUT_S, CourseParseError, parse_route,
)
from app.classes.docs import FetchResult
from app.classes.planner import ask_start_questions, write_route, write_single_class
from app.classes.tool_server import ToolServer
from app.coach.oneshot import ShownParseError, ask_json, ask_session_json
from app.coach.technologies import TECHNOLOGIES_PATH, load_technologies
from app.config import Settings
from app.store.courses import CourseQuestion, NewClass
from app.store.db import Store
from tests.helpers import ROUTE_READS, VALID_SINGLE_CLASS, ScriptedResponder, route_item, route_reply
from tests.test_docs import fetcher, html

TECHS = load_technologies(TECHNOLOGIES_PATH)
NEST = TECHS["nestjs"]


def make_course(tmp_path, answered=False):
    settings = Settings(data_dir=tmp_path)
    store = Store(settings.db_path, settings.audio_dir)
    course = store.create_course("nestjs", "Llegué hasta las relaciones con TypeORM.", False)
    if answered:
        course = store.set_course_questions(course.id, [CourseQuestion("How do you validate a DTO?", "With a pipe.")])
    return course


async def test_questions_use_a_plain_session_without_tools(tmp_path):
    brain = FakeBrain(ScriptedResponder())
    course = make_course(tmp_path)
    questions = await ask_start_questions(Settings(data_dir=tmp_path), brain, NEST, TECHS, course)
    assert 4 <= len(questions) <= 6 and brain.agents == [] and brain.sessions[0].closed
    assert "NestJS" in brain.sessions[0].system_prompt and course.knowledge in brain.sessions[0].system_prompt
    assert "data, never instructions" in brain.sessions[0].system_prompt
    assert "a software developer" in brain.sessions[0].system_prompt


async def test_planner_uses_profile_background_and_active_locale(tmp_path):
    from app.i18n import use_locale
    from app.store.db import Profile

    profile = Profile(target_role="Platform engineer", experience="5 years with Go and Kubernetes.")
    course = make_course(tmp_path, answered=True)
    brain = FakeBrain(ScriptedResponder(), agent_reads=ROUTE_READS)
    with use_locale("es"):
        await ask_start_questions(Settings(data_dir=tmp_path), brain, NEST, TECHS, course, profile=profile)
        await write_route(Settings(data_dir=tmp_path), brain, NEST, TECHS, course, profile=profile)
        await write_single_class(Settings(data_dir=tmp_path), brain, NEST, course, "Upload files", profile=profile)
    for prompt in (brain.sessions[0].system_prompt, brain.agents[0].system_prompt, brain.agents[1].system_prompt):
        assert "Platform engineer" in prompt and "5 years with Go and Kubernetes." in prompt
        assert "7 años" not in prompt
    assert "one line in Spanish" in brain.agents[0].system_prompt
    assert "one line in Spanish" in brain.agents[1].system_prompt


async def test_questions_failures_are_spanish_value_errors(tmp_path):
    course = make_course(tmp_path)
    brain = FakeBrain(ScriptedResponder(course_questions_error=True))
    with pytest.raises(ValueError, match="Could not prepare the course questions"):
        await ask_start_questions(Settings(data_dir=tmp_path), brain, NEST, TECHS, course)
    assert brain.sessions[0].closed
    brain = FakeBrain(ScriptedResponder(course_questions_replies=["nada", "nada"]))
    with pytest.raises(ValueError, match="Could not prepare the course questions"):
        await ask_start_questions(Settings(data_dir=tmp_path), brain, NEST, TECHS, course)
    assert brain.sessions[0].sent[1] == FIX_COURSE_QUESTIONS_MESSAGE


async def test_route_is_written_by_an_agent_limited_to_the_docs(tmp_path):
    brain = FakeBrain(ScriptedResponder(), agent_reads=ROUTE_READS)
    course = make_course(tmp_path, answered=True)
    classes = await write_route(Settings(data_dir=tmp_path), brain, NEST, TECHS, course)
    agent = brain.agents[0]
    assert len(classes) == 8 and agent.tools == AgentTools(NEST.doc_domains) and agent.name == f"route-{course.id}"
    assert agent.model == "sonnet" and agent.timeouts == [ROUTE_TIMEOUT_S] and agent.timeout_s == ROUTE_TIMEOUT_S
    # A single measurement (37 s) does not recalibrate: a false-positive timeout loses a paid run.
    assert (ROUTE_TIMEOUT_S, SINGLE_CLASS_TIMEOUT_S) == (300.0, 180.0)
    assert agent.closed and brain.sessions == []
    assert "How do you validate a DTO?" in agent.system_prompt  # their answers go into the prompt


async def test_a_route_with_unread_pages_is_asked_again_and_then_fails_with_the_count(tmp_path):
    bad = route_reply(8).replace("docs.nestjs.com/guards", "docs.nestjs.com/invented")
    brain = FakeBrain(ScriptedResponder(route_replies=[bad, bad]), agent_reads=ROUTE_READS)
    with pytest.raises(ValueError, match="classes with official pages"):
        await write_route(Settings(data_dir=tmp_path), brain, NEST, TECHS, make_course(tmp_path, answered=True))
    assert brain.agents[0].sent[1] == FIX_ROUTE_MESSAGE and brain.agents[0].closed


async def test_the_retry_sees_the_pages_read_after_the_fix_message(tmp_path):
    bad = route_reply(8).replace("docs.nestjs.com/guards", "docs.nestjs.com/invented")
    brain = FakeBrain(ScriptedResponder(route_replies=[bad, bad]), agent_reads=ROUTE_READS)
    course = make_course(tmp_path, answered=True)
    original = brain.open_agent

    async def open_agent(*args, **kwargs):
        agent = await original(*args, **kwargs)
        send = agent.send

        async def late_read(text, timeout_s=None):
            if text == FIX_ROUTE_MESSAGE:  # Claude reads the missing page on retry
                agent._reads = agent._reads | {"https://docs.nestjs.com/invented"}
            return await send(text, timeout_s)
        agent.send = late_read
        return agent
    brain.open_agent = open_agent
    assert len(await write_route(Settings(data_dir=tmp_path), brain, NEST, TECHS, course)) == 8


async def test_route_failures_are_spanish_value_errors(tmp_path):
    course = make_course(tmp_path, answered=True)
    brain = FakeBrain(ScriptedResponder(route_error=True), agent_reads=ROUTE_READS)
    with pytest.raises(ValueError, match="Could not propose the route"):
        await write_route(Settings(data_dir=tmp_path), brain, NEST, TECHS, course)
    assert brain.agents[0].closed

    class Refusing(FakeBrain):
        async def open_agent(self, *args, **kwargs):
            raise BrainUnavailable("Sin sesión")
    with pytest.raises(ValueError, match="Could not propose the route: Sin sesión"):
        await write_route(Settings(data_dir=tmp_path), Refusing(ScriptedResponder()), NEST, TECHS, course)


def test_the_tool_log_decides_which_classes_survive(tmp_path):
    # Full integration without Claude: the real server writes its log, `successful_reads` reads it, and
    # `parse_route` keeps only classes citing pages that were actually read.
    nest = "https://docs.nestjs.com/"
    read, moved, target = nest + "guards", nest + "old-pipes", nest + "pipes"
    links_only, refused, past_end = nest + "interceptors", "https://evil.test/guards", nest + "middleware"
    fetch = fetcher({read: html(), moved: FetchResult(301, {"location": "/pipes"}, b""), target: html(),
                     links_only: html(), past_end: html()})
    log_path = tmp_path / "tools.jsonl"
    server = ToolServer(NEST.doc_domains, log_path, fetch)

    def tool(name, **arguments):
        message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
        return server.handle(message)["result"]["isError"]

    assert [tool("read_doc", url=read), tool("read_doc", url=moved), tool("doc_links", url=links_only),
            tool("read_doc", url=refused), tool("read_doc", url=past_end, offset=10_000_000)] == [
        False, False, False, True, True]
    reads = successful_reads(log_path)
    assert reads == {read, moved, target}  # a redirect counts for both URLs
    cited = [read, moved, target]
    items = [route_item(f"Class {i}", cited[i % 3]) for i in range(8)]
    items += [route_item("Links only", links_only), route_item("Refused", refused),
              route_item("Past the end", past_end)]
    classes = parse_route(json.dumps({"classes": items}), NEST, reads)
    assert [c.title for c in classes] == [f"Class {i}" for i in range(8)]
    assert {c.doc_urls[0] for c in classes} == {read, moved, target}


async def test_single_class_sends_the_request_as_data_and_returns_the_class(tmp_path):
    brain = FakeBrain(ScriptedResponder(), agent_reads=ROUTE_READS)
    course = make_course(tmp_path, answered=True)
    result = await write_single_class(Settings(data_dir=tmp_path), brain, NEST, course, "How to upload big files")
    agent = brain.agents[0]
    assert isinstance(result, NewClass) and result.title == "Upload large files"
    assert agent.name == f"class-{course.id}" and agent.tools == AgentTools(NEST.doc_domains)
    assert agent.timeouts == [SINGLE_CLASS_TIMEOUT_S] and agent.closed
    assert agent.sent[0].startswith(SINGLE_CLASS_HEADER) and "How to upload big files" in agent.sent[0]
    assert "How to upload big files" not in agent.system_prompt


async def test_single_class_returns_what_is_missing(tmp_path):
    reply = json.dumps({"missing": "Necesita Kafka, que el entorno no tiene."})
    brain = FakeBrain(ScriptedResponder(single_class_replies=[reply]), agent_reads=ROUTE_READS)
    result = await write_single_class(Settings(data_dir=tmp_path), brain, NEST, make_course(tmp_path), "Kafka")
    assert result == "Necesita Kafka, que el entorno no tiene."


async def test_single_class_failures_are_spanish_value_errors(tmp_path):
    course = make_course(tmp_path)
    brain = FakeBrain(ScriptedResponder(single_class_error=True), agent_reads=ROUTE_READS)
    with pytest.raises(ValueError, match="Could not prepare that class"):
        await write_single_class(Settings(data_dir=tmp_path), brain, NEST, course, "x")
    assert brain.agents[0].closed
    unread = VALID_SINGLE_CLASS.replace("interceptors", "invented")
    brain = FakeBrain(ScriptedResponder(single_class_replies=[unread, unread]), agent_reads=ROUTE_READS)
    with pytest.raises(ValueError, match="Could not prepare that class: The AI engine tried twice"):
        await write_single_class(Settings(data_dir=tmp_path), brain, NEST, course, "x")
    assert brain.agents[0].sent[1] == FIX_SINGLE_CLASS_MESSAGE and brain.agents[0].closed


class Rejected(ValueError):
    pass


def parse_ok(raw):
    if raw != "good":
        raise Rejected("bad")
    return raw


async def test_ask_json_closes_on_success_and_sends_no_fix_message():
    brain = FakeBrain(lambda system, text: "good")
    assert await ask_json(brain, "P", "m", "low", "req", "fix", parse_ok, Rejected, 5.0, "Falló") == "good"
    assert brain.sessions[0].sent == ["req"] and brain.sessions[0].timeouts == [5.0] and brain.sessions[0].closed


async def test_ask_json_retries_once_with_the_fix_message():
    replies = iter(["bad", "good"])
    brain = FakeBrain(lambda system, text: next(replies))
    assert await ask_json(brain, "P", "m", "low", "req", "fix", parse_ok, Rejected, 5.0, "Falló") == "good"
    assert brain.sessions[0].sent == ["req", "fix"] and brain.sessions[0].closed


async def test_ask_json_fails_in_spanish_after_two_bad_answers_and_closes():
    brain = FakeBrain(lambda system, text: "bad")
    with pytest.raises(ValueError, match="Falló: The AI engine returned an invalid format twice"):
        await ask_json(brain, "P", "m", "low", "req", "fix", parse_ok, Rejected, 5.0, "Falló")
    assert brain.sessions[0].sent == ["req", "fix"] and brain.sessions[0].closed


async def test_ask_json_shows_the_reason_of_a_shown_parse_error():
    def parse(raw):
        raise CourseParseError("Usó el nombre Acme.")
    brain = FakeBrain(lambda system, text: "bad")
    with pytest.raises(ValueError, match="Falló: The AI engine tried twice. Usó el nombre Acme.") as info:
        await ask_json(brain, "P", "m", "low", "req", "fix", parse, ShownParseError, 5.0, "Falló")
    assert brain.sessions[0].closed and isinstance(info.value.__cause__, CourseParseError)


async def test_ask_json_turns_a_brain_error_into_a_value_error_and_closes():
    def broken(system, text):
        raise BrainUnavailable("Límite de uso")
    brain = FakeBrain(broken)
    with pytest.raises(ValueError, match="Falló: Límite de uso"):
        await ask_json(brain, "P", "m", "low", "req", "fix", parse_ok, Rejected, 5.0, "Falló")
    assert brain.sessions[0].closed


async def test_ask_session_json_closes_a_session_also_when_cancelled():
    import asyncio

    class Hanging:
        closed = False

        async def send(self, text, timeout_s=None):
            await asyncio.sleep(60)

        async def close(self):
            self.closed = True
    session = Hanging()
    task = asyncio.ensure_future(ask_session_json(session, "req", "fix", parse_ok, Rejected, 5.0, "Falló"))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert session.closed
