"""Tests for backend internationalization (app/i18n.py) and LocaleMiddleware."""
from __future__ import annotations

import ast
import asyncio
import json
import os
import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.access import KEY_COOKIE, KEY_FILE, KEY_HOST, KeyMiddleware
from app.classes.workspace import render_launcher
from app.coach import catalog as catalog_mod, lessons as lessons_mod, modes as modes_mod
from app.coach.catalog import load_catalog
from app.coach.lessons import find_lesson, load_curriculum
from app.coach.modes import load_interview_catalog
from app.coach.stories import PrivateNameError, StoryParseError, parse_story_draft, validate_draft
from app.i18n import (
    DEFAULT_LOCALE,
    LOCALES_DIR,
    WEB_LOCALES_DIR,
    LocaleMiddleware,
    WarningSpec,
    current_locale,
    language_name,
    localized_text,
    native_coach_notes,
    parse_accept_language,
    render_warning,
    resolve_locale,
    t,
    use_locale,
    warning,
)
from app.main import create_app
from app.projects.reader import GhCli, SourceError, SourceLimits, normalize_repo, read_folder
from app.store.db import Profile
from tests.helpers import TEST_HOSTS, VALID_STORY_DRAFT, make_services


def test_parse_accept_language_weights_subtags_and_ties() -> None:
    assert parse_accept_language("fr-CA;q=0.5, es-419, es;q=0.9, en;q=0.8") == ("es", "en", "fr")
    assert parse_accept_language("fr;q=0.5, es-MX;q=0.9, en;q=0.9") == ("es", "en", "fr")
    assert parse_accept_language("de-AT;q=0.7, ja;q=0.7, pt-BR;q=0.7") == ("de", "ja", "pt")
    assert parse_accept_language("es\t;\tq=0.7, en\t;\tq=0.8") == ("en", "es")
    assert parse_accept_language("es;\tq=0.9, en;q=0.1") == ("es", "en")


def test_parse_accept_language_adversarial_and_locale_path_traversal(tmp_path: Path) -> None:
    assert parse_accept_language("../../etc/passwd") == ()
    assert parse_accept_language("es-419;q=0") == ()
    assert parse_accept_language("en;q=NaN") == ()
    assert parse_accept_language("en;q=1.5") == ()
    assert parse_accept_language("en;q=-0.2") == ()
    assert parse_accept_language("en;q=inf") == ()
    assert parse_accept_language("en;q=0.5;q=0.9") == ()
    assert parse_accept_language("es;q\x00=1") == ()
    assert parse_accept_language("es;q\r=1") == ()
    assert parse_accept_language("es;q\x00=1, en;q=0.8") == ("en",)
    assert parse_accept_language("*, a;q=1, es_MX;q=0.8, 123;q=0.9") == ()
    assert parse_accept_language("") == ()
    assert parse_accept_language(None) == ()
    assert parse_accept_language("fr;q=0.5, es-MX;q=0.9, en;q=0.9, ../../etc/passwd;q=1") == ("es", "en", "fr")
    assert parse_accept_language("es-419;q=0, en;q=NaN, pt-BR;q=0.4") == ("pt",)

    # Place a decoy JSON outside locales_dir to prove traversal never reads it.
    secret = tmp_path / "secret.json"
    secret.write_text(json.dumps({"k": "LEAKED", "coach.language_name": "LEAKED"}), encoding="utf-8")
    locales_dir = tmp_path / "locales"
    locales_dir.mkdir()
    (locales_dir / "en.json").write_text(
        json.dumps({"k": "English text", "coach.language_name": "English"}), encoding="utf-8"
    )
    (locales_dir / "es.json").write_text(
        json.dumps({"k": "Texto en español", "coach.language_name": "Spanish"}), encoding="utf-8"
    )

    assert t("k", locale="../../etc/passwd", locales_dir=locales_dir) == "English text"
    assert t("k", locale="../secret", locales_dir=locales_dir) == "English text"
    assert t("k", locale="en\n", locales_dir=locales_dir) == "English text"
    assert language_name("../es", locales_dir=locales_dir) == "English"
    assert language_name("../../secret", locales_dir=locales_dir) == "English"
    assert native_coach_notes("../es", locales_dir=locales_dir) == ""


def test_resolve_locale_precedence() -> None:
    available = ("en", "es")
    assert resolve_locale("es", "en-US", available) == "es"
    assert resolve_locale("en", "es-MX", available) == "en"
    assert resolve_locale(None, "es-419, en;q=0.8", available) == "es"
    assert resolve_locale("fr", "es-MX, en;q=0.8", available) == "es"
    assert resolve_locale("fr", "de-DE", available) == DEFAULT_LOCALE
    assert resolve_locale("../es", "fr-FR", available) == DEFAULT_LOCALE
    assert resolve_locale(None, None, available) == DEFAULT_LOCALE


def test_t_preserves_braces_in_param_values_and_unknown_placeholders(tmp_path: Path) -> None:
    (tmp_path / "en.json").write_text(
        json.dumps({"err": "Failed: {detail} ({missing}) [{extra}]"}), encoding="utf-8"
    )
    assert (
        t("err", locale="en", locales_dir=tmp_path, detail="{bad}", extra="x")
        == "Failed: {bad} ({missing}) [x]"
    )
    assert (
        t("err", locale="en", locales_dir=tmp_path, detail="{missing}", extra="{detail}")
        == "Failed: {missing} ({missing}) [{detail}]"
    )


def test_t_hot_reloads_when_file_mtime_changes(tmp_path: Path) -> None:
    path = tmp_path / "en.json"
    path.write_text(json.dumps({"greeting": "v1"}), encoding="utf-8")
    assert t("greeting", locale="en", locales_dir=tmp_path) == "v1"

    before = path.stat()
    path.write_text(json.dumps({"greeting": "v2"}), encoding="utf-8")
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))
    assert t("greeting", locale="en", locales_dir=tmp_path) == "v2"


def test_t_falls_back_from_missing_locale_to_en_then_key(tmp_path: Path) -> None:
    (tmp_path / "en.json").write_text(
        json.dumps({"only_en": "English only", "shared": "Hello"}), encoding="utf-8"
    )
    (tmp_path / "es.json").write_text(json.dumps({"shared": "Hola"}), encoding="utf-8")

    assert t("shared", locale="es", locales_dir=tmp_path) == "Hola"
    assert t("only_en", locale="es", locales_dir=tmp_path) == "English only"
    assert t("shared", locale="fr", locales_dir=tmp_path) == "Hello"
    assert t("does.not.exist", locale="es", locales_dir=tmp_path) == "does.not.exist"


def test_third_locale_degrades_gracefully_without_backend_locale_file(tmp_path: Path) -> None:
    locales_dir = tmp_path / "app_locales"
    locales_dir.mkdir()
    (locales_dir / "en.json").write_text(
        json.dumps({"msg": "English fallback", "coach.language_name": "English", "coach.native_notes": ""}),
        encoding="utf-8",
    )
    (locales_dir / "es.json").write_text(
        json.dumps(
            {
                "msg": "Español",
                "coach.language_name": "Spanish",
                "coach.native_notes": "Native Spanish speaker.",
            }
        ),
        encoding="utf-8",
    )
    web_locales_dir = tmp_path / "web_locales"
    web_locales_dir.mkdir()
    (web_locales_dir / "index.json").write_text(
        json.dumps([{"code": "en", "name": "English"}, {"code": "fr", "name": "Français"}]),
        encoding="utf-8",
    )

    assert t("msg", locale="fr", locales_dir=locales_dir) == "English fallback"
    assert language_name("fr", locales_dir=locales_dir, web_locales_dir=web_locales_dir) == "Français"
    assert native_coach_notes("fr", locales_dir=locales_dir) == ""
    assert language_name("de", locales_dir=locales_dir, web_locales_dir=web_locales_dir) == "de"

    # Also verify shipped app/locales/{en,es}.json metadata.
    assert language_name("en") == "English"
    assert language_name("es") == "Spanish"
    assert native_coach_notes("en") == ""
    assert "Spanish" in native_coach_notes("es")


def test_localized_text_accepts_plain_string_or_locale_map_and_validates() -> None:
    assert localized_text("  Plain  ", locale="es", field="name", where="test") == "Plain"
    mapping = {"en": "Hi", "es": "Hola"}
    assert localized_text(mapping, locale="es", field="label", where="test") == "Hola"
    assert localized_text(mapping, locale="en", field="label", where="test") == "Hi"
    assert localized_text(mapping, locale="fr", field="label", where="test") == "Hi"

    with use_locale("es"):
        assert localized_text(mapping, field="label", where="test") == "Hola"

    for bad in ("", "   ", None, 42, ["Hi"], {}, {"es": "Hola"}, {"en": "  "}, {"en": "Hi", "es": 5}, {"en": "Hi", "../es": "Bad"}):
        with pytest.raises(ValueError, match="test"):
            localized_text(bad, locale="en", field="label", where="test")


def test_use_locale_propagates_to_asyncio_task_and_to_thread() -> None:
    async def run() -> tuple[str, str, str]:
        with use_locale("es"):
            task_locale = await asyncio.create_task(_async_read_locale())
            thread_locale = await asyncio.to_thread(current_locale)
        return task_locale, thread_locale, current_locale()

    async def _async_read_locale() -> str:
        await asyncio.sleep(0)
        return current_locale()

    task_loc, thread_loc, after_loc = asyncio.run(run())
    assert task_loc == "es"
    assert thread_loc == "es"
    assert after_loc == DEFAULT_LOCALE


def test_warning_spec_renders_in_active_locale() -> None:
    spec = warning("coach.language_name")
    assert isinstance(spec, WarningSpec)
    assert render_warning(spec, locale="en") == "English"
    assert render_warning(spec, locale="es") == "Spanish"
    with use_locale("es"):
        assert render_warning(spec) == "Spanish"
    assert render_warning("plain warning text", locale="es") == "plain warning text"


def test_locale_middleware_runs_inside_key_middleware(tmp_path: Path) -> None:
    app = create_app(lambda: make_services(tmp_path), allowed_hosts=TEST_HOSTS)

    @app.get("/api/test-locale")
    async def probe_locale() -> dict[str, str]:
        return {"locale": current_locale()}

    with TestClient(app, base_url=f"http://{KEY_HOST}:8000") as client:
        services = app.state.services
        spy = MagicMock(wraps=services.store.get_profile)
        services.store.get_profile = spy

        # Unauthenticated request is rejected by KeyMiddleware before LocaleMiddleware touches SQLite.
        unauth = client.get("/api/test-locale", headers={"Accept-Language": "es-MX"})
        assert unauth.status_code == 401
        assert spy.call_count == 0

        # Unauthenticated root page also avoids hitting SQLite.
        root_unauth = client.get("/", headers={"Accept-Language": "es-MX"})
        assert root_unauth.status_code == 401
        assert spy.call_count == 0

        # Authenticate via cookie.
        key = (tmp_path / KEY_FILE).read_text(encoding="utf-8").strip()
        client.cookies.set(KEY_COOKIE, key)

        # With saved language=None, falls back to Accept-Language.
        r_accept = client.get("/api/test-locale", headers={"Accept-Language": "es-419, en;q=0.8"})
        assert r_accept.status_code == 200
        assert r_accept.json() == {"locale": "es"}
        assert spy.call_count == 1

        # With saved language="en", profile overrides Accept-Language.
        services.store.save_profile(Profile("", "", "", "", language="en"))
        r_saved_en = client.get("/api/test-locale", headers={"Accept-Language": "es-ES"})
        assert r_saved_en.status_code == 200
        assert r_saved_en.json() == {"locale": "en"}

        # With saved language="es", profile overrides Accept-Language.
        services.store.save_profile(Profile("", "", "", "", language="es"))
        r_saved_es = client.get("/api/test-locale", headers={"Accept-Language": "en-US"})
        assert r_saved_es.status_code == 200
        assert r_saved_es.json() == {"locale": "es"}

        # ContextVar is reset after the request finishes.
        assert current_locale() == DEFAULT_LOCALE


def test_locale_middleware_handles_minimal_app_without_services() -> None:
    mini = FastAPI()
    mini.add_middleware(LocaleMiddleware)
    mini.add_middleware(KeyMiddleware)

    @mini.get("/ping")
    async def ping() -> dict[str, str]:
        return {"locale": current_locale()}

    with TestClient(mini) as client:
        r = client.get("/ping", headers={"Accept-Language": "es-MX, en;q=0.8"})
        assert r.status_code == 200
        assert r.json() == {"locale": "es"}


def test_yaml_catalogs_return_en_by_default_and_es_when_requested() -> None:
    # Catalog
    cat_default = load_catalog()
    cat_en = load_catalog(locale="en")
    cat_es = load_catalog(locale="es")
    cat_fr = load_catalog(locale="fr")
    assert cat_default == cat_en == cat_fr
    assert cat_es.categories["v_b"].name == "/v/ frente a /b/"
    assert cat_en.categories["v_b"].name != cat_es.categories["v_b"].name
    assert cat_en.categories["v_b"].explanation != cat_es.categories["v_b"].explanation
    with use_locale("es"):
        assert load_catalog() == cat_es

    # Curriculum
    cur_default = load_curriculum()
    cur_en = load_curriculum(locale="en")
    cur_es = load_curriculum(locale="es")
    cur_fr = load_curriculum(locale="fr")
    assert cur_default == cur_en == cur_fr
    assert cur_es[0].title == "Responder con STAR"
    assert cur_en[0].title != cur_es[0].title
    assert cur_en[0].objective != cur_es[0].objective
    assert find_lesson("star", locale="es").title == "Responder con STAR"
    assert find_lesson("star", locale="fr") == find_lesson("star", locale="en")

    # Interview catalog
    int_default = load_interview_catalog()
    int_en = load_interview_catalog(locale="en")
    int_es = load_interview_catalog(locale="es")
    int_fr = load_interview_catalog(locale="fr")
    assert int_default == int_en == int_fr
    assert {k: p.name for k, p in int_en.personas.items()} == {k: p.name for k, p in int_es.personas.items()}
    assert int_es.types["mixed"].label == "Completa (mixta)"
    assert int_en.types["mixed"].label != int_es.types["mixed"].label
    assert int_en.types["behavioral"].description == int_es.types["behavioral"].description


def test_catalog_en_explanations_avoid_spanish_assumptions() -> None:
    en_cat = load_catalog(locale="en")
    assert len(en_cat.categories) == 14
    for cat in en_cat.categories.values():
        combined = f"{cat.name} {cat.explanation}".lower()
        assert "spanish" not in combined, cat.id
        assert "español" not in combined, cat.id

    es_cat = load_catalog(locale="es")
    assert es_cat.categories["v_b"].name == "/v/ frente a /b/"
    assert es_cat.categories["epenthesis"].name == "e antes de s + consonante"


def test_yaml_loaders_accept_hand_edited_plain_strings(tmp_path: Path) -> None:
    catalog_path = tmp_path / "catalog.yaml"
    catalog_path.write_text(
        'categories:\n  - id: custom\n    name: "Custom sound"\n    explanation: "Plain explanation."\n    example: "word"\n',
        encoding="utf-8",
    )
    curriculum_path = tmp_path / "curriculum.yaml"
    curriculum_path.write_text(
        'lessons:\n  - {id: custom, title: "Plain title", objective: "Plain objective", technique: "Tech", practice: "Prac"}\n',
        encoding="utf-8",
    )
    interview_path = tmp_path / "interview.yaml"
    interview_path.write_text(
        'personas:\n  p: {name: "Interviewer", label: "Plain persona", description: "desc"}\n'
        'types:\n  t: {label: "Plain type", description: "desc"}\n',
        encoding="utf-8",
    )

    for loc in ("en", "es", "fr"):
        cat = load_catalog(catalog_path, locale=loc)
        assert (cat.categories["custom"].name, cat.categories["custom"].explanation) == ("Custom sound", "Plain explanation.")
        cur = load_curriculum(curriculum_path, locale=loc)
        assert (cur[0].title, cur[0].objective) == ("Plain title", "Plain objective")
        assert find_lesson("custom", curriculum_path, locale=loc).title == "Plain title"
        ic = load_interview_catalog(interview_path, locale=loc)
        assert (ic.personas["p"].label, ic.types["t"].label) == ("Plain persona", "Plain type")


def test_parse_accept_language_rejects_bare_q_and_unicode_digit_qvalue() -> None:
    # Bare `;q` without `=` is malformed and must be rejected rather than defaulting to q=1.0.
    assert parse_accept_language("es;q, en;q=0.5") == ("en",)
    assert parse_accept_language("es;q") == ()
    # Unicode digits (Arabic-Indic 5 = \u0665) must be rejected in qvalue parsing.
    assert parse_accept_language("es;q=0.\u0665, en;q=0.4") == ("en",)
    assert parse_accept_language("es;q=0.\u0665") == ()
    # Standard ASCII qvalues with up to 3 decimals remain valid; 4 decimals rejected.
    assert parse_accept_language("es;q=0.750, en;q=0.5") == ("es", "en")
    assert parse_accept_language("es;q=0.7501, en;q=0.5") == ("en",)


def test_locale_middleware_skips_db_on_static_even_without_key_gate(tmp_path: Path) -> None:
    services = make_services(tmp_path)
    spy = MagicMock(wraps=services.store.get_profile)
    services.store.get_profile = spy
    app = create_app(lambda: services, allowed_hosts=TEST_HOSTS, require_key=False)
    with TestClient(app) as client:
        # Startup recovery calls get_profile() for interrupted preparations/evaluations; reset before probing static.
        spy.reset_mock()
        assert client.get("/static/app.js").status_code == 200
        assert spy.call_count == 0
        assert client.get("/api/profile").status_code == 200
        # Called once in LocaleMiddleware and once in the GET /api/profile route handler.
        assert spy.call_count == 2


def test_health_warnings_follow_request_locale(tmp_path: Path) -> None:
    services = make_services(tmp_path)
    services.warnings = [WarningSpec("voice.whisper_cpu")]
    app = create_app(lambda: services, allowed_hosts=TEST_HOSTS, require_key=False)
    with TestClient(app) as client:
        services.store.save_profile(Profile("", "", "", "", language="en"))
        en_body = client.get("/api/health").json()
        assert any("Whisper is running on CPU" in w for w in en_body["warnings"])

        services.store.save_profile(Profile("", "", "", "", language="es"))
        es_body = client.get("/api/health").json()
        assert any("Whisper corre en CPU" in w for w in es_body["warnings"])


def test_projects_and_stories_endpoints_follow_request_locale(tmp_path: Path) -> None:
    services = make_services(tmp_path)
    services.store.create_project("P1", "Python", "claude_code", "All", True, ())
    services.store.create_project("P2", "Go", "by_hand", "All", True, ())
    services.store.create_project("P3", "JS", "vibe_coding", "All", True, ())
    story = services.store.create_story("hard_bug", None, "Something broke")
    app = create_app(lambda: services, allowed_hosts=TEST_HOSTS, require_key=False)

    with TestClient(app) as client:
        # Default / en
        services.store.save_profile(Profile("", "", "", "", language="en"))
        projects_en = client.get("/api/projects").json()
        assert [p["built_with_label"] for p in projects_en] == [
            "with Claude Code",
            "by hand",
            "vibe coding",
        ]
        stories_en = client.get("/api/stories").json()
        assert stories_en["stories"][0]["id"] == story.id
        assert stories_en["stories"][0]["category_label"] == "Difficult bug"
        assert [c["label"] for c in stories_en["categories"][:3]] == [
            "Difficult bug",
            "Conflict",
            "Failure or mistake",
        ]
        # Foreign origin returns English error in en
        origin_en = client.post(
            "/api/stories",
            json={"category": "hard_bug", "project_id": None, "telling": "x"},
            headers={"origin": "http://evil.example"},
        )
        assert origin_en.status_code == 403 and origin_en.json()["detail"] == "Origin not allowed."

        # es
        services.store.save_profile(Profile("", "", "", "", language="es"))
        projects_es = client.get("/api/projects").json()
        assert [p["built_with_label"] for p in projects_es] == [
            "con Claude Code",
            "a mano",
            "vibe coding",
        ]
        stories_es = client.get("/api/stories").json()
        assert stories_es["stories"][0]["category_label"] == "Bug difícil"
        assert [c["label"] for c in stories_es["categories"][:3]] == [
            "Bug difícil",
            "Conflicto",
            "Fracaso o error",
        ]
        # Foreign origin returns Spanish error in es
        origin_es = client.post(
            "/api/stories",
            json={"category": "hard_bug", "project_id": None, "telling": "x"},
            headers={"origin": "http://evil.example"},
        )
        assert origin_es.status_code == 403 and origin_es.json()["detail"] == "Origen no permitido."


def test_stories_private_name_and_draft_errors_are_bilingual() -> None:
    draft = json.loads(VALID_STORY_DRAFT)
    leaky = json.dumps({**draft, "english": "I built it for Acme."})

    with use_locale("en"):
        with pytest.raises(PrivateNameError) as en_priv:
            parse_story_draft(leaky, private_names=["Acme"])
        assert "private name" in str(en_priv.value).lower() and "Acme" in str(en_priv.value)
        with pytest.raises(StoryParseError) as en_missing:
            validate_draft({**draft, "english": ""})
        assert "English version" in str(en_missing.value)

    with use_locale("es"):
        with pytest.raises(PrivateNameError) as es_priv:
            parse_story_draft(leaky, private_names=["Acme"])
        assert "nombre que no se dice" in str(es_priv.value) and "Acme" in str(es_priv.value)
        with pytest.raises(StoryParseError) as es_missing:
            validate_draft({**draft, "english": ""})
        assert "versión en inglés" in str(es_missing.value)


def test_reader_errors_are_bilingual(tmp_path: Path) -> None:
    def missing_gh(*_args, **_kwargs):
        raise FileNotFoundError()

    missing_dir = tmp_path / "does-not-exist"

    with use_locale("en"):
        with pytest.raises(ValueError) as en_repo:
            normalize_repo("invalid repo")
        assert "owner/repo" in str(en_repo.value)
        assert "GitHub" in str(en_repo.value) and "Escribe" not in str(en_repo.value)

        with pytest.raises(SourceError) as en_folder:
            read_folder(missing_dir, SourceLimits())
        assert "does not exist" in str(en_folder.value)

        with pytest.raises(SourceError) as en_gh:
            GhCli(run=missing_gh).get("repos/o/r")
        assert "GitHub CLI" in str(en_gh.value) and "No encuentro" not in str(en_gh.value)

    with use_locale("es"):
        with pytest.raises(ValueError) as es_repo:
            normalize_repo("invalid repo")
        assert "Escribe el repositorio" in str(es_repo.value)

        with pytest.raises(SourceError) as es_folder:
            read_folder(missing_dir, SourceLimits())
        assert "no existe" in str(es_folder.value)

        with pytest.raises(SourceError) as es_gh:
            GhCli(run=missing_gh).get("repos/o/r")
        assert "No encuentro el programa gh" in str(es_gh.value)


def test_docker_status_cache_follows_request_locale(tmp_path: Path) -> None:
    from app.classes.docker import DockerCli, ExecResult

    docker = DockerCli(exe=r"C:\Docker\docker.exe")
    calls = 0

    def fake_docker(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        return ExecResult(1, "Cannot connect to the Docker daemon", False)

    docker._docker = fake_docker  # type: ignore[method-assign]
    services = make_services(tmp_path)
    services.docker = docker
    app = create_app(lambda: services, allowed_hosts=TEST_HOSTS, require_key=False)

    with TestClient(app) as client:
        # Wait for the startup Docker sweep to finish and reset counter before testing request caching.
        if services.background:
            import time
            deadline = time.monotonic() + 5.0
            while services.background and time.monotonic() < deadline:
                time.sleep(0.02)
        calls = 0
        services.docker_status = None
        services.store.save_profile(Profile("", "", "", "", language="es"))
        es_body = client.get("/api/health").json()
        assert calls == 1
        assert es_body["docker"] is not None
        assert "Docker no está en marcha" in es_body["docker"]
        assert any("Docker no está en marcha" in w for w in es_body["warnings"])

        services.store.save_profile(Profile("", "", "", "", language="en"))
        en_body = client.get("/api/health").json()
        assert calls == 1  # cached within TTL, re-rendered in request locale
        assert en_body["docker"] is not None
        assert "Docker is not running" in en_body["docker"]
        assert "Docker no está en marcha" not in en_body["docker"]
        assert any("Docker is not running" in w for w in en_body["warnings"])


async def test_startup_recovery_uses_saved_profile_locale(tmp_path: Path) -> None:
    from app.classes.evaluation import recover_evaluations
    from app.classes.preparation import recover_preparations
    from app.store.courses import NewClass
    from tests.helpers import make_content

    services = make_services(tmp_path)
    course = services.store.create_course("nestjs", "Modules", False)
    course = services.store.replace_route(
        course.id,
        [
            NewClass("Prep class", "Why", "new", (), ()),
            NewClass("Eval class", "Why", "new", (), ()),
        ],
    )
    prep_cls, eval_cls = course.classes
    services.store.begin_preparation(prep_cls.id, "p1", str(tmp_path / "p1"), "setup")
    services.store.begin_preparation(eval_cls.id, "p2", str(tmp_path / "p2"), "setup")
    services.store.finish_preparation(
        eval_cls.id, "p2", folder=str(tmp_path), deps_volume="v", test_count=1,
        content_json=make_content().to_json(),
    )
    services.store.begin_evaluation(eval_cls.id, "e1", "prepare")

    # Spanish profile -> Spanish interruption messages written on startup recovery.
    services.store.save_profile(Profile("", "", "", "", language="es"))
    await recover_preparations(services)
    await recover_evaluations(services)
    await asyncio.gather(*services.background)
    assert "La app se cerró mientras se preparaba" in services.store.get_class(prep_cls.id).prep_error
    assert "La app se cerró mientras se evaluaba" in services.store.get_class(eval_cls.id).eval_error

    # Reset and verify language=None falls back cleanly to English.
    services.store.begin_preparation(prep_cls.id, "p3", str(tmp_path / "p3"), "setup")
    services.store.begin_evaluation(eval_cls.id, "e2", "prepare")
    services.store.save_profile(Profile("", "", "", "", language=None))
    await recover_preparations(services)
    await recover_evaluations(services)
    await asyncio.gather(*services.background)
    assert "The app closed while the class was being prepared" in services.store.get_class(prep_cls.id).prep_error
    assert "The app closed while the class was being evaluated" in services.store.get_class(eval_cls.id).eval_error


_PLACEHOLDER_RE = re.compile(r"\{(\w+)\}")
_SPANISH_DIACRITIC_RE = re.compile(r"[áéíóúñ¿¡ÁÉÍÓÚÑ]")
_META_LOCALE_KEYS = frozenset({"coach.language_name", "coach.native_notes"})


def _load_json_no_duplicates(path: Path) -> dict[str, object]:
    duplicates: list[str] = []

    def _hook(pairs: list[tuple[str, object]]) -> dict[str, object]:
        obj: dict[str, object] = {}
        for key, value in pairs:
            if key in obj:
                duplicates.append(key)
            obj[key] = value
        return obj

    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_hook)
    assert not duplicates, f"Duplicate JSON keys in {path}: {duplicates}"
    assert isinstance(data, dict), f"Root of {path} must be a JSON object"
    return data


def _placeholders(template: str) -> set[str]:
    return set(_PLACEHOLDER_RE.findall(template))


def test_app_locales_have_exact_key_and_placeholder_parity() -> None:
    en = _load_json_no_duplicates(LOCALES_DIR / "en.json")
    es = _load_json_no_duplicates(LOCALES_DIR / "es.json")

    for lang, mapping in (("en", en), ("es", es)):
        for key, value in mapping.items():
            assert isinstance(key, str) and key, f"Invalid key {key!r} in {lang}.json"
            assert isinstance(value, str), f"Non-string value for {key!r} in {lang}.json"
            if (lang, key) != ("en", "coach.native_notes"):
                assert value.strip(), f"Empty value for {key!r} in {lang}.json"

    assert set(en) == set(es), (
        f"only in en: {sorted(set(en) - set(es))}; only in es: {sorted(set(es) - set(en))}"
    )
    for key in en:
        assert _placeholders(str(en[key])) == _placeholders(str(es[key])), f"Placeholder mismatch for {key!r}"

    # Also verify web/locales/{en,es}.json top-level key and placeholder parity.
    web_en = _load_json_no_duplicates(WEB_LOCALES_DIR / "en.json")
    web_es = _load_json_no_duplicates(WEB_LOCALES_DIR / "es.json")
    assert set(web_en) == set(web_es), (
        f"web only in en: {sorted(set(web_en) - set(web_es))}; only in es: {sorted(set(web_es) - set(web_en))}"
    )
    for key in web_en:
        val_en, val_es = web_en[key], web_es[key]
        if isinstance(val_en, str) and isinstance(val_es, str):
            assert _placeholders(val_en) == _placeholders(val_es), f"Web placeholder mismatch for {key!r}"
        elif isinstance(val_en, dict) and isinstance(val_es, dict):
            assert "other" in val_en and "other" in val_es, f"Missing 'other' plural form for {key!r}"
            assert _placeholders(str(val_en["other"])) == _placeholders(str(val_es["other"])), (
                f"Web placeholder mismatch for {key!r}['other']"
            )
        else:
            raise AssertionError(f"Type mismatch for web locale key {key!r}: {type(val_en)} vs {type(val_es)}")


def test_ast_all_literal_i18n_keys_exist_and_no_dead_keys() -> None:
    app_root = Path(__file__).resolve().parent.parent / "app"
    en = _load_json_no_duplicates(LOCALES_DIR / "en.json")
    es = _load_json_no_duplicates(LOCALES_DIR / "es.json")

    allowed_helper_funcs = frozenset({
        ("app/i18n.py", "warning"),
        ("app/i18n.py", "render_warning"),
        ("app/classes/courses.py", "kind_label"),
        ("app/classes/courses.py", "status_label"),
        ("app/classes/preparation.py", "app_run_label"),
        ("app/coach/stories.py", "built_with_label"),
        ("app/coach/stories.py", "story_category_label"),
        ("app/coach/stories.py", "validate_draft"),
    })
    allowed_module_dictcomp_sources = {
        ("app/classes/courses.py", "KIND_LABELS"): "CLASS_KIND_KEYS",
        ("app/classes/courses.py", "STATUS_LABELS"): "CLASS_STATUS_KEYS",
        ("app/classes/preparation.py", "APP_RUNS"): "APP_RUN_KEYS",
    }

    referenced: set[str] = set()
    dynamic_calls: list[tuple[str, int, str]] = []
    unexpected_var_calls: list[tuple[str, int, str]] = []

    for py_file in sorted(app_root.rglob("*.py")):
        rel = py_file.relative_to(app_root.parent).as_posix()
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=rel)
        key_map_names: set[str] = set()

        for node in ast.walk(tree):
            target_names: list[str] = []
            dict_node: ast.AST | None = None
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict):
                target_names = [t_node.id for t_node in node.targets if isinstance(t_node, ast.Name)]
                dict_node = node.value
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and isinstance(node.value, ast.Dict):
                target_names = [node.target.id]
                dict_node = node.value

            if dict_node is not None and any(name.endswith("_KEYS") for name in target_names):
                key_map_names.update(name for name in target_names if name.endswith("_KEYS"))
                for value in dict_node.values:
                    assert isinstance(value, ast.Constant) and isinstance(value.value, str), (
                        f"Non-literal value in *_KEYS dict in {rel}:{node.lineno}"
                    )
                    referenced.add(value.value)

        def _visit(node: ast.AST, func_name: str | None, assign_target: str | None, comp_iter_id: str | None) -> None:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for child in ast.iter_child_nodes(node):
                    _visit(child, node.name, None, None)
                return
            if isinstance(node, ast.Assign) and func_name is None and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                _visit(node.value, None, node.targets[0].id, None)
                return
            if isinstance(node, ast.DictComp) and assign_target is not None:
                iter_id: str | None = None
                if (
                    len(node.generators) == 1
                    and isinstance(node.generators[0].iter, ast.Call)
                    and isinstance(node.generators[0].iter.func, ast.Attribute)
                    and isinstance(node.generators[0].iter.func.value, ast.Name)
                    and node.generators[0].iter.func.attr == "items"
                ):
                    iter_id = node.generators[0].iter.func.value.id
                for child in ast.iter_child_nodes(node):
                    _visit(child, func_name, assign_target, iter_id)
                return

            if isinstance(node, ast.Call):
                func = node.func
                call_name: str | None = None
                if isinstance(func, ast.Name) and func.id in ("t", "warning", "WarningSpec"):
                    call_name = func.id
                elif (
                    isinstance(func, ast.Attribute)
                    and isinstance(func.value, ast.Name)
                    and func.value.id == "i18n"
                    and func.attr in ("t", "warning", "WarningSpec")
                ):
                    call_name = func.attr
                if call_name is not None:
                    key_arg = node.args[0] if node.args else next((kw.value for kw in node.keywords if kw.arg == "key"), None)
                    assert key_arg is not None, f"Missing key argument in {rel}:{node.lineno}"
                    if isinstance(key_arg, ast.Constant) and isinstance(key_arg.value, str):
                        referenced.add(key_arg.value)
                    elif isinstance(key_arg, ast.Subscript) and isinstance(key_arg.value, ast.Name) and key_arg.value.id in key_map_names:
                        pass
                    elif isinstance(key_arg, (ast.JoinedStr, ast.BinOp, ast.Call, ast.IfExp, ast.BoolOp, ast.Subscript)):
                        dynamic_calls.append((rel, node.lineno, ast.dump(key_arg)))
                    else:
                        in_allowed_func = func_name is not None and (rel, func_name) in allowed_helper_funcs
                        expected_source = allowed_module_dictcomp_sources.get((rel, assign_target or ""))
                        in_allowed_comp = expected_source is not None and comp_iter_id == expected_source
                        if not (in_allowed_func or in_allowed_comp):
                            unexpected_var_calls.append((rel, node.lineno, ast.dump(key_arg)))

            for child in ast.iter_child_nodes(node):
                _visit(child, func_name, assign_target, comp_iter_id)

        _visit(tree, None, None, None)

    assert not dynamic_calls, f"Dynamic i18n key expressions are forbidden: {dynamic_calls}"
    assert not unexpected_var_calls, f"Unexpected non-literal i18n key calls: {unexpected_var_calls}"

    missing_en = sorted(referenced - set(en))
    missing_es = sorted(referenced - set(es))
    assert not missing_en, f"Keys referenced in app/ missing from app/locales/en.json: {missing_en}"
    assert not missing_es, f"Keys referenced in app/ missing from app/locales/es.json: {missing_es}"

    dead_keys = sorted((set(en) - _META_LOCALE_KEYS) - referenced)
    assert not dead_keys, f"Dead keys in app/locales/en.json not referenced in app/: {dead_keys}"


def test_all_four_yaml_catalogs_have_en_es_parity() -> None:
    cat_raw = yaml.safe_load(catalog_mod.CATALOG_PATH.read_text(encoding="utf-8"))
    for entry in cat_raw["categories"]:
        for field in ("name", "explanation"):
            val = entry[field]
            assert isinstance(val, dict) and {"en", "es"} <= set(val), (entry["id"], field)
            assert all(isinstance(text, str) and text.strip() for text in val.values())
    cat_en, cat_es = load_catalog(locale="en"), load_catalog(locale="es")
    assert list(cat_en.categories) == list(cat_es.categories)
    for cid in cat_en.categories:
        assert cat_en.categories[cid].explanation != cat_es.categories[cid].explanation
    assert cat_en.categories["v_b"].name != cat_es.categories["v_b"].name

    cur_raw = yaml.safe_load(lessons_mod.CURRICULUM_PATH.read_text(encoding="utf-8"))
    for entry in cur_raw["lessons"]:
        for field in ("title", "objective"):
            val = entry[field]
            assert isinstance(val, dict) and {"en", "es"} <= set(val), (entry["id"], field)
            assert all(isinstance(text, str) and text.strip() for text in val.values())
    cur_en, cur_es = load_curriculum(locale="en"), load_curriculum(locale="es")
    assert [l.id for l in cur_en] == [l.id for l in cur_es]
    for le, ls in zip(cur_en, cur_es):
        assert le.title != ls.title
        assert le.objective != ls.objective

    int_raw = yaml.safe_load(modes_mod.CATALOG_PATH.read_text(encoding="utf-8"))
    for section in ("personas", "types"):
        for item_id, entry in int_raw[section].items():
            val = entry["label"]
            assert isinstance(val, dict) and {"en", "es"} <= set(val), (section, item_id)
            assert all(isinstance(text, str) and text.strip() for text in val.values())
    int_en, int_es = load_interview_catalog(locale="en"), load_interview_catalog(locale="es")
    assert list(int_en.personas) == list(int_es.personas)
    assert list(int_en.types) == list(int_es.types)
    assert int_en.types["mixed"].label != int_es.types["mixed"].label

    char_path = Path(__file__).resolve().parent.parent / "characters" / "maya" / "character.yaml"
    char_raw = yaml.safe_load(char_path.read_text(encoding="utf-8"))
    desc = char_raw["description"]
    assert isinstance(desc, dict) and {"en", "es"} <= set(desc)
    assert all(isinstance(text, str) and text.strip() for text in desc.values())
    if "bond_hint" in char_raw and char_raw["bond_hint"] is not None:
        bond_hint = char_raw["bond_hint"]
        assert isinstance(bond_hint, dict) and {"en", "es"} <= set(bond_hint)
        assert all(isinstance(text, str) and text.strip() for text in bond_hint.values())
    for candidate in char_raw["voice"]["candidates"]:
        label = candidate["label"]
        if isinstance(label, dict):
            assert {"en", "es"} <= set(label), candidate["id"]
            assert all(isinstance(text, str) and text.strip() for text in label.values())
    for section in ("moods", "stages"):
        for entry in char_raw[section]:
            label = entry["label"]
            assert isinstance(label, dict) and {"en", "es"} <= set(label), (section, entry["id"])
            assert all(isinstance(text, str) and text.strip() for text in label.values())
            if section == "moods" and isinstance(entry.get("stage"), dict):
                stage_label = entry["stage"]["label"]
                assert isinstance(stage_label, dict) and {"en", "es"} <= set(stage_label), entry["id"]
                assert all(isinstance(text, str) and text.strip() for text in stage_label.values())


def test_t_falls_back_cleanly_on_corrupt_json_invalid_utf8_or_directory(tmp_path: Path, caplog) -> None:
    locales_dir = tmp_path / "locales"
    locales_dir.mkdir()
    (locales_dir / "en.json").write_text(
        json.dumps({"k": "English fallback", "coach.language_name": "English"}), encoding="utf-8"
    )
    (locales_dir / "es.json").write_text("{broken json", encoding="utf-8")
    (locales_dir / "fr.json").write_bytes(b"\xff\xfe\x00\x01")
    (locales_dir / "de.json").mkdir()
    web_dir = tmp_path / "web_locales"
    web_dir.mkdir()
    (web_dir / "index.json").write_text("{not a list", encoding="utf-8")

    with caplog.at_level("WARNING", logger="app.i18n"):
        assert t("k", locale="es", locales_dir=locales_dir) == "English fallback"
        assert t("k", locale="fr", locales_dir=locales_dir) == "English fallback"
        assert t("k", locale="de", locales_dir=locales_dir) == "English fallback"
        assert language_name("fr", locales_dir=locales_dir, web_locales_dir=web_dir) == "fr"
    assert any("es.json" in rec.getMessage() for rec in caplog.records)
    assert any("fr.json" in rec.getMessage() for rec in caplog.records)
    assert any("index.json" in rec.getMessage() for rec in caplog.records)


def test_app_locales_contain_no_raw_html_chars() -> None:
    for path in sorted(LOCALES_DIR.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        for key, value in data.items():
            assert "<" not in value and ">" not in value, f"Raw HTML char in {path.name}[{key}]: {value!r}"


def test_render_launcher_ascii_and_no_closing_paren_for_all_backend_locales() -> None:
    locale_files = sorted(LOCALES_DIR.glob("*.json"))
    assert locale_files, "Expected at least one backend locale file"
    unsafe_chars = set("()%!^&|<>\r\n")
    combos = (
        ((3000,), False, True),
        ((3000, 3001), False, True),
        ((), False, True),
        ((), False, False),
        ((3000,), True, True),
    )
    for path in locale_files:
        locale = path.stem
        for ports, app_from_class, has_ports in combos:
            script = render_launcher(
                r"C:\Docker\docker.exe",
                Path(r"C:\coach\compose.yaml"),
                ports=ports,
                app_from_class=app_from_class,
                has_ports=has_ports,
                locale=locale,
            )
            assert script.isascii(), f"Non-ASCII launcher output for locale={locale!r}"
            for line in script.splitlines():
                stripped = line.lstrip()
                if stripped.lower().startswith(("echo ", "rem ")):
                    payload = stripped.split(" ", 1)[1]
                    assert not (set(payload) & unsafe_chars), (
                        f"Unsafe cmd.exe char in launcher line for locale={locale!r}: {line!r}"
                    )


def _assert_no_spanish_diacritics(value: object) -> None:
    if isinstance(value, str):
        assert not _SPANISH_DIACRITIC_RE.search(value), f"Spanish diacritic leaked in en mode: {value!r}"
    elif isinstance(value, dict):
        for k, v in value.items():
            _assert_no_spanish_diacritics(k)
            _assert_no_spanish_diacritics(v)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _assert_no_spanish_diacritics(item)


def test_end_to_end_http_and_ws_bilingual(tmp_path: Path) -> None:
    services = make_services(tmp_path)
    services.warnings = [WarningSpec("voice.whisper_cpu")]
    services.store.add_pron_word("very", "/v/", "/b/", ["v_b"], None, None, None)
    services.store.create_project("P1", "Python", "claude_code", "All", True, ())
    services.store.create_story("hard_bug", None, "Something broke")
    app = create_app(lambda: services, allowed_hosts=TEST_HOSTS, require_key=False)

    with TestClient(app) as client:
        def check_mode(*, headers: dict[str, str] | None, expect_es: bool) -> None:
            hdrs = headers or {}
            interview = client.get("/api/interview-options", headers=hdrs).json()
            mixed = next(item for item in interview["types"] if item["id"] == "mixed")
            lessons = client.get("/api/lessons", headers=hdrs).json()
            pron = client.get("/api/pronunciation/words", headers=hdrs).json()
            projects = client.get("/api/projects", headers=hdrs).json()
            stories = client.get("/api/stories", headers=hdrs).json()
            techs = client.get("/api/technologies", headers=hdrs).json()
            health = client.get("/api/health", headers=hdrs).json()

            err_400 = client.post(
                "/api/profile/vocabulary",
                json={"target_role": "", "job_description": "", "experience": ""},
                headers=hdrs,
            )
            err_404 = client.delete("/api/pronunciation/words/999", headers=hdrs)
            err_422 = client.put(
                "/api/profile",
                json={"target_role": "", "job_description": "", "experience": "", "language": "xx"},
                headers=hdrs,
            )
            err_400_course = client.post(
                "/api/courses",
                json={"technology": "bogus", "knows_nothing": True},
                headers=hdrs,
            )

            assert err_400.status_code == 400
            assert err_404.status_code == 404
            assert err_422.status_code == 422
            assert err_400_course.status_code == 400

            with client.websocket_connect("/ws/session", headers=hdrs) as ws:
                ws.send_text("not json")
                ws_invalid = ws.receive_json()
                ws.send_json({"type": "turn", "audio_b64": ""})
                ws_no_session = ws.receive_json()
                ws.send_json({"type": "start", "mode": "bogus"})
                ws_bad_mode = ws.receive_json()

                before = len(services.brain.sessions)
                ws.send_json({"type": "start", "mode": "conversation", "topic": "APIs"})
                # Consume session + initial greeting reply events cleanly before ending.
                seen_types = set()
                while "reply_text" not in seen_types:
                    seen_types.add(ws.receive_json()["type"])
                ws.send_json({"type": "end"})
                while ws.receive_json()["type"] != "ended":
                    pass
                new_sessions = services.brain.sessions[before:]
                coach_session = next(s for s in new_sessions if "spoken English coach" in s.system_prompt)

            if expect_es:
                assert mixed["label"] == "Completa (mixta)"
                assert lessons[0]["title"] == "Responder con STAR"
                assert pron["sounds"][0]["name"] == "/v/ frente a /b/"
                assert pron["sounds"][0]["status"] == "weak"
                assert "dientes de arriba" in pron["words"][0]["categories"][0]["explanation"]
                assert projects[0]["built_with_label"] == "con Claude Code"
                assert stories["stories"][0]["category_label"] == "Bug difícil"
                assert techs["technologies"] and isinstance(techs["technologies"], list)
                assert any("Whisper corre en CPU" in w for w in health["warnings"])
                assert "Escribe tu experiencia" in err_400.json()["detail"]
                assert err_404.json()["detail"] == "Esa palabra no está en tu historial."
                assert err_422.json()["detail"] == "Idioma no disponible."
                assert err_400_course.json()["detail"] == "La tecnología «bogus» no existe."
                assert ws_invalid["message"] == "Mensaje inválido."
                assert ws_no_session["message"] == "Primero inicia una sesión."
                assert ws_bad_mode["message"] == "Modo desconocido: bogus"
                assert "in Spanish" in coach_session.system_prompt
                assert "native Spanish speaker" in coach_session.system_prompt
            else:
                assert mixed["label"] == "Full (mixed)"
                assert lessons[0]["title"] == "Answer with STAR"
                assert pron["sounds"][0]["name"] == "/v/ vs /b/"
                assert pron["sounds"][0]["status"] == "weak"
                assert "upper teeth" in pron["words"][0]["categories"][0]["explanation"]
                assert projects[0]["built_with_label"] == "with Claude Code"
                assert stories["stories"][0]["category_label"] == "Difficult bug"
                assert techs["technologies"] and isinstance(techs["technologies"], list)
                assert any("Whisper is running on CPU" in w for w in health["warnings"])
                assert "Write your experience" in err_400.json()["detail"]
                assert err_404.json()["detail"] == "That word is not in your history."
                assert err_422.json()["detail"] == "Language not available."
                assert err_400_course.json()["detail"] == 'The technology "bogus" does not exist.'
                assert ws_invalid["message"] == "Invalid message."
                assert ws_no_session["message"] == "Start a session first."
                assert ws_bad_mode["message"] == "Unknown mode: bogus"
                assert "in English" in coach_session.system_prompt
                assert "Spanish" not in coach_session.system_prompt
                for payload in (
                    interview, lessons, pron, projects, stories, techs, health,
                    err_400.json(), err_404.json(), err_422.json(), err_400_course.json(),
                    ws_invalid, ws_no_session, ws_bad_mode, coach_session.system_prompt,
                ):
                    _assert_no_spanish_diacritics(payload)

        # 1. Default en (no profile language, no Accept-Language)
        check_mode(headers=None, expect_es=False)
        # 2. es via Accept-Language
        check_mode(headers={"Accept-Language": "es-ES"}, expect_es=True)
        # 3. es via profile.language (overrides Accept-Language: en-US)
        services.store.save_profile(Profile("", "", "", "", language="es"))
        check_mode(headers={"Accept-Language": "en-US"}, expect_es=True)


