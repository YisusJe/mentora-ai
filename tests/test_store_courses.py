import sqlite3

import pytest

from app.store.courses import CourseQuestion, NewClass
from app.store.db import Store


def store(tmp_path):
    return Store(tmp_path / "app.db", tmp_path / "audio")


def new(title, kind="new"):
    return NewClass(title, "Para qué sirve", kind, ("https://docs.nestjs.com/guards",), ("redis",))


def set_status(tmp_path, class_id, status):
    conn = sqlite3.connect(tmp_path / "app.db")
    conn.execute("UPDATE course_classes SET status = ? WHERE id = ?", (status, class_id))
    conn.commit()
    conn.close()


def test_one_course_per_technology(tmp_path):
    s = store(tmp_path)
    course = s.create_course("nestjs", "Sé TypeORM", False)
    assert course.status == "start" and course.classes == () and not course.knows_nothing
    assert s.create_course("nestjs", "otra vez", True) is None
    assert s.course_for("nestjs").id == course.id and s.course_for("java") is None
    assert [c.id for c in s.list_courses()] == [course.id]


def test_questions_and_route_round_trip(tmp_path):
    s = store(tmp_path)
    cid = s.create_course("nestjs", "x", False).id
    assert s.set_course_questions(cid, [CourseQuestion("How do you validate a DTO?")]).status == "questions"
    course = s.replace_route(cid, [new("A"), new("B", "review")])
    assert course.status == "route" and [(c.position, c.title, c.kind, c.status) for c in course.classes] == [
        (1, "A", "new", "pending"), (2, "B", "review", "pending")]
    assert course.classes[0].doc_urls == ("https://docs.nestjs.com/guards",) and course.classes[0].services == ("redis",)
    assert course.classes[0].origin == "route"
    assert course.questions == (CourseQuestion("How do you validate a DTO?"),)


def test_saving_answers_never_changes_the_status(tmp_path):
    s = store(tmp_path)
    cid = s.create_course("nestjs", "x", False).id
    answered = [CourseQuestion("Q1?", "A1")]
    assert s.save_course_answers(cid, answered).status == "start"
    s.set_course_questions(cid, [CourseQuestion("Q1?")])
    assert s.save_course_answers(cid, answered).status == "questions"
    s.replace_route(cid, [new("A")])
    saved = s.save_course_answers(cid, [CourseQuestion("Q1?", "B1")])
    assert saved.status == "route" and saved.questions == (CourseQuestion("Q1?", "B1"),) and len(saved.classes) == 1
    assert s.save_course_answers(999, answered) is None


def test_replace_route_refuses_when_a_class_is_no_longer_pending(tmp_path):
    s = store(tmp_path)
    cid = s.create_course("nestjs", "x", False).id
    first = s.replace_route(cid, [new("A"), new("B"), new("C")])
    set_status(tmp_path, first.classes[1].id, "preparing")
    with pytest.raises(ValueError, match="route cannot be rebuilt"):
        s.replace_route(cid, [new("X"), new("Y")])
    after = s.get_course(cid)
    assert [(c.id, c.title, c.status) for c in after.classes] == [
        (c.id, c.title, "preparing" if c.title == "B" else "pending") for c in first.classes]


def test_add_class_respects_the_limit(tmp_path):
    s = store(tmp_path)
    cid = s.create_course("nestjs", "x", False).id
    s.replace_route(cid, [new("A")])
    assert len(s.add_class(cid, new("B"), 2).classes) == 2
    with pytest.raises(ValueError, match="at most 2 classes"):
        s.add_class(cid, new("C"), 2)
    assert [c.title for c in s.get_course(cid).classes] == ["A", "B"]


def test_add_remove_and_reorder(tmp_path):
    s = store(tmp_path)
    cid = s.create_course("nestjs", "x", False).id
    a, b = s.replace_route(cid, [new("A"), new("B")]).classes
    course = s.add_class(cid, new("C"), 40)
    c = course.classes[-1]
    assert (c.title, c.position, c.origin, c.status) == ("C", 3, "requested", "pending")

    assert s.remove_class(cid, a.id) is True
    assert [(x.title, x.position) for x in s.get_course(cid).classes] == [("B", 1), ("C", 2)]

    course = s.reorder_classes(cid, [c.id, b.id])
    assert [(x.title, x.position) for x in course.classes] == [("C", 1), ("B", 2)]

    for bad in ([c.id], [c.id, c.id], [c.id, b.id, a.id], [c.id, 99999]):
        with pytest.raises(ValueError):
            s.reorder_classes(cid, bad)
    assert [x.title for x in s.get_course(cid).classes] == ["C", "B"]

    set_status(tmp_path, b.id, "ready")
    assert s.remove_class(cid, b.id) is False
    assert [x.title for x in s.get_course(cid).classes] == ["C", "B"]


def test_a_class_of_another_course_is_not_found_nor_reorderable(tmp_path):
    s = store(tmp_path)
    one = s.create_course("nestjs", "x", False).id
    two = s.create_course("java", "x", False).id
    foreign = s.replace_route(two, [new("Z")]).classes[0]
    s.replace_route(one, [new("A")])
    assert s.remove_class(one, foreign.id) is None
    with pytest.raises(ValueError):
        s.reorder_classes(one, [foreign.id])
    assert [x.title for x in s.get_course(two).classes] == ["Z"]


def test_remove_course_only_when_everything_is_pending(tmp_path):
    s = store(tmp_path)
    cid = s.create_course("nestjs", "x", False).id
    course = s.replace_route(cid, [new("A"), new("B")])
    set_status(tmp_path, course.classes[0].id, "passed")
    assert s.remove_course(cid) is False
    assert s.get_course(cid) is not None and len(s.get_course(cid).classes) == 2
    set_status(tmp_path, course.classes[0].id, "pending")
    assert s.remove_course(cid) is True
    assert s.get_course(cid) is None and s.list_courses() == []
    conn = sqlite3.connect(tmp_path / "app.db")
    assert conn.execute("SELECT COUNT(*) FROM course_classes").fetchone()[0] == 0
    conn.close()
    assert s.create_course("nestjs", "otra", False) is not None


def test_missing_ids_return_none(tmp_path):
    s = store(tmp_path)
    assert s.get_course(1) is None
    assert s.set_course_questions(1, [CourseQuestion("q")]) is None
    assert s.replace_route(1, [new("A")]) is None
    assert s.add_class(1, new("A"), 40) is None
    assert s.remove_class(1, 1) is None
    assert s.reorder_classes(1, []) is None
    assert s.remove_course(1) is None
    cid = s.create_course("nestjs", "x", False).id
    assert s.remove_class(cid, 999) is None


def test_the_tables_survive_reopening_the_database(tmp_path):
    s = store(tmp_path)
    cid = s.create_course("nestjs", "x", True).id
    s.set_course_questions(cid, [CourseQuestion("q?", "a")])
    s.replace_route(cid, [new("A")])
    again = store(tmp_path)
    course = again.course_for("nestjs")
    assert course.id == cid and course.knows_nothing is True
    assert course.questions == (CourseQuestion("q?", "a"),)
    assert [c.title for c in course.classes] == ["A"]


# ---- Preparation state ----

from app.store.courses import ApprovedPackage, CommandEntry, PendingPackage  # noqa: E402


def one_class(tmp_path, count=1):
    s = store(tmp_path)
    cid = s.create_course("nestjs", "x", False).id
    course = s.replace_route(cid, [new(f"C{i}") for i in range(count)])
    return s, course, course.classes[0]


def test_an_old_database_gets_the_new_columns_and_keeps_its_classes(tmp_path):
    conn = sqlite3.connect(tmp_path / "app.db")
    conn.executescript("""
        CREATE TABLE courses (id INTEGER PRIMARY KEY AUTOINCREMENT, technology TEXT NOT NULL UNIQUE,
            knowledge TEXT NOT NULL DEFAULT '', knows_nothing INTEGER NOT NULL DEFAULT 0,
            questions_json TEXT NOT NULL DEFAULT '[]', status TEXT NOT NULL DEFAULT 'start',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE course_classes (id INTEGER PRIMARY KEY AUTOINCREMENT,
            course_id INTEGER NOT NULL REFERENCES courses(id), position INTEGER NOT NULL, title TEXT NOT NULL,
            why TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT 'new',
            doc_urls_json TEXT NOT NULL DEFAULT '[]', services_json TEXT NOT NULL DEFAULT '[]',
            origin TEXT NOT NULL DEFAULT 'route', status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        INSERT INTO courses (technology, created_at, updated_at) VALUES ('nestjs', 'a', 'a');
        INSERT INTO course_classes (course_id, position, title, created_at, updated_at) VALUES (1, 1, 'Old', 'a', 'a');
    """)
    conn.commit()
    conn.close()
    s = store(tmp_path)
    c = s.get_course(1).classes[0]
    assert (c.title, c.status) == ("Old", "pending")
    assert (c.prep_id, c.prep_dir, c.prep_step, c.prep_error, c.folder, c.deps_volume) == ("",) * 6
    assert (c.pending_package, c.denied_packages, c.test_count, c.content_json, c.prepared_at) == (None, (), 0, "", "")


def test_begin_preparation_only_from_preparable_states(tmp_path):
    s, _, c = one_class(tmp_path)
    started = s.begin_preparation(c.id, "p1", "C:/prep/p1", "install")
    assert (started.status, started.prep_id, started.prep_dir, started.prep_step) == (
        "preparing", "p1", "C:/prep/p1", "install")
    assert s.begin_preparation(c.id, "p2", "x", "install") is None
    set_status(tmp_path, c.id, "ready")
    assert s.begin_preparation(c.id, "p3", "x", "install") is None
    set_status(tmp_path, c.id, "failed_prep")
    assert s.begin_preparation(c.id, "p4", "x", "install").prep_id == "p4"
    assert s.begin_preparation(999, "p", "x", "s") is None


def test_begin_preparation_clears_the_error_and_the_pending_package(tmp_path):
    s, _, c = one_class(tmp_path)
    s.begin_preparation(c.id, "p1", "d", "a")
    s.ask_package(c.id, "p1", PendingPackage("zod", "valida", None))
    s.begin_preparation(c.id, "p2", "d", "a")
    got = s.get_class(c.id)
    assert got.pending_package is None and got.prep_error == ""
    s.fail_preparation(c.id, "p2", "roto")
    assert s.get_class(c.id).prep_error == "roto"
    assert s.begin_preparation(c.id, "p3", "d", "a").prep_error == ""


def test_only_the_current_preparation_can_finish_it(tmp_path):
    s, _, c = one_class(tmp_path)
    s.begin_preparation(c.id, "new", "d", "install")
    kw = dict(folder="f", deps_volume="v", test_count=3, content_json="{}")
    assert s.finish_preparation(c.id, "old", **kw) is None
    assert s.fail_preparation(c.id, "old", "x") is None
    assert s.ask_package(c.id, "old", PendingPackage("zod", "w", None)) is None
    s.set_prep_step(c.id, "old", "tests")
    got = s.get_class(c.id)
    assert (got.status, got.prep_step) == ("preparing", "install")
    s.set_prep_step(c.id, "new", "tests")
    assert s.get_class(c.id).prep_step == "tests"


def test_finish_fail_and_ask_package(tmp_path):
    s, course, _ = one_class(tmp_path, 3)
    a, b, d = [x.id for x in course.classes]
    for i in (a, b, d):
        s.begin_preparation(i, "p", "dir", "step")
    done = s.finish_preparation(a, "p", folder="F", deps_volume="V", test_count=4, content_json='{"x":1}')
    assert (done.status, done.folder, done.deps_volume, done.test_count, done.content_json) == (
        "ready", "F", "V", 4, '{"x":1}') and done.prepared_at
    failed = s.fail_preparation(b, "p", "porque sí", folder="F2")
    assert (failed.status, failed.prep_error, failed.folder) == ("failed_prep", "porque sí", "F2")
    asked = s.ask_package(d, "p", PendingPackage("zod", "valida", "https://zod.dev"), folder="F3")
    assert asked.status == "needs_approval" and asked.folder == "F3"
    assert asked.pending_package == PendingPackage("zod", "valida", "https://zod.dev")
    assert asked.pending_package.url == "https://www.npmjs.com/package/zod"


def test_deny_and_approve_packages(tmp_path):
    s, _, c = one_class(tmp_path)
    s.approve_package("nestjs", "zod", "zod.dev")
    s.approve_package("nestjs", "zod", "otro.dev")
    s.approve_package("nestjs", "bullmq", None)
    s.approve_package("java", "x", None)
    assert s.approved_packages("nestjs") == (ApprovedPackage("bullmq", None), ApprovedPackage("zod", "zod.dev"))
    s.deny_package(c.id, "left-pad")
    assert s.deny_package(c.id, "left-pad").denied_packages == ("left-pad",)
    assert s.deny_package(c.id, "evil").denied_packages == ("left-pad", "evil")
    assert s.deny_package(999, "x") is None


def test_commands_are_kept_per_preparation(tmp_path):
    s, _, c = one_class(tmp_path)

    def entry(n, role="app"):
        return CommandEntry(role, "npm", f"cmd {n}", 0, 1.5, False, False, f"out {n}", "2026-01-01")

    s.add_class_commands(c.id, "p1", [entry(i) for i in range(5)])
    s.add_class_commands(c.id, "p2", [CommandEntry("preparer", "run", "x", None, 0.0, True, True, "", "t")])
    got = s.class_commands(c.id, "p1")
    assert [e.detail for e in got] == [f"cmd {i}" for i in range(5)] and got[0] == entry(0)
    assert [e.detail for e in s.class_commands(c.id, "p1", limit=2)] == ["cmd 3", "cmd 4"]
    last = s.class_commands(c.id, "p2")[0]
    assert (last.exit_code, last.timed_out, last.refused) == (None, True, True)


def test_interrupted_preparations_fail_at_startup(tmp_path):
    s, course, _ = one_class(tmp_path, 2)
    a, b = [x.id for x in course.classes]
    s.begin_preparation(a, "p", "d", "s")
    assert s.fail_interrupted_preparations("Se cerró la app.") == 1
    got = s.get_class(a)
    assert (got.status, got.prep_error) == ("failed_prep", "Se cerró la app.")
    assert s.get_class(b).status == "pending" and s.fail_interrupted_preparations("x") == 0


def test_the_dependency_volumes_of_the_classes_are_listed(tmp_path):
    s, course, _ = one_class(tmp_path, 3)
    a, b, d = [x.id for x in course.classes]
    assert s.referenced_deps_volumes() == set()
    for class_id in (a, b, d):
        s.begin_preparation(class_id, f"p{class_id}", "d", "s")
    s.finish_preparation(a, f"p{a}", folder="f", deps_volume="coach-class-1-aaaa-deps", test_count=1, content_json="{}")
    s.finish_preparation(b, f"p{b}", folder="f", deps_volume="coach-class-2-bbbb-deps", test_count=1, content_json="{}")
    s.fail_preparation(d, f"p{d}", "x")
    set_status(tmp_path, b, "passed")
    assert s.referenced_deps_volumes() == {"coach-class-1-aaaa-deps", "coach-class-2-bbbb-deps"}


def test_failed_and_waiting_classes_can_be_removed_but_not_ready_ones(tmp_path):
    s, course, _ = one_class(tmp_path, 3)
    cid = course.id
    a, b, d = [x.id for x in course.classes]
    s.add_class_commands(a, "p", [CommandEntry("app", "npm", "t", 0, 1.0, False, False, "", "t")])
    set_status(tmp_path, a, "failed_prep")
    set_status(tmp_path, b, "needs_approval")
    set_status(tmp_path, d, "ready")
    assert s.remove_class(cid, d) is False
    assert s.remove_class(cid, a) is True and s.class_commands(a, "p") == []
    assert s.remove_course(cid) is False
    assert s.remove_class(cid, b) is True
    set_status(tmp_path, d, "failed_prep")
    s.add_class_commands(d, "q", [CommandEntry("app", "npm", "t", 0, 1.0, False, False, "", "t")])
    assert s.remove_course(cid) is True
    conn = sqlite3.connect(tmp_path / "app.db")
    assert conn.execute("SELECT COUNT(*) FROM class_commands").fetchone()[0] == 0


def test_a_class_remembers_its_section(tmp_path):
    s, _course, cls = one_class(tmp_path)
    assert s.get_class(cls.id).section == 0
    s.set_class_section(cls.id, 3)
    assert s.get_class(cls.id).section == 3
    s.set_class_section(9999, 1)  # does not exist: does not fail


def ready_class(tmp_path, count=1):
    s, course, _ = one_class(tmp_path, count)
    for c in course.classes:
        s.begin_preparation(c.id, f"p{c.id}", "dir", "step")
        s.finish_preparation(c.id, f"p{c.id}", folder="F", deps_volume="V", test_count=2, content_json="{}")
    return s, s.get_course(course.id)


def test_old_database_gets_evaluation_columns_and_table(tmp_path):
    test_an_old_database_gets_the_new_columns_and_keeps_its_classes(tmp_path)
    s = store(tmp_path)
    c = s.get_course(1).classes[0]
    assert (c.score, c.eval_id, c.eval_status, c.eval_step, c.eval_error) == (None, "", "", "", "")
    assert s.class_evaluations(c.id) == []


def test_begin_evaluation_and_step_only_on_openable_idle_classes(tmp_path):
    s, course = ready_class(tmp_path, 2)
    a, b = [c.id for c in course.classes]
    set_status(tmp_path, b, "pending")
    assert s.begin_evaluation(b, "e-pend", "tests") is None
    assert s.begin_evaluation(999, "e-none", "tests") is None

    started = s.begin_evaluation(a, "e1", "Pasando tests")
    assert (started.eval_status, started.eval_id, started.eval_step, started.eval_error) == (
        "running", "e1", "Pasando tests", "")
    assert s.begin_evaluation(a, "e2", "other") is None

    s.set_eval_step(a, "stale", "wrong")
    assert s.get_class(a).eval_step == "Pasando tests"
    s.set_eval_step(a, "e1", "El instructor revisa")
    assert s.get_class(a).eval_step == "El instructor revisa"

    assert s.fail_evaluation(a, "stale", "ignored") is None
    failed = s.fail_evaluation(a, "e1", "Docker falló.")
    assert (failed.eval_status, failed.eval_step, failed.eval_error) == ("failed", "", "Docker falló.")
    assert s.begin_evaluation(a, "e2", "Pasando tests").eval_error == ""


def test_finish_evaluation_updates_status_preserves_passed_and_keeps_history(tmp_path):
    s, course = ready_class(tmp_path, 1)
    cid = course.classes[0].id

    assert s.begin_evaluation(cid, "e1", "tests") is not None
    assert s.finish_evaluation(cid, "stale", score=4, passed=True, checks_passed=2, checks_total=2, review_json="{}") is None

    cls1, ev1 = s.finish_evaluation(
        cid, "e1", score=3, passed=False, checks_passed=1, checks_total=2, review_json='{"score":3}')
    assert (cls1.status, cls1.score, cls1.eval_status, cls1.eval_step) == ("ready", 3, "", "")
    assert (ev1.score, ev1.passed, ev1.checks_passed, ev1.checks_total) == (3, False, 1, 2)

    assert s.begin_evaluation(cid, "e2", "tests") is not None
    cls2, ev2 = s.finish_evaluation(
        cid, "e2", score=5, passed=True, checks_passed=2, checks_total=2, review_json='{"score":5}')
    assert (cls2.status, cls2.score) == ("passed", 5) and ev2.passed is True

    # Re-evaluating a passed class with a lower score records history but never loses passed or best score.
    assert s.begin_evaluation(cid, "e3", "tests") is not None
    cls3, ev3 = s.finish_evaluation(
        cid, "e3", score=2, passed=False, checks_passed=0, checks_total=2, review_json='{"score":2}')
    assert (cls3.status, cls3.score) == ("passed", 5)
    assert [e.id for e in s.class_evaluations(cid)] == [ev3.id, ev2.id, ev1.id]
    assert s.get_evaluation(cid, ev2.id) == ev2
    assert s.get_evaluation(999, ev2.id) is None


def test_fail_interrupted_evaluations_and_all_class_commands(tmp_path):
    s, course = ready_class(tmp_path, 2)
    a, b = [c.id for c in course.classes]
    s.add_class_commands(a, "old-prep", [CommandEntry("preparer", "run", "old", 0, 1.0, False, False, "", "t0")])
    s.add_class_commands(a, f"p{a}", [CommandEntry("preparer", "run", "prep", 0, 1.0, False, False, "", "t1")])
    s.begin_evaluation(a, "e1", "tests")
    s.add_class_commands(a, "e1", [CommandEntry("app", "tests", "official", 0, 2.0, False, False, "", "t2")])
    s.finish_evaluation(a, "e1", score=4, passed=True, checks_passed=2, checks_total=2, review_json="{}")
    s.begin_evaluation(a, "e2", "review")
    s.add_class_commands(a, "e2", [CommandEntry("reviewer", "run", "npx tsc", 0, 1.2, False, False, "", "t3")])

    cmds = s.all_class_commands(a, f"p{a}", "e2")
    assert [c.detail for c in cmds] == ["prep", "official", "npx tsc"]
    assert s.fail_interrupted_evaluations("Cerrada.") == 1
    assert (s.get_class(a).eval_status, s.get_class(a).eval_error) == ("failed", "Cerrada.")
    assert s.get_class(b).eval_status == "" and s.fail_interrupted_evaluations("x") == 0

    # cascade cleanup on pending/failed remove_course
    set_status(tmp_path, a, "failed_prep")
    set_status(tmp_path, b, "failed_prep")
    assert s.remove_course(course.id) is True
    conn = sqlite3.connect(tmp_path / "app.db")
    assert conn.execute("SELECT COUNT(*) FROM class_evaluations").fetchone()[0] == 0
    conn.close()

