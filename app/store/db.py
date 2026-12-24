"""SQLite persistence: sessions, turns (with audio), recurring errors, user profile, and practiced lessons."""
from __future__ import annotations

import json
import re
import sqlite3
import threading
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timezone, tzinfo
from pathlib import Path

from app.store.courses import CoursesMixin
from app.store.util import now as _now
from app.store.util import read_json as _read_json
from app.voice.phones import word_key

SCHEMA = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")
# Companion voice knob columns (keys from app.voice.style.KNOBS) in companion_voices.
_COMPANION_KNOB_COLUMNS = {"pitch": "pitch", "timbre": "timbre", "expressiveness": "expressiveness", "pauses": "pauses"}
_SQLITE_INT_MIN = -(1 << 63)
_SQLITE_INT_MAX = (1 << 63) - 1

_CLASS_PREP_COLUMNS = (
    ("prep_id", "TEXT NOT NULL DEFAULT ''"), ("prep_dir", "TEXT NOT NULL DEFAULT ''"),
    ("prep_step", "TEXT NOT NULL DEFAULT ''"), ("prep_error", "TEXT NOT NULL DEFAULT ''"),
    ("pending_package_json", "TEXT"), ("denied_packages_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("folder", "TEXT NOT NULL DEFAULT ''"), ("deps_volume", "TEXT NOT NULL DEFAULT ''"),
    ("test_count", "INTEGER NOT NULL DEFAULT 0"), ("content_json", "TEXT"), ("prepared_at", "TEXT"),
    ("section", "INTEGER NOT NULL DEFAULT 0"), ("score", "INTEGER"),
    ("eval_id", "TEXT NOT NULL DEFAULT ''"), ("eval_status", "TEXT NOT NULL DEFAULT ''"),
    ("eval_step", "TEXT NOT NULL DEFAULT ''"), ("eval_error", "TEXT NOT NULL DEFAULT ''"))


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, decl: str) -> None:
    """Additive migration for databases with an older schema: adds the column if missing without touching any rows."""
    columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    if column not in columns:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")


def _read_vocabulary(raw: str | None) -> tuple[str, ...]:
    """Read a JSON list of keywords; if it is not a list of strings, return () without error."""
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return ()
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return tuple(value)
    return ()


# Pronunciation word levels (design §4.5).
PRON_ENTRY_LEVEL = 3
PRON_PRACTICE_GAIN = 3
PRON_SPOKEN_GAIN = 2
PRON_FAIL_LOSS = 4
PRON_MIN_LEVEL = 1
PRON_MAX_LEVEL = 20
PRON_DAILY_CAP = 6  # maximum net gain a word can achieve per local day
FALSE_ALARM_LIMIT = 2  # false alarms after which a category stops being flagged on that word
PRON_WEAK_BELOW = 10  # average level below which a sound is considered weak


def apply_level_change(level: int, gained_today: int, kind: str) -> tuple[int, int]:
    """Return (new_level, applied_delta). kind: "practice" | "spoken" | "fail"; gains respect the daily cap.

    `gained_today` is net (gained minus lost today): a failure allows recovering what it removed, but the word
    never ends the day more than `PRON_DAILY_CAP` above the level it started with.
    """
    if kind == "fail":
        new = max(PRON_MIN_LEVEL, level - PRON_FAIL_LOSS)
    elif kind in ("practice", "spoken"):
        gain = PRON_PRACTICE_GAIN if kind == "practice" else PRON_SPOKEN_GAIN
        gain = min(gain, max(0, PRON_DAILY_CAP - gained_today))
        new = min(PRON_MAX_LEVEL, level + gain)
    else:
        raise ValueError(f"Unknown kind: {kind}")
    return new, new - level


@dataclass(frozen=True)
class ErrorStat:
    category: str
    count: int
    last_example: str
    last_correction: str


@dataclass(frozen=True)
class Profile:
    target_role: str = ""
    job_description: str = ""
    experience: str = ""
    name: str = ""  # kept at the end so earlier positional constructions remain valid
    vocabulary: tuple[str, ...] = ()  # keywords the learner uses when talking about their work
    language: str | None = None  # UI language code chosen by the user; None = never chosen


COMPANION_MEMORIES_MAX = 200


@dataclass(frozen=True)
class CompanionMemory:
    id: int
    character_id: str
    text: str
    session_id: int | None
    created_at: str


@dataclass(frozen=True)
class LessonStat:
    lesson_id: str
    times_practiced: int
    last_score: int | None
    last_practiced: str | None


@dataclass(frozen=True)
class PronWord:
    id: int
    word: str
    level: int
    status: str  # "pending" if level < 20, else "mastered"
    produced_ipa: str
    expected_ipa: str
    categories: tuple[str, ...]
    turn_id: int | None
    clip_start: float | None
    clip_end: float | None
    added_at: str
    last_seen: str
    times_practiced: int
    last_ok: bool | None
    display: str = ""  # how it is written when displayed and spoken (PHP, NestJS); `word` is the lowercase key


@dataclass(frozen=True)
class SoundStat:
    category: str
    words: int
    pending: int
    avg_level: float
    status: str  # "weak" (avg level < 10) | "improving" | "mastered" (no pending words; takes priority)


_PRON_WORD_SELECT = """SELECT w.*,
    (SELECT COUNT(*) FROM pron_attempts a WHERE a.word_id = w.id) AS times_practiced,
    (SELECT a.ok FROM pron_attempts a WHERE a.word_id = w.id ORDER BY a.id DESC LIMIT 1) AS last_ok
    FROM pron_words w"""


def _pron_word(row: sqlite3.Row) -> PronWord:
    return PronWord(
        row["id"], row["word"], row["level"], "mastered" if row["level"] >= PRON_MAX_LEVEL else "pending",
        row["produced_ipa"], row["expected_ipa"], _read_vocabulary(row["categories_json"]), row["turn_id"],
        row["clip_start"], row["clip_end"], row["added_at"], row["last_seen"], row["times_practiced"],
        None if row["last_ok"] is None else bool(row["last_ok"]),
        row["display"] or row["word"])  # rows from before this column have no spelling: fall back to key


@dataclass(frozen=True)
class Source:
    id: int
    project_id: int
    kind: str  # "github" | "folder" | "summary"
    location: str
    summary: str
    last_read_at: str | None
    last_error: str | None


@dataclass(frozen=True)
class Fact:
    id: int
    project_id: int
    text: str
    status: str  # "proposed" | "approved"
    origin: str  # "sources" | "manual"


@dataclass(frozen=True)
class Project:
    id: int
    name: str
    stack: str
    built_with: str
    contribution: str
    use_in_stories: bool
    private_names: tuple[str, ...]
    sources: tuple[Source, ...]  # ordered by id
    facts: tuple[Fact, ...]  # ordered by id


def _source(row: sqlite3.Row) -> Source:
    return Source(row["id"], row["project_id"], row["kind"], row["location"], row["summary"],
                  row["last_read_at"], row["last_error"])


def _fact(row: sqlite3.Row) -> Fact:
    return Fact(row["id"], row["project_id"], row["text"], row["status"], row["origin"])


def _load_project(conn: sqlite3.Connection, project_id: int) -> Project | None:
    row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    if row is None:
        return None
    sources = conn.execute("SELECT * FROM project_sources WHERE project_id = ? ORDER BY id", (project_id,)).fetchall()
    facts = conn.execute("SELECT * FROM project_facts WHERE project_id = ? ORDER BY id", (project_id,)).fetchall()
    return Project(row["id"], row["name"], row["stack"], row["built_with"], row["contribution"],
                   bool(row["use_in_stories"]), _read_vocabulary(row["private_names_json"]),
                   tuple(_source(r) for r in sources), tuple(_fact(r) for r in facts))


# Stories: level from 1 to 20 that never decreases; increases based on the round's score.
STORY_ENTRY_LEVEL = 1
STORY_READY_LEVEL = 20
STORY_GAIN_BY_SCORE = {5: 3, 4: 2, 3: 1}  # scores of 2 or less do not increase level


def story_level_gain(score: int, help_opened: bool) -> int:
    """How much the story level rises for that score; halved (floored) when bullet-point help was opened."""
    gain = STORY_GAIN_BY_SCORE.get(score, 0)
    return gain // 2 if help_opened else gain


@dataclass(frozen=True)
class Clarification:
    question: str
    answer: str = ""


@dataclass(frozen=True)
class Story:
    id: int
    title: str
    category: str
    project_id: int | None
    telling: str
    clarifications: tuple[Clarification, ...]
    draft: dict | None
    status: str  # "draft" | "review" | "approved"
    level: int
    created_at: str
    updated_at: str
    approved_at: str | None
    rounds: int
    last_score: int | None

    @property
    def ready(self) -> bool:
        return self.level >= STORY_READY_LEVEL


@dataclass(frozen=True)
class StoryRound:
    story_id: int
    score: int
    delta: int
    level_before: int
    level_after: int


_STORY_SELECT = """SELECT s.*,
    (SELECT COUNT(*) FROM story_rounds r WHERE r.story_id = s.id) AS rounds,
    (SELECT r.score FROM story_rounds r WHERE r.story_id = s.id ORDER BY r.id DESC LIMIT 1) AS last_score
    FROM stories s"""


def _story(row: sqlite3.Row) -> Story:
    clarifications = tuple(
        Clarification(str(c.get("question", "")), str(c.get("answer", "")))
        for c in _read_json(row["clarifications_json"], []) if isinstance(c, dict))
    draft = _read_json(row["draft_json"], None)
    return Story(row["id"], row["title"], row["category"], row["project_id"], row["telling"], clarifications,
                 draft if isinstance(draft, dict) else None, row["status"], row["level"], row["created_at"],
                 row["updated_at"], row["approved_at"], row["rounds"], row["last_score"])


def _load_story(conn: sqlite3.Connection, story_id: int) -> Story | None:
    row = conn.execute(_STORY_SELECT + " WHERE s.id = ?", (story_id,)).fetchone()
    return None if row is None else _story(row)


def _spelling(word: str) -> str:
    """The word stripped of leading/trailing punctuation, preserving original casing as first seen ("PHP." -> "PHP")."""
    return re.sub(r"^[^\w]+|[^\w]+$", "", word.strip())


class Store(CoursesMixin):
    def __init__(self, db_path: Path, audio_dir: Path) -> None:
        self._db_path = db_path
        self._audio_dir = audio_dir
        self._lock = threading.Lock()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        audio_dir.mkdir(parents=True, exist_ok=True)
        with self._tx() as conn:
            conn.executescript(SCHEMA)
            # Databases created before latency (Phase 1) or reports (Phase 2a) were stored: never lose data.
            _ensure_column(conn, "turns", "latency_s", "REAL")
            _ensure_column(conn, "sessions", "report_json", "TEXT")
            _ensure_column(conn, "profile", "name", "TEXT NOT NULL DEFAULT ''")  # candidate's name
            _ensure_column(conn, "profile", "vocabulary", "TEXT NOT NULL DEFAULT '[]'")  # keywords (JSON list)
            _ensure_column(conn, "turns", "pronunciation_json", "TEXT")  # turn pronunciation analysis (Phase 3)
            _ensure_column(conn, "pron_words", "display", "TEXT NOT NULL DEFAULT ''")  # word spelling
            # Sounds added to a word by a failed attempt, so they can be removed if undone ("I said it right" after X).
            _ensure_column(conn, "pron_attempts", "added_categories_json", "TEXT NOT NULL DEFAULT '[]'")
            # Original Whisper transcript when the learner corrects a turn's transcript (NULL = uncorrected).
            _ensure_column(conn, "turns", "transcript_whisper", "TEXT")
            _ensure_column(conn, "profile", "language", "TEXT")  # UI language; NULL = never chosen
            _ensure_column(conn, "profile", "brain_provider", "TEXT")
            _ensure_column(conn, "profile", "character_id", "TEXT")
            # Class preparation (C1b): new course_classes columns on C1a databases.
            for column, decl in _CLASS_PREP_COLUMNS:
                _ensure_column(conn, "course_classes", column, decl)
            # Study days (non-deleted log): backfill existing attempts once without duplicating.
            conn.execute("INSERT OR IGNORE INTO study_days (day) SELECT DISTINCT day FROM pron_attempts")

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = sqlite3.connect(self._db_path)
            conn.row_factory = sqlite3.Row
            try:
                yield conn
                conn.commit()
            finally:
                conn.close()

    def create_session(self, mode: str, topic: str, interlocutor_model: str, coach_model: str) -> int:
        with self._tx() as conn:
            cur = conn.execute(
                "INSERT INTO sessions (mode, topic, started_at, interlocutor_model, coach_model) VALUES (?, ?, ?, ?, ?)",
                (mode, topic, _now(), interlocutor_model, coach_model),
            )
            return int(cur.lastrowid)

    def end_session(self, session_id: int) -> None:
        with self._tx() as conn:
            conn.execute("UPDATE sessions SET ended_at = ? WHERE id = ?", (_now(), session_id))

    def get_session(self, session_id: int) -> dict | None:
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
            return dict(row) if row else None

    def set_session_report(self, session_id: int, report: dict) -> None:
        with self._tx() as conn:
            conn.execute(
                "UPDATE sessions SET report_json = ? WHERE id = ?",
                (json.dumps(report, ensure_ascii=False), session_id),
            )

    def add_turn(self, session_id: int, attempt: int, prompt_text: str, transcript: str, audio_wav: bytes | None) -> int:
        with self._tx() as conn:
            idx = conn.execute("SELECT COALESCE(MAX(idx), 0) + 1 FROM turns WHERE session_id = ?", (session_id,)).fetchone()[0]
            cur = conn.execute(
                "INSERT INTO turns (session_id, idx, attempt, created_at, prompt_text, transcript) VALUES (?, ?, ?, ?, ?, ?)",
                (session_id, idx, attempt, _now(), prompt_text, transcript),
            )
            turn_id = int(cur.lastrowid)
            if audio_wav is not None:
                path = self._audio_dir / str(session_id) / f"{turn_id}.wav"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(audio_wav)
                conn.execute("UPDATE turns SET audio_path = ? WHERE id = ?", (str(path), turn_id))
            return turn_id

    def set_turn_reply(self, turn_id: int, reply_text: str) -> None:
        with self._tx() as conn:
            conn.execute("UPDATE turns SET reply_text = ? WHERE id = ?", (reply_text, turn_id))

    def set_turn_latency(self, turn_id: int, seconds: float) -> None:
        with self._tx() as conn:
            conn.execute("UPDATE turns SET latency_s = ? WHERE id = ?", (round(seconds, 2), turn_id))

    def set_turn_analysis(self, turn_id: int, fluency: dict, feedback: dict | None) -> None:
        with self._tx() as conn:
            conn.execute(
                "UPDATE turns SET fluency_json = ?, feedback_json = ? WHERE id = ?",
                (json.dumps(fluency, ensure_ascii=False), json.dumps(feedback, ensure_ascii=False) if feedback is not None else None, turn_id),
            )

    def get_turn(self, turn_id: int) -> dict | None:
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM turns WHERE id = ?", (turn_id,)).fetchone()
            return dict(row) if row else None

    def studied_days(self, tz: tzinfo | None = None) -> set[date]:
        """Days with at least one turn (`created_at` in UTC converted to `tz`; None = system local) or a
        pronunciation attempt (`day`, already local; also `study_days`, which persists even if the word is removed).
        Unparseable values are skipped."""
        with self._tx() as conn:
            stamps = [r[0] for r in conn.execute("SELECT created_at FROM turns")]
            attempt_days = [r[0] for r in conn.execute(
                "SELECT day FROM pron_attempts UNION SELECT day FROM study_days")]
        days: set[date] = set()
        for stamp in stamps:
            try:
                moment = datetime.fromisoformat(stamp)
                if moment.tzinfo is None:
                    moment = moment.replace(tzinfo=timezone.utc)
                days.add(moment.astimezone(tz).date())
            except (TypeError, ValueError, OverflowError, OSError):
                continue
        for day in attempt_days:
            try:
                days.add(date.fromisoformat(day))
            except (TypeError, ValueError):
                continue
        return days

    def counted_conversations(self, min_answers: int) -> int:
        """Conversation sessions with at least `min_answers` first-attempt turns."""
        with self._tx() as conn:
            return int(conn.execute(
                """SELECT COUNT(*) FROM (
                       SELECT s.id FROM sessions s JOIN turns t ON t.session_id = s.id AND t.attempt = 1
                       WHERE s.mode = 'conversation' GROUP BY s.id HAVING COUNT(t.id) >= ?)""",
                (min_answers,)).fetchone()[0])

    def conversation_lines(self, session_id: int) -> list[tuple[str, str, str | None]]:
        """(what the companion said, what the learner said, what the companion replied) for first-attempt turns."""
        with self._tx() as conn:
            rows = conn.execute(
                "SELECT prompt_text, transcript, reply_text FROM turns WHERE session_id = ? AND attempt = 1 ORDER BY id",
                (session_id,)).fetchall()
        return [(r["prompt_text"], r["transcript"], r["reply_text"]) for r in rows]

    def add_companion_memories(
        self,
        character_id: str,
        session_id: int | None,
        texts: Sequence[str],
        keep: int = COMPANION_MEMORIES_MAX,
    ) -> list[CompanionMemory]:
        """Store memories for `character_id` in order and trim oldest rows for that character beyond `keep`."""
        added: list[CompanionMemory] = []
        with self._tx() as conn:
            for text in texts:
                created = _now()
                cur = conn.execute(
                    "INSERT INTO companion_memories (character_id, text, session_id, created_at) VALUES (?, ?, ?, ?)",
                    (character_id, text, session_id, created),
                )
                added.append(CompanionMemory(int(cur.lastrowid), character_id, text, session_id, created))
            conn.execute(
                """DELETE FROM companion_memories
                   WHERE character_id = ?
                     AND id NOT IN (
                         SELECT id FROM companion_memories
                         WHERE character_id = ?
                         ORDER BY id DESC
                         LIMIT ?
                     )""",
                (character_id, character_id, min(max(0, keep), _SQLITE_INT_MAX)),
            )
        return added

    def list_companion_memories(self, character_id: str, limit: int | None = None) -> list[CompanionMemory]:
        """List memories for `character_id`, most recent first."""
        if limit is not None:
            if limit <= 0:
                return []
            limit = min(limit, _SQLITE_INT_MAX)
        with self._tx() as conn:
            rows = conn.execute(
                "SELECT * FROM companion_memories WHERE character_id = ? ORDER BY id DESC LIMIT ?",
                (character_id, -1 if limit is None else limit),
            ).fetchall()
        return [
            CompanionMemory(r["id"], r["character_id"], r["text"], r["session_id"], r["created_at"])
            for r in rows
        ]

    def remove_companion_memory(self, character_id: str, memory_id: int) -> bool:
        """Delete a companion memory only if it belongs to `character_id`."""
        if memory_id < _SQLITE_INT_MIN or memory_id > _SQLITE_INT_MAX:
            return False
        with self._tx() as conn:
            return conn.execute(
                "DELETE FROM companion_memories WHERE id = ? AND character_id = ?",
                (memory_id, character_id),
            ).rowcount > 0

    def correct_turn_transcript(self, turn_id: int, text: str) -> None:
        """Set `text` as the turn's transcript; the first time, preserve the Whisper text first."""
        with self._tx() as conn:
            conn.execute(
                "UPDATE turns SET transcript_whisper = COALESCE(transcript_whisper, transcript), transcript = ? WHERE id = ?",
                (text, turn_id))

    def unrecord_errors(self, categories: Sequence[str]) -> None:
        """Subtract 1 from each category and delete any row reaching 0; missing categories are no-ops."""
        with self._tx() as conn:
            for category in categories:
                conn.execute("UPDATE errors SET count = count - 1 WHERE category = ?", (category,))
            conn.execute("DELETE FROM errors WHERE count <= 0")

    def record_errors(self, items: list[tuple[str, str, str]]) -> None:
        with self._tx() as conn:
            for category, yours, correct in items:
                conn.execute(
                    """INSERT INTO errors (category, count, last_example, last_correction, last_seen)
                       VALUES (?, 1, ?, ?, ?)
                       ON CONFLICT(category) DO UPDATE SET
                           count = count + 1,
                           last_example = excluded.last_example,
                           last_correction = excluded.last_correction,
                           last_seen = excluded.last_seen""",
                    (category, yours, correct, _now()),
                )

    def top_errors(self, limit: int = 5) -> list[ErrorStat]:
        with self._tx() as conn:
            rows = conn.execute(
                "SELECT category, count, last_example, last_correction FROM errors ORDER BY count DESC, last_seen DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [ErrorStat(r["category"], r["count"], r["last_example"], r["last_correction"]) for r in rows]

    def get_profile(self) -> Profile:
        with self._tx() as conn:
            row = conn.execute(
                "SELECT target_role, job_description, experience, name, vocabulary, language FROM profile WHERE id = 1").fetchone()
            if not row:
                return Profile()
            return Profile(row["target_role"], row["job_description"], row["experience"], row["name"],
                           _read_vocabulary(row["vocabulary"]), row["language"])

    def get_brain_provider(self) -> str | None:
        """Brain provider chosen by the user, or None if never chosen."""
        with self._tx() as conn:
            row = conn.execute("SELECT brain_provider FROM profile WHERE id = 1").fetchone()
        if not row or not row["brain_provider"]:
            return None
        return row["brain_provider"]

    def set_brain_provider(self, provider: str) -> None:
        """Save the chosen brain provider without touching the rest of the profile."""
        with self._tx() as conn:
            conn.execute(
                """INSERT INTO profile (id, brain_provider) VALUES (1, ?)
                   ON CONFLICT(id) DO UPDATE SET brain_provider = excluded.brain_provider""",
                (provider,),
            )

    def get_character_id(self) -> str | None:
        """Return the saved active character ID, or None if never selected."""
        with self._tx() as conn:
            row = conn.execute("SELECT character_id FROM profile WHERE id = 1").fetchone()
        if not row or not row["character_id"]:
            return None
        return row["character_id"]

    def set_character_id(self, character_id: str) -> None:
        """Save the active character ID without touching the rest of the profile."""
        with self._tx() as conn:
            conn.execute(
                """INSERT INTO profile (id, character_id) VALUES (1, ?)
                   ON CONFLICT(id) DO UPDATE SET character_id = excluded.character_id""",
                (character_id,),
            )

    def get_companion_voice(self, character_id: str) -> tuple[str, float] | None:
        """Return saved `(voice, speed)` for `character_id`, or None if unset."""
        with self._tx() as conn:
            row = conn.execute(
                "SELECT voice, speed FROM companion_voices WHERE character_id = ?",
                (character_id,),
            ).fetchone()
        if not row or not row["voice"]:
            return None
        return row["voice"], float(row["speed"])

    def get_companion_knobs(self, character_id: str) -> dict[str, float] | None:
        """Return saved voice knobs for `character_id`, or None if any knob is unset."""
        columns = ", ".join(_COMPANION_KNOB_COLUMNS.values())
        with self._tx() as conn:
            row = conn.execute(
                f"SELECT {columns} FROM companion_voices WHERE character_id = ?",
                (character_id,),
            ).fetchone()
        if not row or any(row[column] is None for column in _COMPANION_KNOB_COLUMNS.values()):
            return None
        return {name: float(row[column]) for name, column in _COMPANION_KNOB_COLUMNS.items()}

    def set_companion_voice(
        self,
        character_id: str,
        voice: str,
        speed: float,
        knobs: Mapping[str, float] | None = None,
    ) -> None:
        """Upsert voice and speed for `character_id`, updating knobs only when provided."""
        with self._tx() as conn:
            conn.execute(
                """INSERT INTO companion_voices (character_id, voice, speed) VALUES (?, ?, ?)
                   ON CONFLICT(character_id) DO UPDATE SET voice = excluded.voice, speed = excluded.speed""",
                (character_id, voice, speed),
            )
            if knobs is not None:
                assignments = ", ".join(f"{column} = ?" for column in _COMPANION_KNOB_COLUMNS.values())
                conn.execute(
                    f"UPDATE companion_voices SET {assignments} WHERE character_id = ?",
                    [*[float(knobs[name]) for name in _COMPANION_KNOB_COLUMNS], character_id],
                )

    def save_profile(self, profile: Profile) -> None:
        with self._tx() as conn:
            conn.execute(
                """INSERT INTO profile (id, target_role, job_description, experience, name, vocabulary, language, updated_at)
                   VALUES (1, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET
                       target_role = excluded.target_role,
                       job_description = excluded.job_description,
                       experience = excluded.experience,
                       name = excluded.name,
                       vocabulary = excluded.vocabulary,
                       language = excluded.language,
                       updated_at = excluded.updated_at""",
                (profile.target_role, profile.job_description, profile.experience, profile.name,
                 json.dumps(list(profile.vocabulary), ensure_ascii=False), profile.language, _now()),
            )

    def record_lesson_result(self, lesson_id: str, score: int) -> None:
        with self._tx() as conn:
            conn.execute(
                """INSERT INTO lessons (lesson_id, times_practiced, last_score, last_practiced)
                   VALUES (?, 1, ?, ?)
                   ON CONFLICT(lesson_id) DO UPDATE SET
                       times_practiced = times_practiced + 1,
                       last_score = excluded.last_score,
                       last_practiced = excluded.last_practiced""",
                (lesson_id, score, _now()),
            )

    def lesson_stats(self) -> dict[str, LessonStat]:
        with self._tx() as conn:
            rows = conn.execute("SELECT lesson_id, times_practiced, last_score, last_practiced FROM lessons").fetchall()
            return {
                r["lesson_id"]: LessonStat(r["lesson_id"], r["times_practiced"], r["last_score"], r["last_practiced"])
                for r in rows
            }

    # --- Pronunciation (Phase 3) ---

    @staticmethod
    def _pron_row(conn: sqlite3.Connection, where: str, params: tuple) -> PronWord | None:
        row = conn.execute(f"{_PRON_WORD_SELECT} WHERE {where}", params).fetchone()
        return _pron_word(row) if row else None

    def add_pron_word(self, word: str, produced_ipa: str, expected_ipa: str, categories: Iterable[str],
                      turn_id: int | None, clip_start: float | None, clip_end: float | None) -> PronWord:
        key = word_key(word)
        spelling = _spelling(word)
        now = _now()
        categories = list(categories)
        with self._tx() as conn:
            row = conn.execute("SELECT id, categories_json FROM pron_words WHERE word = ?", (key,)).fetchone()
            if row is None:
                conn.execute(
                    """INSERT INTO pron_words (word, display, level, produced_ipa, expected_ipa, categories_json,
                                               turn_id, clip_start, clip_end, added_at, last_seen)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (key, spelling, PRON_ENTRY_LEVEL, produced_ipa, expected_ipa,
                     json.dumps(list(dict.fromkeys(categories)), ensure_ascii=False), turn_id, clip_start, clip_end, now, now))
            else:
                merged = list(dict.fromkeys([*_read_vocabulary(row["categories_json"]), *categories]))
                # The spelling is the first one seen; a row from before the column takes the current one.
                conn.execute(
                    """UPDATE pron_words SET produced_ipa = ?, expected_ipa = ?, categories_json = ?, turn_id = ?,
                              clip_start = ?, clip_end = ?, last_seen = ?,
                              display = CASE WHEN display = '' THEN ? ELSE display END WHERE id = ?""",
                    (produced_ipa, expected_ipa, json.dumps(merged, ensure_ascii=False), turn_id, clip_start, clip_end,
                     now, spelling, row["id"]))
            return self._pron_row(conn, "w.word = ?", (key,))

    def get_pron_word(self, word_id: int) -> PronWord | None:
        with self._tx() as conn:
            return self._pron_row(conn, "w.id = ?", (word_id,))

    def find_pron_word(self, word: str) -> PronWord | None:
        with self._tx() as conn:
            return self._pron_row(conn, "w.word = ?", (word_key(word),))

    def list_pron_words(self) -> list[PronWord]:
        """Pending words first by ascending level, then mastered ones; ties broken by descending last_seen."""
        with self._tx() as conn:
            rows = conn.execute(
                f"{_PRON_WORD_SELECT} ORDER BY (w.level >= ?), w.level ASC, w.last_seen DESC, w.id DESC",
                (PRON_MAX_LEVEL,)).fetchall()
            return [_pron_word(r) for r in rows]

    def pending_pron_words(self, limit: int | None, exclude: Iterable[str] = ()) -> list[PronWord]:
        """Pending words in `list_pron_words` order, excluding `exclude`; if `limit` is None, return all."""
        excluded = {word_key(w) for w in exclude}
        pending = [w for w in self.list_pron_words() if w.status == "pending" and w.word not in excluded]
        return pending[:limit]

    def remove_pron_word(self, word_id: int) -> None:
        with self._tx() as conn:
            conn.execute("DELETE FROM pron_attempts WHERE word_id = ?", (word_id,))
            conn.execute("DELETE FROM pron_sentences WHERE word_id = ?", (word_id,))
            conn.execute("DELETE FROM pron_words WHERE id = ?", (word_id,))

    def record_pron_attempt(self, word_id: int, ok: bool, source: str, produced_ipa: str, categories: Iterable[str],
                            kind: str | None = None, now: datetime | None = None,
                            undo_last_fail: bool = False) -> PronWord:
        return self._insert_pron_attempt(word_id, ok, source, produced_ipa, categories, kind, now, undo_last_fail)[0]

    def record_spoken_attempt(self, word_id: int, ok: bool, produced_ipa: str, categories: Iterable[str],
                              now: datetime | None = None) -> int:
        """Like `record_pron_attempt(..., source="spoken")`, but returns the attempt id (so it can be undone)."""
        return self._insert_pron_attempt(word_id, ok, "spoken", produced_ipa, categories, None, now, False)[1]

    def undo_pron_attempt(self, attempt_id: int) -> None:
        """Undo an attempt: level reverts to `level - delta`, the word loses the sounds it added, and the attempt
        is deleted (along with its share of the daily cap). A non-existent id is a no-op."""
        with self._tx() as conn:
            attempt = conn.execute(
                "SELECT word_id, delta, added_categories_json FROM pron_attempts WHERE id = ?", (attempt_id,)).fetchone()
            if attempt is None:
                return
            word = conn.execute("SELECT level, categories_json FROM pron_words WHERE id = ?",
                                (attempt["word_id"],)).fetchone()
            if word is not None:
                level = min(PRON_MAX_LEVEL, max(PRON_MIN_LEVEL, word["level"] - attempt["delta"]))
                undone = set(_read_vocabulary(attempt["added_categories_json"]))
                kept = [c for c in _read_vocabulary(word["categories_json"]) if c not in undone]
                conn.execute("UPDATE pron_words SET level = ?, categories_json = ? WHERE id = ?",
                             (level, json.dumps(kept, ensure_ascii=False), attempt["word_id"]))
            conn.execute("DELETE FROM pron_attempts WHERE id = ?", (attempt_id,))

    def _insert_pron_attempt(self, word_id: int, ok: bool, source: str, produced_ipa: str, categories: Iterable[str],
                             kind: str | None, now: datetime | None, undo_last_fail: bool) -> tuple[PronWord, int]:
        """Record an attempt and update the level. Default kind: practice (pass), spoken (spoken pass), fail.

        A failure adds the missed sounds to the word so history and "Your sounds" reflect them.
        `undo_last_fail` ("I said it right" after a failed practice): if the word's last attempt is a practice
        failure, undo it first (delete it, revert the level, and remove sounds that only it added) and then apply
        this attempt, respecting the daily cap.
        """
        if kind is None:
            kind = "fail" if not ok else ("spoken" if source == "spoken" else "practice")
        moment = now or datetime.now()
        day = moment.date().isoformat()  # local day: the daily cap counts per user's local day
        categories = list(dict.fromkeys(categories))
        with self._tx() as conn:
            row = conn.execute("SELECT level, categories_json FROM pron_words WHERE id = ?", (word_id,)).fetchone()
            if row is None:
                raise KeyError(f"Unknown pronunciation word: {word_id}")
            level = row["level"]
            word_categories = list(_read_vocabulary(row["categories_json"]))
            if undo_last_fail:
                last = conn.execute(
                    """SELECT id, ok, delta, source, added_categories_json FROM pron_attempts WHERE word_id = ?
                       ORDER BY id DESC LIMIT 1""", (word_id,)).fetchone()
                if last is not None and not last["ok"] and last["source"] == "practice":
                    level = min(PRON_MAX_LEVEL, max(PRON_MIN_LEVEL, level - last["delta"]))
                    undone = set(_read_vocabulary(last["added_categories_json"]))
                    word_categories = [c for c in word_categories if c not in undone]
                    conn.execute("DELETE FROM pron_attempts WHERE id = ?", (last["id"],))
            # Net: stored deltas are the applied ones (already clamped to min and max), so their sum is today's change.
            gained = conn.execute(
                "SELECT COALESCE(SUM(delta), 0) FROM pron_attempts WHERE word_id = ? AND day = ?",
                (word_id, day)).fetchone()[0]
            new_level, delta = apply_level_change(level, gained, kind)
            added = [] if ok else [c for c in categories if c not in word_categories]
            conn.execute("INSERT OR IGNORE INTO study_days (day) VALUES (?)", (day,))
            cur = conn.execute(
                """INSERT INTO pron_attempts (word_id, at, day, ok, delta, source, produced_ipa, categories_json,
                                              added_categories_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (word_id, moment.isoformat(timespec="seconds"), day, int(ok), delta, source, produced_ipa,
                 json.dumps(categories, ensure_ascii=False), json.dumps(added, ensure_ascii=False)))
            conn.execute("UPDATE pron_words SET level = ?, categories_json = ?, last_seen = ? WHERE id = ?",
                         (new_level, json.dumps([*word_categories, *added], ensure_ascii=False), _now(), word_id))
            return self._pron_row(conn, "w.id = ?", (word_id,)), int(cur.lastrowid)

    def record_false_alarm(self, word: str, category: str) -> int:
        key = word_key(word)
        with self._tx() as conn:
            conn.execute(
                """INSERT INTO pron_false_alarms (word, category, count) VALUES (?, ?, 1)
                   ON CONFLICT(word, category) DO UPDATE SET count = count + 1""",
                (key, category))
            return int(conn.execute(
                "SELECT count FROM pron_false_alarms WHERE word = ? AND category = ?", (key, category)).fetchone()[0])

    def false_alarm_counts(self, word: str) -> dict[str, int]:
        with self._tx() as conn:
            rows = conn.execute("SELECT category, count FROM pron_false_alarms WHERE word = ?", (word_key(word),)).fetchall()
            return {r["category"]: r["count"] for r in rows}

    def allowed_categories(self, word: str, categories: Iterable[str]) -> tuple[str, ...]:
        counts = self.false_alarm_counts(word)
        return tuple(c for c in categories if counts.get(c, 0) < FALSE_ALARM_LIMIT)

    def sound_stats(self) -> list[SoundStat]:
        levels: dict[str, list[int]] = {}
        for w in self.list_pron_words():
            for category in w.categories:
                levels.setdefault(category, []).append(w.level)
        stats = []
        for category, values in levels.items():
            pending = sum(1 for v in values if v < PRON_MAX_LEVEL)
            avg = sum(values) / len(values)
            status = "mastered" if pending == 0 else ("weak" if avg < PRON_WEAK_BELOW else "improving")
            stats.append(SoundStat(category, len(values), pending, avg, status))
        return sorted(stats, key=lambda s: s.category)

    def weak_sounds(self, limit: int = 3) -> list[SoundStat]:
        """Ordering, not filtering: unmastered sounds, weak first, then by ascending average level."""
        open_sounds = [s for s in self.sound_stats() if s.status != "mastered"]
        return sorted(open_sounds, key=lambda s: (s.status != "weak", s.avg_level, s.category))[:limit]

    def set_turn_pronunciation(self, turn_id: int, data: dict) -> None:
        with self._tx() as conn:
            conn.execute("UPDATE turns SET pronunciation_json = ? WHERE id = ?",
                         (json.dumps(data, ensure_ascii=False), turn_id))

    def session_pronunciation(self, session_id: int) -> list[dict]:
        with self._tx() as conn:
            rows = conn.execute(
                "SELECT id, audio_path, pronunciation_json FROM turns WHERE session_id = ? ORDER BY idx, id",
                (session_id,)).fetchall()
            return [{"turn_id": r["id"], "audio_path": r["audio_path"],
                     "pronunciation": json.loads(r["pronunciation_json"]) if r["pronunciation_json"] else None}
                    for r in rows]

    def add_pron_sentences(self, word_id: int, sentences: Iterable[str]) -> None:
        with self._tx() as conn:
            conn.executemany("INSERT INTO pron_sentences (word_id, sentence) VALUES (?, ?)",
                             [(word_id, s) for s in sentences])

    def pop_pron_sentence(self, word_id: int) -> str | None:
        with self._tx() as conn:
            row = conn.execute(
                "SELECT id, sentence FROM pron_sentences WHERE word_id = ? AND used = 0 ORDER BY id LIMIT 1",
                (word_id,)).fetchone()
            if row is None:
                return None
            conn.execute("UPDATE pron_sentences SET used = 1 WHERE id = ?", (row["id"],))
            return row["sentence"]

    def count_pron_sentences(self, word_id: int) -> int:
        with self._tx() as conn:
            return int(conn.execute(
                "SELECT COUNT(*) FROM pron_sentences WHERE word_id = ? AND used = 0", (word_id,)).fetchone()[0])

    # --- Projects, sources, and facts (Phase 2b-2) ---

    def create_project(self, name: str, stack: str, built_with: str, contribution: str, use_in_stories: bool,
                       private_names: Sequence[str]) -> Project:
        now = _now()
        with self._tx() as conn:
            cur = conn.execute(
                "INSERT INTO projects (name, stack, built_with, contribution, use_in_stories, private_names_json,"
                " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (name, stack, built_with, contribution, int(use_in_stories), json.dumps(list(private_names)), now, now))
            return _load_project(conn, int(cur.lastrowid))

    def update_project(self, project_id: int, name: str, stack: str, built_with: str, contribution: str,
                       use_in_stories: bool, private_names: Sequence[str]) -> Project | None:
        with self._tx() as conn:
            conn.execute(
                "UPDATE projects SET name = ?, stack = ?, built_with = ?, contribution = ?, use_in_stories = ?,"
                " private_names_json = ?, updated_at = ? WHERE id = ?",
                (name, stack, built_with, contribution, int(use_in_stories), json.dumps(list(private_names)),
                 _now(), project_id))
            return _load_project(conn, project_id)

    def get_project(self, project_id: int) -> Project | None:
        with self._tx() as conn:
            return _load_project(conn, project_id)

    def list_projects(self) -> list[Project]:
        with self._tx() as conn:
            ids = [r["id"] for r in conn.execute("SELECT id FROM projects ORDER BY id")]
            return [_load_project(conn, i) for i in ids]

    def remove_project(self, project_id: int) -> None:
        """Delete the project along with its sources and facts; its stories become unlinked from any project."""
        with self._tx() as conn:
            conn.execute("UPDATE stories SET project_id = NULL WHERE project_id = ?", (project_id,))
            conn.execute("DELETE FROM project_sources WHERE project_id = ?", (project_id,))
            conn.execute("DELETE FROM project_facts WHERE project_id = ?", (project_id,))
            conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))

    @staticmethod
    def _touch_project(conn: sqlite3.Connection, project_id: int) -> None:
        conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (_now(), project_id))

    def add_source(self, project_id: int, kind: str, location: str, summary: str) -> Source:
        with self._tx() as conn:
            cur = conn.execute("INSERT INTO project_sources (project_id, kind, location, summary) VALUES (?, ?, ?, ?)",
                               (project_id, kind, location, summary))
            self._touch_project(conn, project_id)
            return _source(conn.execute("SELECT * FROM project_sources WHERE id = ?", (cur.lastrowid,)).fetchone())

    def remove_source(self, project_id: int, source_id: int) -> bool:
        with self._tx() as conn:
            cur = conn.execute("DELETE FROM project_sources WHERE id = ? AND project_id = ?", (source_id, project_id))
            if cur.rowcount:
                self._touch_project(conn, project_id)
            return cur.rowcount > 0

    def set_source_read(self, source_id: int, error: str | None) -> None:
        """Record that the source was read now, with the Spanish error message if it failed."""
        with self._tx() as conn:
            conn.execute("UPDATE project_sources SET last_read_at = ?, last_error = ? WHERE id = ?",
                         (_now(), error, source_id))

    def add_fact(self, project_id: int, text: str, status: str, origin: str) -> Fact:
        with self._tx() as conn:
            cur = conn.execute(
                "INSERT INTO project_facts (project_id, text, status, origin, created_at) VALUES (?, ?, ?, ?, ?)",
                (project_id, text, status, origin, _now()))
            self._touch_project(conn, project_id)
            return _fact(conn.execute("SELECT * FROM project_facts WHERE id = ?", (cur.lastrowid,)).fetchone())

    def replace_proposed_facts(self, project_id: int, texts: Sequence[str]) -> None:
        """Delete proposed facts and add the new ones as proposed from sources; approved facts are untouched."""
        now = _now()
        with self._tx() as conn:
            conn.execute("DELETE FROM project_facts WHERE project_id = ? AND status = 'proposed'", (project_id,))
            conn.executemany(
                "INSERT INTO project_facts (project_id, text, status, origin, created_at)"
                " VALUES (?, ?, 'proposed', 'sources', ?)", [(project_id, t, now) for t in texts])
            self._touch_project(conn, project_id)

    def update_fact(self, project_id: int, fact_id: int, text: str, status: str) -> Fact | None:
        with self._tx() as conn:
            cur = conn.execute("UPDATE project_facts SET text = ?, status = ? WHERE id = ? AND project_id = ?",
                               (text, status, fact_id, project_id))
            if not cur.rowcount:
                return None
            self._touch_project(conn, project_id)
            return _fact(conn.execute("SELECT * FROM project_facts WHERE id = ?", (fact_id,)).fetchone())

    def remove_fact(self, project_id: int, fact_id: int) -> bool:
        with self._tx() as conn:
            cur = conn.execute("DELETE FROM project_facts WHERE id = ? AND project_id = ?", (fact_id, project_id))
            if cur.rowcount:
                self._touch_project(conn, project_id)
            return cur.rowcount > 0

    # --- Stories, questions, and rounds (Phase 2b-2) ---

    def create_story(self, category: str, project_id: int | None, telling: str) -> Story:
        now = _now()
        with self._tx() as conn:
            cur = conn.execute(
                "INSERT INTO stories (category, project_id, telling, level, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?)", (category, project_id, telling, STORY_ENTRY_LEVEL, now, now))
            return _load_story(conn, int(cur.lastrowid))

    def get_story(self, story_id: int) -> Story | None:
        with self._tx() as conn:
            return _load_story(conn, story_id)

    def list_stories(self) -> list[Story]:
        with self._tx() as conn:
            return [_story(r) for r in conn.execute(_STORY_SELECT + " ORDER BY s.id")]

    def approved_stories(self) -> list[Story]:
        with self._tx() as conn:
            return [_story(r) for r in conn.execute(_STORY_SELECT + " WHERE s.status = 'approved' ORDER BY s.id")]

    def edit_story(self, story_id: int, title: str, category: str, project_id: int | None,
                   telling: str) -> Story | None:
        with self._tx() as conn:
            conn.execute("UPDATE stories SET title = ?, category = ?, project_id = ?, telling = ?, updated_at = ?"
                         " WHERE id = ?", (title, category, project_id, telling, _now(), story_id))
            return _load_story(conn, story_id)

    def set_story_clarifications(self, story_id: int, clarifications: Sequence[Clarification]) -> Story | None:
        raw = json.dumps([{"question": c.question, "answer": c.answer} for c in clarifications], ensure_ascii=False)
        with self._tx() as conn:
            conn.execute("UPDATE stories SET clarifications_json = ?, updated_at = ? WHERE id = ?",
                         (raw, _now(), story_id))
            return _load_story(conn, story_id)

    def set_story_draft(self, story_id: int, draft: dict, status: str) -> Story | None:
        """Save the draft (if title is empty, take the draft's title) and drop usage counts for removed questions."""
        with self._tx() as conn:
            row = conn.execute("SELECT title FROM stories WHERE id = ?", (story_id,)).fetchone()
            if row is None:
                return None
            title = row["title"] or str(draft.get("title", ""))
            conn.execute("UPDATE stories SET draft_json = ?, status = ?, title = ?, updated_at = ? WHERE id = ?",
                         (json.dumps(draft, ensure_ascii=False), status, title, _now(), story_id))
            questions = [str(q) for q in draft.get("questions", [])]
            marks = ",".join("?" * len(questions))
            conn.execute(f"DELETE FROM story_question_uses WHERE story_id = ? AND question NOT IN ({marks})",
                         (story_id, *questions))
            return _load_story(conn, story_id)

    def approve_story(self, story_id: int) -> Story | None:
        now = _now()
        with self._tx() as conn:
            conn.execute("UPDATE stories SET status = 'approved', approved_at = ?, updated_at = ? WHERE id = ?",
                         (now, now, story_id))
            return _load_story(conn, story_id)

    def remove_story(self, story_id: int) -> None:
        """Delete the story along with its rounds and question usage counts."""
        with self._tx() as conn:
            conn.execute("DELETE FROM story_rounds WHERE story_id = ?", (story_id,))
            conn.execute("DELETE FROM story_question_uses WHERE story_id = ?", (story_id,))
            conn.execute("DELETE FROM stories WHERE id = ?", (story_id,))

    def least_used_question(self, story_id: int, allowed: Callable[[str], bool] | None = None) -> str | None:
        """Draft question with fewest uses among those allowed by `allowed` (all if omitted); ties broken by first.
        None if none remain."""
        with self._tx() as conn:
            row = conn.execute("SELECT draft_json FROM stories WHERE id = ?", (story_id,)).fetchone()
            draft = _read_json(row["draft_json"], None) if row else None
            questions = [str(q) for q in draft.get("questions", [])] if isinstance(draft, dict) else []
            questions = [q for q in questions if allowed is None or allowed(q)]
            if not questions:
                return None
            used = {r["question"]: r["times_used"] for r in conn.execute(
                "SELECT question, times_used FROM story_question_uses WHERE story_id = ?", (story_id,))}
            return min(questions, key=lambda q: used.get(q, 0))  # min returns the first item on a tie

    def use_story_question(self, story_id: int, question: str) -> None:
        with self._tx() as conn:
            conn.execute(
                "INSERT INTO story_question_uses (story_id, question, times_used) VALUES (?, ?, 1)"
                " ON CONFLICT(story_id, question) DO UPDATE SET times_used = times_used + 1", (story_id, question))

    def record_story_round(self, story_id: int, session_id: int | None, question: str, score: int, help: str,
                           help_opened: bool) -> StoryRound:
        with self._tx() as conn:
            row = conn.execute("SELECT level FROM stories WHERE id = ?", (story_id,)).fetchone()
            if row is None:
                raise KeyError(story_id)
            before = row["level"]
            after = min(STORY_READY_LEVEL, before + story_level_gain(score, help_opened))
            now = _now()
            conn.execute(
                "INSERT INTO story_rounds (story_id, session_id, at, question, score, help, help_opened, delta,"
                " level_after) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (story_id, session_id, now, question, score, help, int(help_opened), after - before, after))
            conn.execute("UPDATE stories SET level = ?, updated_at = ? WHERE id = ?", (after, now, story_id))
            return StoryRound(story_id, score, after - before, before, after)
