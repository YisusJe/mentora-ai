"""Programming courses and their classes in the store (the route written by Claude and adjusted by the user)."""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass

from app.i18n import t
from app.store.util import now, read_json

CLASS_STATUSES = ("pending", "preparing", "needs_approval", "ready", "passed", "failed_prep")
# A class can be prepared from these statuses (approving a package restarts preparation from
# needs_approval) and these can be removed.
PREPARABLE_STATUSES = ("pending", "failed_prep", "needs_approval")
REMOVABLE_STATUSES = ("pending", "failed_prep", "needs_approval")
_REMOVABLE_SQL = ", ".join(f"'{s}'" for s in REMOVABLE_STATUSES)


@dataclass(frozen=True)
class CourseQuestion:
    question: str
    answer: str = ""


@dataclass(frozen=True)
class NewClass:
    title: str
    why: str
    kind: str  # "review" or "new"
    doc_urls: tuple[str, ...]
    services: tuple[str, ...]


@dataclass(frozen=True)
class PendingPackage:
    name: str
    why: str
    docs: str | None = None

    @property
    def url(self) -> str:
        """The URL is constructed by the app, never by Claude."""
        return f"https://www.npmjs.com/package/{self.name}"


@dataclass(frozen=True)
class ApprovedPackage:
    name: str
    docs: str | None = None


@dataclass(frozen=True)
class CommandEntry:
    role: str  # "preparer" (Claude), "reviewer" (Claude), or "app" (the checks)
    tool: str
    detail: str
    exit_code: int | None
    seconds: float
    timed_out: bool
    refused: bool
    output: str
    at: str


@dataclass(frozen=True)
class ClassEvaluation:
    id: int
    class_id: int
    eval_id: str
    score: int
    passed: bool
    checks_passed: int
    checks_total: int
    review_json: str
    created_at: str


@dataclass(frozen=True)
class CourseClass:
    id: int
    course_id: int
    position: int
    title: str
    why: str
    kind: str
    doc_urls: tuple[str, ...]
    services: tuple[str, ...]
    origin: str  # "route" or "requested"
    status: str
    prep_id: str = ""
    prep_dir: str = ""
    prep_step: str = ""
    prep_error: str = ""
    pending_package: PendingPackage | None = None
    denied_packages: tuple[str, ...] = ()
    folder: str = ""  # the class root (what VS Code opens), never its project/
    deps_volume: str = ""
    test_count: int = 0
    content_json: str = ""
    prepared_at: str = ""
    section: int = 0  # last viewed index; len(sections) is the activity
    score: int | None = None
    eval_id: str = ""
    eval_status: str = ""
    eval_step: str = ""
    eval_error: str = ""


@dataclass(frozen=True)
class Course:
    id: int
    technology: str
    knowledge: str
    knows_nothing: bool
    questions: tuple[CourseQuestion, ...]
    status: str  # "start", "questions", or "route"
    classes: tuple[CourseClass, ...]
    created_at: str
    updated_at: str


def _strings(raw: str | None) -> tuple[str, ...]:
    value = read_json(raw, [])
    return tuple(str(v) for v in value) if isinstance(value, list) else ()


def _pending_package(raw: str | None) -> PendingPackage | None:
    value = read_json(raw, None)
    if not isinstance(value, dict) or not isinstance(value.get("name"), str):
        return None
    docs = value.get("docs")
    return PendingPackage(value["name"], str(value.get("why", "")), docs if isinstance(docs, str) else None)


def _class(row: sqlite3.Row) -> CourseClass:
    return CourseClass(
        row["id"], row["course_id"], row["position"], row["title"], row["why"], row["kind"],
        _strings(row["doc_urls_json"]), _strings(row["services_json"]), row["origin"], row["status"],
        row["prep_id"], row["prep_dir"], row["prep_step"], row["prep_error"],
        _pending_package(row["pending_package_json"]), _strings(row["denied_packages_json"]), row["folder"],
        row["deps_volume"], row["test_count"], row["content_json"] or "", row["prepared_at"] or "", row["section"],
        row["score"], row["eval_id"], row["eval_status"], row["eval_step"], row["eval_error"])


def _evaluation(row: sqlite3.Row) -> ClassEvaluation:
    return ClassEvaluation(
        row["id"], row["class_id"], row["eval_id"], row["score"], bool(row["passed"]),
        row["checks_passed"], row["checks_total"], row["review_json"], row["created_at"])


def _command(row: sqlite3.Row) -> CommandEntry:
    return CommandEntry(row["role"], row["tool"], row["detail"], row["exit_code"], row["seconds"],
                        bool(row["timed_out"]), bool(row["refused"]), row["output"], row["at"])


def _load_class(conn: sqlite3.Connection, class_id: int) -> CourseClass | None:
    row = conn.execute("SELECT * FROM course_classes WHERE id = ?", (class_id,)).fetchone()
    return None if row is None else _class(row)


def _current(conn: sqlite3.Connection, class_id: int, prep_id: str, sets: str, args: tuple) -> CourseClass | None:
    """Update the class only if it is still `preparing` with that `prep_id`: a stale task never overwrites a new one."""
    cur = conn.execute(
        f"UPDATE course_classes SET {sets}, updated_at = ? WHERE id = ? AND status = 'preparing' AND prep_id = ?",
        (*args, now(), class_id, prep_id))
    return _load_class(conn, class_id) if cur.rowcount else None


def _load_course(conn: sqlite3.Connection, where: str, args: tuple) -> Course | None:
    row = conn.execute(f"SELECT * FROM courses WHERE {where}", args).fetchone()
    if row is None:
        return None
    questions = tuple(
        CourseQuestion(str(q.get("question", "")), str(q.get("answer", "")))
        for q in read_json(row["questions_json"], []) if isinstance(q, dict))
    classes = tuple(_class(c) for c in conn.execute(
        "SELECT * FROM course_classes WHERE course_id = ? ORDER BY position, id", (row["id"],)))
    return Course(row["id"], row["technology"], row["knowledge"], bool(row["knows_nothing"]), questions,
                  row["status"], classes, row["created_at"], row["updated_at"])


def _insert_class(conn: sqlite3.Connection, course_id: int, position: int, new: NewClass, origin: str) -> None:
    stamp = now()
    conn.execute(
        "INSERT INTO course_classes (course_id, position, title, why, kind, doc_urls_json, services_json, origin,"
        " status, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)",
        (course_id, position, new.title, new.why, new.kind, json.dumps(list(new.doc_urls), ensure_ascii=False),
         json.dumps(list(new.services), ensure_ascii=False), origin, stamp, stamp))


def _renumber(conn: sqlite3.Connection, course_id: int) -> None:
    """Renumber the course's class positions to 1..n without gaps, preserving their existing order."""
    ids = [r["id"] for r in conn.execute(
        "SELECT id FROM course_classes WHERE course_id = ? ORDER BY position, id", (course_id,))]
    for position, class_id in enumerate(ids, start=1):
        conn.execute("UPDATE course_classes SET position = ? WHERE id = ?", (position, class_id))


def _touch(conn: sqlite3.Connection, course_id: int, status: str | None = None) -> None:
    if status is None:
        conn.execute("UPDATE courses SET updated_at = ? WHERE id = ?", (now(), course_id))
    else:
        conn.execute("UPDATE courses SET status = ?, updated_at = ? WHERE id = ?", (status, now(), course_id))


class CoursesMixin:
    """Course methods for `Store`. Each multi-step change runs in a single transaction (`_tx`)."""

    def create_course(self, technology: str, knowledge: str, knows_nothing: bool) -> Course | None:
        with self._tx() as conn:
            if conn.execute("SELECT 1 FROM courses WHERE technology = ?", (technology,)).fetchone():
                return None
            stamp = now()
            cur = conn.execute(
                "INSERT INTO courses (technology, knowledge, knows_nothing, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?)", (technology, knowledge, int(knows_nothing), stamp, stamp))
            return _load_course(conn, "id = ?", (cur.lastrowid,))

    def get_course(self, course_id: int) -> Course | None:
        with self._tx() as conn:
            return _load_course(conn, "id = ?", (course_id,))

    def course_for(self, technology: str) -> Course | None:
        with self._tx() as conn:
            return _load_course(conn, "technology = ?", (technology,))

    def list_courses(self) -> list[Course]:
        with self._tx() as conn:
            ids = [r["id"] for r in conn.execute("SELECT id FROM courses ORDER BY id")]
            return [_load_course(conn, "id = ?", (i,)) for i in ids]

    def set_course_questions(self, course_id: int, questions: Sequence[CourseQuestion]) -> Course | None:
        with self._tx() as conn:
            if conn.execute("SELECT 1 FROM courses WHERE id = ?", (course_id,)).fetchone() is None:
                return None
            raw = json.dumps([{"question": q.question, "answer": q.answer} for q in questions], ensure_ascii=False)
            conn.execute("UPDATE courses SET questions_json = ? WHERE id = ?", (raw, course_id))
            _touch(conn, course_id, "questions")
            return _load_course(conn, "id = ?", (course_id,))

    def save_course_answers(self, course_id: int, questions: Sequence[CourseQuestion]) -> Course | None:
        """Save questions with their answers without changing the course status (a course with a route keeps it)."""
        with self._tx() as conn:
            if conn.execute("SELECT 1 FROM courses WHERE id = ?", (course_id,)).fetchone() is None:
                return None
            raw = json.dumps([{"question": q.question, "answer": q.answer} for q in questions], ensure_ascii=False)
            conn.execute("UPDATE courses SET questions_json = ? WHERE id = ?", (raw, course_id))
            _touch(conn, course_id)
            return _load_course(conn, "id = ?", (course_id,))

    def replace_route(self, course_id: int, classes: Sequence[NewClass]) -> Course | None:
        """Delete pending classes and append the new ones after the remaining ones; all or nothing."""
        with self._tx() as conn:
            if conn.execute("SELECT 1 FROM courses WHERE id = ?", (course_id,)).fetchone() is None:
                return None
            if conn.execute("SELECT 1 FROM course_classes WHERE course_id = ? AND status != 'pending'",
                            (course_id,)).fetchone() is not None:
                raise ValueError(t("classes.route_locked"))
            conn.execute("DELETE FROM course_classes WHERE course_id = ? AND status = 'pending'", (course_id,))
            _renumber(conn, course_id)
            kept = conn.execute("SELECT COUNT(*) FROM course_classes WHERE course_id = ?", (course_id,)).fetchone()[0]
            for offset, new in enumerate(classes, start=1):
                _insert_class(conn, course_id, kept + offset, new, "route")
            _touch(conn, course_id, "route")
            return _load_course(conn, "id = ?", (course_id,))

    def add_class(self, course_id: int, new: NewClass, limit: int) -> Course | None:
        """Append a requested class at the end; if already at `limit` classes, raise ValueError."""
        with self._tx() as conn:
            if conn.execute("SELECT 1 FROM courses WHERE id = ?", (course_id,)).fetchone() is None:
                return None
            count = conn.execute("SELECT COUNT(*) FROM course_classes WHERE course_id = ?", (course_id,)).fetchone()[0]
            if count >= limit:
                raise ValueError(t("classes.too_many_classes", limit=limit))
            last = conn.execute("SELECT COALESCE(MAX(position), 0) FROM course_classes WHERE course_id = ?",
                                (course_id,)).fetchone()[0]
            _insert_class(conn, course_id, last + 1, new, "requested")
            _touch(conn, course_id)
            return _load_course(conn, "id = ?", (course_id,))

    def remove_class(self, course_id: int, class_id: int) -> bool | None:
        with self._tx() as conn:
            row = conn.execute("SELECT status FROM course_classes WHERE id = ? AND course_id = ?",
                               (class_id, course_id)).fetchone()
            if row is None:
                return None
            if row["status"] not in REMOVABLE_STATUSES:
                return False
            conn.execute("DELETE FROM class_commands WHERE class_id = ?", (class_id,))
            conn.execute("DELETE FROM class_evaluations WHERE class_id = ?", (class_id,))
            conn.execute("DELETE FROM course_classes WHERE id = ?", (class_id,))
            _renumber(conn, course_id)
            _touch(conn, course_id)
            return True

    def reorder_classes(self, course_id: int, class_ids: Sequence[int]) -> Course | None:
        with self._tx() as conn:
            if conn.execute("SELECT 1 FROM courses WHERE id = ?", (course_id,)).fetchone() is None:
                return None
            existing = {r["id"] for r in conn.execute(
                "SELECT id FROM course_classes WHERE course_id = ?", (course_id,))}
            if len(class_ids) != len(existing) or set(class_ids) != existing:
                raise ValueError(t("classes.reorder_mismatch"))
            for position, class_id in enumerate(class_ids, start=1):
                conn.execute("UPDATE course_classes SET position = ? WHERE id = ?", (position, class_id))
            _touch(conn, course_id)
            return _load_course(conn, "id = ?", (course_id,))

    def remove_course(self, course_id: int) -> bool | None:
        with self._tx() as conn:
            if conn.execute("SELECT 1 FROM courses WHERE id = ?", (course_id,)).fetchone() is None:
                return None
            if conn.execute(f"SELECT 1 FROM course_classes WHERE course_id = ? AND status NOT IN ({_REMOVABLE_SQL})",
                            (course_id,)).fetchone():
                return False
            conn.execute("DELETE FROM class_commands WHERE class_id IN"
                         " (SELECT id FROM course_classes WHERE course_id = ?)", (course_id,))
            conn.execute("DELETE FROM class_evaluations WHERE class_id IN"
                         " (SELECT id FROM course_classes WHERE course_id = ?)", (course_id,))
            conn.execute("DELETE FROM course_classes WHERE course_id = ?", (course_id,))
            conn.execute("DELETE FROM courses WHERE id = ?", (course_id,))
            return True

    # ---- Class preparation (C1b) ----

    def get_class(self, class_id: int) -> CourseClass | None:
        with self._tx() as conn:
            return _load_class(conn, class_id)

    def set_class_section(self, class_id: int, section: int) -> None:
        """Remember which section the class is on (the activity is `len(sections)`). No-op if missing."""
        with self._tx() as conn:
            conn.execute("UPDATE course_classes SET section = ? WHERE id = ?", (section, class_id))

    def begin_preparation(self, class_id: int, prep_id: str, prep_dir: str, step: str) -> CourseClass | None:
        """Set the class to `preparing` only from a preparable status; otherwise return None."""
        marks = ", ".join("?" for _ in PREPARABLE_STATUSES)
        with self._tx() as conn:
            cur = conn.execute(
                "UPDATE course_classes SET status = 'preparing', prep_id = ?, prep_dir = ?, prep_step = ?,"
                " prep_error = '', pending_package_json = NULL, updated_at = ?"
                f" WHERE id = ? AND status IN ({marks})",
                (prep_id, prep_dir, step, now(), class_id, *PREPARABLE_STATUSES))
            return _load_class(conn, class_id) if cur.rowcount else None

    def set_prep_step(self, class_id: int, prep_id: str, step: str) -> None:
        with self._tx() as conn:
            _current(conn, class_id, prep_id, "prep_step = ?", (step,))

    def finish_preparation(self, class_id: int, prep_id: str, *, folder: str, deps_volume: str, test_count: int,
                           content_json: str) -> CourseClass | None:
        with self._tx() as conn:
            return _current(
                conn, class_id, prep_id,
                "status = 'ready', folder = ?, deps_volume = ?, test_count = ?, content_json = ?, prepared_at = ?",
                (folder, deps_volume, test_count, content_json, now()))

    def fail_preparation(self, class_id: int, prep_id: str, reason: str, *, folder: str = "") -> CourseClass | None:
        with self._tx() as conn:
            return _current(conn, class_id, prep_id, "status = 'failed_prep', prep_error = ?, folder = ?",
                            (reason, folder))

    def ask_package(self, class_id: int, prep_id: str, package: PendingPackage, *,
                    folder: str = "") -> CourseClass | None:
        raw = json.dumps({"name": package.name, "why": package.why, "docs": package.docs}, ensure_ascii=False)
        with self._tx() as conn:
            return _current(conn, class_id, prep_id,
                            "status = 'needs_approval', pending_package_json = ?, folder = ?", (raw, folder))

    def deny_package(self, class_id: int, name: str) -> CourseClass | None:
        with self._tx() as conn:
            row = conn.execute("SELECT denied_packages_json FROM course_classes WHERE id = ?", (class_id,)).fetchone()
            if row is None:
                return None
            denied = list(_strings(row["denied_packages_json"]))
            if name not in denied:
                denied.append(name)
            conn.execute("UPDATE course_classes SET denied_packages_json = ?, updated_at = ? WHERE id = ?",
                         (json.dumps(denied, ensure_ascii=False), now(), class_id))
            return _load_class(conn, class_id)

    def approve_package(self, technology: str, name: str, docs: str | None) -> None:
        with self._tx() as conn:
            conn.execute("INSERT OR IGNORE INTO approved_packages (technology, name, docs, approved_at)"
                         " VALUES (?, ?, ?, ?)", (technology, name, docs, now()))

    def approved_packages(self, technology: str) -> tuple[ApprovedPackage, ...]:
        with self._tx() as conn:
            return tuple(ApprovedPackage(r["name"], r["docs"]) for r in conn.execute(
                "SELECT name, docs FROM approved_packages WHERE technology = ? ORDER BY name", (technology,)))

    def add_class_commands(self, class_id: int, prep_id: str, entries: Sequence[CommandEntry]) -> None:
        with self._tx() as conn:
            conn.executemany(
                "INSERT INTO class_commands (class_id, prep_id, role, tool, detail, exit_code, seconds, timed_out,"
                " refused, output, at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [(class_id, prep_id, e.role, e.tool, e.detail, e.exit_code, e.seconds, int(e.timed_out),
                  int(e.refused), e.output, e.at) for e in entries])

    def class_commands(self, class_id: int, prep_id: str, limit: int = 200) -> list[CommandEntry]:
        """The last `limit` commands from that preparation, in the order they were executed."""
        with self._tx() as conn:
            rows = conn.execute(
                "SELECT * FROM class_commands WHERE class_id = ? AND prep_id = ? ORDER BY id DESC LIMIT ?",
                (class_id, prep_id, limit)).fetchall()
        return [_command(r) for r in reversed(rows)]

    # ---- Class evaluation (C1d) ----

    def begin_evaluation(self, class_id: int, eval_id: str, step: str) -> CourseClass | None:
        """Set a `ready` or `passed` class's evaluation to `running` if none is already running."""
        with self._tx() as conn:
            cur = conn.execute(
                "UPDATE course_classes SET eval_id = ?, eval_status = 'running', eval_step = ?, eval_error = '',"
                " updated_at = ? WHERE id = ? AND status IN ('ready', 'passed') AND eval_status != 'running'",
                (eval_id, step, now(), class_id))
            return _load_class(conn, class_id) if cur.rowcount else None

    def set_eval_step(self, class_id: int, eval_id: str, step: str) -> None:
        with self._tx() as conn:
            conn.execute(
                "UPDATE course_classes SET eval_step = ?, updated_at = ?"
                " WHERE id = ? AND eval_status = 'running' AND eval_id = ?",
                (step, now(), class_id, eval_id))

    def finish_evaluation(self, class_id: int, eval_id: str, *, score: int, passed: bool, checks_passed: int,
                          checks_total: int, review_json: str) -> tuple[CourseClass, ClassEvaluation] | None:
        stamp = now()
        with self._tx() as conn:
            row = conn.execute(
                "SELECT status, score FROM course_classes WHERE id = ? AND eval_status = 'running' AND eval_id = ?",
                (class_id, eval_id)).fetchone()
            if row is None:
                return None
            cur = conn.execute(
                "INSERT INTO class_evaluations (class_id, eval_id, score, passed, checks_passed, checks_total,"
                " review_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (class_id, eval_id, score, int(passed), checks_passed, checks_total, review_json, stamp))
            next_status = "passed" if passed or row["status"] == "passed" else "ready"
            best_score = max(row["score"] or 0, score)
            conn.execute(
                "UPDATE course_classes SET status = ?, score = ?, eval_status = '', eval_step = '', eval_error = '',"
                " updated_at = ? WHERE id = ? AND eval_id = ?",
                (next_status, best_score, stamp, class_id, eval_id))
            ev_row = conn.execute("SELECT * FROM class_evaluations WHERE id = ?", (cur.lastrowid,)).fetchone()
            cls_row = _load_class(conn, class_id)
            assert cls_row is not None and ev_row is not None
            return cls_row, _evaluation(ev_row)

    def fail_evaluation(self, class_id: int, eval_id: str, reason: str) -> CourseClass | None:
        with self._tx() as conn:
            cur = conn.execute(
                "UPDATE course_classes SET eval_status = 'failed', eval_step = '', eval_error = ?, updated_at = ?"
                " WHERE id = ? AND eval_status = 'running' AND eval_id = ?",
                (reason, now(), class_id, eval_id))
            return _load_class(conn, class_id) if cur.rowcount else None

    def fail_interrupted_evaluations(self, reason: str) -> int:
        with self._tx() as conn:
            return conn.execute(
                "UPDATE course_classes SET eval_status = 'failed', eval_step = '', eval_error = ?, updated_at = ?"
                " WHERE eval_status = 'running'", (reason, now())).rowcount

    def class_evaluations(self, class_id: int, limit: int = 50) -> list[ClassEvaluation]:
        with self._tx() as conn:
            rows = conn.execute(
                "SELECT * FROM class_evaluations WHERE class_id = ? ORDER BY id DESC LIMIT ?",
                (class_id, limit)).fetchall()
        return [_evaluation(r) for r in rows]

    def get_evaluation(self, class_id: int, evaluation_id: int) -> ClassEvaluation | None:
        with self._tx() as conn:
            row = conn.execute(
                "SELECT * FROM class_evaluations WHERE id = ? AND class_id = ?", (evaluation_id, class_id)).fetchone()
        return None if row is None else _evaluation(row)

    def all_class_commands(self, class_id: int, prep_id: str, eval_id: str = "",
                           limit: int = 200) -> list[CommandEntry]:
        """Commands from the current preparation and from evaluations of that class, in chronological order."""
        with self._tx() as conn:
            rows = conn.execute(
                "SELECT * FROM class_commands WHERE class_id = ? AND ("
                " prep_id IN (?, ?) OR prep_id IN (SELECT eval_id FROM class_evaluations WHERE class_id = ?)"
                ") ORDER BY id DESC LIMIT ?",
                (class_id, prep_id, eval_id, class_id, limit)).fetchall()
        return [_command(r) for r in reversed(rows)]

    def referenced_deps_volumes(self) -> set[str]:
        """Dependency volumes used by any class (those belonging to delivered classes)."""
        with self._tx() as conn:
            return {r["deps_volume"] for r in conn.execute(
                "SELECT DISTINCT deps_volume FROM course_classes WHERE deps_volume != ''")}

    def fail_interrupted_preparations(self, reason: str) -> int:
        """Preparations still in `preparing` (the app closed) transition to `failed_prep`. Called on startup."""
        with self._tx() as conn:
            return conn.execute(
                "UPDATE course_classes SET status = 'failed_prep', prep_error = ?, updated_at = ?"
                " WHERE status = 'preparing'", (reason, now())).rowcount
