import json
import sqlite3
from datetime import datetime
from pathlib import Path

from app.store.db import Profile, Store


def make_store(tmp_path: Path) -> Store:
    return Store(tmp_path / "app.db", tmp_path / "audio")


def test_session_lifecycle(tmp_path):
    store = make_store(tmp_path)
    sid = store.create_session("conversation", "remote work", "haiku", "sonnet")
    session = store.get_session(sid)
    assert (session["mode"], session["topic"], session["ended_at"]) == ("conversation", "remote work", None)
    store.end_session(sid)
    assert store.get_session(sid)["ended_at"] is not None


def test_turns_get_consecutive_idx_and_audio_file(tmp_path):
    store = make_store(tmp_path)
    sid = store.create_session("conversation", "", "haiku", "sonnet")
    t1 = store.add_turn(sid, 1, "How are you?", "I am fine", b"RIFF-fake")
    t2 = store.add_turn(sid, 1, "Why?", "Because", None)
    turn1, turn2 = store.get_turn(t1), store.get_turn(t2)
    assert (turn1["idx"], turn2["idx"]) == (1, 2)
    assert turn1["prompt_text"] == "How are you?"
    assert Path(turn1["audio_path"]).read_bytes() == b"RIFF-fake"
    assert turn2["audio_path"] is None


def test_reply_and_analysis_are_stored_as_json(tmp_path):
    store = make_store(tmp_path)
    t = store.add_turn(store.create_session("conversation", "", "haiku", "sonnet"), 1, "Q", "A", None)
    store.set_turn_reply(t, "Nice!")
    store.set_turn_analysis(t, {"wpm": 120.0}, {"content": "ok"})
    turn = store.get_turn(t)
    assert turn["reply_text"] == "Nice!"
    assert json.loads(turn["fluency_json"]) == {"wpm": 120.0}
    assert json.loads(turn["feedback_json"]) == {"content": "ok"}


def test_analysis_without_feedback_keeps_null(tmp_path):
    store = make_store(tmp_path)
    t = store.add_turn(store.create_session("conversation", "", "haiku", "sonnet"), 1, "Q", "A", None)
    store.set_turn_analysis(t, {"wpm": 0.0}, None)
    assert store.get_turn(t)["feedback_json"] is None


def test_recurrent_errors_are_counted_and_ranked(tmp_path):
    store = make_store(tmp_path)
    store.record_errors([("grammar/since-vs-for", "since two years", "for two years")])
    store.record_errors([
        ("grammar/since-vs-for", "since three months", "for three months"),
        ("vocab/make-vs-do", "make homework", "do homework"),
    ])
    top = store.top_errors(5)
    assert [e.category for e in top] == ["grammar/since-vs-for", "vocab/make-vs-do"]
    assert top[0].count == 2
    assert (top[0].last_example, top[0].last_correction) == ("since three months", "for three months")
    assert store.top_errors(1) == top[:1]


def test_data_persists_after_reopening(tmp_path):
    make_store(tmp_path).record_errors([("vocab/x", "a", "b")])
    assert make_store(tmp_path).top_errors(5)[0].category == "vocab/x"


def test_old_database_is_migrated_with_latency_column(tmp_path):
    import sqlite3

    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE sessions (id INTEGER PRIMARY KEY AUTOINCREMENT, mode TEXT NOT NULL, topic TEXT NOT NULL DEFAULT '',
            started_at TEXT NOT NULL, ended_at TEXT, interlocutor_model TEXT NOT NULL, coach_model TEXT NOT NULL);
        CREATE TABLE turns (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id INTEGER NOT NULL REFERENCES sessions(id),
            idx INTEGER NOT NULL, attempt INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL,
            prompt_text TEXT NOT NULL DEFAULT '', transcript TEXT NOT NULL, audio_path TEXT, reply_text TEXT,
            fluency_json TEXT, feedback_json TEXT);
        INSERT INTO sessions (mode, topic, started_at, interlocutor_model, coach_model) VALUES ('conversation', 't', 'now', 'h', 's');
        INSERT INTO turns (session_id, idx, created_at, transcript, reply_text) VALUES (1, 1, 'now', 'hello there', 'hi');
    """)
    conn.commit()
    conn.close()

    store = Store(db, tmp_path / "audio")
    turn = store.get_turn(1)
    assert (turn["transcript"], turn["reply_text"], turn["latency_s"]) == ("hello there", "hi", None)
    store.set_turn_latency(1, 2.3456)
    assert store.get_turn(1)["latency_s"] == 2.35
    Store(db, tmp_path / "audio")  # reopening does not re-migrate or fail


def test_profile_is_empty_until_saved(tmp_path):
    assert make_store(tmp_path).get_profile() == Profile(target_role="", job_description="", experience="")


def test_profile_is_saved_and_updated_in_a_single_row(tmp_path):
    store = make_store(tmp_path)
    store.save_profile(Profile("Backend developer", "We use Kafka and AWS.", "Construí una API de pagos — 3 años"))
    assert store.get_profile() == Profile("Backend developer", "We use Kafka and AWS.", "Construí una API de pagos — 3 años")
    store.save_profile(Profile(target_role="Data engineer"))
    assert make_store(tmp_path).get_profile() == Profile(target_role="Data engineer")
    conn = sqlite3.connect(tmp_path / "app.db")
    count, updated_at = conn.execute("SELECT COUNT(*), MAX(updated_at) FROM profile").fetchone()
    conn.close()
    assert count == 1
    assert updated_at is not None


def test_session_report_is_stored_as_readable_json(tmp_path):
    store = make_store(tmp_path)
    sid = store.create_session("interview", "backend developer", "haiku", "sonnet")
    assert store.get_session(sid)["report_json"] is None
    report = {"overall": "Buen ritmo, pero falta el resultado en STAR.", "scores": {"content": 3}}
    store.set_session_report(sid, report)
    raw = store.get_session(sid)["report_json"]
    assert "Buen ritmo" in raw and "\\u" not in raw  # ensure_ascii=False: accents remain readable
    assert json.loads(raw) == report


def test_profile_name_is_saved_and_read(tmp_path):
    store = make_store(tmp_path)
    assert store.get_profile().name == ""
    store.save_profile(Profile("Dev", "jd", "exp", name="Alex"))
    assert make_store(tmp_path).get_profile() == Profile("Dev", "jd", "exp", "Alex")


def test_old_profile_table_without_name_is_migrated_keeping_the_row(tmp_path):
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE profile (id INTEGER PRIMARY KEY CHECK (id = 1), target_role TEXT NOT NULL DEFAULT '',
            job_description TEXT NOT NULL DEFAULT '', experience TEXT NOT NULL DEFAULT '', updated_at TEXT);
        INSERT INTO profile VALUES (1, 'Backend', 'jd', 'exp', 'ayer');
    """)
    conn.commit()
    conn.close()
    store = Store(db, tmp_path / "audio")
    assert store.get_profile() == Profile("Backend", "jd", "exp", "")
    store.save_profile(Profile("Backend", "jd", "exp", "Alex"))
    assert store.get_profile().name == "Alex"


def test_old_database_without_report_nor_latency_is_migrated_without_losing_rows(tmp_path):
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE sessions (id INTEGER PRIMARY KEY AUTOINCREMENT, mode TEXT NOT NULL, topic TEXT NOT NULL DEFAULT '',
            started_at TEXT NOT NULL, ended_at TEXT, interlocutor_model TEXT NOT NULL, coach_model TEXT NOT NULL);
        CREATE TABLE turns (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id INTEGER NOT NULL REFERENCES sessions(id),
            idx INTEGER NOT NULL, attempt INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL,
            prompt_text TEXT NOT NULL DEFAULT '', transcript TEXT NOT NULL, audio_path TEXT, reply_text TEXT,
            fluency_json TEXT, feedback_json TEXT);
        CREATE TABLE errors (category TEXT PRIMARY KEY, count INTEGER NOT NULL, last_example TEXT NOT NULL,
            last_correction TEXT NOT NULL, last_seen TEXT NOT NULL);
        INSERT INTO sessions (mode, topic, started_at, ended_at, interlocutor_model, coach_model)
            VALUES ('conversation', 'remote work', 'ayer', 'ayer', 'haiku', 'sonnet');
        INSERT INTO turns (session_id, idx, created_at, transcript, reply_text) VALUES (1, 1, 'ayer', 'hello there', 'hi');
        INSERT INTO errors VALUES ('grammar/articles', 4, 'a apple', 'an apple', 'ayer');
    """)
    conn.commit()
    conn.close()

    store = Store(db, tmp_path / "audio")
    session = store.get_session(1)
    assert (session["topic"], session["ended_at"], session["report_json"]) == ("remote work", "ayer", None)
    turn = store.get_turn(1)
    assert (turn["transcript"], turn["reply_text"], turn["latency_s"]) == ("hello there", "hi", None)
    assert (store.top_errors(1)[0].category, store.top_errors(1)[0].count) == ("grammar/articles", 4)
    assert store.get_profile() == Profile()
    store.set_session_report(1, {"overall": "ok"})
    reopened = Store(db, tmp_path / "audio")  # reopening does not re-migrate or fail
    assert json.loads(reopened.get_session(1)["report_json"]) == {"overall": "ok"}


def test_lesson_stats_are_empty_until_a_lesson_is_practiced(tmp_path):
    assert make_store(tmp_path).lesson_stats() == {}


def test_lesson_result_is_counted_and_keeps_the_last_score(tmp_path):
    store = make_store(tmp_path)
    store.record_lesson_result("star", 2)
    store.record_lesson_result("star", 4)
    store.record_lesson_result("buying_time", 3)
    stats = make_store(tmp_path).lesson_stats()  # survives reopening the database
    assert set(stats) == {"star", "buying_time"}
    star = stats["star"]
    assert (star.lesson_id, star.times_practiced, star.last_score) == ("star", 2, 4)
    assert star.last_practiced is not None
    assert (stats["buying_time"].times_practiced, stats["buying_time"].last_score) == (1, 3)


def test_old_database_without_lessons_table_gets_it_keeping_its_rows(tmp_path):
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE profile (id INTEGER PRIMARY KEY CHECK (id = 1), name TEXT NOT NULL DEFAULT '',
            target_role TEXT NOT NULL DEFAULT '', job_description TEXT NOT NULL DEFAULT '',
            experience TEXT NOT NULL DEFAULT '', updated_at TEXT);
        INSERT INTO profile VALUES (1, 'Alex', 'Frontend developer', 'jd', 'exp', 'ayer');
    """)
    conn.commit()
    conn.close()
    store = Store(db, tmp_path / "audio")
    assert store.get_profile() == Profile("Frontend developer", "jd", "exp", "Alex")
    assert store.lesson_stats() == {}
    store.record_lesson_result("star", 5)
    assert Store(db, tmp_path / "audio").lesson_stats()["star"].last_score == 5


def test_companion_voice_round_trip_and_save_profile_keeps_it(tmp_path):
    store = make_store(tmp_path)
    assert store.get_companion_voice("maya") is None
    store.set_companion_voice("maya", "af_bella", 1.1)
    store.save_profile(Profile("Dev", "jd", "exp", "Alex"))
    reopened = make_store(tmp_path)
    assert reopened.get_companion_voice("maya") == ("af_bella", 1.1)
    assert reopened.get_profile() == Profile("Dev", "jd", "exp", "Alex")


def test_old_database_gets_character_id_and_companion_voice_table(tmp_path):
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE profile (id INTEGER PRIMARY KEY CHECK (id = 1), name TEXT NOT NULL DEFAULT '',
            target_role TEXT NOT NULL DEFAULT '', job_description TEXT NOT NULL DEFAULT '',
            experience TEXT NOT NULL DEFAULT '', updated_at TEXT);
        INSERT INTO profile VALUES (1, 'Alex', 'Frontend developer', 'jd', 'exp', 'ayer');
    """)
    conn.commit()
    conn.close()
    store = Store(db, tmp_path / "audio")
    assert store.get_character_id() is None
    assert store.get_companion_voice("maya") is None and store.get_companion_knobs("maya") is None
    store.set_character_id("maya")
    store.set_companion_voice("maya", "bf_lily", 1.0, TEST_KNOBS)
    reopened = Store(db, tmp_path / "audio")
    assert reopened.get_character_id() == "maya"
    assert reopened.get_companion_voice("maya") == ("bf_lily", 1.0)
    assert reopened.get_companion_knobs("maya") == TEST_KNOBS
    assert store.get_profile() == Profile("Frontend developer", "jd", "exp", "Alex")


TEST_KNOBS = {"pitch": 2.0, "timbre": 10.0, "expressiveness": 1.2, "pauses": 0.35}


def test_companion_knobs_are_saved_with_the_voice_and_kept_when_only_the_voice_changes(tmp_path):
    store = make_store(tmp_path)
    store.set_companion_voice("maya", "af_heart", 1.0)
    assert store.get_companion_knobs("maya") is None  # no knobs saved: defaults from character.yaml
    store.set_companion_voice("maya", "af_heart", 1.0, TEST_KNOBS)
    store.set_companion_voice("maya", "af_bella", 1.0)
    reopened = make_store(tmp_path)
    assert reopened.get_companion_voice("maya") == ("af_bella", 1.0)
    assert reopened.get_companion_knobs("maya") == TEST_KNOBS


def test_profile_vocabulary_round_trip(tmp_path):
    store = make_store(tmp_path)
    assert store.get_profile().vocabulary == ()
    store.save_profile(Profile("Dev", "jd", "exp", "Alex", ("AcmePay", "Redis", "ñandú")))
    assert make_store(tmp_path).get_profile() == Profile("Dev", "jd", "exp", "Alex", ("AcmePay", "Redis", "ñandú"))


def test_profile_saved_before_the_vocabulary_column_reads_it_empty_and_keeps_the_rest(tmp_path):
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE profile (id INTEGER PRIMARY KEY CHECK (id = 1), target_role TEXT NOT NULL DEFAULT '',
            job_description TEXT NOT NULL DEFAULT '', experience TEXT NOT NULL DEFAULT '',
            name TEXT NOT NULL DEFAULT '', updated_at TEXT);
        INSERT INTO profile VALUES (1, 'Backend', 'jd', 'exp', 'Alex', 'ayer');
    """)
    conn.commit()
    conn.close()
    store = Store(db, tmp_path / "audio")
    assert store.get_profile() == Profile("Backend", "jd", "exp", "Alex")
    assert store.get_profile().vocabulary == ()
    store.save_profile(Profile("Backend", "jd", "exp", "Alex", ("Kafka",)))
    assert store.get_profile().vocabulary == ("Kafka",)


def test_invalid_vocabulary_json_reads_as_empty(tmp_path):
    store = make_store(tmp_path)
    store.save_profile(Profile("Dev", "jd", "exp", "Alex", ("Kafka",)))
    for bad in ("not json", '{"a": 1}', '[1, 2]', '["ok", 3]', "null"):
        conn = sqlite3.connect(tmp_path / "app.db")
        conn.execute("UPDATE profile SET vocabulary = ?", (bad,))
        conn.commit()
        conn.close()
        assert store.get_profile() == Profile("Dev", "jd", "exp", "Alex")


# --- Phase 3: pronunciation ---

from datetime import datetime, timedelta  # noqa: E402

import pytest  # noqa: E402

from app.store.db import apply_level_change  # noqa: E402


@pytest.mark.parametrize("level, gained, kind, expected", [
    (3, 0, "practice", (6, 3)),
    (3, 0, "spoken", (5, 2)),
    (3, 0, "fail", (1, -2)),
    (19, 0, "practice", (20, 1)),
    (3, 4, "practice", (5, 2)),
    (3, 6, "spoken", (3, 0)),
    (3, -4, "practice", (6, 3)),  # `gained` is net: a miss today lets you recover what it deducted
    (20, 0, "fail", (16, -4)),
])
def test_apply_level_change_follows_the_design_table(level, gained, kind, expected):
    assert apply_level_change(level, gained, kind) == expected


def _add(store, word="sync", cats=("short_i",), ipa="sɪŋk", turn_id=None):
    return store.add_pron_word(word, ipa, "sɪŋk", list(cats), turn_id, 0.5, 1.0)


def test_new_pron_word_enters_at_level_3_and_an_existing_one_keeps_its_level(tmp_path):
    store = make_store(tmp_path)
    first = _add(store, "Sync,")
    assert (first.word, first.level, first.status, first.categories) == ("sync", 3, "pending", ("short_i",))
    store.record_pron_attempt(first.id, True, "practice", "sɪŋk", ["short_i"])
    again = store.add_pron_word("sync", "siŋk", "sɪŋk", ["z"], None, 2.0, 2.5)
    assert again.id == first.id
    assert again.level == 6
    assert set(again.categories) == {"short_i", "z"}
    assert again.produced_ipa == "siŋk"
    assert (again.clip_start, again.clip_end) == (2.0, 2.5)
    assert store.find_pron_word("SYNC.").id == first.id
    assert store.get_pron_word(999) is None


def test_attempts_move_the_level_with_the_daily_cap_and_master_at_20(tmp_path):
    store = make_store(tmp_path)
    word = _add(store)
    day1 = datetime(2026, 10, 1, 10, 0)
    levels = [store.record_pron_attempt(word.id, True, "practice", "", [], now=day1).level for _ in range(3)]
    assert levels == [6, 9, 9]
    day2 = datetime(2026, 10, 2, 10, 0)
    assert store.record_pron_attempt(word.id, True, "practice", "", [], now=day2).level == 12
    failed = store.record_pron_attempt(word.id, False, "practice", "", [], now=day2)
    assert (failed.level, failed.times_practiced, failed.last_ok) == (8, 5, False)
    day = day2
    while store.get_pron_word(word.id).level < 20:
        day += timedelta(days=1)
        store.record_pron_attempt(word.id, True, "said_well", "", [], now=day)
    mastered = store.get_pron_word(word.id)
    assert (mastered.level, mastered.status) == (20, "mastered")
    dropped = store.record_pron_attempt(word.id, False, "spoken", "", [], now=day + timedelta(days=1))
    assert (dropped.level, dropped.status) == (16, "pending")


def test_spoken_success_gains_2(tmp_path):
    store = make_store(tmp_path)
    word = _add(store)
    assert store.record_pron_attempt(word.id, True, "spoken", "", []).level == 5


def test_false_alarm_limit_blocks_a_category(tmp_path):
    store = make_store(tmp_path)
    assert store.record_false_alarm("Sync,", "short_i") == 1
    assert store.allowed_categories("sync", ["short_i", "z"]) == ("short_i", "z")
    assert store.record_false_alarm("sync", "short_i") == 2
    assert store.allowed_categories("sync", ["short_i", "z"]) == ("z",)
    assert store.false_alarm_counts("sync") == {"short_i": 2}
    assert store.false_alarm_counts("other") == {}


def test_remove_pron_word_deletes_attempts_and_sentences(tmp_path):
    store = make_store(tmp_path)
    word = _add(store)
    other = _add(store, "queue")
    store.record_pron_attempt(word.id, True, "practice", "", [])
    store.add_pron_sentences(word.id, ["a sync."])
    store.add_pron_sentences(other.id, ["a queue."])
    store.remove_pron_word(word.id)
    assert store.get_pron_word(word.id) is None
    assert store.count_pron_sentences(word.id) == 0
    assert store.count_pron_sentences(other.id) == 1
    conn = sqlite3.connect(tmp_path / "app.db")
    assert conn.execute("SELECT COUNT(*) FROM pron_attempts").fetchone()[0] == 0
    conn.close()


def test_list_and_pending_order_and_exclusion(tmp_path):
    store = make_store(tmp_path)
    ids = {w: _add(store, w).id for w in ("sync", "queue", "cache", "async")}
    day = datetime(2026, 10, 1)
    store.record_pron_attempt(ids["queue"], True, "practice", "", [], now=day)  # 6
    for i in range(7):  # cache reaches 20
        store.record_pron_attempt(ids["cache"], True, "practice", "", [], now=day + timedelta(days=i))
    assert store.get_pron_word(ids["cache"]).status == "mastered"
    listed = store.list_pron_words()
    assert listed[-1].word == "cache"
    assert listed[0].level == 3 and listed[2].word == "queue"
    assert [w.word for w in store.pending_pron_words(10)] == [w.word for w in listed][:3]
    pending = store.pending_pron_words(2, exclude=["sync"])
    assert len(pending) == 2 and "sync" not in [w.word for w in pending]
    assert pending[-1].word == "queue"


def test_sound_stats_and_weak_sounds_status(tmp_path):
    store = make_store(tmp_path)
    _add(store, "sync", ["short_i"])
    mid = _add(store, "queue", ["z"])
    done = _add(store, "cache", ["z"])
    only = _add(store, "async", ["th"])
    day = datetime(2026, 10, 1)
    for i in range(7):
        store.record_pron_attempt(done.id, True, "practice", "", [], now=day + timedelta(days=i))
        store.record_pron_attempt(only.id, True, "practice", "", [], now=day + timedelta(days=i))
    for i in range(2):  # 3 -> 9 on day 1 (cap +6) -> 15 on day 2
        store.record_pron_attempt(mid.id, True, "practice", "", [], now=day + timedelta(days=i))
        store.record_pron_attempt(mid.id, True, "practice", "", [], now=day + timedelta(days=i))
    stats = {s.category: s for s in store.sound_stats()}
    assert (stats["short_i"].status, stats["short_i"].words, stats["short_i"].pending) == ("weak", 1, 1)
    assert (stats["z"].status, stats["z"].avg_level, stats["z"].pending) == ("improving", 17.5, 1)
    assert (stats["th"].status, stats["th"].pending) == ("mastered", 0)
    assert [s.category for s in store.weak_sounds(1)] == ["short_i"]
    # it is an ordering, not a filter: weak first, then improving; mastered are excluded
    assert [s.category for s in store.weak_sounds(5)] == ["short_i", "z"]


def test_weak_sounds_still_returns_improving_sounds_when_none_is_weak(tmp_path):
    store = make_store(tmp_path)
    a = _add(store, "sync", ["short_i"])
    b = _add(store, "queue", ["z"])
    day = datetime(2026, 10, 1)
    for i in range(2):  # sync -> 15
        store.record_pron_attempt(a.id, True, "practice", "", [], now=day + timedelta(days=i))
        store.record_pron_attempt(a.id, True, "practice", "", [], now=day + timedelta(days=i))
    for when in (day, day, day + timedelta(days=1)):  # queue -> 9 -> 12
        store.record_pron_attempt(b.id, True, "practice", "", [], now=when)
    stats = {s.category: s for s in store.sound_stats()}
    assert {s.status for s in stats.values()} == {"improving"}
    assert [s.category for s in store.weak_sounds(5)] == ["z", "short_i"]  # by ascending avg_level
    assert [s.category for s in store.weak_sounds(1)] == ["z"]


def test_after_a_failure_the_word_recovers_but_never_ends_the_day_above_plus_6(tmp_path):
    # The cap is net: what a miss deducts can be recovered the same day, without exceeding +6 over the
    # day's starting level (mastering it still takes at least 3 days).
    store = make_store(tmp_path)
    word = _add(store)
    day = datetime(2026, 10, 1, 10, 0)
    levels = [store.record_pron_attempt(word.id, ok, "practice", "", [], now=day).level
              for ok in (True, True, False, True, True, True)]
    assert levels == [6, 9, 5, 8, 9, 9]


def test_alternating_hits_and_misses_at_level_1_still_lets_a_hit_raise_the_bar(tmp_path):
    # The "doesn't" case: alternating +3 and -3 used up a cap that only counted gains, and from then on each
    # hit gave +0 and the bar stayed at 1 all day.
    store = make_store(tmp_path)
    word = _add(store)
    _set_level(tmp_path, word.id, 1)
    day = datetime(2026, 11, 12, 1, 15)
    levels = [store.record_pron_attempt(word.id, ok, "practice", "", [], now=day).level
              for ok in (True, False, True, False, True)]
    assert levels == [4, 1, 4, 1, 4]


def test_turn_pronunciation_round_trip_and_session_listing(tmp_path):
    store = make_store(tmp_path)
    sid = store.create_session("conversation", "", "haiku", "sonnet")
    t1 = store.add_turn(sid, 1, "q", "one", b"RIFF")
    t2 = store.add_turn(sid, 1, "q", "two", None)
    assert store.get_turn(t1)["pronunciation_json"] is None
    store.set_turn_pronunciation(t1, {"words": [{"w": "ñandú", "ok": False}]})
    listing = store.session_pronunciation(sid)
    assert [e["turn_id"] for e in listing] == [t1, t2]
    assert listing[0]["pronunciation"] == {"words": [{"w": "ñandú", "ok": False}]}
    assert listing[0]["audio_path"].endswith(f"{t1}.wav")
    assert listing[1]["pronunciation"] is None and listing[1]["audio_path"] is None
    assert "ñandú" in store.get_turn(t1)["pronunciation_json"]


def test_sentences_cache_pops_once_and_counts_unused(tmp_path):
    store = make_store(tmp_path)
    word = _add(store)
    assert store.pop_pron_sentence(word.id) is None
    store.add_pron_sentences(word.id, ["First.", "Second."])
    assert store.count_pron_sentences(word.id) == 2
    assert store.pop_pron_sentence(word.id) == "First."
    assert store.count_pron_sentences(word.id) == 1
    assert store.pop_pron_sentence(word.id) == "Second."
    assert store.pop_pron_sentence(word.id) is None
    assert store.count_pron_sentences(word.id) == 0


def test_old_database_without_pronunciation_gets_tables_and_column_keeping_rows(tmp_path):
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE sessions (id INTEGER PRIMARY KEY AUTOINCREMENT, mode TEXT NOT NULL, topic TEXT NOT NULL DEFAULT '',
            started_at TEXT NOT NULL, ended_at TEXT, interlocutor_model TEXT NOT NULL, coach_model TEXT NOT NULL,
            report_json TEXT);
        CREATE TABLE turns (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id INTEGER NOT NULL REFERENCES sessions(id),
            idx INTEGER NOT NULL, attempt INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL,
            prompt_text TEXT NOT NULL DEFAULT '', transcript TEXT NOT NULL, audio_path TEXT, reply_text TEXT,
            fluency_json TEXT, feedback_json TEXT, latency_s REAL);
        INSERT INTO sessions (mode, topic, started_at, interlocutor_model, coach_model)
            VALUES ('conversation', 'x', 'ayer', 'haiku', 'sonnet');
        INSERT INTO turns (session_id, idx, created_at, transcript) VALUES (1, 1, 'ayer', 'hello there');
    """)
    conn.commit()
    conn.close()
    store = Store(db, tmp_path / "audio")
    assert store.get_turn(1)["transcript"] == "hello there"
    assert store.get_turn(1)["pronunciation_json"] is None
    assert store.list_pron_words() == [] and store.sound_stats() == []
    word = _add(store, turn_id=1)
    store.set_turn_pronunciation(1, {"a": 1})
    reopened = Store(db, tmp_path / "audio")  # reopening does not re-migrate or fail
    assert reopened.find_pron_word("sync").id == word.id
    assert reopened.session_pronunciation(1)[0]["pronunciation"] == {"a": 1}


def _set_level(tmp_path, word_id: int, level: int) -> None:
    conn = sqlite3.connect(tmp_path / "app.db")
    conn.execute("UPDATE pron_words SET level = ? WHERE id = ?", (level, word_id))
    conn.commit()
    conn.close()


def _attempt_rows(tmp_path) -> list[tuple]:
    conn = sqlite3.connect(tmp_path / "app.db")
    rows = conn.execute("SELECT source, ok, delta FROM pron_attempts ORDER BY id").fetchall()
    conn.close()
    return rows


def test_said_well_after_a_failed_practice_cancels_it_before_gaining(tmp_path):
    store = make_store(tmp_path)
    word = _add(store)
    _set_level(tmp_path, word.id, 10)
    day = datetime(2026, 10, 5, 10, 0)
    assert store.record_pron_attempt(word.id, False, "practice", "siŋk", ["short_i"], now=day).level == 6
    # "I said it right" after the ✗: the miss is undone (back to 10) and then adds 3. Not 6 + 3 = 9.
    said = store.record_pron_attempt(word.id, True, "said_well", "siŋk", [], now=day, undo_last_fail=True)
    assert (said.level, said.times_practiced, said.last_ok) == (13, 1, True)
    assert _attempt_rows(tmp_path) == [("said_well", 1, 3)]
    # The daily cap still applies: with +6 already gained today, the miss is undone without adding more.
    store.record_pron_attempt(word.id, True, "practice", "", [], now=day)  # 13 -> 16 (+6 today)
    assert store.record_pron_attempt(word.id, False, "practice", "", ["z"], now=day).level == 12
    assert store.record_pron_attempt(word.id, True, "said_well", "", [], now=day, undo_last_fail=True).level == 16
    # If the last attempt is not a practice miss (here, a spoken one), nothing is undone.
    other = _add(store, "queue")
    assert store.record_pron_attempt(other.id, False, "spoken", "", ["z"], now=day).level == 1
    assert store.record_pron_attempt(other.id, True, "said_well", "", [], now=day, undo_last_fail=True).level == 4


def test_a_failed_attempt_adds_its_sounds_to_the_word(tmp_path):
    store = make_store(tmp_path)
    word = _add(store)  # enters with short_i
    store.record_pron_attempt(word.id, False, "practice", "", ["z", "short_i"])
    assert store.get_pron_word(word.id).categories == ("short_i", "z")
    store.record_pron_attempt(word.id, False, "spoken", "", ["th"])
    store.record_pron_attempt(word.id, True, "practice", "", [])
    assert store.get_pron_word(word.id).categories == ("short_i", "z", "th")
    assert {s.category for s in store.sound_stats()} == {"short_i", "z", "th"}  # "Your sounds" sees them
    # Undoing a miss ("I said it right" after ✗) removes sounds that only that miss had added.
    store.record_pron_attempt(word.id, False, "practice", "", ["v_b", "z"])
    assert store.get_pron_word(word.id).categories == ("short_i", "z", "th", "v_b")
    store.record_pron_attempt(word.id, True, "said_well", "", [], undo_last_fail=True)
    assert store.get_pron_word(word.id).categories == ("short_i", "z", "th")


def test_pron_word_keeps_its_first_seen_spelling_to_show_and_say(tmp_path):
    store = make_store(tmp_path)
    php = store.add_pron_word("PHP.", "/beɪtʃpiː/", "/piːeɪtʃpiː/", ["p_b"], None, None, None)
    assert (php.word, php.display) == ("php", "PHP")  # lowercase key; what is shown and spoken stays as-is
    assert store.add_pron_word("php", "/biːtʃpiː/", "/piːeɪtʃpiː/", ["p_b"], None, None, None).display == "PHP"
    assert store.find_pron_word("Php").display == "PHP" and store.list_pron_words()[0].display == "PHP"


def test_old_pron_tables_get_display_and_attempt_columns_keeping_rows(tmp_path):
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE pron_words (id INTEGER PRIMARY KEY AUTOINCREMENT, word TEXT NOT NULL UNIQUE,
            level INTEGER NOT NULL DEFAULT 3, produced_ipa TEXT NOT NULL DEFAULT '', expected_ipa TEXT NOT NULL DEFAULT '',
            categories_json TEXT NOT NULL DEFAULT '[]', turn_id INTEGER, clip_start REAL, clip_end REAL,
            added_at TEXT NOT NULL, last_seen TEXT NOT NULL);
        CREATE TABLE pron_attempts (id INTEGER PRIMARY KEY AUTOINCREMENT, word_id INTEGER NOT NULL, at TEXT NOT NULL,
            day TEXT NOT NULL, ok INTEGER NOT NULL, delta INTEGER NOT NULL, source TEXT NOT NULL,
            produced_ipa TEXT NOT NULL DEFAULT '', categories_json TEXT NOT NULL DEFAULT '[]');
        INSERT INTO pron_words (word, level, categories_json, added_at, last_seen)
            VALUES ('nestjs', 7, '["z"]', '2026-10-20T10:00:00+00:00', '2026-10-20T10:00:00+00:00');
        INSERT INTO pron_attempts (word_id, at, day, ok, delta, source) VALUES (1, 'ayer', '2026-10-20', 0, -4, 'practice');
    """)
    conn.commit()
    conn.close()
    store = Store(db, tmp_path / "audio")
    old = store.find_pron_word("nestjs")
    assert (old.level, old.categories, old.display, old.times_practiced) == (7, ("z",), "nestjs", 1)  # no display casing: the key
    # The first time it is seen again, its display casing is saved; an old miss can be undone even if it recorded no sounds.
    assert store.add_pron_word("NestJS", "/x/", "/y/", ["z"], None, None, None).display == "NestJS"
    said = store.record_pron_attempt(old.id, True, "said_well", "", [], now=datetime(2026, 10, 22), undo_last_fail=True)
    assert (said.level, said.categories) == (14, ("z",))
    Store(db, tmp_path / "audio")  # reopening does not re-migrate or fail


def _acmepay(store: Store, name: str = "AcmePay"):
    return store.create_project(name, "TypeScript, Postgres", "claude_code", "Hice el backend", True, ["Acme"])


def test_project_round_trip_with_sources_and_facts(tmp_path):
    store = make_store(tmp_path)
    project = _acmepay(store)
    github = store.add_source(project.id, "github", "example-org/sample-app", "")
    summary = store.add_source(project.id, "summary", "", "App de reportes")
    approved = store.add_fact(project.id, "Usa Postgres", "approved", "manual")
    proposed = store.add_fact(project.id, "Tiene login con Google", "proposed", "sources")
    got = store.get_project(project.id)
    assert (got.name, got.stack, got.built_with, got.contribution) == (
        "AcmePay", "TypeScript, Postgres", "claude_code", "Hice el backend")
    assert got.private_names == ("Acme",) and got.use_in_stories is True
    assert [s.id for s in got.sources] == [github.id, summary.id]
    assert (got.sources[0].kind, got.sources[0].location) == ("github", "example-org/sample-app")
    assert (got.sources[0].last_read_at, got.sources[0].last_error) == (None, None)
    assert got.sources[1].summary == "App de reportes"
    assert [(f.id, f.status, f.origin) for f in got.facts] == [
        (approved.id, "approved", "manual"), (proposed.id, "proposed", "sources")]
    assert store.get_project(999) is None
    assert [p.id for p in store.list_projects()] == [project.id]


def test_update_project_keeps_sources_and_facts(tmp_path):
    store = make_store(tmp_path)
    project = _acmepay(store)
    store.add_source(project.id, "folder", "C:/x", "")
    store.add_fact(project.id, "Usa Postgres", "approved", "manual")
    updated = store.update_project(project.id, "AcmePay 2", "Go", "by_hand", "Todo", False, ["A", "B"])
    assert (updated.name, updated.stack, updated.built_with, updated.use_in_stories) == (
        "AcmePay 2", "Go", "by_hand", False)
    assert updated.private_names == ("A", "B")
    assert len(updated.sources) == 1 and len(updated.facts) == 1
    assert store.update_project(999, "x", "", "by_hand", "", True, []) is None


def test_replace_proposed_facts_keeps_the_approved_ones(tmp_path):
    store = make_store(tmp_path)
    project = _acmepay(store)
    store.add_fact(project.id, "A", "approved", "manual")
    store.add_fact(project.id, "B", "proposed", "sources")
    store.replace_proposed_facts(project.id, ["C", "D"])
    facts = store.get_project(project.id).facts
    assert [(f.text, f.status, f.origin) for f in facts] == [
        ("A", "approved", "manual"), ("C", "proposed", "sources"), ("D", "proposed", "sources")]


def test_update_and_remove_fact_only_within_its_project(tmp_path):
    store = make_store(tmp_path)
    mine, other = _acmepay(store), _acmepay(store, "Otro")
    fact = store.add_fact(mine.id, "Borrador", "proposed", "sources")
    edited = store.update_fact(mine.id, fact.id, "Editado", "approved")
    assert (edited.text, edited.status, edited.origin) == ("Editado", "approved", "sources")
    assert store.update_fact(other.id, fact.id, "Robado", "approved") is None
    assert store.remove_fact(other.id, fact.id) is False
    assert store.get_project(mine.id).facts[0].text == "Editado"
    assert store.remove_fact(mine.id, fact.id) is True
    assert store.get_project(mine.id).facts == ()


def test_set_source_read_records_time_and_error(tmp_path):
    store = make_store(tmp_path)
    project = _acmepay(store)
    source = store.add_source(project.id, "github", "a/b", "")
    store.set_source_read(source.id, "gh no está instalado")
    read = store.get_project(project.id).sources[0]
    assert read.last_error == "gh no está instalado" and read.last_read_at is not None
    store.set_source_read(source.id, None)
    read = store.get_project(project.id).sources[0]
    assert read.last_error is None and read.last_read_at is not None


def test_remove_source_only_within_its_project(tmp_path):
    store = make_store(tmp_path)
    mine, other = _acmepay(store), _acmepay(store, "Otro")
    source = store.add_source(mine.id, "summary", "", "x")
    assert store.remove_source(other.id, source.id) is False
    assert store.remove_source(mine.id, source.id) is True
    assert store.get_project(mine.id).sources == ()


def test_remove_project_deletes_its_sources_and_facts(tmp_path):
    store = make_store(tmp_path)
    gone, kept = _acmepay(store), _acmepay(store, "Otro")
    store.add_source(gone.id, "summary", "", "x")
    store.add_fact(gone.id, "h", "approved", "manual")
    store.add_fact(kept.id, "k", "approved", "manual")
    store.remove_project(gone.id)
    assert store.get_project(gone.id) is None
    conn = sqlite3.connect(tmp_path / "app.db")
    assert conn.execute("SELECT COUNT(*) FROM project_sources").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM project_facts").fetchall() == [(1,)]
    conn.close()
    assert [p.id for p in store.list_projects()] == [kept.id]


def test_old_database_gets_the_project_tables_keeping_rows(tmp_path):
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE sessions (id INTEGER PRIMARY KEY AUTOINCREMENT, mode TEXT NOT NULL, topic TEXT NOT NULL DEFAULT '',
            started_at TEXT NOT NULL, ended_at TEXT, interlocutor_model TEXT NOT NULL, coach_model TEXT NOT NULL,
            report_json TEXT);
        INSERT INTO sessions (mode, topic, started_at, interlocutor_model, coach_model)
            VALUES ('interview', 'viejo', 'ayer', 'haiku', 'sonnet');
    """)
    conn.commit()
    conn.close()
    store = Store(db, tmp_path / "audio")
    assert store.list_projects() == []
    project = _acmepay(store)
    store.add_fact(project.id, "h", "approved", "manual")
    reopened = Store(db, tmp_path / "audio")  # reopening does not re-migrate or fail
    assert reopened.get_project(project.id).facts[0].text == "h"
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT topic FROM sessions").fetchall() == [("viejo",)]
    conn.close()


# --- Stories (Phase 2b-2) ---

from app.store.db import Clarification, STORY_READY_LEVEL, story_level_gain  # noqa: E402


@pytest.mark.parametrize("score,opened,gain", [(5, False, 3), (4, False, 2), (3, False, 1), (2, False, 0),
                                               (1, False, 0), (5, True, 1), (4, True, 1), (3, True, 0)])
def test_story_level_gain_follows_the_design(score, opened, gain):
    assert story_level_gain(score, opened) == gain


def _draft(questions=("A", "B", "C"), title="Mi historia"):
    return {"title": title, "questions": list(questions), "key_points": []}


def _round(store, story_id, score, opened=False):
    return store.record_story_round(story_id, None, "A", score, "full", opened)


def test_story_lifecycle_keeps_the_level_on_redo_and_reapproval(tmp_path):
    store = make_store(tmp_path)
    story = store.create_story("conflict", None, "Lo conté así")
    assert (story.status, story.level, story.title, story.draft) == ("draft", 1, "", None)
    story = store.set_story_draft(story.id, _draft(), "review")
    assert (story.status, story.title) == ("review", "Mi historia")
    story = store.approve_story(story.id)
    assert story.status == "approved" and story.approved_at is not None and story.level == 1
    for _ in range(3):
        _round(store, story.id, 5)
    assert store.get_story(story.id).level == 10
    story = store.set_story_draft(story.id, _draft(title="Otra"), "review")
    assert (story.level, story.status, story.title) == (10, "review", "Mi historia")
    assert store.approve_story(story.id).level == 10
    assert [s.id for s in store.approved_stories()] == [story.id]
    assert store.approve_story(999) is None


def test_record_story_round_never_goes_down_and_caps_at_20(tmp_path):
    store = make_store(tmp_path)
    story = store.create_story("conflict", None, "x")
    for _ in range(6):
        _round(store, story.id, 5)  # 1 + 18 = 19
    assert store.get_story(story.id).level == 19
    r = _round(store, story.id, 5)
    assert (r.delta, r.level_before, r.level_after) == (1, 19, 20)
    got = store.get_story(story.id)
    assert got.ready and got.level == STORY_READY_LEVEL
    r = _round(store, story.id, 1)
    assert (r.delta, r.level_after) == (0, 20)
    got = store.get_story(story.id)
    assert (got.rounds, got.last_score, got.level) == (8, 1, 20)
    with pytest.raises(KeyError):
        _round(store, 999, 5)


def test_least_used_question_and_changed_questions_start_at_zero(tmp_path):
    store = make_store(tmp_path)
    story = store.create_story("conflict", None, "x")
    assert store.least_used_question(story.id) is None  # no draft
    store.set_story_draft(story.id, _draft(), "review")
    for q in ("A", "A", "B"):
        store.use_story_question(story.id, q)
    assert store.least_used_question(story.id) == "C"
    store.use_story_question(story.id, "C")
    assert store.least_used_question(story.id) == "B"
    store.set_story_draft(story.id, _draft(("A", "D")), "review")
    assert store.least_used_question(story.id) == "D"
    conn = sqlite3.connect(tmp_path / "app.db")
    assert conn.execute("SELECT question, times_used FROM story_question_uses ORDER BY question").fetchall() == [("A", 2)]
    conn.close()
    assert store.least_used_question(999) is None


def test_least_used_question_only_picks_the_allowed_ones(tmp_path):
    store = make_store(tmp_path)
    story = store.create_story("conflict", None, "x")
    store.set_story_draft(story.id, _draft(), "review")
    store.use_story_question(story.id, "A")
    assert store.least_used_question(story.id, allowed=lambda q: q != "B") == "C"
    assert store.least_used_question(story.id, allowed=lambda q: q == "A") == "A"  # the only allowed one, even though already used
    assert store.least_used_question(story.id, allowed=lambda q: False) is None


def test_edit_story_does_not_touch_status_or_level(tmp_path):
    store = make_store(tmp_path)
    story = store.create_story("conflict", None, "x")
    store.set_story_draft(story.id, _draft(), "review")
    store.approve_story(story.id)
    _round(store, story.id, 5)
    edited = store.edit_story(story.id, "Nuevo título", "leadership", None, "Otro relato")
    assert (edited.title, edited.category, edited.telling) == ("Nuevo título", "leadership", "Otro relato")
    assert (edited.status, edited.level, edited.draft) == ("approved", 4, _draft())
    assert store.edit_story(999, "", "x", None, "y") is None


def test_set_story_clarifications_roundtrip(tmp_path):
    store = make_store(tmp_path)
    story = store.create_story("conflict", None, "x")
    got = store.set_story_clarifications(story.id, [Clarification("¿Cuándo?", "En 2024"), Clarification("¿Quién?")])
    assert got.clarifications == (Clarification("¿Cuándo?", "En 2024"), Clarification("¿Quién?", ""))
    assert store.get_story(story.id).clarifications == got.clarifications
    assert store.set_story_clarifications(999, []) is None


def test_remove_story_deletes_its_rounds_and_question_uses(tmp_path):
    store = make_store(tmp_path)
    gone, kept = store.create_story("a", None, "x"), store.create_story("a", None, "y")
    for s in (gone, kept):
        store.set_story_draft(s.id, _draft(), "review")
        store.use_story_question(s.id, "A")
        _round(store, s.id, 4)
    store.remove_story(gone.id)
    assert store.get_story(gone.id) is None
    conn = sqlite3.connect(tmp_path / "app.db")
    assert conn.execute("SELECT story_id FROM story_rounds").fetchall() == [(kept.id,)]
    assert conn.execute("SELECT story_id FROM story_question_uses").fetchall() == [(kept.id,)]
    conn.close()
    assert [s.id for s in store.list_stories()] == [kept.id]


def test_remove_project_unlinks_its_stories(tmp_path):
    store = make_store(tmp_path)
    project = _acmepay(store)
    story = store.create_story("a", project.id, "x")
    assert store.get_story(story.id).project_id == project.id
    store.remove_project(project.id)
    assert store.get_story(story.id).project_id is None


def test_old_database_gets_the_story_tables_keeping_rows(tmp_path):
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE sessions (id INTEGER PRIMARY KEY AUTOINCREMENT, mode TEXT NOT NULL, topic TEXT NOT NULL DEFAULT '',
            started_at TEXT NOT NULL, ended_at TEXT, interlocutor_model TEXT NOT NULL, coach_model TEXT NOT NULL,
            report_json TEXT);
        INSERT INTO sessions (mode, topic, started_at, interlocutor_model, coach_model)
            VALUES ('interview', 'viejo', 'ayer', 'haiku', 'sonnet');
    """)
    conn.commit()
    conn.close()
    store = Store(db, tmp_path / "audio")
    assert store.list_stories() == []
    story = store.create_story("a", None, "x")
    reopened = Store(db, tmp_path / "audio")
    assert reopened.get_story(story.id).telling == "x"
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT topic FROM sessions").fetchall() == [("viejo",)]
    conn.close()


@pytest.fixture
def store(tmp_path):
    return make_store(tmp_path)


def test_correcting_a_transcript_keeps_whisper_s_text_once(store):
    session = store.create_session("conversation", "", "haiku", "sonnet")
    turn = store.add_turn(session, 1, "Hi", "eggs with red", None)
    store.correct_turn_transcript(turn, "eggs with bread")
    store.correct_turn_transcript(turn, "eggs with bread and jam")
    row = store.get_turn(turn)
    assert (row["transcript"], row["transcript_whisper"]) == ("eggs with bread and jam", "eggs with red")


def test_unrecord_errors_subtracts_and_drops_at_zero(store):
    store.record_errors([("grammar/articles", "a", "the"), ("grammar/articles", "a", "the"),
                         ("vocab/word-choice", "x", "y")])
    store.unrecord_errors(["grammar/articles", "vocab/word-choice", "grammar/missing-word"])
    assert [(e.category, e.count) for e in store.top_errors()] == [("grammar/articles", 1)]


def test_undoing_a_spoken_attempt_restores_level_sounds_and_daily_cap(store):
    word = store.add_pron_word("very", "/bɛɹiː/", "/vɛɹiː/", ["v_b"], None, None, None)  # level 3
    failed = store.record_spoken_attempt(word.id, False, "/bɛɹiː/", ["v_b", "th"])
    assert store.get_pron_word(word.id).level == 1
    store.undo_pron_attempt(failed)
    assert (store.get_pron_word(word.id).level, store.get_pron_word(word.id).categories) == (3, ("v_b",))
    for _ in range(3):  # +2 three times: the daily cap (6) fills up...
        gained = store.record_spoken_attempt(word.id, True, "/vɛɹiː/", [])
    store.undo_pron_attempt(gained)  # ...and undoing the last one frees its share
    assert store.get_pron_word(word.id).level == 7
    store.record_spoken_attempt(word.id, True, "/vɛɹiː/", [])
    assert store.get_pron_word(word.id).level == 9
    store.undo_pron_attempt(999_999)  # does not exist: no-op


def test_old_database_gets_the_transcript_whisper_column_keeping_rows(tmp_path):
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE sessions (id INTEGER PRIMARY KEY AUTOINCREMENT, mode TEXT NOT NULL, topic TEXT NOT NULL DEFAULT '',
            started_at TEXT NOT NULL, ended_at TEXT, interlocutor_model TEXT NOT NULL, coach_model TEXT NOT NULL,
            report_json TEXT);
        CREATE TABLE turns (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id INTEGER NOT NULL REFERENCES sessions(id),
            idx INTEGER NOT NULL, attempt INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL,
            prompt_text TEXT NOT NULL DEFAULT '', transcript TEXT NOT NULL, audio_path TEXT, reply_text TEXT,
            fluency_json TEXT, feedback_json TEXT, latency_s REAL);
        INSERT INTO sessions (mode, topic, started_at, interlocutor_model, coach_model)
            VALUES ('conversation', 'x', 'ayer', 'haiku', 'sonnet');
        INSERT INTO turns (session_id, idx, created_at, transcript) VALUES (1, 1, 'ayer', 'hello there');
    """)
    conn.commit()
    conn.close()
    store = Store(db, tmp_path / "audio")
    assert store.get_turn(1)["transcript"] == "hello there"
    assert store.get_turn(1)["transcript_whisper"] is None
    store.correct_turn_transcript(1, "hello world")
    assert store.get_turn(1)["transcript_whisper"] == "hello there"


def _set_turn_created_at(tmp_path, turn_id, value):
    conn = sqlite3.connect(tmp_path / "app.db")
    conn.execute("UPDATE turns SET created_at = ? WHERE id = ?", (value, turn_id))
    conn.commit()
    conn.close()


def test_studied_days_use_the_local_day_of_each_turn(tmp_path):
    from datetime import date, timedelta, timezone
    store = make_store(tmp_path)
    sid = store.create_session("conversation", "", "haiku", "sonnet")
    turn = store.add_turn(sid, 1, "Hi", "Hello", None)
    _set_turn_created_at(tmp_path, turn, "2026-10-27T23:30:00+00:00")
    assert store.studied_days(timezone(timedelta(hours=2))) == {date(2026, 10, 28)}
    assert store.studied_days(timezone.utc) == {date(2026, 10, 27)}


def test_studied_days_include_pronunciation_attempts(tmp_path):
    from datetime import date
    store = make_store(tmp_path)
    word = _add(store)
    store.record_pron_attempt(word.id, True, "practice", "sɪŋk", [], now=datetime(2026, 10, 20, 10, 0))
    assert date(2026, 10, 20) in store.studied_days()


def test_studied_day_survives_removing_the_word(tmp_path):
    from datetime import date
    store = make_store(tmp_path)
    word = _add(store)
    store.record_pron_attempt(word.id, True, "practice", "sɪŋk", [], now=datetime(2026, 10, 20, 10, 0))
    store.remove_pron_word(word.id)
    assert date(2026, 10, 20) in store.studied_days()


def test_old_database_attempts_are_backfilled_into_study_days(tmp_path):
    from datetime import date
    store = make_store(tmp_path)
    word = _add(store)
    store.record_pron_attempt(word.id, True, "practice", "sɪŋk", [], now=datetime(2026, 10, 20, 10, 0))
    conn = sqlite3.connect(tmp_path / "app.db")
    conn.execute("DROP TABLE study_days")  # a database from before this table existed
    conn.commit()
    conn.close()
    reopened = make_store(tmp_path)
    reopened.remove_pron_word(word.id)
    assert date(2026, 10, 20) in reopened.studied_days()
    make_store(tmp_path)  # reopening again is idempotent


def test_studied_days_skip_unreadable_values(tmp_path):
    store = make_store(tmp_path)
    sid = store.create_session("conversation", "", "haiku", "sonnet")
    turn = store.add_turn(sid, 1, "Hi", "Hello", None)
    _set_turn_created_at(tmp_path, turn, "no es una fecha")
    assert store.studied_days() == set()


def test_counted_conversations_need_four_answers_in_conversation_mode(tmp_path):
    store = make_store(tmp_path)
    counted = store.create_session("conversation", "", "haiku", "sonnet")
    for _ in range(4):
        store.add_turn(counted, 1, "q", "a", None)
    store.add_turn(counted, 2, "q", "a", None)
    short = store.create_session("conversation", "", "haiku", "sonnet")
    for attempt in (1, 1, 1, 2, 2):
        store.add_turn(short, attempt, "q", "a", None)
    interview = store.create_session("interview", "", "haiku", "sonnet")
    for _ in range(5):
        store.add_turn(interview, 1, "q", "a", None)
    assert store.counted_conversations(4) == 1


def test_conversation_lines_skip_retries_and_keep_corrections(tmp_path):
    store = make_store(tmp_path)
    sid = store.create_session("conversation", "", "haiku", "sonnet")
    t1 = store.add_turn(sid, 1, "Hi!", "I like tea", None)
    store.set_turn_reply(t1, "Nice!")
    store.add_turn(sid, 2, "Why?", "retry", None)
    t3 = store.add_turn(sid, 1, "Why tea?", "It is warm", None)
    store.set_turn_reply(t3, "Cozy.")
    store.correct_turn_transcript(t1, "I love tea")
    assert store.conversation_lines(sid) == [("Hi!", "I love tea", "Nice!"), ("Why tea?", "It is warm", "Cozy.")]


def test_companion_memories_keep_only_the_newest_per_character(tmp_path):
    store = make_store(tmp_path)
    sid = store.create_session("conversation", "", "haiku", "sonnet")
    added = store.add_companion_memories("maya", sid, ["uno"], keep=2)
    assert [m.text for m in added] == ["uno"]
    store.add_companion_memories("maya", sid, ["dos"], keep=2)
    store.add_companion_memories("maya", sid, ["tres"], keep=2)
    store.add_companion_memories("other", sid, ["cuatro"], keep=2)
    memories = store.list_companion_memories("maya")
    assert [m.text for m in memories] == ["tres", "dos"]
    assert memories[0].session_id == sid
    assert [m.text for m in store.list_companion_memories("maya", limit=1)] == ["tres"]
    assert store.remove_companion_memory("other", memories[0].id) is False
    assert store.remove_companion_memory("maya", memories[0].id) is True
    assert store.remove_companion_memory("maya", memories[0].id) is False
    assert [m.text for m in store.list_companion_memories("other")] == ["cuatro"]


def test_old_database_gets_the_companion_memories_table(tmp_path):
    store = make_store(tmp_path)
    store.save_profile(Profile("Dev", "jd", "exp", "Alex"))
    conn = sqlite3.connect(tmp_path / "app.db")
    conn.execute("DROP TABLE companion_memories")
    conn.commit()
    conn.close()
    reopened = make_store(tmp_path)
    assert reopened.list_companion_memories("maya") == []
    assert reopened.get_profile() == Profile("Dev", "jd", "exp", "Alex")


def test_old_profile_table_gets_the_language_column(tmp_path):
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE profile (id INTEGER PRIMARY KEY CHECK (id = 1), name TEXT NOT NULL DEFAULT '',
            target_role TEXT NOT NULL DEFAULT '', job_description TEXT NOT NULL DEFAULT '',
            experience TEXT NOT NULL DEFAULT '', updated_at TEXT);
        INSERT INTO profile VALUES (1, 'Alex', 'Frontend developer', 'jd', 'exp', 'ayer');
    """)
    conn.commit()
    conn.close()
    store = Store(db, tmp_path / "audio")
    profile = store.get_profile()
    assert profile.language is None and profile.name == "Alex" and profile.target_role == "Frontend developer"


def test_save_profile_with_language_keeps_the_companion_voice(tmp_path):
    store = make_store(tmp_path)
    store.set_companion_voice("maya", "af_bella", 1.1)
    store.save_profile(Profile("Dev", "jd", "exp", "Alex", language="en"))
    reopened = make_store(tmp_path)
    assert reopened.get_companion_voice("maya") == ("af_bella", 1.1)
    assert reopened.get_profile().language == "en"
    reopened.save_profile(Profile("Dev", "jd", "exp", "Alex", language=None))
    assert make_store(tmp_path).get_profile().language is None


def test_brain_provider_round_trip_and_preserves_profile_fields(tmp_path):
    store = make_store(tmp_path)
    assert store.get_brain_provider() is None
    store.save_profile(Profile("Dev", "jd", "exp", "Alex", language="en"))
    store.set_companion_voice("maya", "af_bella", 1.1)

    store.set_brain_provider("agy")
    assert make_store(tmp_path).get_brain_provider() == "agy"

    store.set_brain_provider("claude")
    reopened = make_store(tmp_path)
    assert reopened.get_brain_provider() == "claude"
    assert reopened.get_profile() == Profile("Dev", "jd", "exp", "Alex", language="en")
    assert reopened.get_companion_voice("maya") == ("af_bella", 1.1)

    reopened.save_profile(Profile("Senior Dev", "jd2", "exp2", "Alex", language="es"))
    assert make_store(tmp_path).get_brain_provider() == "claude"


def test_old_profile_table_gets_the_brain_provider_column(tmp_path):
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE profile (id INTEGER PRIMARY KEY CHECK (id = 1), name TEXT NOT NULL DEFAULT '',
            target_role TEXT NOT NULL DEFAULT '', job_description TEXT NOT NULL DEFAULT '',
            experience TEXT NOT NULL DEFAULT '', updated_at TEXT);
        INSERT INTO profile VALUES (1, 'Alex', 'Frontend developer', 'jd', 'exp', 'ayer');
    """)
    conn.commit()
    conn.close()

    store = Store(db, tmp_path / "audio")
    assert store.get_brain_provider() is None
    assert store.get_profile() == Profile("Frontend developer", "jd", "exp", "Alex")
    store.set_brain_provider("agy")
    assert Store(db, tmp_path / "audio").get_brain_provider() == "agy"


def test_character_id_round_trip_and_save_profile_preserves_it(tmp_path):
    store = make_store(tmp_path)
    assert store.get_character_id() is None
    store.set_character_id("maya")
    assert make_store(tmp_path).get_character_id() == "maya"

    store.save_profile(Profile("Dev", "jd", "exp", "Alex", language="en"))
    reopened = make_store(tmp_path)
    assert reopened.get_character_id() == "maya"
    assert reopened.get_profile() == Profile("Dev", "jd", "exp", "Alex", language="en")

    db = tmp_path / "old_profile.db"
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE profile (id INTEGER PRIMARY KEY CHECK (id = 1), name TEXT NOT NULL DEFAULT '',
            target_role TEXT NOT NULL DEFAULT '', job_description TEXT NOT NULL DEFAULT '',
            experience TEXT NOT NULL DEFAULT '', updated_at TEXT);
        INSERT INTO profile VALUES (1, 'Alex', 'Backend', 'jd', 'exp', 'yesterday');
    """)
    conn.commit()
    conn.close()
    migrated = Store(db, tmp_path / "old_audio")
    assert migrated.get_character_id() is None
    migrated.set_character_id("alex")
    assert Store(db, tmp_path / "old_audio").get_character_id() == "alex"
    assert migrated.get_profile().name == "Alex"


def test_companion_voices_and_knobs_isolated_per_character(tmp_path):
    store = make_store(tmp_path)
    assert store.get_companion_voice("maya") is None
    assert store.get_companion_knobs("maya") is None

    maya_knobs = {"pitch": 1.5, "timbre": 8.0, "expressiveness": 1.2, "pauses": 0.3}
    store.set_companion_voice("maya", "af_bella", 1.1, maya_knobs)
    store.set_companion_voice("alex", "am_adam", 0.95)

    reopened = make_store(tmp_path)
    assert reopened.get_companion_voice("maya") == ("af_bella", 1.1)
    assert reopened.get_companion_knobs("maya") == maya_knobs
    assert reopened.get_companion_voice("alex") == ("am_adam", 0.95)
    assert reopened.get_companion_knobs("alex") is None

    reopened.set_companion_voice("maya", "af_nova", 1.05)
    assert reopened.get_companion_voice("maya") == ("af_nova", 1.05)
    assert reopened.get_companion_knobs("maya") == maya_knobs
    assert reopened.get_companion_voice("alex") == ("am_adam", 0.95)


def test_companion_memories_isolated_per_character_capped_and_scoped_delete(tmp_path):
    store = make_store(tmp_path)
    added = store.add_companion_memories("maya", None, ["m1", "m2", "m3"], keep=2)
    assert [m.character_id for m in added] == ["maya", "maya", "maya"]

    maya_list = store.list_companion_memories("maya")
    assert [m.text for m in maya_list] == ["m3", "m2"]

    store.add_companion_memories("alex", None, ["a1", "a2", "a3"], keep=1)
    assert [m.text for m in store.list_companion_memories("alex")] == ["a3"]
    assert [m.text for m in store.list_companion_memories("maya")] == ["m3", "m2"]
    assert [m.text for m in store.list_companion_memories("maya", limit=1)] == ["m3"]
    assert store.list_companion_memories("maya", limit=0) == []
    assert store.list_companion_memories("maya", limit=-5) == []

    target_id = maya_list[0].id
    assert store.remove_companion_memory("alex", target_id) is False
    assert [m.text for m in store.list_companion_memories("maya")] == ["m3", "m2"]
    assert store.remove_companion_memory("maya", target_id) is True
    assert [m.text for m in store.list_companion_memories("maya")] == ["m2"]

    assert [m.text for m in store.list_companion_memories("maya", limit=10**25)] == ["m2"]
    assert store.remove_companion_memory("maya", 10**25) is False
    assert store.remove_companion_memory("maya", -(10**25)) is False


