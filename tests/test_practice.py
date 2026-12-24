import asyncio
import base64
import json
import sqlite3
import time
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from app.brain.base import BrainUnavailable
from app.brain.fake import FakeBrain
from app.classes.teaching import ASK_MAX
from app.coach.catalog import load_catalog
from app.coach.correction import TranscriptChange
from app.coach.lessons import FIX_LESSON_MESSAGE, LESSON_RESULT_HEADER, LESSON_RESULT_TIMEOUT_S
from app.coach.modes import conversation_config, story_config
from app.coach.practice import (
    ASK_BUSY, ASK_LENGTH, NOT_A_CLASS,
    CORRECTION_BUSY, CORRECTION_HEADER, CORRECTION_LENGTH, CORRECTION_NO_CHANGES, CORRECTION_NOT_LAST,
    CORRECTION_SESSION_OVER, CORRECTION_TOO_EARLY,
    DOUBTFUL_PROB, FIX_JSON_MESSAGE, INTERVIEW_OVER_MESSAGE, LESSON_OVER_MESSAGE, MAX_TURN_S, MAX_VOCABULARY,
    PRACTICE_WORDS_MAX, STORY_OVER_MESSAGE,
    PRACTICE_WORDS_PENDING, PRONUNCIATION_HEADER, REDO_FAILED_PREFIX, START_TOKEN, WRAP_UP_TOKEN, PracticeSession,
    answer_tag,
    build_coach_message, build_correction_message, build_practice_words, doubtful_indices, extract_vocabulary,
    format_doubtful, format_fluency, format_pronunciation, proper_terms, rank_session_words, split_avatar_tags,
    strip_control_tags, AvatarCue,
)
from app.coach.report import FIX_REPORT_MESSAGE, REPORT_HEADER, REPORT_TIMEOUT_S
from app.coach.stories import FIX_STORY_RESULT_MESSAGE, STORY_RESULT_HEADER, STORY_RESULT_TIMEOUT_S
from app.config import Settings
from app.store.db import FALSE_ALARM_LIMIT, Store
from app.voice.fluency import Fluency
from app.voice.pronounce import Pronouncer, PronunciationIssue, TurnPronunciation
from app.voice.types import TimedSpeech, Word
from tests.helpers import (
    VALID_FEEDBACK, VALID_LESSON_CARD, VALID_LESSON_RESULT, VALID_REPORT, VALID_STORY_DRAFT, VALID_STORY_RESULT,
    FakePhonemes,
    FakePhonemizer, FakeSTT, FakeTTS, ScriptedResponder, SequenceSTT, SlowBrain, approved_story, fake_pronouncer,
    feedback_with, make_config, ready_class_in, silence_wav, speech_wav, timed_phones,
)


def make_interview(max_answers: int, **overrides):
    """Interview config matching interview_config: ends with the report."""
    return make_config(mode="interview", max_answers=max_answers, finish_kind="interview_report", **overrides)


def make_lesson(max_answers: int = 2, **overrides):
    """Lesson config matching prepare_lesson for "star" with VALID_LESSON_CARD: ends with the result."""
    values = {"topic": "Responder con STAR", "lesson_id": "star", "lesson_card": json.loads(VALID_LESSON_CARD)}
    values.update(overrides)
    return make_config(mode="lesson", max_answers=max_answers, finish_kind="lesson_result", **values)


CONFIG = make_config()
INTERVIEW = make_interview(2, topic="backend developer")
LESSON = make_lesson()
TEXT = "I have worked there since two years"
REPEAT_TEXT = "Sorry, could you repeat the question?"
REPEATED_QUESTION = "Sure! What was the hardest bug you fixed last year?"

@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "app.db", tmp_path / "audio")


async def open_practice(store, responder=None, stt=None, config=None, pronouncer=None, tts=None, brain=None):
    events: list[dict] = []

    async def emit(event: dict) -> None:
        events.append(event)

    brain = brain or FakeBrain(responder or ScriptedResponder())
    session = await PracticeSession.start(config or CONFIG, brain, stt or FakeSTT(), tts or FakeTTS(), store, emit,
                                          pronouncer=pronouncer)
    interlocutor, coach = brain.sessions
    return session, events, interlocutor, coach


def kinds(events):
    return [e["type"] for e in events]


async def test_start_opens_both_roles_and_speaks_opening(store):
    session, events, interlocutor, coach = await open_practice(store)
    assert kinds(events) == ["session", "reply_text", "reply_audio"]
    assert events[1]["text"] == "Hi! How's your day going?"
    assert base64.b64decode(events[2]["audio_b64"]) == b"WAV:Hi! How's your day going?"
    assert interlocutor.sent == [START_TOKEN]
    assert (interlocutor.model, coach.model) == ("haiku", "sonnet")
    assert "remote work" in interlocutor.system_prompt
    await session.close()


async def test_coach_prompt_includes_recurrent_errors(store):
    store.record_errors([("grammar/since-vs-for", "since two years", "for two years")])
    config = conversation_config(Settings(), store, "remote work")
    session, _events, _interlocutor, coach = await open_practice(store, config=config)
    assert "grammar/since-vs-for (seen 1×)" in coach.system_prompt
    await session.close()


async def test_turn_emits_transcript_reply_and_feedback(store):
    session, events, interlocutor, coach = await open_practice(store)
    events.clear()
    await session.handle_turn(speech_wav())
    await session.close()  # waits for pending analysis
    assert kinds(events)[0] == "transcript"
    assert sorted(kinds(events)[1:]) == ["feedback", "reply_audio", "reply_text"]
    transcript = events[0]
    assert (transcript["text"], transcript["attempt"], transcript["retry"]) == (TEXT, 1, False)
    feedback = next(e for e in events if e["type"] == "feedback")
    assert feedback["feedback"]["corrections"][0]["category"] == "grammar/prepositions"
    assert feedback["fluency"]["word_count"] == 7
    assert interlocutor.sent[-1] == TEXT
    assert 'PREVIOUS INTERLOCUTOR TURN:\n"Hi! How\'s your day going?"' in coach.sent[0]
    turn = store.get_turn(transcript["turn_id"])
    assert turn["reply_text"] == "Nice! Tell me more."
    assert turn["feedback_json"] is not None
    assert store.top_errors(1)[0].category == "grammar/prepositions"


async def test_silence_is_rejected_without_calling_claude(store):
    session, events, interlocutor, coach = await open_practice(store)
    events.clear()
    await session.handle_turn(silence_wav())
    await session.close()
    assert kinds(events) == ["no_speech"]
    assert interlocutor.sent == [START_TOKEN]
    assert coach.sent == []


async def test_empty_transcription_counts_as_no_speech(store):
    session, events, _interlocutor, coach = await open_practice(store, stt=FakeSTT(text=""))
    events.clear()
    await session.handle_turn(speech_wav())
    await session.close()
    assert kinds(events) == ["no_speech"]
    assert coach.sent == []


async def test_a_turn_longer_than_the_cap_is_rejected_without_transcribing(store):
    stt = FakeSTT()
    session, events, interlocutor, _coach = await open_practice(store, stt=stt)
    events.clear()
    await session.handle_turn(speech_wav(MAX_TURN_S + 1))
    assert kinds(events) == ["error"]
    assert events[0]["message"] == ("The recording is too long: the maximum is 310 s per turn. "
                                    "Shorten your answer and record again.")
    assert stt.vocabulary_seen == [] and interlocutor.sent == [START_TOKEN] and session.answers == 0
    await session.close()
    assert MAX_TURN_S == 310.0


async def test_unreadable_audio_reports_error(store):
    session, events, *_ = await open_practice(store)
    events.clear()
    await session.handle_turn(b"no es audio")
    await session.close()
    assert kinds(events) == ["error"]
    assert "Could not read the audio" in events[0]["message"]


async def test_retry_reanswers_same_question_without_advancing(store):
    session, events, interlocutor, coach = await open_practice(store)
    await session.handle_turn(speech_wav())
    await settle(session)  # first turn feedback may arrive after its voice: don't let it drop after clear()
    events.clear()
    await session.handle_turn(speech_wav(), retry=True)
    await session.close()
    assert sorted(kinds(events)) == ["feedback", "transcript"]
    assert (events[0]["retry"], events[0]["attempt"]) == (True, 2)
    assert interlocutor.sent == [START_TOKEN, TEXT]
    assert "RETRY" in coach.sent[-1]
    assert "Hi! How's your day going?" in coach.sent[-1]


async def test_retry_without_previous_turn_is_a_normal_turn(store):
    session, events, interlocutor, _coach = await open_practice(store)
    events.clear()
    await session.handle_turn(speech_wav(), retry=True)
    await session.close()
    assert events[0]["retry"] is False
    assert interlocutor.sent[-1] == TEXT


async def test_invalid_json_is_retried_once(store):
    session, events, _interlocutor, coach = await open_practice(store, ScriptedResponder(coach_replies=["esto no es json", VALID_FEEDBACK]))
    await session.handle_turn(speech_wav())
    await session.close()
    feedback = next(e for e in events if e["type"] == "feedback")
    assert feedback["feedback"] is not None
    assert coach.sent[-1] == FIX_JSON_MESSAGE


async def test_invalid_json_twice_sends_raw_text(store):
    session, events, *_ = await open_practice(store, ScriptedResponder(coach_replies=["nada", "tampoco"]))
    await session.handle_turn(speech_wav())
    await session.close()
    feedback = next(e for e in events if e["type"] == "feedback")
    assert feedback["feedback"] is None
    assert feedback["raw"] == "tampoco"


async def test_coach_unavailable_still_sends_reply_and_fluency(store):
    session, events, *_ = await open_practice(store, ScriptedResponder(coach_error=True))
    events.clear()
    await session.handle_turn(speech_wav())
    await session.close()
    feedback = next(e for e in events if e["type"] == "feedback")
    assert feedback["feedback"] is None
    assert "Usage limit reached" in feedback["error"]
    assert feedback["fluency"]["word_count"] == 7
    assert "reply_audio" in kinds(events)


async def test_interlocutor_failure_reports_error_but_feedback_arrives(store):
    session, events, *_ = await open_practice(store, ScriptedResponder(interlocutor_error=True))
    events.clear()
    await session.handle_turn(speech_wav())
    await session.close()
    assert "error" in kinds(events)
    assert "feedback" in kinds(events)
    assert "reply_audio" not in kinds(events)


async def test_back_to_back_turns_get_feedback_in_order(store):
    session, events, *_ = await open_practice(store)
    events.clear()
    await session.handle_turn(speech_wav())
    await session.handle_turn(speech_wav())
    await session.close()
    transcripts = [e["turn_id"] for e in events if e["type"] == "transcript"]
    feedbacks = [e["turn_id"] for e in events if e["type"] == "feedback"]
    assert len(transcripts) == 2
    assert feedbacks == transcripts


async def test_close_ends_session_and_closes_brains(store):
    session, _events, interlocutor, coach = await open_practice(store)
    await session.close()
    assert interlocutor.closed and coach.closed
    assert store.get_session(session.session_id)["ended_at"] is not None


async def test_json_fix_retry_is_not_interleaved_with_next_turn(store):
    events: list[dict] = []

    async def emit(event: dict) -> None:
        events.append(event)

    responder = ScriptedResponder(coach_replies=["esto no es json", VALID_FEEDBACK, VALID_FEEDBACK])
    brain = SlowBrain(responder)
    session = await PracticeSession.start(CONFIG, brain, FakeSTT(), FakeTTS(), store, emit)
    _interlocutor, coach = brain.sessions
    await session.handle_turn(speech_wav())
    await session.handle_turn(speech_wav())
    await session.close()
    assert coach.sent[1] == FIX_JSON_MESSAGE
    assert coach.sent[0].startswith("USER TURN")
    assert coach.sent[2].startswith("USER TURN")
    transcripts = [e["turn_id"] for e in events if e["type"] == "transcript"]
    feedbacks = [e for e in events if e["type"] == "feedback"]
    assert [e["turn_id"] for e in feedbacks] == transcripts
    assert all(e["feedback"] is not None for e in feedbacks)


async def test_start_failure_closes_brains_and_ends_session(store):
    class BrokenTTS:
        def synthesize_timed(self, text: str):
            raise RuntimeError("tts roto")

    async def emit(event: dict) -> None:
        pass

    brain = FakeBrain(ScriptedResponder())
    with pytest.raises(RuntimeError):
        await PracticeSession.start(CONFIG, brain, FakeSTT(), BrokenTTS(), store, emit)
    assert len(brain.sessions) == 2
    assert all(s.closed for s in brain.sessions)
    assert store.get_session(1)["ended_at"] is not None


@pytest.mark.parametrize("topic, line, expected", [
    ("league of legends esports conversation",
     "Hey, how's it going? So I heard you're into League esports—do you follow any particular teams or regions, like LEC, LCK, or any of that?",
     ["league", "legends", "esports", "League", "LEC", "LCK"]),
    ("", "Oh nice, so Furia pulled off a surprise win against Cold Knight—that's cool! Are you more into watching LCK?",
     ["Furia", "Cold", "Knight", "LCK"]),
    ("remote work", "Hi! How's your day going?", ["remote", "work"]),
    ("", "", []),
    ("", "I played 3 games with T1", ["3", "T1"]),
    ("work work", "Work is Work", ["work", "Work"]),
])
def test_extract_vocabulary(topic, line, expected):
    assert extract_vocabulary(topic, line) == expected


def test_extract_vocabulary_is_capped():
    topic = " ".join(f"word{i}" for i in range(50))
    assert len(extract_vocabulary(topic, "")) == MAX_VOCABULARY


async def test_first_turn_gets_topic_vocabulary(store):
    stt = FakeSTT()
    session, *_ = await open_practice(store, stt=stt)
    await session.handle_turn(speech_wav())
    await session.close()
    assert stt.vocabulary_seen[0] == ["remote", "work"]


async def test_retry_vocabulary_comes_from_the_retried_question(store, monkeypatch):
    calls = []

    def spy(topic, partner_line, seed=()):
        calls.append((topic, partner_line))
        return []

    monkeypatch.setattr("app.coach.practice.extract_vocabulary", spy)
    session, *_ = await open_practice(store)
    await session.handle_turn(speech_wav())
    await session.handle_turn(speech_wav(), retry=True)
    await session.close()
    assert calls[1] == ("remote work", "Hi! How's your day going?")
    assert all("Nice! Tell me more." not in line for _topic, line in calls)


async def test_normal_turn_stores_latency_and_retry_does_not(store):
    session, events, *_ = await open_practice(store)
    await session.handle_turn(speech_wav())
    await session.handle_turn(speech_wav(), retry=True)
    await session.close()
    first, retry = [e["turn_id"] for e in events if e["type"] == "transcript"]
    latency = store.get_turn(first)["latency_s"]
    assert isinstance(latency, float) and latency > 0
    assert store.get_turn(retry)["latency_s"] is None


def test_fluency_line_for_the_coach_includes_speaking_time():
    fluency = Fluency(wpm=110.4, speaking_time=62.4, word_count=114, long_pauses=[], fillers={"um": 2})
    assert format_fluency(fluency) == "62 s speaking, 110 words/min, 0 long pauses, fillers: um×2"


def test_extract_vocabulary_appends_the_seed_after_topic_and_partner_line():
    assert extract_vocabulary("backend", "Tell me about Kafka at Acme.", ("AWS", "Kafka")) == ["backend", "Kafka", "Acme", "AWS"]


def test_proper_terms_finds_names_acronyms_and_digits():
    assert proper_terms("We use Kafka. Python and AWS on 3 teams.") == ["Kafka", "AWS", "3"]


async def test_vocabulary_seed_reaches_whisper(store):
    stt = FakeSTT()
    session, *_ = await open_practice(store, stt=stt, config=make_config(vocabulary_seed=("Kafka", "PostgreSQL")))
    await session.handle_turn(speech_wav())
    await session.close()
    assert stt.vocabulary_seen[0] == ["remote", "work", "Kafka", "PostgreSQL"]


async def test_start_opens_each_role_with_the_prompt_from_the_config(store):
    config = make_config(interlocutor_prompt="PROMPT DEL INTERLOCUTOR", coach_prompt="You are a spoken English coach. PROMPT DEL COACH")
    session, _events, interlocutor, coach = await open_practice(store, config=config)
    assert interlocutor.system_prompt == "PROMPT DEL INTERLOCUTOR"
    assert coach.system_prompt == "You are a spoken English coach. PROMPT DEL COACH"
    await session.close()


def report_messages(coach) -> list[str]:
    return [m for m in coach.sent if m.startswith(REPORT_HEADER)]


async def test_interview_counts_answers_wraps_up_and_reports(store):
    session, events, interlocutor, coach = await open_practice(store, config=INTERVIEW)
    events.clear()
    await session.handle_turn(speech_wav())
    assert [e for e in events if e["type"] == "progress"] == [{"type": "progress", "answered": 1, "total": 2}]
    assert interlocutor.sent[-1] == f"[ANSWER 1/2] {TEXT}"
    assert not session.done

    await session.handle_turn(speech_wav())
    assert interlocutor.sent[-1] == f"[ANSWER 2/2] {TEXT}\n\n{WRAP_UP_TOKEN}"
    assert session.done
    assert [e["answered"] for e in events if e["type"] == "progress"] == [1, 2]
    order = kinds(events)
    closing_audio = len(order) - 1 - order[::-1].index("reply_audio")
    assert closing_audio < order.index("report_pending") < order.index("report")
    assert order.count("feedback") == 2
    assert max(i for i, kind in enumerate(order) if kind == "feedback") < order.index("report")
    report = next(e for e in events if e["type"] == "report")
    assert report["report"]["overall"] == json.loads(VALID_REPORT)["overall"]
    assert "error" not in report
    [message] = report_messages(coach)
    assert "Hi! How's your day going?" in message and "Nice! Tell me more." in message
    assert "since two years → for two years" in message and "Se entiende bien." in message
    assert coach.timeouts[coach.sent.index(message)] == REPORT_TIMEOUT_S
    assert json.loads(store.get_session(session.session_id)["report_json"]) == report["report"]

    sent_before = (list(interlocutor.sent), list(coach.sent))
    events.clear()
    await session.handle_turn(speech_wav())
    assert events == [{"type": "error", "message": INTERVIEW_OVER_MESSAGE}]
    assert (interlocutor.sent, coach.sent) == sent_before
    await session.close()


async def test_retry_does_not_use_up_a_question_and_the_report_uses_the_last_attempt(store):
    stt = SequenceSTT(["I work in backend since two years", "I have worked in backend for two years", "I enjoy teamwork"])
    session, events, interlocutor, coach = await open_practice(store, stt=stt, config=INTERVIEW)
    await session.handle_turn(speech_wav())
    await session.handle_turn(speech_wav(), retry=True)
    assert [e["answered"] for e in events if e["type"] == "progress"] == [1]
    assert not session.done
    await session.handle_turn(speech_wav())
    assert [e["answered"] for e in events if e["type"] == "progress"] == [1, 2]
    assert interlocutor.sent[-1] == f"[ANSWER 2/2] I enjoy teamwork\n\n{WRAP_UP_TOKEN}"
    [message] = report_messages(coach)
    assert "I have worked in backend for two years" in message
    assert "I work in backend since two years" not in message
    assert "I enjoy teamwork" in message
    assert message.count("QUESTION ") == 2
    await session.close()


async def test_finish_after_one_answer_reports_on_what_there_is(store):
    session, events, _interlocutor, coach = await open_practice(store, config=make_interview(5))
    await session.handle_turn(speech_wav())
    assert not session.done
    await session.finish()
    report = next(e for e in events if e["type"] == "report")
    assert report["report"] is not None
    [message] = report_messages(coach)
    assert "QUESTION 1:" in message and "QUESTION 2:" not in message
    assert session.done
    await session.close()


async def test_finish_is_idempotent(store):
    session, events, _interlocutor, coach = await open_practice(store, config=make_interview(5))
    await session.handle_turn(speech_wav())
    await session.finish()
    sent = len(coach.sent)
    await session.finish()
    assert kinds(events).count("report_pending") == 1
    assert kinds(events).count("report") == 1
    assert len(coach.sent) == sent
    await session.close()


async def test_finish_without_answers_has_no_report(store):
    session, events, _interlocutor, coach = await open_practice(store, config=INTERVIEW)
    await session.handle_turn(silence_wav())  # silence does not count as an answer
    events.clear()
    await session.finish()
    assert events == [{"type": "practice_words", "words": []}]  # no report, but the list is always emitted
    assert coach.sent == []
    assert not session.done
    assert store.get_session(session.session_id)["report_json"] is None
    await session.close()


async def test_interview_report_with_the_bank_sends_the_titles(store):
    data = json.loads(VALID_REPORT)
    data["questions"][0].update(story="Inventada", better_story="Sincronización sin conexión")
    responder = ScriptedResponder(report_replies=[json.dumps(data)])
    config = make_interview(1, story_titles=("Sincronización sin conexión",))
    session, events, _interlocutor, coach = await open_practice(store, responder, config=config)
    await session.handle_turn(speech_wav())
    [message] = report_messages(coach)
    assert '"Sincronización sin conexión"' in message and '"better_story"' in message
    question = next(e for e in events if e["type"] == "report")["report"]["questions"][0]
    assert (question["story"], question["better_story"], question["warnings"]) == (None, "Sincronización sin conexión", [])
    await session.close()


async def test_invalid_report_is_retried_once(store):
    responder = ScriptedResponder(report_replies=["esto no es un informe", VALID_REPORT])
    session, events, _interlocutor, coach = await open_practice(store, responder, config=make_interview(1))
    await session.handle_turn(speech_wav())
    report = next(e for e in events if e["type"] == "report")
    assert report["report"] is not None
    assert coach.sent[-1] == FIX_REPORT_MESSAGE
    assert coach.timeouts[-1] == REPORT_TIMEOUT_S
    await session.close()


async def test_invalid_report_twice_emits_a_spanish_error_and_keeps_the_feedback(store):
    responder = ScriptedResponder(report_replies=["nada", "tampoco"])
    session, events, _interlocutor, _coach = await open_practice(store, responder, config=make_interview(1))
    await session.handle_turn(speech_wav())
    report = next(e for e in events if e["type"] == "report")
    assert report["report"] is None
    assert "invalid format twice" in report["error"]
    assert any(e["type"] == "feedback" and e["feedback"] is not None for e in events)
    assert store.get_session(session.session_id)["report_json"] is None
    assert session.done
    await session.close()


async def test_coach_down_for_the_report_emits_a_spanish_error(store):
    responder = ScriptedResponder(report_error=True)
    session, events, *_ = await open_practice(store, responder, config=make_interview(1))
    await session.handle_turn(speech_wav())
    report = next(e for e in events if e["type"] == "report")
    assert report["report"] is None
    assert "Could not generate the report" in report["error"] and "Usage limit reached" in report["error"]
    await session.close()


async def test_interlocutor_failure_on_the_last_answer_still_closes_with_a_report(store):
    responder = ScriptedResponder(interlocutor_error=True)
    session, events, *_ = await open_practice(store, responder, config=make_interview(1))
    await session.handle_turn(speech_wav())
    assert "error" in kinds(events)
    assert session.done
    assert next(e for e in events if e["type"] == "report")["report"] is not None
    await session.close()


async def test_conversation_has_no_progress_wrap_up_or_report(store):
    session, events, interlocutor, coach = await open_practice(store)
    await session.handle_turn(speech_wav())
    await session.handle_turn(speech_wav())
    await session.finish()
    await session.close()
    assert not {"progress", "report_pending", "report"} & set(kinds(events))
    assert all(WRAP_UP_TOKEN not in message for message in interlocutor.sent)
    assert report_messages(coach) == []
    assert not session.done


async def test_report_waits_for_the_last_answers_pending_feedback(store):
    last_feedback = json.dumps({**json.loads(VALID_FEEDBACK), "content": "Comentario de la ultima respuesta.",
                                "corrections": [{"yours": "ULTIMO ERROR", "correct": "ultima correccion", "natural": "x",
                                                 "why": "y", "category": "Grammar/ Prepositions"}]})
    responder = ScriptedResponder(coach_replies=[VALID_FEEDBACK, last_feedback])
    events: list[dict] = []

    async def emit(event: dict) -> None:
        events.append(event)

    brain = SlowBrain(responder, coach_delay=0.3)
    session = await PracticeSession.start(INTERVIEW, brain, FakeSTT(), FakeTTS(), store, emit)
    _interlocutor, coach = brain.sessions
    await session.handle_turn(speech_wav())
    await session.handle_turn(speech_wav())  # the last one: its analysis is still pending when finish() starts
    assert next(e for e in events if e["type"] == "report")["report"] is not None
    [message] = report_messages(coach)
    assert "ULTIMO ERROR → ultima correccion" in message and "Comentario de la ultima respuesta." in message
    assert "since two years → for two years" in message
    await session.close()


async def test_report_is_emitted_with_a_warning_when_saving_it_fails(store, monkeypatch):
    session, events, *_ = await open_practice(store, config=make_interview(1))

    def broken(*args, **kwargs):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(store, "set_session_report", broken)
    await session.handle_turn(speech_wav())
    report = next(e for e in events if e["type"] == "report")
    assert report["report"] is not None
    assert report["warning"] == "Could not save the report to the database."
    await session.close()


async def test_wrap_up_still_finishes_when_the_wrap_up_voice_fails(store):
    session, events, *_ = await open_practice(store, config=make_interview(1))

    class WrapUpBrokenTTS:
        def synthesize_timed(self, text: str) -> TimedSpeech:
            if text.startswith("Thanks, that's all"):
                raise RuntimeError("tts roto")
            return TimedSpeech(b"WAV", [])

    session._tts = WrapUpBrokenTTS()
    with pytest.raises(RuntimeError):
        await session.handle_turn(speech_wav())
    assert next(e for e in events if e["type"] == "report")["report"] is not None
    await session.close()


def lesson_messages(coach) -> list[str]:
    return [m for m in coach.sent if m.startswith(LESSON_RESULT_HEADER)]


def progress_values(events) -> list[int]:
    return [e["answered"] for e in events if e["type"] == "progress"]


@pytest.mark.parametrize("reply, expected", [
    (f"[REPEAT] {REPEATED_QUESTION}", (REPEATED_QUESTION, True)),
    ("  [REPEAT]Sure, I meant your strengths.", ("Sure, I meant your strengths.", True)),
    ("[ANSWER 2/3] Thanks! Why do you want this job?", ("Thanks! Why do you want this job?", False)),
    ("Great answer. [REPEAT]", ("Great answer.", False)),
    ("Nice! Tell me more.", ("Nice! Tell me more.", False)),
])
def test_control_tags_are_stripped_from_the_reply(reply, expected):
    assert strip_control_tags(reply) == expected


def test_split_avatar_tags_reads_face_and_move_and_cleans_the_text():
    assert split_avatar_tags("[face:teasing][move:nod] Oh really?", ("neutral", "teasing"), ("nod",)) == (
        "Oh really?", AvatarCue("teasing", "nod"))


def test_unknown_or_missing_tags_fall_back_to_neutral():
    faces, moves = ("neutral", "happy"), ("wave",)
    assert split_avatar_tags("[face:evil] Hi", faces, moves) == ("Hi", AvatarCue())
    assert split_avatar_tags("Hi", faces, moves) == ("Hi", AvatarCue("neutral", None))
    assert split_avatar_tags("[move:dance] Hi", faces, moves) == ("Hi", AvatarCue("neutral", None))
    assert split_avatar_tags("[face:happy] Hi", (), ()) == ("Hi", AvatarCue())  # without lists, never another face


def test_avatar_tags_anywhere_are_never_spoken():
    assert split_avatar_tags("Sure. [FACE:Happy] Let's go [move:wave]", ("neutral", "happy"), ("wave",)) == (
        "Sure. Let's go", AvatarCue("happy", "wave"))
    assert split_avatar_tags("[ face : happy ] [face:neutral] Hi", ("neutral", "happy"), ()) == (
        "Hi", AvatarCue("happy", None))


@pytest.mark.parametrize("reply, cue", [
    ("[face:very-happy] Hi", AvatarCue("neutral", None)),
    ("[face:happy, move:nod] Hi", AvatarCue("happy", None)),
    ("[face:happy2] Hi", AvatarCue("happy", None)),
    ("[face:] Hi", AvatarCue("neutral", None)),
    ("[face:Happy Face] Hi", AvatarCue("happy", None)),
    ("[move: nod!] Hi", AvatarCue("neutral", "nod")),
])
def test_malformed_tags_are_never_spoken(reply, cue):
    assert split_avatar_tags(reply, ("neutral", "happy"), ("nod",)) == ("Hi", cue)


async def test_face_tag_before_repeat_still_repeats(store):
    stt = SequenceSTT([REPEAT_TEXT, "I built a billing service in Go"])
    responder = ScriptedResponder(interlocutor_prefix="[face:curious] ")
    config = make_interview(3, faces=("neutral", "curious"))
    session, events, _interlocutor, _coach = await open_practice(store, responder=responder, stt=stt, config=config)
    await session.handle_turn(speech_wav())  # asks for the question to be repeated
    assert progress_values(events) == [1, 0]
    reply = [e for e in events if e["type"] == "reply_text"][-1]
    assert reply["text"] == REPEATED_QUESTION and reply["face"] == "curious"
    assert all("[" not in e["text"] for e in events if e["type"] == "reply_text")
    await session.close()


async def test_reply_events_carry_face_move_and_visemes(store):
    responder = ScriptedResponder(interlocutor_prefix="[face:happy][move:wave] ")
    config = make_config(faces=("neutral", "happy"), moves=("wave",))
    session, events, _interlocutor, _coach = await open_practice(store, responder=responder, config=config)
    await session.handle_turn(speech_wav())
    reply = [e for e in events if e["type"] == "reply_text"][-1]
    assert (reply["text"], reply["face"], reply["move"]) == ("Nice! Tell me more.", "happy", "wave")
    audio = [e for e in events if e["type"] == "reply_audio"][-1]
    assert audio["visemes"] == [[0.0, 0.1, "aa"]]
    turn = [e for e in events if e["type"] == "transcript"][-1]
    assert store.get_turn(turn["turn_id"])["reply_text"] == "Nice! Tell me more."
    await session.close()


async def test_opening_greeting_is_stripped_too(store):
    responder = ScriptedResponder(interlocutor_prefix="[face:happy] ")
    session, events, *_ = await open_practice(store, responder=responder, config=make_config(faces=("neutral", "happy")))
    greeting = next(e for e in events if e["type"] == "reply_text")
    assert (greeting["text"], greeting["face"], greeting["move"]) == ("Hi! How's your day going?", "happy", None)
    await session.close()


async def test_avatar_error_is_sent_after_session(store):
    session, events, *_ = await open_practice(store, config=make_config(avatar_error="avatar.yaml: roto"))
    errors = [i for i, e in enumerate(events) if e["type"] == "error"]
    assert [events[i]["message"] for i in errors] == ["avatar.yaml: roto"]
    assert errors[0] > kinds(events).index("session")
    await session.close()


async def test_session_event_carries_the_base_face(store):
    session, events, *_ = await open_practice(store, config=make_config(base_face="sweet"))
    assert next(e for e in events if e["type"] == "session")["base_face"] == "sweet"
    await session.close()


async def test_companion_error_is_sent_after_session(store):
    session, events, *_ = await open_practice(store, config=make_config(companion_error="character.yaml: broken"))
    errors = [i for i, e in enumerate(events) if e["type"] == "error"]
    assert [events[i]["message"] for i in errors] == ["character.yaml: broken"]
    assert errors[0] > kinds(events).index("session")
    await session.close()


async def test_answers_are_tagged_in_the_interview_and_the_lesson_but_not_in_the_conversation(store):
    assert answer_tag(4, 8) == "[ANSWER 4/8]"
    for config, prefix in ((make_interview(3), "[ANSWER 1/3] "), (LESSON, "[ANSWER 1/2] "), (CONFIG, "")):
        session, _events, interlocutor, _coach = await open_practice(store, config=config)
        await session.handle_turn(speech_wav())
        await session.close()
        assert interlocutor.sent[-1] == f"{prefix}{TEXT}"


async def test_repeat_request_does_not_use_up_a_question_and_is_never_heard_nor_reported(store):
    stt = SequenceSTT([REPEAT_TEXT, "I built a billing service in Go", "I had a conflict about the API design"])
    session, events, interlocutor, coach = await open_practice(store, stt=stt, config=INTERVIEW)
    await session.handle_turn(speech_wav())  # asks for the question to be repeated
    assert progress_values(events) == [1, 0]
    assert not session.done
    replies = [e["text"] for e in events if e["type"] == "reply_text"]
    assert replies[-1] == REPEATED_QUESTION
    last_audio = [e for e in events if e["type"] == "reply_audio"][-1]
    assert base64.b64decode(last_audio["audio_b64"]) == f"WAV:{REPEATED_QUESTION}".encode()
    repeat_turn = [e for e in events if e["type"] == "transcript"][-1]
    assert store.get_turn(repeat_turn["turn_id"])["reply_text"] == REPEATED_QUESTION

    await session.handle_turn(speech_wav())
    await session.handle_turn(speech_wav())
    assert interlocutor.sent[1:] == [
        f"[ANSWER 1/2] {REPEAT_TEXT}",
        "[ANSWER 1/2] I built a billing service in Go",
        f"[ANSWER 2/2] I had a conflict about the API design\n\n{WRAP_UP_TOKEN}",
    ]
    assert progress_values(events) == [1, 0, 1, 2]
    assert session.done
    assert all("[REPEAT]" not in e["text"] for e in events if e["type"] == "reply_text")
    assert kinds(events).count("feedback") == 3  # the repeat request also receives feedback on its English
    [message] = report_messages(coach)
    assert message.count("QUESTION ") == 2 and REPEAT_TEXT not in message
    assert f'QUESTION 1:\n"{REPEATED_QUESTION}"\nANSWER:\n"I built a billing service in Go"' in message
    await session.close()


async def test_retry_after_a_repeat_request_replaces_the_last_counted_answer(store):
    stt = SequenceSTT(["I work in backend since two years", REPEAT_TEXT, "I have worked in backend for two years",
                       "I enjoy teamwork"])
    session, events, interlocutor, coach = await open_practice(store, stt=stt, config=make_interview(3))
    await session.handle_turn(speech_wav())  # answer 1
    await session.handle_turn(speech_wav())  # asks to repeat question 2
    await session.handle_turn(speech_wav(), retry=True)  # retries answer 1
    retry = [e for e in events if e["type"] == "transcript"][-1]
    assert (retry["retry"], retry["attempt"]) == (True, 2)
    assert progress_values(events) == [1, 2, 1]
    await session.handle_turn(speech_wav())  # answer 2, to the repeated question
    assert interlocutor.sent[-1] == "[ANSWER 2/3] I enjoy teamwork"
    await session.finish()
    [retry_message] = [m for m in coach.sent if m.startswith("USER TURN") and "RETRY" in m]
    assert 'PREVIOUS INTERLOCUTOR TURN:\n"Hi! How\'s your day going?"' in retry_message
    assert 'Their previous attempt was:\n"I work in backend since two years"' in retry_message
    [message] = report_messages(coach)
    assert message.count("QUESTION ") == 2
    assert 'QUESTION 1:\n"Hi! How\'s your day going?"\nANSWER:\n"I have worked in backend for two years"' in message
    assert f'QUESTION 2:\n"{REPEATED_QUESTION}"\nANSWER:\n"I enjoy teamwork"' in message
    assert "I work in backend since two years" not in message and REPEAT_TEXT not in message
    await session.close()


async def test_lesson_runs_its_questions_and_ends_with_a_saved_result(store):
    session, events, interlocutor, coach = await open_practice(store, config=LESSON)
    await session.handle_turn(speech_wav())
    await session.handle_turn(speech_wav())
    assert interlocutor.sent[1:] == [f"[ANSWER 1/2] {TEXT}", f"[ANSWER 2/2] {TEXT}\n\n{WRAP_UP_TOKEN}"]
    assert session.done
    order = kinds(events)
    closing_audio = len(order) - 1 - order[::-1].index("reply_audio")
    assert closing_audio < order.index("lesson_result_pending") < order.index("lesson_result")
    assert not {"report_pending", "report"} & set(order)
    assert max(i for i, kind in enumerate(order) if kind == "feedback") < order.index("lesson_result")
    result = next(e for e in events if e["type"] == "lesson_result")
    assert result == {"type": "lesson_result", "result": json.loads(VALID_LESSON_RESULT)}
    [message] = lesson_messages(coach)
    assert '"Answer with STAR"' in message and message.count("QUESTION ") == 2
    assert coach.timeouts[coach.sent.index(message)] == LESSON_RESULT_TIMEOUT_S == 60.0  # result took 18 s in real E2E
    stat = store.lesson_stats()["star"]
    assert (stat.times_practiced, stat.last_score) == (1, 4)
    saved = json.loads(store.get_session(session.session_id)["report_json"])
    assert saved == {"lesson_id": "star", "card": json.loads(VALID_LESSON_CARD), "result": result["result"]}

    events.clear()
    await session.handle_turn(speech_wav())
    assert events == [{"type": "error", "message": LESSON_OVER_MESSAGE}]
    await session.close()


async def test_lesson_retry_does_not_use_up_a_question_and_the_result_uses_the_last_attempt(store):
    stt = SequenceSTT(["We had a deadline and I worked hard",
                       "We had a two-week deadline, so I split the work and we shipped on time",
                       "I disagreed with a teammate about the state library"])
    session, events, _interlocutor, coach = await open_practice(store, stt=stt, config=LESSON)
    await session.handle_turn(speech_wav())
    await session.handle_turn(speech_wav(), retry=True)
    assert progress_values(events) == [1]
    assert not session.done
    await session.handle_turn(speech_wav())
    assert session.done
    [message] = lesson_messages(coach)
    assert message.count("QUESTION ") == 2
    assert "we shipped on time" in message and "I worked hard" not in message
    assert "state library" in message
    await session.close()


async def test_repeat_request_in_a_lesson_is_left_out_of_the_result(store):
    stt = SequenceSTT([REPEAT_TEXT, "We had a two-week deadline", "I disagreed about the state library"])
    session, events, _interlocutor, coach = await open_practice(store, stt=stt, config=LESSON)
    for _ in range(3):
        await session.handle_turn(speech_wav())
    assert progress_values(events) == [1, 0, 1, 2]
    assert session.done
    [message] = lesson_messages(coach)
    assert message.count("QUESTION ") - message.count("BEFORE QUESTION ") == 2 and f'ASKED FOR CLARIFICATION: "{REPEAT_TEXT}"' in message
    await session.close()


async def test_finishing_a_lesson_after_one_answer_gives_a_result_with_what_there_is(store):
    session, events, _interlocutor, coach = await open_practice(store, config=make_lesson(3))
    await session.handle_turn(speech_wav())
    assert not session.done
    await session.finish()
    assert next(e for e in events if e["type"] == "lesson_result")["result"] is not None
    [message] = lesson_messages(coach)
    assert "QUESTION 1:" in message and "QUESTION 2:" not in message
    assert store.lesson_stats()["star"].times_practiced == 1
    assert session.done
    await session.close()


async def test_finishing_a_lesson_without_answers_has_no_result(store):
    # finish() only closes once: each case needs its own session.
    for turns in (0, 1):  # no turns at all, or only asking to repeat the question (does not count either)
        session, events, _interlocutor, coach = await open_practice(store, stt=FakeSTT(REPEAT_TEXT), config=LESSON)
        for _ in range(turns):
            await session.handle_turn(speech_wav())
        await session.finish()
        await session.close()
        assert not {"lesson_result_pending", "lesson_result"} & set(kinds(events))
        # Without result or pronunciation, finish() does not wait for the Coach: turn feedback may arrive later.
        assert [e for e in events if e["type"] == "practice_words"] == [{"type": "practice_words", "words": []}]
        assert lesson_messages(coach) == []
        assert store.get_session(session.session_id)["report_json"] is None
        assert not session.done
    assert store.lesson_stats() == {}


async def test_invalid_lesson_result_is_retried_once(store):
    responder = ScriptedResponder(result_replies=["esto no es un resultado", VALID_LESSON_RESULT])
    session, events, _interlocutor, coach = await open_practice(store, responder, config=make_lesson(1))
    await session.handle_turn(speech_wav())
    assert next(e for e in events if e["type"] == "lesson_result")["result"]["score"] == 4
    assert coach.sent[-1] == FIX_LESSON_MESSAGE
    await session.close()


async def test_invalid_lesson_result_twice_emits_a_spanish_error_and_keeps_the_feedback(store):
    responder = ScriptedResponder(result_replies=["nada", "tampoco"])
    session, events, _interlocutor, _coach = await open_practice(store, responder, config=make_lesson(1))
    await session.handle_turn(speech_wav())
    result = next(e for e in events if e["type"] == "lesson_result")
    assert result["result"] is None
    assert "invalid format twice" in result["error"]
    assert any(e["type"] == "feedback" and e["feedback"] is not None for e in events)
    assert store.lesson_stats() == {}
    assert store.get_session(session.session_id)["report_json"] is None
    await session.close()


async def test_coach_down_for_the_lesson_result_emits_a_spanish_error(store):
    session, events, *_ = await open_practice(store, ScriptedResponder(result_error=True), config=make_lesson(1))
    await session.handle_turn(speech_wav())
    result = next(e for e in events if e["type"] == "lesson_result")
    assert result["result"] is None
    assert "Could not evaluate the lesson" in result["error"] and "Usage limit reached" in result["error"]
    assert store.lesson_stats() == {}
    await session.close()


async def test_lesson_missing_from_the_curriculum_gets_a_spanish_error(store):
    session, events, _interlocutor, coach = await open_practice(store, config=make_lesson(1, lesson_id="borrada"))
    await session.handle_turn(speech_wav())
    result = next(e for e in events if e["type"] == "lesson_result")
    assert result["result"] is None and "Unknown lesson: borrada" in result["error"]
    assert lesson_messages(coach) == []
    assert store.lesson_stats() == {}
    await session.close()


async def test_lesson_result_is_emitted_with_a_warning_when_saving_it_fails(store, monkeypatch):
    session, events, *_ = await open_practice(store, config=make_lesson(1))

    def broken(*args, **kwargs):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(store, "record_lesson_result", broken)
    await session.handle_turn(speech_wav())
    result = next(e for e in events if e["type"] == "lesson_result")
    assert result["result"] is not None
    assert result["warning"] == "Could not save the lesson result to the database."
    await session.close()


async def test_repeat_on_the_last_question_does_not_close_the_interview(store):
    stt = SequenceSTT(["I built a billing service in Go", REPEAT_TEXT, "I had a conflict about the API design"])
    session, events, interlocutor, coach = await open_practice(store, stt=stt, config=INTERVIEW)
    await session.handle_turn(speech_wav())
    await session.handle_turn(speech_wav())  # asks to repeat the last question
    assert interlocutor.sent[-1] == f"[ANSWER 2/2] {REPEAT_TEXT}\n\n{WRAP_UP_TOKEN}"
    assert not {"report_pending", "report"} & set(kinds(events))
    assert not session.done
    assert progress_values(events) == [1, 2, 1]
    assert [e["text"] for e in events if e["type"] == "reply_text"][-1] == REPEATED_QUESTION
    await session.handle_turn(speech_wav())
    assert interlocutor.sent[-1] == f"[ANSWER 2/2] I had a conflict about the API design\n\n{WRAP_UP_TOKEN}"
    assert session.done and progress_values(events) == [1, 2, 1, 2]
    [message] = report_messages(coach)
    assert message.count("QUESTION ") == 2 and REPEAT_TEXT not in message
    assert "I had a conflict about the API design" in message
    await session.close()


async def test_repeat_on_the_last_question_does_not_close_the_lesson(store):
    stt = SequenceSTT(["We had a two-week deadline", REPEAT_TEXT, "I disagreed about the state library"])
    session, events, _interlocutor, coach = await open_practice(store, stt=stt, config=LESSON)
    await session.handle_turn(speech_wav())
    await session.handle_turn(speech_wav())
    assert not {"lesson_result_pending", "lesson_result"} & set(kinds(events))
    assert not session.done and progress_values(events) == [1, 2, 1]
    await session.handle_turn(speech_wav())
    assert session.done
    assert next(e for e in events if e["type"] == "lesson_result")["result"] is not None
    [message] = lesson_messages(coach)
    assert message.count("QUESTION ") - message.count("BEFORE QUESTION ") == 2 and f'ASKED FOR CLARIFICATION: "{REPEAT_TEXT}"' in message
    await session.close()


def make_story_round(store, level: int = 1):
    """A project and an approved story in the test store, with that level, and its round config."""
    story = approved_story(store, level=level)
    config, _event = story_config(Settings(interlocutor_model="haiku", coach_model="sonnet"), store, story.id)
    return config


def story_messages(coach) -> list[str]:
    return [m for m in coach.sent if m.startswith(STORY_RESULT_HEADER)]


async def test_story_round_runs_story_and_follow_up_and_ends_with_a_saved_result(store):
    config = make_story_round(store, level=1)
    session, events, interlocutor, coach = await open_practice(store, config=config)
    assert session.help_opened is False
    await session.handle_turn(speech_wav())  # the story telling
    assert not session.done
    await session.handle_turn(speech_wav())  # the single follow-up at level 1: closes automatically
    assert interlocutor.sent[1:] == [f"[ANSWER 1/2] {TEXT}", f"[ANSWER 2/2] {TEXT}\n\n{WRAP_UP_TOKEN}"]
    assert session.done and progress_values(events) == [1, 2]
    order = kinds(events)
    closing_audio = len(order) - 1 - order[::-1].index("reply_audio")
    assert closing_audio < order.index("story_result_pending") < order.index("story_result") < order.index(
        "practice_words")
    assert not {"report_pending", "report", "lesson_result_pending", "lesson_result"} & set(order)
    assert max(i for i, kind in enumerate(order) if kind == "feedback") < order.index("story_result")
    result = next(e for e in events if e["type"] == "story_result")
    assert result == {"type": "story_result", "result": json.loads(VALID_STORY_RESULT),
                      "level": {"before": 1, "after": 3, "delta": 2, "help_opened": False}}
    [message] = story_messages(coach)
    assert coach.timeouts[coach.sent.index(message)] == STORY_RESULT_TIMEOUT_S == 60.0
    assert "TELLING. INTERVIEWER QUESTION:" in message and "FOLLOW-UP 1:" in message
    assert json.loads(VALID_STORY_DRAFT)["english"] in message  # the prepared version, for comparison
    saved = json.loads(store.get_session(session.session_id)["report_json"])
    assert saved == {"story_id": config.story_id, "question": config.story_question, "help": "full",
                     "help_opened": False, "result": result["result"], "level": result["level"]}
    assert store.get_session(session.session_id)["mode"] == "story"
    story = store.get_story(config.story_id)
    assert (story.level, story.rounds, story.last_score) == (3, 1, 4)

    events.clear()
    await session.handle_turn(speech_wav())
    assert events == [{"type": "error", "message": STORY_OVER_MESSAGE}]
    await session.close()


async def test_opening_the_help_halves_the_gain(store):
    config = make_story_round(store, level=8)
    assert (config.max_answers, config.story_help) == (3, "cues")
    session, events, interlocutor, coach = await open_practice(store, config=config)
    await session.handle_turn(speech_wav())
    session.mark_help_opened()
    session.mark_help_opened()  # doesn't matter how many times it's opened
    await session.handle_turn(speech_wav())
    await session.handle_turn(speech_wav())
    assert interlocutor.sent[-1] == f"[ANSWER 3/3] {TEXT}\n\n{WRAP_UP_TOKEN}"
    result = next(e for e in events if e["type"] == "story_result")
    assert result["level"] == {"before": 8, "after": 9, "delta": 1, "help_opened": True}
    [message] = story_messages(coach)
    assert 'opened "show points"' in message and "did not open" not in message
    assert json.loads(store.get_session(session.session_id)["report_json"])["help_opened"] is True
    await session.close()


async def test_help_opened_is_ignored_with_the_full_help(store):
    session, events, *_ = await open_practice(store, config=make_story_round(store, level=1))
    session.mark_help_opened()
    assert session.help_opened is False
    await session.handle_turn(speech_wav())
    await session.handle_turn(speech_wav())
    assert next(e for e in events if e["type"] == "story_result")["level"]["delta"] == 2
    await session.close()

    # With help removed, opening it after finishing the round does not count either.
    session, events, *_ = await open_practice(store, config=make_story_round(store, level=15))
    for _ in range(3):
        await session.handle_turn(speech_wav())
    session.mark_help_opened()
    assert session.help_opened is False
    assert next(e for e in events if e["type"] == "story_result")["level"]["help_opened"] is False
    await session.close()


async def test_retry_and_repeat_work_in_a_story_round(store):
    stt = SequenceSTT(["We had a sync problem", "The worker nodes stopped syncing without a network, so I cached the catalog",
                       REPEAT_TEXT, "With fifty nodes I would refresh the catalog in the background"])
    session, events, interlocutor, coach = await open_practice(store, stt=stt, config=make_story_round(store))
    await session.handle_turn(speech_wav())
    await session.handle_turn(speech_wav(), retry=True)  # retrying the story does not consume the follow-up
    assert progress_values(events) == [1] and not session.done
    await session.handle_turn(speech_wav())  # asks to repeat the follow-up: does not count or close
    assert progress_values(events) == [1, 2, 1] and not session.done
    assert not {"story_result_pending", "story_result"} & set(kinds(events))
    await session.handle_turn(speech_wav())
    assert session.done and progress_values(events) == [1, 2, 1, 2]
    assert interlocutor.sent[1:] == [
        "[ANSWER 1/2] We had a sync problem",
        f"[ANSWER 2/2] {REPEAT_TEXT}\n\n{WRAP_UP_TOKEN}",
        f"[ANSWER 2/2] With fifty nodes I would refresh the catalog in the background\n\n{WRAP_UP_TOKEN}",
    ]
    [message] = story_messages(coach)
    assert 'ANSWER:\n"The worker nodes stopped syncing without a network, so I cached the catalog"' in message
    assert "We had a sync problem" not in message
    assert f'BEFORE FOLLOW-UP 1 THEY ASKED FOR CLARIFICATION: "{REPEAT_TEXT}"' in message
    assert f'FOLLOW-UP 1:\n"{REPEATED_QUESTION}"\nANSWER:\n"With fifty nodes' in message
    assert next(e for e in events if e["type"] == "story_result")["result"] is not None
    await session.close()


async def test_invalid_story_result_is_retried_once(store):
    responder = ScriptedResponder(story_result_replies=["esto no es un resultado", VALID_STORY_RESULT])
    session, events, _interlocutor, coach = await open_practice(store, responder, config=make_story_round(store))
    for _ in range(2):
        await session.handle_turn(speech_wav())
    assert next(e for e in events if e["type"] == "story_result")["result"]["score"] == 4
    assert coach.sent[-1] == FIX_STORY_RESULT_MESSAGE and coach.timeouts[-1] == STORY_RESULT_TIMEOUT_S
    await session.close()


async def test_invalid_story_result_twice_emits_a_spanish_error_and_keeps_the_level(store):
    config = make_story_round(store)
    responder = ScriptedResponder(story_result_replies=["nada", "tampoco"])
    session, events, _interlocutor, coach = await open_practice(store, responder, config=config)
    for _ in range(2):
        await session.handle_turn(speech_wav())
    result = next(e for e in events if e["type"] == "story_result")
    assert result["result"] is None and "level" not in result
    assert result["error"] == ("The coach returned the story result in an invalid format twice. "
                               "You still have feedback for each answer below.")
    assert coach.sent[-1] == FIX_STORY_RESULT_MESSAGE
    assert any(e["type"] == "feedback" and e["feedback"] is not None for e in events)
    story = store.get_story(config.story_id)
    assert (story.level, story.rounds) == (1, 0)
    assert store.get_session(session.session_id)["report_json"] is None
    assert kinds(events)[-1] == "practice_words"
    await session.close()


async def test_coach_down_for_the_story_result_emits_a_spanish_error(store):
    config = make_story_round(store)
    session, events, *_ = await open_practice(store, ScriptedResponder(story_result_error=True), config=config)
    for _ in range(2):
        await session.handle_turn(speech_wav())
    result = next(e for e in events if e["type"] == "story_result")
    assert result["result"] is None
    assert "Could not evaluate the round" in result["error"] and "Usage limit reached" in result["error"]
    assert store.get_story(config.story_id).level == 1
    await session.close()


async def test_story_removed_during_the_round_gives_a_spanish_error_result(store):
    config = make_story_round(store)
    session, events, _interlocutor, coach = await open_practice(store, config=config)
    await session.handle_turn(speech_wav())
    store.remove_story(config.story_id)
    await session.handle_turn(speech_wav())  # the last one: closes automatically without raising
    assert session.done
    result = next(e for e in events if e["type"] == "story_result")
    assert result == {"type": "story_result", "result": None,
                      "error": "The story no longer exists; could not evaluate the round."}
    assert story_messages(coach) == []  # Claude was not called
    order = kinds(events)
    assert order.index("story_result_pending") < order.index("story_result") < order.index("practice_words")
    assert store.get_session(session.session_id)["report_json"] is None
    await session.close()


async def test_story_result_is_emitted_with_a_warning_and_no_level_when_saving_it_fails(store, monkeypatch):
    config = make_story_round(store)
    session, events, *_ = await open_practice(store, config=config)

    def broken(*args, **kwargs):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(store, "record_story_round", broken)
    for _ in range(2):
        await session.handle_turn(speech_wav())
    result = next(e for e in events if e["type"] == "story_result")
    assert result["result"] is not None and "level" not in result
    assert result["warning"] == "Could not save the story result to the database."
    await session.close()


async def test_story_round_finished_without_answers_has_no_result(store):
    for turns in (0, 1):  # no turns at all, or only asking to repeat the question (does not count either)
        config = make_story_round(store)
        session, events, _interlocutor, coach = await open_practice(store, stt=FakeSTT(REPEAT_TEXT), config=config)
        for _ in range(turns):
            await session.handle_turn(speech_wav())
        await session.finish()
        await session.close()
        assert not {"story_result_pending", "story_result"} & set(kinds(events))
        assert [e for e in events if e["type"] == "practice_words"] == [{"type": "practice_words", "words": []}]
        assert story_messages(coach) == []
        assert store.get_session(session.session_id)["report_json"] is None
        story = store.get_story(config.story_id)
        assert (story.level, story.rounds) == (1, 0)


async def test_finishing_a_story_round_after_the_story_gives_a_result(store):
    config = make_story_round(store, level=8)
    session, events, _interlocutor, coach = await open_practice(store, config=config)
    await session.handle_turn(speech_wav())
    await session.finish()  # Finishing after the story: evaluated with what is available
    result = next(e for e in events if e["type"] == "story_result")
    assert result["result"] is not None and result["level"]["delta"] == 2
    [message] = story_messages(coach)
    assert "TELLING. INTERVIEWER QUESTION:" in message and "FOLLOW-UP" not in message
    assert session.done
    await session.close()


async def test_retry_after_repeat_after_retry_keeps_the_attempt_count(store):
    stt = SequenceSTT(["I work in backend since two years", "I work in backend for two years", REPEAT_TEXT,
                       "I have worked in backend for two years"])
    session, events, _interlocutor, coach = await open_practice(store, stt=stt, config=make_interview(3))
    await session.handle_turn(speech_wav())
    await session.handle_turn(speech_wav(), retry=True)  # attempt 2
    await session.handle_turn(speech_wav())  # asks to repeat
    await session.handle_turn(speech_wav(), retry=True)  # back to answer 1: attempt 3
    retry = [e for e in events if e["type"] == "transcript"][-1]
    assert (retry["retry"], retry["attempt"]) == (True, 3)
    await session.finish()
    [retry_message] = [m for m in coach.sent if "RETRY" in m and "have worked in backend" in m]
    assert 'Their previous attempt was:\n"I work in backend for two years"' in retry_message
    await session.close()


async def test_repeat_tag_in_conversation_is_stripped_but_does_not_uncount(store):
    stt = SequenceSTT(["I like remote work", "I like remote work a lot", "Could you repeat the question?"])
    session, events, interlocutor, coach = await open_practice(store, stt=stt)
    await session.handle_turn(speech_wav())
    await session.handle_turn(speech_wav(), retry=True)
    await session.handle_turn(speech_wav())  # the Interlocutor replies with [REPEAT]
    assert session.answers == 2
    assert all("[REPEAT]" not in e["text"] for e in events if e["type"] == "reply_text")
    last_audio = [e for e in events if e["type"] == "reply_audio"][-1]
    assert base64.b64decode(last_audio["audio_b64"]) == f"WAV:{REPEATED_QUESTION}".encode()
    assert "progress" not in kinds(events)
    stt._texts.append("I like remote work very much")
    await session.handle_turn(speech_wav(), retry=True)
    retry = [e for e in events if e["type"] == "transcript"][-1]
    assert (retry["retry"], retry["attempt"]) == (True, 2)
    await session.close()  # waits for the retry analysis
    [last] = [m for m in coach.sent if "very much" in m]
    assert 'Their previous attempt was:\n"Could you repeat the question?"' in last


def words_with_probs(*pairs: tuple[str, float]) -> list[Word]:
    return [Word(text, i * 0.5, i * 0.5 + 0.4, prob) for i, (text, prob) in enumerate(pairs)]


def test_doubtful_indices_skip_fillers_punctuation_and_confident_words():
    words = words_with_probs(("uh", 0.03), ("environment", 0.22), ("PHP,", 0.30), ("React", 0.46), ("-", 0.10), ("the", 0.95))
    assert DOUBTFUL_PROB == 0.4
    assert doubtful_indices(words) == [1, 2]


def test_format_doubtful_quotes_each_word_with_its_context():
    words = words_with_probs(("I", 0.9), ("led", 0.9), ("back", 0.9), ("environment", 0.22), ("integrations,", 0.9),
                             ("in", 0.9), ("Go.", 0.9), ("Kafka", 0.1))
    assert format_doubtful(words, [3]) == '- "environment" in "…led back environment integrations, in…"'
    assert format_doubtful(words, [0, 7]) == '- "I" in "…I led back…"\n- "Kafka" in "…in Go. Kafka…"'
    assert format_doubtful(words, []) == ""
    edge = words_with_probs(("Environment,", 0.2), ("is", 0.9), ("big", 0.9), ("now", 0.9))
    assert format_doubtful(edge, [0]) == '- "Environment" in "…Environment, is big…"'


def test_coach_message_lists_doubtful_words_only_when_there_are_some():
    fluency = Fluency(wpm=100.0, speaking_time=10.0, word_count=10, long_pauses=[], fillers={})
    plain = build_coach_message("hello", "Hi", fluency, "before")
    assert "DOUBTFUL WORDS" not in plain
    assert plain == build_coach_message("hello", "Hi", fluency, "before", doubtful="")
    line = '- "environment" in "…led back environment integrations…"'
    message = build_coach_message("hello", "Hi", fluency, "before", doubtful=line)
    header = ("DOUBTFUL WORDS (speech recognition is unsure about these; they may be Whisper errors, "
              "not the student's):\n" + line)
    assert header in message
    assert message.index("FLUENCY:") < message.index("DOUBTFUL WORDS") < message.index("RETRY")


async def test_turn_emits_doubtful_indices_and_the_coach_gets_them(store):
    stt = FakeSTT("I led back environment integrations", probs=[0.9, 0.9, 0.9, 0.22, 0.9])
    session, events, _interlocutor, coach = await open_practice(store, stt=stt)
    await session.handle_turn(speech_wav())
    await session.close()
    assert next(e for e in events if e["type"] == "transcript")["doubtful"] == [3]
    assert "DOUBTFUL WORDS" in coach.sent[0]
    assert '- "environment" in "…led back environment integrations…"' in coach.sent[0]
    clean_session, clean_events, _i, clean_coach = await open_practice(store)
    await clean_session.handle_turn(speech_wav())
    await clean_session.close()
    assert next(e for e in clean_events if e["type"] == "transcript")["doubtful"] == []
    assert "DOUBTFUL WORDS" not in clean_coach.sent[0]


async def test_report_lists_the_doubtful_words_of_the_last_attempt(store):
    stt = SequenceSTT(["I work in TatsMine", "I work in backend", "I enjoy teamwork"],
                      probs=[[0.9, 0.9, 0.9, 0.1], [0.9, 0.9, 0.9, 0.9], [0.9, 0.9, 0.3]])
    session, _events, _interlocutor, coach = await open_practice(store, stt=stt, config=INTERVIEW)
    await session.handle_turn(speech_wav())
    await session.handle_turn(speech_wav(), retry=True)
    await session.handle_turn(speech_wav())
    [message] = report_messages(coach)
    assert "TatsMine" not in message
    assert message.count("Doubtful recognition words") == 1
    assert "(may be Whisper errors, not the candidate's): teamwork." in message
    await session.close()


# --- Measured pronunciation in the turn (Phase 3) ---

PRON_TEXT = "I think the data is very good"
SAID_WELL = ["aɪ", "θ ɪ ŋ k", "ð ə", "d eɪ ɾ ə", "ɪ z", "v ɛ ɹ iː", "ɡ ʊ d"]
SAID_TINK_BERY = ["aɪ", "t ɪ ŋ k", "ð ə", "d eɪ ɾ ə", "ɪ z", "b ɛ ɹ i", "ɡ ʊ d"]  # th and v_b
STREET_TEXT = "I have street data with raw json"
SAID_STREET = ["aɪ", "h æ v", "s t ɹ iː t", "d eɪ ɾ ə", "w ɪ ð", "ɹ oʊ", "dʒ eɪ s ɑː n"]


def spoken(text: str, said: list[str]):
    """Phonemes for a FakeSTT turn, distributed within each word's time window."""
    return timed_phones(FakeSTT(text).transcribe(None).words, said)


def feedback_events(events) -> list[dict]:
    return [e for e in events if e["type"] == "feedback"]


async def settle(session) -> None:
    """Waits for pending analyses (Coach and pronunciation) to finish without closing the session."""
    await asyncio.gather(*list(session._pending))


def attempts(tmp_path) -> list[tuple[str, int, int]]:
    with sqlite3.connect(tmp_path / "app.db") as conn:
        return conn.execute("SELECT source, ok, delta FROM pron_attempts ORDER BY id").fetchall()


def test_format_pronunciation_lines_and_empty():
    catalog = load_catalog()
    assert format_pronunciation(TurnPronunciation((), (), ()), catalog) == ""
    david = PronunciationIssue((0,), "David", "/deɪvɪd/", "/deɪbiː/", ("v_b", "final_consonant"), 0.0, 0.4)
    think = PronunciationIssue((3,), "think", "/θɪŋk/", "/tɪŋk/", ("th",), 1.5, 1.9)
    assert format_pronunciation(TurnPronunciation((), (david, think), ()), catalog) == (
        '- "David": said /deɪbiː/, expected /deɪvɪd/ — /v/ vs /b/, final consonant\n'
        '- "think": said /tɪŋk/, expected /θɪŋk/ — /θ/ and /ð/'
    )


def test_coach_message_has_the_measured_block_only_when_there_are_issues():
    fluency = Fluency(wpm=100.0, speaking_time=10.0, word_count=10, long_pauses=[], fillers={})
    doubtful = '- "environment" in "…led back environment integrations…"'
    plain = build_coach_message("hello", "Hi", fluency, "before", doubtful=doubtful)
    assert PRONUNCIATION_HEADER == "MEASURED PRONUNCIATION"
    assert PRONUNCIATION_HEADER not in plain
    assert plain == build_coach_message("hello", "Hi", fluency, "before", doubtful=doubtful, pronunciation="")
    line = '- "think": said /tɪŋk/, expected /θɪŋk/ — /θ/ and /ð/'
    message = build_coach_message("hello", "Hi", fluency, "before", doubtful=doubtful, pronunciation=line)
    assert ('MEASURED PRONUNCIATION (phonemes, approximate; explain ONLY these words in "pronunciation"):\n'
            + line) in message
    assert message.index("DOUBTFUL WORDS") < message.index(PRONUNCIATION_HEADER) < message.index("RETRY")


async def test_turn_with_measured_issues_reaches_the_coach_the_event_and_the_store(store):
    text = "I think the data is Very good"  # tip is matched case-insensitively in both directions
    reply = feedback_with(pronunciation=[
        {"word": "Think", "issue": "/θ/ → /t/", "tip": "Saca la punta de la lengua entre los dientes."},
        {"word": "very", "issue": "/v/ → /b/", "tip": "Apoya los dientes de arriba en el labio de abajo."},
        {"word": "good", "issue": "/ɡ/ → /k/", "tip": "Una nota sobre una palabra que no se midió."},
    ])
    session, events, _interlocutor, coach = await open_practice(
        store, ScriptedResponder(coach_replies=[reply]), stt=FakeSTT(text),
        pronouncer=fake_pronouncer(script=[spoken(text, SAID_TINK_BERY)]))
    await session.handle_turn(speech_wav())
    await session.close()
    assert PRONUNCIATION_HEADER in coach.sent[0]
    assert '- "think": said /tɪŋk/, expected /θɪŋk/ — /θ/ and /ð/' in coach.sent[0]
    assert '- "Very": said /bɛɹiː/, expected /vɛɹiː/ — /v/ vs /b/' in coach.sent[0]
    [event] = feedback_events(events)
    issues = event["pronunciation"]["issues"]
    assert [(i["word"], i["indices"], i["meant"]) for i in issues] == [("think", [1], None), ("Very", [5], None)]
    assert issues[0]["categories"] == [
        {"id": "th", "name": "/θ/ and /ð/", "explanation": load_catalog().categories["th"].explanation}]
    assert issues[1]["categories"][0]["name"] == "/v/ vs /b/"
    assert [i["tip"] for i in issues] == ["Saca la punta de la lengua entre los dientes.",
                                          "Apoya los dientes de arriba en el labio de abajo."]
    assert set(issues[0]) == {"indices", "word", "expected_ipa", "produced_ipa", "categories", "start", "end", "meant",
                              "tip"}
    assert event["pronunciation"]["confirmed"] == []
    # The note on "good", which was not measured, is discarded.
    assert [note["word"] for note in event["feedback"]["pronunciation"]] == ["Think", "very"]
    turn_id = event["turn_id"]
    assert json.loads(store.get_turn(turn_id)["pronunciation_json"]) == event["pronunciation"]
    assert [(t, issue.word, issue.categories) for t, issue in session._session_issues] == [
        (turn_id, "think", ("th",)), (turn_id, "Very", ("v_b",))]


async def test_an_issue_without_a_coach_tip_has_tip_none(store):
    session, events, *_ = await open_practice(store, stt=FakeSTT(PRON_TEXT),
                                              pronouncer=fake_pronouncer(script=[spoken(PRON_TEXT, SAID_TINK_BERY)]))
    await session.handle_turn(speech_wav())
    await session.close()
    [event] = feedback_events(events)
    assert [(i["word"], i["tip"]) for i in event["pronunciation"]["issues"]] == [("think", None), ("very", None)]


async def test_confirmed_doubtful_words_leave_doubtful_in_the_feedback_and_the_coach_message(store):
    probs = [0.9, 0.9, 0.9, 0.2, 0.9, 0.9, 0.3]  # data and good, doubtful
    said = SAID_WELL[:6] + ["b ʌ t"]  # data, as expected (confirmed); good, unrecognizable (remains doubtful)
    session, events, _interlocutor, coach = await open_practice(
        store, stt=FakeSTT(PRON_TEXT, probs), pronouncer=fake_pronouncer(script=[spoken(PRON_TEXT, said)]))
    await session.handle_turn(speech_wav())
    await session.close()
    assert next(e for e in events if e["type"] == "transcript")["doubtful"] == [3, 6]  # transcript event does not change
    [event] = feedback_events(events)
    assert event["pronunciation"] == {"issues": [], "confirmed": [3]}
    assert '- "good" in "…is very good…"' in coach.sent[0]
    assert '- "data"' not in coach.sent[0]
    assert session._answered[0].doubtful == ("good",)  # the report does not treat it as doubtful either


async def test_misheard_is_verified_with_phonemes(store):
    guesses = [{"heard": "street", "meant": "strict"}, {"heard": "raw", "meant": "row"},
               {"heard": "street", "meant": "strict"}]  # repeated: one word, a single issue
    reply = feedback_with(misheard=guesses)
    session, events, _interlocutor, coach = await open_practice(
        store, ScriptedResponder(coach_replies=[reply]), stt=FakeSTT(STREET_TEXT),
        pronouncer=fake_pronouncer(script=[spoken(STREET_TEXT, SAID_STREET)]))
    await session.handle_turn(speech_wav())
    await session.close()
    assert PRONUNCIATION_HEADER not in coach.sent[0]  # nothing measured before the Coach: street was said as street
    [event] = feedback_events(events)
    [strict] = event["pronunciation"]["issues"]  # row was a Whisper error: nothing to record
    assert (strict["meant"], strict["word"], strict["indices"]) == ("strict", "strict", [2])
    assert (strict["expected_ipa"], strict["produced_ipa"]) == ("/stɹɪkt/", "/stɹiːt/")
    assert [c["id"] for c in strict["categories"]] == ["short_i", "final_consonant"]
    assert strict["tip"] is None
    assert event["feedback"]["misheard"] == guesses
    assert [(t, issue.meant, issue.indices) for t, issue in session._session_issues] == [
        (event["turn_id"], "strict", (2,))]


async def test_misheard_uses_an_occurrence_without_a_measured_issue(store):
    text = "street data street"
    reply = feedback_with(misheard=[{"heard": "street", "meant": "strict"}])
    # The first "street" already has a measured issue (epenthetic e); the second is the one verified.
    said = ["e s t ɹ iː t", "d eɪ ɾ ə", "s t ɹ iː t"]
    session, events, *_ = await open_practice(store, ScriptedResponder(coach_replies=[reply]), stt=FakeSTT(text),
                                              pronouncer=fake_pronouncer(script=[spoken(text, said)]))
    await session.handle_turn(speech_wav())
    await session.close()
    [event] = feedback_events(events)
    assert [(i["word"], i["indices"], i["meant"]) for i in event["pronunciation"]["issues"]] == [
        ("street", [0], None), ("strict", [2], "strict")]


async def test_pending_word_said_well_gains_2_and_said_wrong_loses_4(store, tmp_path):
    store.add_pron_word("very", "/bɛɹiː/", "/vɛɹiː/", ["v_b"], None, None, None)  # enters at level 3
    twice, once = "the data is very very good", "the data is very good"
    stt = SequenceSTT([twice, once, once, once], probs=[[0.9] * 6, [0.9] * 5, [0.9, 0.9, 0.9, 0.2, 0.9], [0.9] * 5])
    pronouncer = fake_pronouncer(script=[
        spoken(twice, ["ð ə", "d eɪ ɾ ə", "ɪ z", "v ɛ ɹ iː", "v ɛ ɹ iː", "ɡ ʊ d"]),
        spoken(once, ["ð ə", "d eɪ ɾ ə", "ɪ z", "b ɛ ɹ i", "ɡ ʊ d"]),
        spoken(once, ["ð ə", "d eɪ ɾ ə", "ɪ z", "m ɑː n uː", "ɡ ʊ d"]),  # doubtful and unconfirmed: not recognized
        [],  # no phonemes: everything deleted would look like an omitted syllable, but it is not a measurement
    ])
    session, *_ = await open_practice(store, stt=stt, pronouncer=pronouncer)
    await session.handle_turn(speech_wav())
    await settle(session)
    assert store.find_pron_word("very").level == 5
    assert attempts(tmp_path) == [("spoken", 1, 2)]  # spoken twice: a single attempt
    await session.handle_turn(speech_wav())
    await settle(session)
    assert store.find_pron_word("very").level == 1
    assert attempts(tmp_path)[-1] == ("spoken", 0, -4)
    await session.handle_turn(speech_wav())
    await session.handle_turn(speech_wav())
    await session.close()
    assert len(attempts(tmp_path)) == 2


async def test_mastered_word_said_wrong_goes_back_to_pending_and_said_well_changes_nothing(store, tmp_path):
    word = store.add_pron_word("very", "/bɛɹiː/", "/vɛɹiː/", ["v_b"], None, None, None)
    for day in range(1, 7):
        store.record_pron_attempt(word.id, True, "practice", "/vɛɹiː/", [], now=datetime(2026, 10, day))
    assert store.find_pron_word("very").status == "mastered"
    pronouncer = fake_pronouncer(script=[spoken(PRON_TEXT, SAID_WELL), spoken(PRON_TEXT, SAID_TINK_BERY)])
    session, *_ = await open_practice(store, stt=FakeSTT(PRON_TEXT), pronouncer=pronouncer)
    await session.handle_turn(speech_wav())
    await settle(session)
    assert len(attempts(tmp_path)) == 6
    await session.handle_turn(speech_wav())
    await session.close()
    very = store.find_pron_word("very")
    assert (very.level, very.status) == (16, "pending")
    assert attempts(tmp_path)[-1] == ("spoken", 0, -4)


async def test_blocked_category_is_not_reported(store):
    for _ in range(2):
        store.record_false_alarm("think", "th")
        store.record_false_alarm("strict", "short_i")
    four = "think three zero very"  # without false alarms: think, three, and zero would fill the three slots
    reply = feedback_with(misheard=[{"heard": "street", "meant": "strict"}])
    stt = SequenceSTT([four, STREET_TEXT])
    pronouncer = fake_pronouncer(script=[spoken(four, ["t ɪ ŋ k", "t ɹ iː", "s iː ɹ oʊ", "b ɛ ɹ iː"]),
                                         spoken(STREET_TEXT, SAID_STREET)])
    session, events, _interlocutor, coach = await open_practice(
        store, ScriptedResponder(coach_replies=[VALID_FEEDBACK, reply]), stt=stt, pronouncer=pronouncer)
    await session.handle_turn(speech_wav())
    await session.handle_turn(speech_wav())
    await session.close()
    first, second = feedback_events(events)
    # think is omitted and its slot goes to very: the turn still has three issues.
    assert [i["word"] for i in first["pronunciation"]["issues"]] == ["three", "zero", "very"]
    assert '- "think"' not in coach.sent[0]
    # strict is verified, but without short i: only final consonant remains.
    [strict] = second["pronunciation"]["issues"]
    assert [c["id"] for c in strict["categories"]] == ["final_consonant"]


async def test_a_failing_misheard_check_keeps_the_rest_of_the_turn(store):
    text = "I think street data is raw"
    pronouncer = fake_pronouncer(script=[spoken(text, ["aɪ", "t ɪ ŋ k", "s t ɹ iː t", "d eɪ ɾ ə", "ɪ z", "ɹ oʊ"])])
    verify = pronouncer.verify

    def flaky(analysis, heard, meant, catalog, covered=()):
        if heard == "raw":
            raise RuntimeError("hipótesis imposible de alinear")
        return verify(analysis, heard, meant, catalog, covered)

    pronouncer.verify = flaky
    reply = feedback_with(misheard=[{"heard": "raw", "meant": "row"}, {"heard": "street", "meant": "strict"}])
    session, events, *_ = await open_practice(store, ScriptedResponder(coach_replies=[reply]), stt=FakeSTT(text),
                                              pronouncer=pronouncer)
    await session.handle_turn(speech_wav())
    await session.close()
    [event] = feedback_events(events)
    # The measurement (think) and the next hypothesis (strict) stay there, and the turn is saved.
    assert [(i["word"], i["meant"]) for i in event["pronunciation"]["issues"]] == [("think", None), ("strict", "strict")]
    assert json.loads(store.get_turn(event["turn_id"])["pronunciation_json"]) == event["pronunciation"]


async def test_slow_phonemes_neither_delay_the_reply_nor_reorder_the_coach_turns(store):
    class SlowFirstPhonemes:
        device = "fake"

        def __init__(self) -> None:
            self.calls = 0

        def phonemes(self, samples):
            self.calls += 1
            if self.calls == 1:
                time.sleep(0.3)  # a long first turn: its phonemes take longer than the second turn's
            return []

    stt = SequenceSTT(["I think the data is good", "the data is very good"])
    session, events, _interlocutor, coach = await open_practice(
        store, stt=stt, pronouncer=Pronouncer(SlowFirstPhonemes(), FakePhonemizer()))
    events.clear()
    await session.handle_turn(speech_wav())
    assert "reply_audio" in kinds(events) and "feedback" not in kinds(events)  # the Interlocutor does not wait
    await session.handle_turn(speech_wav())
    await session.close()
    assert [message.splitlines()[1] for message in coach.sent] == ['"I think the data is good"', '"the data is very good"']
    transcripts = [e["turn_id"] for e in events if e["type"] == "transcript"]
    assert [e["turn_id"] for e in feedback_events(events)] == transcripts


def on_event_loop() -> bool:
    """Whether the caller is running on the event loop thread (and blocking it) instead of a worker thread."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


class RecordingPronouncer(Pronouncer):
    """Fake Pronouncer that records, per method, whether each call ran on the event loop."""

    def __init__(self, script) -> None:
        super().__init__(FakePhonemes(script), FakePhonemizer())
        self.on_loop: dict[str, list[bool]] = {}

    def _note(self, name: str) -> None:
        self.on_loop.setdefault(name, []).append(on_event_loop())

    def phonemes(self, samples):
        self._note("phonemes")
        return super().phonemes(samples)

    def analyze(self, *args, **kwargs):
        self._note("analyze")
        return super().analyze(*args, **kwargs)

    def verify(self, *args, **kwargs):
        self._note("verify")
        return super().verify(*args, **kwargs)

    def reanalyze(self, *args, **kwargs):
        self._note("reanalyze")
        return super().reanalyze(*args, **kwargs)


async def test_phonemes_analysis_and_misheard_checks_run_off_the_event_loop(store):
    reply = feedback_with(misheard=[{"heard": "street", "meant": "strict"}, {"heard": "raw", "meant": "row"}])
    pronouncer = RecordingPronouncer([spoken(STREET_TEXT, SAID_STREET)])
    session, events, *_ = await open_practice(store, ScriptedResponder(coach_replies=[reply]), stt=FakeSTT(STREET_TEXT),
                                              pronouncer=pronouncer)
    await session.handle_turn(speech_wav())
    await session.close()
    assert pronouncer.on_loop == {"phonemes": [False], "analyze": [False], "verify": [False, False]}
    [event] = feedback_events(events)
    assert [i["word"] for i in event["pronunciation"]["issues"]] == ["strict"]


async def test_turn_without_pronouncer_keeps_the_old_feedback_shape(store):
    session, events, _interlocutor, coach = await open_practice(store, stt=FakeSTT(PRON_TEXT))
    await session.handle_turn(speech_wav())
    await session.close()
    [event] = feedback_events(events)
    assert set(event) == {"type", "turn_id", "fluency", "feedback", "pronunciation"}
    assert event["pronunciation"] is None
    assert event["feedback"]["corrections"][0]["category"] == "grammar/prepositions"
    assert event["feedback"]["misheard"] == []
    assert PRONUNCIATION_HEADER not in coach.sent[0]
    assert store.get_turn(event["turn_id"])["pronunciation_json"] is None
    assert session._session_issues == []


async def test_broken_catalog_disables_pronunciation_with_a_spanish_error(store, monkeypatch):
    def broken(*, locale=None):
        raise ValueError("El catálogo catalog.yaml no es YAML válido: línea 3")

    monkeypatch.setattr("app.coach.practice.load_catalog", broken)
    session, events, _interlocutor, coach = await open_practice(
        store, stt=FakeSTT(PRON_TEXT), pronouncer=fake_pronouncer(script=[spoken(PRON_TEXT, SAID_TINK_BERY)]))
    # After opening the session: an error before `session` would cause the UI to treat startup as failed.
    assert kinds(events) == ["session", "reply_text", "reply_audio", "error"]
    assert events[-1]["message"].startswith("El catálogo catalog.yaml no es YAML válido: línea 3")
    assert "Pronunciation will not be measured" in events[-1]["message"]
    await session.handle_turn(speech_wav())
    await session.close()
    [event] = feedback_events(events)
    assert event["pronunciation"] is None and event["feedback"] is not None
    assert PRONUNCIATION_HEADER not in coach.sent[0]


@pytest.mark.parametrize("where", ["phonemes", "store"])
async def test_a_pronunciation_failure_keeps_the_coach_feedback(store, monkeypatch, where):
    class BrokenPhonemes:
        device = "fake"

        def phonemes(self, samples):
            raise RuntimeError("CUDA out of memory")

    if where == "phonemes":
        pronouncer = Pronouncer(BrokenPhonemes(), FakePhonemizer())
    else:
        pronouncer = fake_pronouncer(script=[spoken(PRON_TEXT, SAID_TINK_BERY)])

        def broken(*args, **kwargs):
            raise RuntimeError("database is locked")

        monkeypatch.setattr(store, "set_turn_pronunciation", broken)
    session, events, *_ = await open_practice(store, stt=FakeSTT(PRON_TEXT), pronouncer=pronouncer)
    await session.handle_turn(speech_wav())
    await session.close()
    [event] = feedback_events(events)
    assert event["pronunciation"] is None
    assert event["feedback"]["corrections"][0]["category"] == "grammar/prepositions"
    assert "error" not in event


async def test_repeat_request_and_retry_still_work_with_pronunciation(store):
    table = {"sorry": (("s", "ɑː", "ɹ", "iː"),), "could": (("k", "ʊ", "d"),), "you": (("j", "uː"),),
             "repeat": (("ɹ", "ɪ", "p", "iː", "t"),), "question": (("k", "w", "ɛ", "s", "tʃ", "ə", "n"),)}
    retried, second = "the data is very good", "the data is good"
    stt = SequenceSTT([PRON_TEXT, REPEAT_TEXT, retried, second])
    pronouncer = fake_pronouncer(table=table, script=[
        spoken(PRON_TEXT, SAID_TINK_BERY), [],
        spoken(retried, ["ð ə", "d eɪ ɾ ə", "ɪ z", "v ɛ ɹ iː", "ɡ ʊ d"]),
        spoken(second, ["ð ə", "d eɪ ɾ ə", "ɪ z", "ɡ ʊ d"]),
    ])
    session, events, interlocutor, coach = await open_practice(store, stt=stt, config=make_interview(3),
                                                               pronouncer=pronouncer)
    await session.handle_turn(speech_wav())  # answer 1, with think and very mispronounced
    await session.handle_turn(speech_wav())  # asks to repeat question 2: does not count
    await session.handle_turn(speech_wav(), retry=True)  # retries answer 1
    retry = [e for e in events if e["type"] == "transcript"][-1]
    assert (retry["retry"], retry["attempt"]) == (True, 2)
    assert progress_values(events) == [1, 2, 1]
    await session.handle_turn(speech_wav())  # answer 2, to the repeated question
    assert interlocutor.sent[1:] == [f"[ANSWER 1/3] {PRON_TEXT}", f"[ANSWER 2/3] {REPEAT_TEXT}",
                                     f"[ANSWER 2/3] {second}"]
    await session.finish()
    feedbacks = feedback_events(events)
    assert len(feedbacks) == 4 and all(e["pronunciation"] is not None for e in feedbacks)
    assert [[i["word"] for i in e["pronunciation"]["issues"]] for e in feedbacks] == [["think", "very"], [], [], []]
    [message] = report_messages(coach)
    assert message.count("QUESTION ") == 2 and REPEAT_TEXT not in message and PRON_TEXT not in message
    assert f'QUESTION 1:\n"Hi! How\'s your day going?"\nANSWER:\n"{retried}"' in message
    assert f'QUESTION 2:\n"{REPEATED_QUESTION}"\nANSWER:\n"{second}"' in message
    await session.close()


# --- Correcting the last turn's transcript ---

EGGS_TEXT = "I had eggs with red"
SAID_BREAD = ["aɪ", "h æ d", "ɛ ɡ z", "w ɪ ð", "b ɹ ɛ d"]
SAID_RED = ["aɪ", "h æ d", "ɛ ɡ z", "w ɪ ð", "ɹ ɛ d"]
BREAD_TEXT = "I had eggs with bread"
JAM = {"jam": (("dʒ", "æ", "m"),)}  # to correct to "I had eggs with jam"


async def turn_to_correct(store, said=SAID_BREAD, responder=None, config=None, table=None):
    """A session with one EGGS_TEXT turn already analyzed; returns (session, events, interlocutor, coach, turn_id)."""
    session, events, interlocutor, coach = await open_practice(
        store, responder, stt=FakeSTT(EGGS_TEXT), config=config,
        pronouncer=fake_pronouncer(script=[spoken(EGGS_TEXT, said)], table=table))
    await session.handle_turn(speech_wav())
    await settle(session)
    turn_id = next(e for e in events if e["type"] == "transcript")["turn_id"]
    events.clear()
    return session, events, interlocutor, coach, turn_id


async def open_slow_practice(store, stt, script):
    """A session with SlowBrain (the Coach takes time to reply) and pronunciation; returns (session, events)."""
    events: list[dict] = []

    async def emit(event: dict) -> None:
        events.append(event)

    session = await PracticeSession.start(CONFIG, SlowBrain(ScriptedResponder()), stt, FakeTTS(), store, emit,
                                          pronouncer=fake_pronouncer(script=script))
    return session, events


def test_correction_message_lists_the_changes_without_doubtful_words():
    fluency = Fluency(wpm=100.0, speaking_time=2.4, word_count=5, long_pauses=[], fillers={})
    changes = [TranscriptChange("red", "bread", (4,), (4,), 2.0, 2.4), TranscriptChange("uh", "", (1,), (), 0.5, 0.9),
               TranscriptChange("", "some", (), (3,), 1.4, 1.5)]
    pronunciation = '- "bread": said /ɹɛd/, expected /bɹɛd/ — initial consonant'
    message = build_correction_message("I had some eggs with bread", "I uh had eggs with red", changes, "Hi!",
                                       fluency, None, pronunciation)
    assert message.startswith(f"{CORRECTION_HEADER}: ")
    assert 'CHANGES: "red" → "bread"; "uh" → (removed); (added) → "some"' in message
    assert message.endswith(build_coach_message("I had some eggs with bread", "Hi!", fluency, None, "", pronunciation))
    assert "DOUBTFUL WORDS" not in message
    assert CORRECTION_HEADER in CONFIG.coach_prompt  # the Coach prompt knows what to do with this message


async def test_correction_rewrites_the_transcript_and_the_feedback(store):
    session, events, _i, coach, turn_id = await turn_to_correct(store)
    await session.correct_turn(turn_id, BREAD_TEXT)
    await settle(session)
    corrected = events[0]
    assert corrected["type"] == "transcript_corrected"
    assert (corrected["turn_id"], corrected["text"], corrected["retry"], corrected["attempt"]) == (
        turn_id, BREAD_TEXT, False, 1)
    assert [w["text"] for w in corrected["words"]] == BREAD_TEXT.split()
    [feedback] = feedback_events(events)
    assert feedback["corrected"] is True
    assert feedback["changes"] == [{"heard": "red", "meant": "bread", "start": 2.0, "end": 2.4, "words": [
        {"index": 4, "word": "bread", "verdict": "whisper_error", "expected_ipa": "/bɹɛd/",
         "produced_ipa": "/bɹɛd/", "categories": []}]}]
    assert feedback["pronunciation"] == {"issues": [], "confirmed": []}
    message = coach.sent[-1]
    assert message.startswith(CORRECTION_HEADER)
    assert 'WHAT WHISPER WROTE:\n"I had eggs with red"' in message
    assert '"red" → "bread"' in message and f'USER TURN:\n"{BREAD_TEXT}"' in message
    row = store.get_turn(turn_id)
    assert (row["transcript"], row["transcript_whisper"]) == (BREAD_TEXT, EGGS_TEXT)
    assert (session._answered[0].answer, session._answered[0].doubtful) == (BREAD_TEXT, ())


async def test_a_missing_first_consonant_becomes_a_practice_word(store):
    session, events, *_, turn_id = await turn_to_correct(store, said=SAID_RED)
    await session.correct_turn(turn_id, BREAD_TEXT)
    await settle(session)
    [feedback] = feedback_events(events)
    [issue] = feedback["pronunciation"]["issues"]
    assert (issue["word"], issue["meant"], [c["id"] for c in issue["categories"]]) == (
        "bread", "bread", ["initial_consonant"])
    assert feedback["changes"][0]["words"][0]["verdict"] == "pronunciation_error"
    assert [(t, i.meant) for t, i in session._session_issues] == [(turn_id, "bread")]
    await session.finish()
    [words] = [e["words"] for e in events if e["type"] == "practice_words"]
    assert [w["word"] for w in words] == ["bread"]


async def test_correction_replaces_the_error_memory(store):
    wrong = feedback_with(corrections=[{"yours": "with red", "correct": "with the red", "natural": "x",
                                        "why": "y", "category": "grammar/articles"}])
    session, events, *_, turn_id = await turn_to_correct(store, responder=ScriptedResponder(coach_replies=[wrong]))
    await session.correct_turn(turn_id, BREAD_TEXT)
    await settle(session)
    assert [(e.category, e.count) for e in store.top_errors()] == [("grammar/prepositions", 1)]


async def test_correction_undoes_spoken_attempts_of_words_the_user_did_not_say(store, tmp_path):
    store.add_pron_word("strict", "/stɹiːt/", "/stɹɪkt/", ["short_i"], None, None, None)  # level 3
    store.add_pron_word("data", "/dɑːtə/", "/deɪɾə/", ["schwa"], None, None, None)  # level 3
    text = "I have strict data"
    session, events, *_ = await open_practice(store, stt=FakeSTT(text), pronouncer=fake_pronouncer(
        script=[spoken(text, ["aɪ", "h æ v", "s t ɹ iː t", "d eɪ ɾ ə"])]))
    await session.handle_turn(speech_wav())
    await settle(session)
    assert store.find_pron_word("strict").level == 1  # a failure was recorded
    assert store.find_pron_word("data").level == 5  # and a pass
    turn_id = next(e for e in events if e["type"] == "transcript")["turn_id"]
    await session.correct_turn(turn_id, "I have street data")
    await settle(session)
    assert store.find_pron_word("strict").level == 3  # did not say it: undone
    assert store.find_pron_word("data").level == 5 and attempts(tmp_path) == [("spoken", 1, 2)]  # unchanged: stays
    assert session._session_issues == []


async def test_a_history_word_written_in_a_correction_counts_by_its_verdict_until_the_next_correction(store, tmp_path):
    store.add_pron_word("bread", "/ɹɛd/", "/bɹɛd/", ["initial_consonant"], None, None, None)  # level 3
    session, events, _i, _c = await open_practice(store, stt=FakeSTT(EGGS_TEXT), pronouncer=fake_pronouncer(
        script=[spoken(EGGS_TEXT, SAID_RED)], table={"jam": (("dʒ", "æ", "m"),)}))
    await session.handle_turn(speech_wav())
    await settle(session)
    turn_id = next(e for e in events if e["type"] == "transcript")["turn_id"]
    await session.correct_turn(turn_id, BREAD_TEXT)
    await settle(session)
    # Normal measurement does not see the missing b (only counted in corrections): the verdict wins, which is a failure.
    assert store.find_pron_word("bread").level == 1 and attempts(tmp_path) == [("spoken", 0, -2)]
    await session.correct_turn(turn_id, "I had eggs with jam")
    await settle(session)
    assert store.find_pron_word("bread").level == 3 and attempts(tmp_path) == []  # no longer said it: undone


async def test_correcting_twice_measures_against_whisper_each_time(store):
    table = {"jam": (("dʒ", "æ", "m"),)}
    session, events, _i, _c = await open_practice(store, stt=FakeSTT(EGGS_TEXT), pronouncer=fake_pronouncer(
        script=[spoken(EGGS_TEXT, SAID_RED)], table=table))
    await session.handle_turn(speech_wav())
    await settle(session)
    turn_id = next(e for e in events if e["type"] == "transcript")["turn_id"]
    await session.correct_turn(turn_id, BREAD_TEXT)
    await settle(session)
    await session.correct_turn(turn_id, "I had eggs with jam")
    await settle(session)
    last = feedback_events(events)[-1]
    assert [(c["heard"], c["meant"]) for c in last["changes"]] == [("red", "jam")]
    assert all(issue.meant != "bread" for _, issue in session._session_issues)


@pytest.mark.parametrize("turn_offset, text, message", [
    (1, BREAD_TEXT, CORRECTION_NOT_LAST),
    (0, "   ", CORRECTION_LENGTH),
    (0, "x" * 8001, CORRECTION_LENGTH),
    (0, "i had EGGS, with red.", CORRECTION_NO_CHANGES),
])
async def test_correction_is_rejected_when_it_cannot_apply(store, turn_offset, text, message):
    session, events, _i, coach, turn_id = await turn_to_correct(store)
    sent = len(coach.sent)
    await session.correct_turn(turn_id + turn_offset, text)
    assert events == [{"type": "error", "message": message}]
    assert len(coach.sent) == sent and store.get_turn(turn_id)["transcript"] == EGGS_TEXT


async def test_correction_accepts_a_text_as_long_as_the_longest_turn(store):
    session, events, _i, _coach, turn_id = await turn_to_correct(store)
    text = "x" * 8000  # a 5-minute fast-speaking turn already exceeds 4000 characters
    await session.correct_turn(turn_id, text)
    await settle(session)
    assert "error" not in kinds(events) and store.get_turn(turn_id)["transcript"] == text


async def test_correction_waits_for_the_feedback_and_for_the_previous_correction(store):
    session, events = await open_slow_practice(store, FakeSTT(EGGS_TEXT), [spoken(EGGS_TEXT, SAID_BREAD)])
    await session.handle_turn(speech_wav())
    turn_id = next(e for e in events if e["type"] == "transcript")["turn_id"]
    assert "feedback" not in kinds(events)  # the Coach has not replied yet
    events.clear()
    await session.correct_turn(turn_id, BREAD_TEXT)
    assert events == [{"type": "error", "message": CORRECTION_TOO_EARLY}]
    await settle(session)
    await session.correct_turn(turn_id, BREAD_TEXT)
    events.clear()
    await session.correct_turn(turn_id, "I had eggs with jam")  # the first one is still being analyzed
    assert events == [{"type": "error", "message": CORRECTION_BUSY}]
    await session.close()
    assert store.get_turn(turn_id)["transcript"] == BREAD_TEXT


async def test_correction_after_the_interview_closed_is_rejected(store):
    session, events, _i, coach, turn_id = await turn_to_correct(store, config=make_interview(1))
    assert session.done  # the single answer closed it
    sent = len(coach.sent)
    await session.correct_turn(turn_id, BREAD_TEXT)
    assert events == [{"type": "error", "message": CORRECTION_SESSION_OVER}]
    assert len(coach.sent) == sent and store.get_turn(turn_id)["transcript"] == EGGS_TEXT


async def test_a_new_turn_during_the_correction_analysis_keeps_both_turns_right(store):
    session, events = await open_slow_practice(
        store, SequenceSTT([EGGS_TEXT, "I had eggs"]),
        [spoken(EGGS_TEXT, SAID_BREAD), spoken("I had eggs", SAID_BREAD[:3])])
    await session.handle_turn(speech_wav())
    await settle(session)
    first = next(e for e in events if e["type"] == "transcript")["turn_id"]
    events.clear()
    await session.correct_turn(first, BREAD_TEXT)
    await session.handle_turn(speech_wav())  # without waiting for the correction analysis
    await settle(session)
    second = next(e for e in events if e["type"] == "transcript")["turn_id"]
    assert [(e["turn_id"], e.get("corrected", False)) for e in feedback_events(events)] == [
        (first, True), (second, False)]
    assert session._last_record.turn_id == second
    events.clear()
    await session.correct_turn(first, "I had eggs with jam")
    assert events == [{"type": "error", "message": CORRECTION_NOT_LAST}]
    await session.close()


async def test_finish_waits_for_the_correction_and_uses_the_corrected_text(store):
    session, events, _i, coach, turn_id = await turn_to_correct(store, said=SAID_RED, config=make_interview(2))
    await session.correct_turn(turn_id, BREAD_TEXT)
    await session.finish()  # without waiting for the correction analysis
    [message] = report_messages(coach)
    assert BREAD_TEXT in message and "with red" not in message
    [words] = [e["words"] for e in events if e["type"] == "practice_words"]
    assert [w["word"] for w in words] == ["bread"]
    await session.close()


async def test_correction_without_pronouncer_marks_changes_unchecked(store):
    session, events, *_ = await open_practice(store, stt=FakeSTT(EGGS_TEXT))
    await session.handle_turn(speech_wav())
    await settle(session)
    turn_id = next(e for e in events if e["type"] == "transcript")["turn_id"]
    events.clear()
    await session.correct_turn(turn_id, BREAD_TEXT)
    await settle(session)
    [feedback] = feedback_events(events)
    assert feedback["pronunciation"] is None and feedback["feedback"] is not None
    assert feedback["changes"][0]["words"] == [{"index": 4, "word": "bread", "verdict": "unchecked", "expected_ipa": "",
                                                "produced_ipa": "", "categories": []}]


async def test_the_correction_is_realigned_off_the_event_loop(store):
    pronouncer = RecordingPronouncer([spoken(EGGS_TEXT, SAID_RED)])
    session, events, *_ = await open_practice(store, stt=FakeSTT(EGGS_TEXT), pronouncer=pronouncer)
    await session.handle_turn(speech_wav())
    await settle(session)
    turn_id = next(e for e in events if e["type"] == "transcript")["turn_id"]
    await session.correct_turn(turn_id, BREAD_TEXT)
    await settle(session)
    assert pronouncer.on_loop["reanalyze"] == [False]


async def test_the_coach_misheard_is_ignored_in_a_correction(store):
    reply = feedback_with(misheard=[{"heard": "eggs", "meant": "legs"}])
    session, events, *_, turn_id = await turn_to_correct(
        store, responder=ScriptedResponder(coach_replies=[VALID_FEEDBACK, reply]))
    await session.correct_turn(turn_id, BREAD_TEXT)
    await settle(session)
    [feedback] = feedback_events(events)
    assert feedback["feedback"]["misheard"] == []
    assert all(i["meant"] != "legs" for i in feedback["pronunciation"]["issues"])
    assert all(i.meant != "legs" for _, i in session._session_issues)


def coach_down_on_corrections():
    """Like ScriptedResponder, but the Coach fails on correction messages."""
    base = ScriptedResponder()

    def respond(system: str, text: str) -> str:
        if "spoken English coach" in system and text.startswith(CORRECTION_HEADER):
            raise BrainUnavailable("Usage limit reached")
        return base(system, text)

    return respond


async def test_coach_down_during_a_correction_keeps_the_transcript_and_the_pronunciation(store):
    session, events, *_, turn_id = await turn_to_correct(store, said=SAID_RED, responder=coach_down_on_corrections())
    assert [e.category for e in store.top_errors()] == ["grammar/prepositions"]
    await session.correct_turn(turn_id, BREAD_TEXT)
    await settle(session)
    assert events[0]["type"] == "transcript_corrected" and store.get_turn(turn_id)["transcript"] == BREAD_TEXT
    [feedback] = feedback_events(events)
    assert feedback["error"].startswith("The coach is unavailable") and feedback["feedback"] is None
    assert feedback["changes"][0]["words"][0]["verdict"] == "pronunciation_error"
    assert [i["word"] for i in feedback["pronunciation"]["issues"]] == ["bread"]
    assert store.top_errors() == []  # the correction from the old feedback is gone


# --- companion replies again to the corrected turn ---

def bread_responder(**kwargs):
    """Like ScriptedResponder, but the companion replies differently when hearing "bread"."""
    base = ScriptedResponder(**kwargs)
    return lambda system, text: ("Bread and eggs, yum!" if "bread" in text and "spoken English coach" not in system
                                 else base(system, text))


def companion_fails_once():
    """Like ScriptedResponder, but fails the first time replying to a turn (the greeting still succeeds)."""
    base = ScriptedResponder()
    failed: list[str] = []

    def respond(system: str, text: str) -> str:
        if "spoken English coach" not in system and text != START_TOKEN and not failed:
            failed.append(text)
            raise BrainUnavailable("Usage limit reached")
        return base(system, text)

    return respond


def companion_down_on(word: str, reason: str = "Usage limit reached"):
    """Like ScriptedResponder, but fails on any message containing `word` (the Coach always replies)."""
    base = ScriptedResponder()

    def respond(system: str, text: str) -> str:
        if word in text and "spoken English coach" not in system:
            raise BrainUnavailable(reason)
        return base(system, text)

    return respond


async def test_companion_answers_the_corrected_turn_again(store):
    session, events, interlocutor, _c, turn_id = await turn_to_correct(store, responder=bread_responder())
    await session.correct_turn(turn_id, BREAD_TEXT)
    await settle(session)
    assert interlocutor.redone == [BREAD_TEXT]
    assert all("with red" not in user for user, _ in interlocutor.history)
    reply = next(e for e in events if e["type"] == "reply_text")
    assert (reply["text"], reply["replaces"]) == ("Bread and eggs, yum!", True)
    assert "reply_audio" in kinds(events)
    assert store.get_turn(turn_id)["reply_text"] == "Bread and eggs, yum!"
    assert session.last_partner_line == "Bread and eggs, yum!"


async def test_normal_replies_do_not_carry_the_replaces_key(store):
    session, events, *_ = await open_practice(store)
    await session.handle_turn(speech_wav())
    await session.close()
    assert [sorted(e) for e in events if e["type"] == "reply_text"] == [["face", "move", "text", "type"]] * 2


async def test_correction_after_companion_failed_sends_instead_of_redoing(store):
    session, events, interlocutor, _c, turn_id = await turn_to_correct(store, responder=companion_fails_once())
    assert store.get_turn(turn_id)["reply_text"] is None  # no reply: there is no exchange to redo
    await session.correct_turn(turn_id, BREAD_TEXT)
    await settle(session)
    assert interlocutor.redone == [] and interlocutor.sent[-1] == BREAD_TEXT
    assert interlocutor.history == [(START_TOKEN, "Hi! How's your day going?"), (BREAD_TEXT, "Nice! Tell me more.")]
    reply = next(e for e in events if e["type"] == "reply_text")
    assert reply["text"] == "Nice! Tell me more." and "replaces" not in reply  # no old reply to replace
    assert store.get_turn(turn_id)["reply_text"] == "Nice! Tell me more."


async def test_interview_correction_keeps_the_answer_tag(store):
    session, events, interlocutor, _c, turn_id = await turn_to_correct(store, config=make_interview(2))
    await session.correct_turn(turn_id, BREAD_TEXT)
    await settle(session)
    assert interlocutor.redone == ["[ANSWER 1/2] I had eggs with bread"]
    assert [e for e in events if e["type"] == "progress"] == [{"type": "progress", "answered": 1, "total": 2}]
    assert session.answers == 1 and not session.done


async def test_a_corrected_answer_can_become_a_repeat_request_and_back(store):
    session, events, interlocutor, _c = await open_practice(store, stt=FakeSTT(EGGS_TEXT), config=make_interview(2))
    await session.handle_turn(speech_wav())
    await settle(session)
    turn_id = next(e for e in events if e["type"] == "transcript")["turn_id"]
    events.clear()
    await session.correct_turn(turn_id, REPEAT_TEXT)
    await settle(session)
    assert interlocutor.redone == [f"[ANSWER 1/2] {REPEAT_TEXT}"]
    assert session.answers == 0 and session._answered[0].excluded
    assert [e for e in events if e["type"] == "progress"] == [{"type": "progress", "answered": 0, "total": 2}]
    assert next(e for e in events if e["type"] == "reply_text")["text"] == REPEATED_QUESTION
    events.clear()
    await session.correct_turn(turn_id, BREAD_TEXT)
    await settle(session)
    assert interlocutor.redone[-1] == "[ANSWER 1/2] I had eggs with bread"
    assert session.answers == 1 and not session._answered[0].excluded
    assert session._answered[0].answer == BREAD_TEXT
    assert [e for e in events if e["type"] == "progress"] == [{"type": "progress", "answered": 1, "total": 2}]
    assert session._last_turn == ("Hi! How's your day going?", BREAD_TEXT)  # a retry starts from the answer
    await session.close()


async def test_correcting_a_repeat_on_the_last_question_closes_the_interview(store):
    session, events, interlocutor, coach = await open_practice(store, stt=FakeSTT(REPEAT_TEXT),
                                                               config=make_interview(1))
    await session.handle_turn(speech_wav())
    await settle(session)
    assert not session.done and session.answers == 0  # asked to repeat the last question: still open
    turn_id = next(e for e in events if e["type"] == "transcript")["turn_id"]
    events.clear()
    await session.correct_turn(turn_id, BREAD_TEXT)
    assert interlocutor.redone == [f"[ANSWER 1/1] {BREAD_TEXT}\n\n{WRAP_UP_TOKEN}"]
    assert session.done and session.answers == 1
    [report] = [e for e in events if e["type"] == "report"]
    assert report["report"] is not None
    [message] = report_messages(coach)
    assert BREAD_TEXT in message and REPEAT_TEXT not in message
    assert kinds(events)[-1] == "practice_words"
    await session.close()


async def test_companion_failing_on_the_redo_keeps_old_reply(store):
    session, events, interlocutor, _c, turn_id = await turn_to_correct(store, responder=companion_down_on("bread"),
                                                                        table=JAM)
    await session.correct_turn(turn_id, BREAD_TEXT)
    await settle(session)
    [error] = [e for e in events if e["type"] == "error"]
    assert error["message"].startswith(REDO_FAILED_PREFIX)
    assert error["message"] == f"{REDO_FAILED_PREFIX}: Usage limit reached. You can try correcting again."
    assert "reply_text" not in kinds(events)
    assert store.get_turn(turn_id)["reply_text"] == "Nice! Tell me more."
    assert session.last_partner_line == "Nice! Tell me more."
    assert interlocutor.history[-1] == (EGGS_TEXT, "Nice! Tell me more.")  # her context still has the old exchange
    [feedback] = feedback_events(events)
    assert feedback["corrected"] is True and feedback["feedback"] is not None
    events.clear()
    await session.correct_turn(turn_id, "I had eggs with jam")  # the turn is still correctable
    await settle(session)
    assert interlocutor.redone[-1] == "I had eggs with jam"
    assert interlocutor.history[-1] == ("I had eggs with jam", "Nice! Tell me more.")
    assert next(e for e in events if e["type"] == "reply_text")["replaces"] is True


async def test_the_redo_error_does_not_double_the_period(store):
    session, events, _i, _c, turn_id = await turn_to_correct(
        store, responder=companion_down_on("bread", "La sesión con Claude ya se cerró."))
    await session.correct_turn(turn_id, BREAD_TEXT)
    await settle(session)
    [error] = [e for e in events if e["type"] == "error"]
    assert error["message"] == f"{REDO_FAILED_PREFIX}: La sesión con Claude ya se cerró. You can try correcting again."


async def test_correction_of_a_retry_only_redoes_the_feedback(store):
    session, events, interlocutor, _c = await open_practice(store, stt=FakeSTT(EGGS_TEXT))
    await session.handle_turn(speech_wav())
    await settle(session)
    await session.handle_turn(speech_wav(), retry=True)
    await settle(session)
    retry_id = [e for e in events if e["type"] == "transcript"][-1]["turn_id"]
    events.clear()
    await session.correct_turn(retry_id, BREAD_TEXT)
    await settle(session)
    assert interlocutor.redone == [] and interlocutor.sent == [START_TOKEN, EGGS_TEXT]
    assert "reply_text" not in kinds(events)
    [feedback] = feedback_events(events)
    assert (feedback["turn_id"], feedback["corrected"]) == (retry_id, True)


def issue(word: str, *categories: str, start: float = 0.0) -> PronunciationIssue:
    return PronunciationIssue((0,), word, f"/{word}/", f"/{word}x/", categories or ("th",), start, start + 0.4)


def test_rank_session_words_prefers_repeated_words_then_more_categories():
    once_two = issue("think", "th", "final_consonant", start=1.0)
    twice_a, twice_b = issue("very", "v_b", start=2.0), issue("Very", "v_b", "final_consonant", start=3.0)
    once_one = issue("data", "th", start=0.5)
    ranked = rank_session_words([once_one, once_two, twice_a, twice_b])
    # One per word (word_key): more occurrences, then more categories; represented by its occurrence with the most categories.
    assert ranked == [twice_b, once_two, once_one]
    tie = rank_session_words([issue("zero", "th", start=1.0), issue("raw", "th", start=0.0)])
    assert [i.word for i in tie] == ["zero", "raw"]  # on a tie, the one that appeared earlier in the session (input order)


def test_practice_words_carry_the_spelling_to_show_and_say(store):
    turn_id = make_turn(store)
    old_pending(store, turn_id, "NestJS")
    items = build_practice_words([(turn_id, replace(issue("PHP", "p_b"), meant="PHP"))], store, load_catalog())
    assert [(i["word"], i["display"], i["source"]) for i in items] == [
        ("php", "PHP", "session"), ("nestjs", "NestJS", "pending")]


def test_verified_misheard_words_rank_before_the_measured_ones():
    measured = [issue("think", "th", "final_consonant", start=0.0), issue("think", "th", start=1.0),
                issue("very", "v_b", "th", "final_consonant", start=2.0)]
    strict = replace(issue("strict", "short_i", start=3.0), meant="strict")
    sync = [replace(issue("sync", "short_i", start=4.0), meant="sync"),
            replace(issue("Sync", "short_i", start=5.0), meant="Sync")]
    bearer = replace(issue("bearer", "omitted_syllable", start=6.0), meant="bearer")
    ranked = rank_session_words([*measured, strict, *sync, bearer])
    # First the verified ones from `misheard` (sorted by occurrences then order), then the measured ones.
    assert [i.word for i in ranked] == ["sync", "strict", "bearer", "think", "very"]


def test_practice_words_show_a_verified_misheard_word_first(store):
    turn_id = make_turn(store)
    measured = [(turn_id, issue(name, "th", "v_b", "final_consonant")) for name in ("alpha", "bravo", "charlie",
                                                                                     "delta", "echo")]
    strict = (turn_id, replace(issue("strict", "short_i"), meant="strict"))
    items = build_practice_words([*measured, strict], store, load_catalog())
    assert [i["word"] for i in items] == ["strict", "alpha", "bravo", "charlie", "delta"]


def test_a_word_that_failed_different_sounds_keeps_them_all_in_one_entry(store):
    data = [issue("data", "th", start=0.0), issue("data", "th", start=0.2)]
    first, second = issue("strict", "short_i", start=0.5), issue("Strict", "final_consonant", start=1.0)
    ranked = rank_session_words([*data, first, second])
    # One entry per word with the union of its sounds; with two sounds, strict ranks ahead of data.
    assert ranked == [replace(first, categories=("short_i", "final_consonant")), data[0]]
    turn_a, turn_b = make_turn(store), make_turn(store)
    pairs = [(turn_a, data[0]), (turn_a, data[1]), (turn_a, first), (turn_b, second)]
    items = build_practice_words(pairs, store, load_catalog())
    assert [(i["word"], [c["id"] for c in i["categories"]]) for i in items] == [
        ("strict", ["short_i", "final_consonant"]), ("data", ["th"])]
    saved = store.find_pron_word("strict")
    assert (saved.categories, saved.turn_id, saved.clip_start) == (("short_i", "final_consonant"), turn_a, 0.5)


def make_turn(store) -> int:
    session_id = store.create_session("conversation", "t", "haiku", "sonnet")
    return store.add_turn(session_id, 1, "q", "a", speech_wav())


def old_pending(store, turn_id: int, *words: str) -> None:
    for word in words:
        store.add_pron_word(word, "/x/", f"/{word}/", ["th"], turn_id, 0.0, 0.4)


def test_practice_words_take_up_to_five_with_two_slots_for_old_pending_words(tmp_path):
    catalog = load_catalog()
    names = ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot"]  # 6 from the session, most to least important
    for pending, shown in ((3, 3), (0, 5), (1, 4)):  # old pending words -> session words that fit
        store = Store(tmp_path / f"{pending}.db", tmp_path / f"audio{pending}")
        turn_id = make_turn(store)
        old_pending(store, turn_id, *[f"old{k}" for k in range(pending)])
        items = build_practice_words([(turn_id, issue(name, "th")) for name in names], store, catalog)
        old = min(pending, PRACTICE_WORDS_PENDING)
        assert len(items) == PRACTICE_WORDS_MAX == shown + old
        assert [i["word"] for i in items[:shown]] == names[:shown]
        assert [i["source"] for i in items] == ["session"] * shown + ["pending"] * old
        assert {i["word"] for i in items[shown:]} <= {f"old{k}" for k in range(pending)}
        assert all(i["level"] == 3 and i["has_clip"] for i in items)
        saved = {w.word: w for w in store.list_pron_words()}
        assert all(saved[name].level == 3 for name in names[:shown])  # shown ones enter history at level 3
        assert not set(names[shown:]) & set(saved)  # ones that don't fit are not saved
    th = catalog.categories["th"]
    assert set(items[0]) == {"id", "word", "display", "level", "produced_ipa", "expected_ipa", "categories", "source",
                             "has_clip"}
    assert (items[0]["produced_ipa"], items[0]["expected_ipa"]) == ("/alphax/", "/alpha/")
    assert items[0]["categories"] == [{"id": "th", "name": th.name, "explanation": th.explanation}]


def added_days_ago(tmp_path, word: str, days: int) -> None:
    """Makes a history word appear as if it entered `days` days ago (added_at and last_seen, in UTC as stored by Store)."""
    moment = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
    with sqlite3.connect(tmp_path / "app.db") as conn:
        conn.execute("UPDATE pron_words SET added_at = ?, last_seen = ? WHERE word = ?", (moment, moment, word))


def test_pending_slots_prefer_words_from_before_today(store, tmp_path):
    turn_id = make_turn(store)
    old_pending(store, turn_id, "older", "oldest", "today", "earlier")
    for word in ("today", "earlier"):  # today's, failed: by level they would come first
        store.record_pron_attempt(store.find_pron_word(word).id, False, "practice", "/x/", ["th"])
    added_days_ago(tmp_path, "older", 1)
    added_days_ago(tmp_path, "oldest", 5)
    items = build_practice_words([(turn_id, issue("alpha", "th"))], store, load_catalog())
    assert [(i["word"], i["source"]) for i in items] == [
        ("alpha", "session"), ("older", "pending"), ("oldest", "pending")]
    # If there are no pending words from previous days, any pending word is eligible.
    for word in ("older", "oldest"):
        store.remove_pron_word(store.find_pron_word(word).id)
    items = build_practice_words([(turn_id, issue("bravo", "th"))], store, load_catalog())
    assert items[0]["word"] == "bravo" and {(i["word"], i["source"]) for i in items[1:]} == {
        ("today", "pending"), ("earlier", "pending")}


def test_practice_words_skip_words_blocked_by_false_alarms(store):
    turn_id = make_turn(store)
    # Old pending words: "I said it right" after an attempt leaves the word in history, with that sound blocked.
    old_pending(store, turn_id, "blocked", "spare")
    store.add_pron_word("partly", "/x/", "/partly/", ["th", "v_b"], turn_id, 0.0, 0.4)
    store.record_pron_attempt(store.find_pron_word("blocked").id, False, "practice", "/x/", ["th"])  # 3 -> 1: first one
    for _ in range(FALSE_ALARM_LIMIT):  # two "I said it right" clicks block that sound for that word
        store.record_false_alarm("think", "th")
        store.record_false_alarm("data", "v_b")
        store.record_false_alarm("blocked", "th")
        store.record_false_alarm("partly", "v_b")
    store.record_false_alarm("very", "v_b")  # only one: does not block yet
    think = [(turn_id, issue("think", "th")) for _ in range(2)]  # most repeated, but blocked: takes no slot
    others = [(turn_id, issue(word, "th")) for word in ("alpha", "bravo", "charlie")]
    items = build_practice_words(
        [*think, (turn_id, issue("very", "v_b")), (turn_id, issue("data", "th", "v_b")), *others], store, load_catalog())
    # data competes with a single category (the blocked one is removed before sorting): ties with very, which appeared earlier.
    assert [(i["word"], i["source"]) for i in items[:3]] == [("very", "session"), ("data", "session"), ("alpha", "session")]
    assert [c["id"] for c in items[1]["categories"]] == ["th"]
    # blocked takes neither of the 2 pending slots, and partly appears only with its allowed sound.
    assert {(i["word"], i["source"], tuple(c["id"] for c in i["categories"])) for i in items[3:]} == {
        ("partly", "pending", ("th",)), ("spare", "pending", ("th",))}
    assert len(items) == PRACTICE_WORDS_MAX
    saved = {w.word: w for w in store.list_pron_words()}
    assert "think" not in saved and saved["data"].categories == ("th",)


def test_a_session_word_already_pending_keeps_its_level_and_is_not_repeated_as_pending(store):
    turn_id = make_turn(store)
    old_pending(store, turn_id, "think", "older")
    store.record_pron_attempt(store.find_pron_word("think").id, False, "practice", "/tɪŋk/", ["th"])  # 3 -> 1
    items = build_practice_words([(turn_id, issue("think", "th", "v_b"))], store, load_catalog())
    assert [(i["word"], i["source"], i["level"]) for i in items] == [("think", "session", 1), ("older", "pending", 3)]
    assert store.find_pron_word("think").categories == ("th", "v_b")


def closing_kinds(events) -> list[str]:
    closing = {"report_pending", "report", "lesson_result_pending", "lesson_result", "practice_words"}
    return [kind for kind in kinds(events) if kind in closing]


async def test_conversation_end_emits_practice_words_before_ended_and_interview_emits_them_after_the_report(store):
    # No issues and no pending words in history: the list arrives empty.
    session, events, *_ = await open_practice(
        store, stt=FakeSTT(PRON_TEXT), pronouncer=fake_pronouncer(script=[spoken(PRON_TEXT, SAID_WELL)]))
    await session.handle_turn(speech_wav())
    await session.finish()
    await session.close()
    assert events[-1] == {"type": "practice_words", "words": []}

    # Conversation: Finishing only returns the list, once.
    session, events, *_ = await open_practice(
        store, stt=FakeSTT(PRON_TEXT), pronouncer=fake_pronouncer(script=[spoken(PRON_TEXT, SAID_TINK_BERY)]))
    await session.handle_turn(speech_wav())
    await session.finish()
    await session.finish()
    await session.close()
    assert closing_kinds(events) == ["practice_words"] and kinds(events)[-1] == "practice_words"
    assert [(w["word"], w["source"], w["level"], w["has_clip"]) for w in events[-1]["words"]] == [
        ("think", "session", 3, True), ("very", "session", 3, True)]
    assert {w.word for w in store.list_pron_words()} == {"think", "very"}

    # Interview: after the report. This time they were said well (+2), so they appear as old pending words.
    session, events, *_ = await open_practice(
        store, config=make_interview(5), stt=FakeSTT(PRON_TEXT),
        pronouncer=fake_pronouncer(script=[spoken(PRON_TEXT, SAID_WELL)]))
    await session.handle_turn(speech_wav())
    await session.finish()
    await session.close()
    assert closing_kinds(events) == ["report_pending", "report", "practice_words"]
    assert kinds(events)[-1] == "practice_words"
    assert {(w["word"], w["source"], w["level"]) for w in events[-1]["words"]} == {
        ("think", "pending", 5), ("very", "pending", 5)}


async def test_conversation_end_waits_for_pending_analyses_only_when_they_can_add_words(store):
    async def finish_with(pronouncer) -> list[str]:
        events: list[dict] = []

        async def emit(event: dict) -> None:
            events.append(event)

        brain = SlowBrain(ScriptedResponder(), coach_delay=0.5)
        session = await PracticeSession.start(CONFIG, brain, FakeSTT(PRON_TEXT), FakeTTS(), store, emit,
                                              pronouncer=pronouncer)
        await session.handle_turn(speech_wav())
        started = time.perf_counter()
        await session.finish()
        waited = time.perf_counter() - started
        closing = kinds(events)
        await session.close()  # on close, it does wait for the Coach: its feedback is saved
        assert "feedback" in kinds(events)
        return closing, waited

    # Without pronunciation the list cannot grow: finish() does not wait for the Coach.
    closing, waited = await finish_with(None)
    assert closing[-1] == "practice_words" and "feedback" not in closing and waited < 0.3
    # When measuring pronunciation, the pending analysis can add words: it waits.
    closing, waited = await finish_with(fake_pronouncer(script=[spoken(PRON_TEXT, SAID_TINK_BERY)]))
    assert closing.index("feedback") < closing.index("practice_words") and waited >= 0.3


async def test_practice_words_follow_the_lesson_result_and_also_a_failed_report_or_result(store):
    session, events, *_ = await open_practice(
        store, config=make_lesson(1), stt=FakeSTT(PRON_TEXT),
        pronouncer=fake_pronouncer(script=[spoken(PRON_TEXT, SAID_TINK_BERY)]))
    await session.handle_turn(speech_wav())  # the single question: the lesson closes automatically
    await session.close()
    assert closing_kinds(events) == ["lesson_result_pending", "lesson_result", "practice_words"]
    assert events[-2]["result"] is not None and [w["word"] for w in events[-1]["words"]] == ["think", "very"]

    for responder, config, kind, key in ((ScriptedResponder(report_error=True), make_interview(1), "report", "report"),
                                         (ScriptedResponder(result_error=True), make_lesson(1), "lesson_result", "result")):
        session, events, *_ = await open_practice(store, responder, config=config)
        await session.handle_turn(speech_wav())  # the single answer: closes automatically, but the Coach does not reply
        await session.close()
        assert closing_kinds(events)[-2:] == [kind, "practice_words"] and kinds(events)[-1] == "practice_words"
        assert events[-2][key] is None


async def test_practice_words_still_go_out_once_when_the_report_or_result_breaks(store, monkeypatch):
    async def broken(self):
        raise RuntimeError("fallo inesperado")

    for config, method in ((make_interview(5), "_finish_interview"), (make_lesson(3), "_finish_lesson")):
        monkeypatch.setattr(PracticeSession, method, broken)
        session, events, *_ = await open_practice(
            store, config=config, stt=FakeSTT(PRON_TEXT),
            pronouncer=fake_pronouncer(script=[spoken(PRON_TEXT, SAID_TINK_BERY)]))
        await session.handle_turn(speech_wav())
        with pytest.raises(RuntimeError, match="fallo inesperado"):
            await session.finish()  # main.py turns it into an `error` event before `ended`
        await session.finish()
        await session.close()
        assert kinds(events).count("practice_words") == 1 and kinds(events)[-1] == "practice_words"
        assert [w["word"] for w in events[-1]["words"]] == ["think", "very"]


# The class with the companion: section tag, typed doubts, and a voice that never reads code.

CLASS_TITLES = ("Guards", "Roles")
CORRECTED_TEXT = "I have worked there for two years"


def class_config_in(store, **overrides):
    """A ready class in the DB and its session config, with two sections: Guards and Roles."""
    class_id = ready_class_in(store)[1].id
    return make_config(mode="class", class_id=class_id, class_titles=CLASS_TITLES, **overrides)


def turn_count(store, session_id: int) -> int:
    with closing(sqlite3.connect(store._db_path)) as conn:
        return conn.execute("SELECT COUNT(*) FROM turns WHERE session_id = ?", (session_id,)).fetchone()[0]


def companion_answers(reply: str):
    """Companion replies `reply` to everything except the greeting; the Coach as usual."""
    base = ScriptedResponder()

    def respond(system: str, text: str) -> str:
        if "spoken English coach" in system or text == START_TOKEN:
            return base(system, text)
        return reply

    return respond


async def test_a_spoken_doubt_carries_its_section(store):
    config = class_config_in(store)
    session, events, interlocutor, _coach = await open_practice(store, config=config)
    assert session.section == 0
    events.clear()
    await session.set_section(1)
    assert events == []  # switching sections produces no reply
    await session.handle_turn(speech_wav())
    await session.close()
    assert interlocutor.sent[-1] == f"[SECTION 2/2: Roles] {TEXT}"
    assert store.get_class(config.class_id).section == 1
    assert "error" not in kinds(events)


async def test_the_session_starts_at_the_remembered_section(store):
    session, _events, interlocutor, _coach = await open_practice(store, config=class_config_in(store, class_section=2))
    assert session.section == 2
    await session.handle_turn(speech_wav())
    await session.close()
    assert interlocutor.sent[-1] == f"[ACTIVITY] {TEXT}"  # the section after the last one is the activity


async def test_a_typed_doubt_goes_only_to_companion_and_is_not_a_turn(store):
    session, events, interlocutor, coach = await open_practice(store, config=class_config_in(store))
    events.clear()
    await session.ask_typed("  How do I read a header?  ")
    await session.close()
    assert interlocutor.sent[-1] == "[TYPED] [SECTION 1/2: Guards] How do I read a header?"
    assert kinds(events) == ["reply_text", "reply_audio"]
    assert events[0]["text"] == "Nice! Tell me more." and session.last_partner_line == "Nice! Tell me more."
    assert turn_count(store, session.session_id) == 0 and coach.sent == [] and store.studied_days() == set()
    assert session.answers == 0


async def test_a_typed_doubt_ends_the_correction_of_the_spoken_turn_before(store):
    session, events, interlocutor, _coach = await open_practice(store, config=class_config_in(store))
    await session.handle_turn(speech_wav())
    await settle(session)
    turn_id = next(e for e in events if e["type"] == "transcript")["turn_id"]
    await session.ask_typed("And roles?")
    events.clear()
    await session.correct_turn(turn_id, CORRECTED_TEXT)
    await session.close()
    # Otherwise, redo_last would replace the typed doubt exchange in the companion's context.
    assert events == [{"type": "error", "message": CORRECTION_NOT_LAST}]
    assert interlocutor.redone == [] and store.get_turn(turn_id)["transcript"] == TEXT


async def test_a_correction_redoes_the_turn_with_its_own_section_tag(store):
    session, events, interlocutor, _coach = await open_practice(store, config=class_config_in(store))
    await session.handle_turn(speech_wav())
    await settle(session)
    turn_id = next(e for e in events if e["type"] == "transcript")["turn_id"]
    await session.set_section(1)  # moved after speaking
    await session.correct_turn(turn_id, CORRECTED_TEXT)
    await settle(session)
    await session.close()
    assert interlocutor.redone == [f"[SECTION 1/2: Guards] {CORRECTED_TEXT}"]  # the turn's section, not the current one


async def test_a_typed_doubt_waits_while_a_correction_is_redone(store):
    brain = SlowBrain(ScriptedResponder())
    session, events, interlocutor, _coach = await open_practice(store, config=class_config_in(store), brain=brain)
    await session.handle_turn(speech_wav())
    await settle(session)
    turn_id = next(e for e in events if e["type"] == "transcript")["turn_id"]
    await session.correct_turn(turn_id, CORRECTED_TEXT)
    events.clear()
    await session.ask_typed("And roles?")  # the Coach is still redoing the corrected turn's feedback
    assert events == [{"type": "error", "message": ASK_BUSY}]
    await settle(session)
    await session.ask_typed("And roles?")
    await session.close()
    assert interlocutor.sent[-1] == "[TYPED] [SECTION 1/2: Guards] And roles?"


async def test_a_typed_doubt_has_1_to_2000_characters(store):
    session, events, interlocutor, _coach = await open_practice(store, config=class_config_in(store))
    events.clear()
    for text in ("   ", "x" * (ASK_MAX + 1)):
        await session.ask_typed(text)
    assert events == [{"type": "error", "message": ASK_LENGTH}] * 2
    assert interlocutor.sent == [START_TOKEN]
    await session.ask_typed(f" {'x' * ASK_MAX} ")  # leading and trailing spaces do not count
    await session.close()
    assert interlocutor.sent[-1] == f"[TYPED] [SECTION 1/2: Guards] {'x' * ASK_MAX}"


async def test_a_typed_doubt_companion_cannot_answer_is_the_usual_error(store):
    session, events, *_ = await open_practice(store, ScriptedResponder(interlocutor_error=True),
                                              config=class_config_in(store))
    events.clear()
    await session.ask_typed("And roles?")
    await session.close()
    assert events == [{"type": "error", "message": "The interlocutor did not reply: Usage limit reached"}]


async def test_a_typed_doubt_after_the_session_ended_is_refused(store):
    session, events, interlocutor, _coach = await open_practice(store, config=class_config_in(store))
    await session.finish()
    events.clear()
    await session.ask_typed("And roles?")
    await session.close()
    assert events == [{"type": "error", "message": session._over_message()}]
    assert interlocutor.sent == [START_TOKEN]


@pytest.mark.parametrize("index", [-1, 3])
async def test_a_section_out_of_range_is_refused(store, index):
    config = class_config_in(store)
    session, events, *_ = await open_practice(store, config=config)
    await session.set_section(2)  # the activity, after the last section, does exist
    events.clear()
    await session.set_section(index)
    await session.close()
    assert events == [{"type": "error", "message": "Invalid message."}]
    assert session.section == 2 and store.get_class(config.class_id).section == 2


async def test_typed_doubts_and_sections_only_exist_in_a_class(store):
    session, events, interlocutor, _coach = await open_practice(store)
    events.clear()
    await session.set_section(0)
    await session.ask_typed("How do I read a header?")
    await session.handle_turn(speech_wav())
    await session.close()
    assert events[:2] == [{"type": "error", "message": NOT_A_CLASS}] * 2
    assert interlocutor.sent == [START_TOKEN, TEXT]  # no section tag outside a class


async def test_the_voice_never_reads_code(store):
    tts = FakeTTS()
    session, events, *_ = await open_practice(store, companion_answers("Look:\n```ts\nconst a = 1;\n```\nThat's it."),
                                              config=class_config_in(store), tts=tts)
    events.clear()
    await session.ask_typed("Show me")
    await session.close()
    assert tts.texts[-1] == "Look: That's it."
    assert events[0]["text"].count("```") == 2  # the chat receives the full text, including its code
    assert base64.b64decode(events[1]["audio_b64"]) == b"WAV:Look: That's it."


async def test_outside_a_class_the_voice_reads_the_reply_as_it_is(store):
    tts = FakeTTS()
    reply = "Look:\n```ts\nconst a = 1;\n```\nThat's it."
    session, *_ = await open_practice(store, companion_answers(reply), tts=tts)
    await session.handle_turn(speech_wav())
    await session.close()
    assert tts.texts[-1] == reply


async def test_a_reply_with_only_code_has_no_audio(store):
    tts = FakeTTS()
    session, events, *_ = await open_practice(store, companion_answers("```ts\nconst a = 1;\n```"),
                                              config=class_config_in(store), tts=tts)
    said = list(tts.texts)
    events.clear()
    await session.ask_typed("Show me")
    await session.close()
    assert kinds(events) == ["reply_text", "reply_audio"]
    assert events[-1] == {"type": "reply_audio", "mime": "audio/wav", "audio_b64": None, "visemes": []}
    assert tts.texts == said  # Kokoro receives nothing
