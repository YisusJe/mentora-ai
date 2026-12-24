import asyncio
import base64
import io
import json
import os
import re
import sqlite3
import time
from pathlib import Path

import pytest
import soundfile as sf
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketDenialResponse
from starlette.websockets import WebSocketDisconnect

from app.access import NO_KEY_DETAIL
from app.brain.base import BrainUnavailable
from app.brain.fake import FakeBrain
from app.brain.switchable import PROVIDER_LABELS, ProviderSpec, SwitchableBrain
from app.classes.docker import app_id_for
from app.coach import lines
from app.coach.bond import DEFAULT_CHARACTER_PATH, load_bond, standing_of
from app.coach.character import DEFAULT_CHARACTER_ID
from app.coach.catalog import load_catalog
from app.coach.memories import MEMORIES_HEADER
from app.coach.practice import PracticeSession
from app.config import Settings
from app.main import (
    ALLOWED_HOSTS, ATTEMPT_AUDIO_B64_MAX, ATTEMPT_SENTENCE_MAX, MAX_ATTEMPT_S, SAID_WELL_CATEGORIES_MAX, Services,
    create_app, next_sentence,
)
from app.origin import ORIGIN_REFUSED
from app.store.db import Profile, PronWord, Store
from app.voice.pronounce import Pronouncer
from tests.helpers import (
    ROUTE_READS, VALID_LESSON_CARD, VALID_LESSON_RESULT, VALID_SENTENCES, VALID_STORY_DRAFT, VALID_STORY_RESULT,
    FakeDocker, FakePhonemizer, FakeSTT, FakeTTS, ScriptedResponder, TEST_HOSTS, approved_story, fake_pronouncer,
    make_app, make_services, ready_class_in, silence_wav, speech_wav, timed_phones,
)


@pytest.fixture
def client(tmp_path):
    with TestClient(make_app(lambda: make_services(tmp_path))) as test_client:
        yield test_client


def receive_until(ws, kind: str) -> list[dict]:
    events = []
    while True:
        event = ws.receive_json()
        events.append(event)
        if event["type"] == kind:
            return events


def test_health(client):
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json()["ok"] is True


def test_static_files_and_the_page_are_always_revalidated(client):
    for path in ("/", "/static/app.js", "/static/locales/es.json"):
        response = client.get(path)
        assert response.status_code == 200, path
        assert response.headers["cache-control"] == "no-cache", path
    first = client.get("/static/locales/es.json")
    again = client.get("/static/locales/es.json", headers={"If-None-Match": first.headers["etag"]})
    assert again.status_code == 304
    assert again.headers["cache-control"] == "no-cache"


def test_web_en_locale_has_no_spanish_specific_instructions_and_matches_es_keys():
    from app.main import WEB_DIR

    en = json.loads((WEB_DIR / "locales" / "en.json").read_text(encoding="utf-8"))
    es = json.loads((WEB_DIR / "locales" / "es.json").read_text(encoding="utf-8"))
    assert set(en) == set(es)
    for key, value in en.items():
        text = value if isinstance(value, str) else " ".join(str(v) for v in value.values())
        assert "in spanish" not in text.lower(), key
        assert "no lo sé" not in text.lower(), key
    assert en["bank.dont_know_answer"] == "I don't know"
    assert en["bank.new_story"] == "+ New story"
    assert en["bank.telling"] == "Tell it in your own words, the way you would tell a friend"
    assert en["classes.answers_hint"] == "Answer in writing, in English or in your language. If you don't know, leave it blank."
    assert en["classes.knowledge_hint"] == (
        "Describe it in a few lines, in your language or in English. You can paste the syllabus or what you want to learn."
    )
    assert en["profile.experience_placeholder"] == (
        "Your experience, your projects and their results (in English or in your language)…"
    )
    assert en["stories.fact_placeholder"] == "A fact about the project"
    assert (en["pronunciation.status_weak"], en["pronunciation.status_improving"], en["pronunciation.status_mastered"]) == (
        "weak", "improving", "mastered"
    )
    assert (es["pronunciation.status_weak"], es["pronunciation.status_improving"], es["pronunciation.status_mastered"]) == (
        "flojo", "mejorando", "dominado"
    )


def test_health_reports_the_phoneme_device(tmp_path):
    with TestClient(make_app(lambda: make_services(tmp_path))) as off:
        assert off.get("/api/health").json()["phoneme_device"] == "off"
    services = make_services(tmp_path)
    services.pronouncer = fake_pronouncer()
    with TestClient(make_app(lambda: services)) as on:
        assert on.get("/api/health").json()["phoneme_device"] == "fake"


def test_pronouncer_is_none_when_the_model_fails_and_health_warns(tmp_path, monkeypatch):
    import app.main as main
    import app.voice.stt as stt_module
    import app.voice.tts as tts_module

    class Stub:
        warning = None
        device = "cuda"

        def __init__(self, *args, **kwargs) -> None:
            pass

        def pronunciations(self, word):
            return []

    warning = "La pronunciación no está disponible: sin modelo. El resto de la app funciona igual."
    monkeypatch.setattr(stt_module, "WhisperTranscriber", Stub)
    monkeypatch.setattr(tts_module, "KokoroSynthesizer", Stub)
    monkeypatch.setattr(main, "load_pronouncer", lambda settings, reference=None: (None, [warning]))
    services = main.load_services(Settings(data_dir=tmp_path))
    services.docker = FakeDocker()  # on startup, the app sweeps preps: never on real Docker
    assert services.pronouncer is None
    with TestClient(make_app(lambda: services)) as test_client:
        body = test_client.get("/api/health").json()
    assert warning in body["warnings"] and body["phoneme_device"] == "off"


def test_load_services_gives_the_phonemizer_kokoros_pronunciations(tmp_path, monkeypatch):
    import app.main as main
    import app.voice.phones as phones_module
    import app.voice.pronounce as pronounce
    import app.voice.stt as stt_module
    import app.voice.tts as tts_module

    class Stub:
        warning = None
        device = "cuda"

        def __init__(self, *args, **kwargs) -> None:
            pass

        def pronunciations(self, word):
            return []

    class RecordingPhonemizer:
        def __init__(self, reference=None) -> None:
            self.reference = reference

        def expected(self, word):
            return (("t", "ɛ", "s", "t"),)

    monkeypatch.setattr(stt_module, "WhisperTranscriber", Stub)
    monkeypatch.setattr(tts_module, "KokoroSynthesizer", Stub)
    monkeypatch.setattr(phones_module, "EspeakPhonemizer", RecordingPhonemizer)
    monkeypatch.setattr(pronounce, "Wav2Vec2Recognizer", Stub)
    services = main.load_services(Settings(data_dir=tmp_path))
    assert services.pronouncer.phonemizer.reference == services.tts.pronunciations
    # The app's Docker carries this copy's tag (its data folder): never sweeps another copy's items.
    assert services.docker.app_id == app_id_for(tmp_path) and len(services.docker.app_id) == 12


def test_load_pronouncer_survives_a_missing_espeak_or_model(tmp_path, monkeypatch):
    import app.voice.phones as phones_module
    import app.voice.pronounce as pronounce

    class BrokenPhonemizer:
        def __init__(self, reference=None) -> None:
            pass

        def expected(self, word):
            raise RuntimeError("espeak-ng no está instalado")

    monkeypatch.setattr(phones_module, "EspeakPhonemizer", BrokenPhonemizer)
    monkeypatch.setattr(pronounce, "Wav2Vec2Recognizer", lambda *a, **k: pytest.fail("no debe cargar el modelo"))
    pronouncer, warnings = pronounce.load_pronouncer(Settings(data_dir=tmp_path))
    assert pronouncer is None
    assert len(warnings) == 1
    assert warnings[0].key == "voice.pronunciation_unavailable"
    assert "espeak-ng no está instalado" in str(dict(warnings[0].params)["reason"])


def test_full_conversation_over_websocket(client):
    with client.websocket_connect("/ws/session") as ws:
        ws.send_json({"type": "start", "topic": "remote work"})
        assert [e["type"] for e in receive_until(ws, "reply_audio")] == ["session", "reply_text", "reply_audio"]
        ws.send_json({"type": "turn", "retry": False, "audio_b64": base64.b64encode(speech_wav()).decode()})
        ws.send_json({"type": "end"})
        kinds = [e["type"] for e in receive_until(ws, "ended")]
        assert kinds[0] == "transcript"
        assert {"reply_text", "reply_audio", "feedback"} <= set(kinds)
        assert kinds[-2:] == ["practice_words", "ended"]  # Ending in conversation: list only


def test_the_pronouncer_reaches_the_practice_session(tmp_path):
    # FakeSTT says "I have worked there since two years": years comes out with /s/ instead of /z/.
    words = FakeSTT().transcribe(None).words
    said = ["aɪ", "h æ v", "w ɜː k t", "ð ɛ ɹ", "s ɪ n s", "t uː", "j ɪ ɹ s"]
    services = make_services(tmp_path, pronouncer=fake_pronouncer(script=[timed_phones(words, said)]))
    with TestClient(make_app(lambda: services)) as client:
        with client.websocket_connect("/ws/session") as ws:
            ws.send_json({"type": "start", "topic": "remote work"})
            receive_until(ws, "reply_audio")
            ws.send_json({"type": "turn", "retry": False, "audio_b64": base64.b64encode(speech_wav()).decode()})
            feedback = receive_until(ws, "feedback")[-1]
    [issue] = feedback["pronunciation"]["issues"]
    assert (issue["word"], issue["categories"][0]["id"]) == ("years", "z")


def test_turn_before_start_is_an_error(client):
    with client.websocket_connect("/ws/session") as ws:
        ws.send_json({"type": "turn", "audio_b64": ""})
        assert ws.receive_json() == {"type": "error", "message": "Start a session first."}


def test_invalid_base64_is_an_error(client):
    with client.websocket_connect("/ws/session") as ws:
        ws.send_json({"type": "start", "topic": ""})
        receive_until(ws, "reply_audio")
        ws.send_json({"type": "turn", "audio_b64": "%%%no-base64%%%"})
        assert receive_until(ws, "error")[-1]["message"] == "The audio was corrupted; please record again."


def test_correction_over_websocket(client):
    with client.websocket_connect("/ws/session") as ws:
        ws.send_json({"type": "correct", "turn_id": 1, "text": "x"})
        assert ws.receive_json() == {"type": "error", "message": "Start a session first."}
        ws.send_json({"type": "start", "topic": "remote work"})
        receive_until(ws, "reply_audio")
        ws.send_json({"type": "turn", "retry": False, "audio_b64": base64.b64encode(speech_wav()).decode()})
        events = receive_until(ws, "feedback")
        turn_id = next(e for e in events if e["type"] == "transcript")["turn_id"]
        for bad in ({"turn_id": "1", "text": "x"}, {"turn_id": True, "text": "x"}, {"turn_id": turn_id, "text": 5},
                    {"text": "x"}):
            ws.send_json({"type": "correct", **bad})
            assert receive_until(ws, "error")[-1]["message"] == "Invalid message."
        ws.send_json({"type": "correct", "turn_id": turn_id, "text": "I have worked there for two years"})
        kinds: list[str] = []
        while not {"feedback", "reply_audio"} <= set(kinds):  # feedback may arrive before or after speech audio
            kinds.append(ws.receive_json()["type"])
        assert kinds[0] == "transcript_corrected" and "reply_text" in kinds


def test_unknown_message_type(client):
    with client.websocket_connect("/ws/session") as ws:
        ws.send_json({"type": "bailar"})
        assert ws.receive_json()["type"] == "error"


def test_malformed_frames_get_spanish_error_and_socket_survives(client):
    with client.websocket_connect("/ws/session") as ws:
        ws.send_text("esto no es json")
        assert ws.receive_json() == {"type": "error", "message": "Invalid message."}
        ws.send_json([1, 2])
        assert ws.receive_json() == {"type": "error", "message": "Invalid message."}
        ws.send_bytes(b"\x00\x01")
        assert ws.receive_json() == {"type": "error", "message": "Invalid message."}
        ws.send_json({"type": "bailar"})
        assert ws.receive_json()["type"] == "error"


def test_cross_origin_websocket_is_rejected(client):
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/session", headers={"origin": "http://evil.example"}) as ws:
            ws.receive_json()


def test_same_origin_websocket_is_accepted(client):
    with client.websocket_connect("/ws/session", headers={"origin": "http://testserver"}) as ws:
        ws.send_json({"type": "bailar"})
        assert ws.receive_json()["type"] == "error"


def test_a_foreign_host_is_rejected_with_400(tmp_path):
    with TestClient(make_app(lambda: make_services(tmp_path))) as client:
        # DNS rebinding: an external site resolving its domain to 127.0.0.1 arrives with its own Host.
        for host in ("evil.example", "evil.example:8000", "192.168.1.20:8000"):
            assert client.get("/api/health", headers={"Host": host}).status_code == 400
        for host in ("localhost:8000", "127.0.0.1:8000", "[::1]:8000", "localhost"):
            assert client.get("/api/health", headers={"Host": host}).status_code == 200
        with pytest.raises(WebSocketDenialResponse) as denied:
            with client.websocket_connect("/ws/session", headers={"Host": "evil.example"}) as ws:
                ws.receive_json()
        assert denied.value.status_code == 400


def test_the_server_only_trusts_local_hosts_and_never_testserver(tmp_path):
    assert ALLOWED_HOSTS == ("localhost", "127.0.0.1", "[::1]", "coach.localhost")
    with TestClient(create_app(lambda: make_services(tmp_path))) as client:  # no override: as in production
        assert client.get("/api/health").status_code == 400  # Host: testserver
        # With the key enabled, local Host passes TrustedHostMiddleware and reaches key auth.
        r = client.get("/api/health", headers={"Host": "127.0.0.1:8000"})
        assert r.status_code == 401 and r.json()["detail"] == NO_KEY_DETAIL


def test_index_and_static_files_are_served(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "<title>Mentora AI</title>" in response.text
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/styles.css").status_code == 200


def test_index_is_a_skeleton_without_visible_text(client):
    html = client.get("/").text
    assert 'id="app"' in html and '/static/app.js' in html and '/static/styles.css' in html
    body = html.split("<body>", 1)[1]
    assert re.sub(r"<[^>]+>", "", body).strip() == ""


def test_front_end_modules_are_served(client):
    for path in ("app.js", "boot.js", "shell.js", "ui.js", "screens/stories.js", "screens/bank.js",
                 "session/session.js", "companion/companion.js"):
        assert client.get(f"/static/{path}").status_code == 200


def theme_tokens() -> tuple[dict[str, str], dict[str, str]]:
    """The #rrggbb colors of the two `:root` blocks in Tailwind's source: light and dark themes."""
    from app.main import WEB_DIR

    css = (WEB_DIR / "styles" / "app.css").read_text(encoding="utf-8")
    light, dark = (dict(re.findall(r"--([\w-]+):\s*(#[0-9a-fA-F]{6})", block))
                   for block in re.findall(r":root\s*\{([^}]*)\}", css))
    return light, dark


def layer_blocks(css: str, layer: str) -> list[str]:
    """The contents of each `@layer <layer> { ... }` block in `css` (source or minified), without outer braces."""
    blocks = []
    for match in re.finditer(r"@layer\s+" + re.escape(layer) + r"\s*\{", css):
        depth, start = 1, match.end()
        for i in range(start, len(css)):
            depth += {"{": 1, "}": -1}.get(css[i], 0)
            if depth == 0:
                blocks.append(css[start:i])
                break
    return blocks


def built_css() -> str:
    """The CSS generated by Tailwind (`scripts/tailwind.py build`), served by the app."""
    from app.main import WEB_DIR

    return (WEB_DIR / "styles.css").read_text(encoding="utf-8")


def test_affection_bar_has_a_color_per_mood_in_both_themes():
    from app.coach.bond import MOOD_TONES, load_bond
    from app.main import WEB_DIR

    # tone rules go in the `components` layer of Tailwind's source, alongside the bar
    (css,) = layer_blocks((WEB_DIR / "styles" / "app.css").read_text(encoding="utf-8"), "components")
    light, dark = theme_tokens()
    assert set(MOOD_TONES) == {"cool", "slate", "amber", "coral", "rose", "magenta", "crimson"}
    tokens = {tone: f"aff-{tone}" for tone in MOOD_TONES}
    for theme in (light, dark):
        assert all(token in theme for token in tokens.values()), theme
    assert f"background: var(--{tokens['amber']})" in re.search(r"\.affection-fill\s*\{([^}]*)\}", css).group(1)
    for tone, token in tokens.items():
        if tone != "amber":
            assert f'.affection[data-tone="{tone}"] .affection-fill {{ background: var(--{token}); }}' in css
    maya_bond = load_bond(WEB_DIR.parent / "characters" / "maya" / "character.yaml")
    assert maya_bond.moods
    assert all(mood.tone in MOOD_TONES for mood in maya_bond.moods)


def contrast(a: str, b: str) -> float:
    """WCAG contrast ratio between two #rrggbb colors."""
    def luminance(color: str) -> float:
        rgb = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    high, low = sorted((luminance(a), luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def blend(color: str, alpha: float, background: str) -> str:
    """The #rrggbb color seen when placing `color` with opacity `alpha` over `background`."""
    mixed = (alpha * int(color[i:i + 2], 16) + (1 - alpha) * int(background[i:i + 2], 16) for i in (1, 3, 5))
    return "#" + "".join(f"{round(c):02x}" for c in mixed)


def test_recording_buttons_are_readable_in_both_themes():
    from app.main import WEB_DIR

    # the "recording" class (session mic and practice-sentence button) has its rule in Tailwind's `components` layer
    (css,) = layer_blocks((WEB_DIR / "styles" / "app.css").read_text(encoding="utf-8"), "components")
    light, dark = theme_tokens()
    for theme in (light, dark):  # text on the "recording" red, also in dark mode (light red)
        assert contrast(theme["on-bad"], theme["bad"]) >= 4.5, theme
    rule = re.search(r"(?<![\w-])\.is-recording\s*\{([^}]*)\}", css).group(1)
    assert "background: var(--bad)" in rule and "color: var(--on-bad)" in rule, rule


def test_tonal_text_is_readable_in_both_themes():
    light, dark = theme_tokens()
    for theme in (light, dark):  # text on tonal buttons and badges, over 14% tint on a card
        for strong, base in (("accent-strong", "accent"), ("ok-strong", "ok"), ("bad", "bad")):
            assert contrast(theme[strong], blend(theme[base], 0.14, theme["card"])) >= 4.5, (strong, theme)


def test_text_is_readable_on_the_page_and_on_cards_in_both_themes():
    light, dark = theme_tokens()
    for theme in (light, dark):  # 4.5:1: page text, card text, and current menu item text
        for text in ("text", "muted", "ok", "bad", "accent-strong", "ok-strong"):
            for surface in ("bg", "card"):
                assert contrast(theme[text], theme[surface]) >= 4.5, (text, surface, theme)
        assert contrast(theme["text"], theme["selected"]) >= 4.5, theme


def test_primary_button_text_is_readable_in_both_themes():
    light, dark = theme_tokens()
    for theme in (light, dark):  # primary button text over accent; in dark mode the accent is light
        assert contrast(theme["on-accent"], theme["accent"]) >= 4.5, theme


def test_built_css_keeps_the_layer_order():
    # the minifier strips `@layer theme, base, components, utilities;`: cascade order follows first appearance in output
    css = built_css()
    first = [css.find(f"@layer {layer}") for layer in ("base", "components", "utilities")]
    assert -1 not in first and first == sorted(first), first
    assert "@layer legacy" not in css
    # code hides elements with `hidden` whose utilities set `flex`: its rule must use !important
    assert any(".hidden{display:none!important}" in block for block in layer_blocks(css, "components"))


def test_the_page_has_its_base_and_status_styles():
    # without the legacy layer, Tailwind's source holds body font/colors and status lines written by showStatus (web/ui.js)
    from app.main import WEB_DIR

    source = (WEB_DIR / "styles" / "app.css").read_text(encoding="utf-8")
    assert not (WEB_DIR / "styles" / "legacy.css").exists()
    (base,) = layer_blocks(source, "base")
    body = re.search(r"(?<![\w-])body\s*\{([^}]*)\}", base).group(1)
    assert "background: var(--bg)" in body and "color: var(--text)" in body, body
    (components,) = layer_blocks(source, "components")
    for kind, colour in (("error", "bad"), ("hint", "muted"), ("ok", "ok")):
        rule = re.search(r"(?<![\w-])\." + kind + r"\s*\{([^}]*)\}", components).group(1)
        assert f"color: var(--{colour})" in rule, (kind, rule)


def test_only_the_app_colours_exist():
    # without Tailwind's palette (text-blue-600 would not follow dark mode): app.css's color block strips it
    from app.main import WEB_DIR

    source = (WEB_DIR / "styles" / "app.css").read_text(encoding="utf-8")
    colours = re.search(r"@theme inline\s*\{([^}]*)\}", source).group(1)
    assert re.match(r"\s*--color-\*:\s*initial;", colours), colours
    css = built_css()
    assert re.findall(r"--color-[\w-]+\s*:", css) == []
    assert ".bg-accent{background-color:var(--accent)}" in css


AUDIO_B64 = base64.b64encode(speech_wav()).decode()
INTERVIEW_START = {"type": "start", "mode": "interview",
                   "interview": {"persona": "recruiter", "kind": "behavioral", "questions": 3}}


def test_interview_over_websocket_reports_before_ended(client):
    with client.websocket_connect("/ws/session") as ws:
        ws.send_json(INTERVIEW_START)
        receive_until(ws, "reply_audio")
        ws.send_json({"type": "turn", "retry": False, "audio_b64": AUDIO_B64})
        assert {"type": "progress", "answered": 1, "total": 3} in receive_until(ws, "reply_audio")
        ws.send_json({"type": "end"})
        events = receive_until(ws, "ended")
    kinds = [e["type"] for e in events]
    assert kinds.index("report_pending") < kinds.index("report") < kinds.index("practice_words") < kinds.index("ended")
    report = next(e for e in events if e["type"] == "report")
    assert report["report"]["scores"]["fluency"] == 4


def test_interview_end_without_answers_has_no_report(client):
    with client.websocket_connect("/ws/session") as ws:
        ws.send_json(INTERVIEW_START)
        receive_until(ws, "reply_audio")
        ws.send_json({"type": "end"})
        assert ws.receive_json() == {"type": "practice_words", "words": []}  # no report, but list always appears
        assert ws.receive_json() == {"type": "ended"}


def test_interview_with_unknown_persona_is_a_spanish_error(client):
    with client.websocket_connect("/ws/session") as ws:
        ws.send_json({"type": "start", "mode": "interview", "interview": {"persona": "xyz", "kind": "behavioral", "questions": 5}})
        assert ws.receive_json() == {"type": "error", "message": "Unknown interviewer: xyz"}
        ws.send_json({"type": "start", "mode": "interview"})
        assert ws.receive_json() == {"type": "error", "message": "Missing interview options."}


def test_interview_start_with_non_string_persona_gets_spanish_error(client):
    with client.websocket_connect("/ws/session") as ws:
        ws.send_json({"type": "start", "mode": "interview", "interview": {"persona": ["x"], "kind": "behavioral", "questions": 3}})
        event = ws.receive_json()
        assert event["type"] == "error"
        assert event["message"].startswith("Unknown interviewer")


def test_unknown_mode_is_a_spanish_error(client):
    with client.websocket_connect("/ws/session") as ws:
        ws.send_json({"type": "start", "mode": "karaoke"})
        assert ws.receive_json() == {"type": "error", "message": "Unknown mode: karaoke"}


def test_profile_round_trip(client):
    assert client.get("/api/profile").json() == {"name": "", "target_role": "", "job_description": "", "experience": "", "vocabulary": [],
                                              "language": None}
    profile = {"name": "Alex", "target_role": "Backend developer", "job_description": "Salary: $120k. Kafka + AWS.",
               "experience": "Construí una API de pagos — 3 años"}
    response = client.put("/api/profile", json=profile)
    assert response.status_code == 200
    assert response.json() == {**profile, "vocabulary": [], "language": None}
    assert client.get("/api/profile").json() == {**profile, "vocabulary": [], "language": None}


def test_profile_put_without_name_still_works(client):
    response = client.put("/api/profile", json={"target_role": "Dev", "job_description": "", "experience": ""})
    assert response.status_code == 200
    assert response.json()["name"] == ""


def test_profile_name_over_200_characters_is_rejected_with_422(client):
    body = {"name": "n" * 201, "target_role": "Dev", "job_description": "", "experience": ""}
    response = client.put("/api/profile", json=body)
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"][-1] == "name"
    assert client.put("/api/profile", json={**body, "name": "n" * 200}).status_code == 200


def test_profile_field_over_the_limit_is_rejected_with_422(client):
    ok = {"target_role": "Dev", "job_description": "x" * 20000, "experience": ""}
    assert client.put("/api/profile", json=ok).status_code == 200
    response = client.put("/api/profile", json={**ok, "experience": "y" * 20001})
    assert response.status_code == 422
    [problem] = response.json()["detail"]
    assert (problem["type"], problem["loc"][-1]) == ("string_too_long", "experience")
    assert client.get("/api/profile").json() == {**ok, "name": "", "vocabulary": [], "language": None}


def test_profile_vocabulary_round_trip_and_normalized(client):
    body = {"target_role": "Dev", "job_description": "", "experience": "",
            "vocabulary": ["  Acme  Pay ", "acmepay", "Acme Pay", "", "Redis"]}
    response = client.put("/api/profile", json=body)
    assert response.status_code == 200
    assert response.json()["vocabulary"] == ["Acme Pay", "acmepay", "Redis"]
    assert client.get("/api/profile").json()["vocabulary"] == ["Acme Pay", "acmepay", "Redis"]


def test_profile_put_without_vocabulary_keeps_the_saved_one(client):
    base = {"target_role": "Dev", "job_description": "", "experience": ""}
    client.put("/api/profile", json={**base, "vocabulary": ["Kafka", "Redis"]})
    response = client.put("/api/profile", json={**base, "target_role": "Lead"})
    assert response.json()["target_role"] == "Lead"
    assert response.json()["vocabulary"] == ["Kafka", "Redis"]
    assert client.put("/api/profile", json={**base, "vocabulary": []}).json()["vocabulary"] == []


def test_profile_vocabulary_over_30_terms_or_60_characters_is_rejected_with_422(client):
    base = {"target_role": "Dev", "job_description": "", "experience": ""}
    assert client.put("/api/profile", json={**base, "vocabulary": [f"T{i}" for i in range(30)]}).status_code == 200
    assert client.put("/api/profile", json={**base, "vocabulary": [f"T{i}" for i in range(31)]}).status_code == 422
    assert client.put("/api/profile", json={**base, "vocabulary": ["a" * 60]}).status_code == 200
    assert client.put("/api/profile", json={**base, "vocabulary": ["a" * 61]}).status_code == 422


def test_interview_with_a_dollar_profile_starts(client):
    response = client.put("/api/profile", json={"target_role": "Dev $role", "job_description": "Pay: $120k ${x} $$", "experience": "$"})
    assert response.status_code == 200
    with client.websocket_connect("/ws/session") as ws:
        ws.send_json(INTERVIEW_START)
        assert [e["type"] for e in receive_until(ws, "reply_audio")] == ["session", "reply_text", "reply_audio"]


def test_interview_options_come_from_the_catalog(client):
    options = client.get("/api/interview-options").json()
    assert [p["id"] for p in options["personas"]] == ["recruiter", "hiring_manager", "senior_engineer"]
    assert options["personas"][0] == {"id": "recruiter", "label": "Recruiter"}
    assert [t["id"] for t in options["types"]] == [
        "tell_me_about_yourself", "behavioral", "project_deep_dive", "technical_concepts", "closing", "mixed",
    ]
    assert options["types"][-1] == {"id": "mixed", "label": "Full (mixed)"}


def test_end_when_finish_raises_sends_error_then_ended(client, monkeypatch):
    async def broken(self):
        raise RuntimeError("boom")

    monkeypatch.setattr(PracticeSession, "finish", broken)
    with client.websocket_connect("/ws/session") as ws:
        ws.send_json(INTERVIEW_START)
        receive_until(ws, "reply_audio")
        ws.send_json({"type": "end"})
        events = receive_until(ws, "ended")
    assert events[-2]["type"] == "error" and "Could not generate the report" in events[-2]["message"]


LESSON_START = {"type": "start", "mode": "lesson", "lesson": {"id": "star"}}
CARD = json.loads(VALID_LESSON_CARD)


def lesson_stat(client, lesson_id: str) -> dict:
    return next(item for item in client.get("/api/lessons").json() if item["id"] == lesson_id)


def test_lesson_over_websocket_prepares_the_card_and_ends_with_a_result(tmp_path):
    services = make_services(tmp_path)
    with TestClient(make_app(lambda: services)) as client:
        with client.websocket_connect("/ws/session") as ws:
            ws.send_json(LESSON_START)
            assert ws.receive_json() == {"type": "lesson_pending"}
            events = receive_until(ws, "reply_audio")
            assert [e["type"] for e in events] == ["lesson", "session", "reply_text", "reply_audio"]
            lesson = events[0]
            assert (lesson["lesson_id"], lesson["title"], lesson["mime"]) == ("star", "Answer with STAR", "audio/wav")
            assert lesson["card"] == CARD
            assert base64.b64decode(lesson["example_audio_b64"]) == b"WAV:" + CARD["example_answer"].encode("utf-8")
            assert lesson["example_visemes"] == [[0.0, 0.1, "aa"]]
            ws.send_json({"type": "turn", "retry": False, "audio_b64": AUDIO_B64})
            assert {"type": "progress", "answered": 1, "total": 2} in receive_until(ws, "reply_audio")
            ws.send_json({"type": "turn", "retry": False, "audio_b64": AUDIO_B64})
            events = receive_until(ws, "lesson_result")
            kinds = [e["type"] for e in events]
            assert kinds.index("lesson_result_pending") < kinds.index("lesson_result")
            assert events[-1] == {"type": "lesson_result", "result": json.loads(VALID_LESSON_RESULT)}
            assert ws.receive_json() == {"type": "practice_words", "words": []}
            ws.send_json({"type": "end"})
            assert ws.receive_json() == {"type": "ended"}
        [card_session, _interlocutor, _coach] = services.brain.sessions
        assert card_session.closed
        stat = lesson_stat(client, "star")
        assert (stat["times_practiced"], stat["last_score"]) == (1, 4)


def test_lesson_still_starts_when_the_example_audio_fails(tmp_path):
    class ExampleBrokenTTS(FakeTTS):
        def synthesize_timed(self, text: str):
            if text == CARD["example_answer"]:
                raise RuntimeError("kokoro roto")
            return super().synthesize_timed(text)

    with TestClient(make_app(lambda: make_services(tmp_path, tts=ExampleBrokenTTS()))) as client:
        with client.websocket_connect("/ws/session") as ws:
            ws.send_json(LESSON_START)
            assert ws.receive_json() == {"type": "lesson_pending"}
            events = receive_until(ws, "reply_audio")
    assert [e["type"] for e in events] == ["lesson", "session", "reply_text", "reply_audio"]
    assert events[0]["example_audio_b64"] is None and events[0]["card"] == CARD
    assert events[0]["example_visemes"] is None


def test_lesson_end_without_answers_has_no_result_and_keeps_the_stats(client):
    with client.websocket_connect("/ws/session") as ws:
        ws.send_json(LESSON_START)
        assert ws.receive_json() == {"type": "lesson_pending"}
        receive_until(ws, "reply_audio")
        ws.send_json({"type": "end"})
        assert ws.receive_json() == {"type": "practice_words", "words": []}
        assert ws.receive_json() == {"type": "ended"}
    assert lesson_stat(client, "star")["times_practiced"] == 0


def test_lesson_end_after_one_answer_gives_the_result_before_ended(client):
    with client.websocket_connect("/ws/session") as ws:
        ws.send_json(LESSON_START)
        assert ws.receive_json() == {"type": "lesson_pending"}
        receive_until(ws, "reply_audio")
        ws.send_json({"type": "turn", "retry": False, "audio_b64": AUDIO_B64})
        receive_until(ws, "reply_audio")
        ws.send_json({"type": "end"})
        events = receive_until(ws, "ended")
    kinds = [e["type"] for e in events]
    assert kinds.index("lesson_result_pending") < kinds.index("lesson_result") < kinds.index("ended")
    assert lesson_stat(client, "star")["times_practiced"] == 1


def test_unknown_or_missing_lesson_is_a_spanish_error(client):
    with client.websocket_connect("/ws/session") as ws:
        ws.send_json({"type": "start", "mode": "lesson", "lesson": {"id": "karaoke"}})
        assert ws.receive_json() == {"type": "lesson_pending"}
        assert ws.receive_json() == {"type": "error", "message": "Unknown lesson: karaoke"}
        ws.send_json({"type": "start", "mode": "lesson"})
        assert ws.receive_json() == {"type": "error", "message": "Missing the lesson you want to practice."}


@pytest.mark.parametrize("failure, reason", [
    ({"card_error": True}, "Usage limit reached"),
    ({"card_replies": ["nada", "tampoco"]}, "invalid card format twice"),
])
def test_card_failure_is_a_spanish_error_without_session_nor_orphan_claude(tmp_path, failure, reason):
    services = make_services(tmp_path, ScriptedResponder(**failure))
    with TestClient(make_app(lambda: services)) as client:
        with client.websocket_connect("/ws/session") as ws:
            ws.send_json(LESSON_START)
            assert ws.receive_json() == {"type": "lesson_pending"}
            error = ws.receive_json()
            assert error["type"] == "error"
            assert error["message"].startswith("Could not prepare the lesson:") and reason in error["message"]
            [card_session] = services.brain.sessions
            assert card_session.closed
            assert services.store.get_session(1) is None
            ws.send_json({"type": "start", "topic": "remote work"})  # socket stays alive
            assert receive_until(ws, "reply_audio")[0] == {"type": "session", "session_id": 1, "base_face": "neutral"}


STORY_DRAFT = json.loads(VALID_STORY_DRAFT)


def test_story_round_over_websocket_sends_the_help_and_counts_help_opened(tmp_path):
    services = make_services(tmp_path)
    story = approved_story(services.store, level=8)
    turn = {"type": "turn", "retry": False, "audio_b64": AUDIO_B64}
    with TestClient(make_app(lambda: services)) as client:
        with client.websocket_connect("/ws/session") as ws:
            ws.send_json({"type": "start", "mode": "story", "story": {"id": story.id}})
            events = receive_until(ws, "reply_audio")
            assert [e["type"] for e in events] == ["story", "session", "reply_text", "reply_audio"]
            shown = events[0]
            assert (shown["story_id"], shown["level"], shown["help"], shown["total"]) == (story.id, 8, "cues", 3)
            assert shown["key_points"] == STORY_DRAFT["key_points"] and shown["english"] == STORY_DRAFT["english"]
            ws.send_json({"type": "help_opened"})  # no reply
            ws.send_json(turn)
            assert {"type": "progress", "answered": 1, "total": 3} in receive_until(ws, "reply_audio")
            ws.send_json(turn)
            receive_until(ws, "reply_audio")
            ws.send_json(turn)
            events = receive_until(ws, "story_result")
            kinds = [e["type"] for e in events]
            assert kinds.index("story_result_pending") < kinds.index("story_result")
            assert events[-1] == {"type": "story_result", "result": json.loads(VALID_STORY_RESULT),
                                  "level": {"before": 8, "after": 9, "delta": 1, "help_opened": True}}
            assert ws.receive_json() == {"type": "practice_words", "words": []}
            ws.send_json({"type": "end"})
            assert ws.receive_json() == {"type": "ended"}
    saved = services.store.get_story(story.id)
    assert (saved.level, saved.rounds, saved.last_score) == (9, 1, 4)


def test_story_start_of_an_unapproved_or_unknown_story_is_a_spanish_error(tmp_path):
    services = make_services(tmp_path)
    review = services.store.create_story("conflict", None, "Lo conté así")
    services.store.set_story_draft(review.id, STORY_DRAFT, "review")
    with TestClient(make_app(lambda: services)) as client:
        with client.websocket_connect("/ws/session") as ws:
            ws.send_json({"type": "start", "mode": "story", "story": {"id": 999}})
            assert ws.receive_json() == {"type": "error", "message": "Unknown story."}
            ws.send_json({"type": "start", "mode": "story", "story": {"id": review.id}})
            assert ws.receive_json() == {
                "type": "error", "message": "That story is not approved yet: approve it before practicing it."}
            for bad in (None, {}, {"id": "1"}, {"id": True}, {"id": 1.5}, [1]):
                ws.send_json({"type": "start", "mode": "story", **({"story": bad} if bad is not None else {})})
                assert ws.receive_json() == {"type": "error", "message": "Missing the story you want to practice."}
            ws.send_json({"type": "help_opened"})  # without a session, does nothing and sends no reply
            ws.send_json({"type": "start", "topic": "remote work"})  # socket stays alive
            assert receive_until(ws, "reply_audio")[0] == {"type": "session", "session_id": 1, "base_face": "neutral"}
    assert services.store.get_session(2) is None  # no round ever opened a session


def test_lessons_api_lists_the_curriculum_in_order_with_stats(client):
    lessons = client.get("/api/lessons").json()
    assert [item["id"] for item in lessons] == [
        "star", "tell_me_about_yourself", "buying_time", "clarifying", "dont_know", "thinking_aloud",
        "questions_for_them", "strong_close",
    ]
    assert lessons[0] == {
        "id": "star", "title": "Answer with STAR",
        "objective": "Tell a story with Situation, Task, Action, and Result without getting lost in background context.",
        "times_practiced": 0, "last_score": None, "last_practiced": None,
    }
    client.app.state.services.store.record_lesson_result("buying_time", 3)
    stat = lesson_stat(client, "buying_time")
    assert (stat["times_practiced"], stat["last_score"]) == (1, 3) and stat["last_practiced"] is not None


def test_lessons_api_with_a_broken_curriculum_is_a_500_with_the_reason(client, monkeypatch):
    def broken():
        raise ValueError("El temario curriculum.yaml no es YAML válido: línea 3")

    monkeypatch.setattr("app.coach.lessons.load_curriculum", broken)
    response = client.get("/api/lessons")
    assert response.status_code == 500
    assert response.json() == {"detail": "El temario curriculum.yaml no es YAML válido: línea 3"}


VOCABULARY_BODY = {"target_role": "Backend developer", "job_description": "", "experience": "I built AcmePay in TypeScript."}


def vocabulary_client(tmp_path, responder):
    settings = Settings(data_dir=tmp_path)
    services = Services(settings, FakeSTT(), FakeTTS(), FakeBrain(responder),
                        Store(settings.db_path, settings.audio_dir), docker=FakeDocker())
    return TestClient(make_app(lambda: services)), services


def test_suggest_vocabulary_returns_terms_without_saving(tmp_path):
    client, services = vocabulary_client(tmp_path, lambda prompt, text: '{"vocabulary": ["AcmePay", "TypeScript"]}')
    with client:
        response = client.post("/api/profile/vocabulary", json=VOCABULARY_BODY, headers={"origin": "http://testserver"})
        assert response.status_code == 200
        assert response.json() == {"vocabulary": ["AcmePay", "TypeScript"]}
        assert services.store.get_profile().vocabulary == ()
        assert services.store.get_profile().experience == ""
        assert all(session.closed for session in services.brain.sessions)


def test_suggest_vocabulary_from_another_origin_is_rejected_with_403(tmp_path):
    client, services = vocabulary_client(tmp_path, lambda prompt, text: '{"vocabulary": ["x"]}')
    with client:
        response = client.post("/api/profile/vocabulary", json=VOCABULARY_BODY, headers={"origin": "http://evil.example"})
        assert (response.status_code, response.json()["detail"]) == (403, ORIGIN_REFUSED)
        assert services.brain.sessions == []


def test_suggest_vocabulary_with_a_blank_profile_is_a_400(tmp_path):
    client, services = vocabulary_client(tmp_path, lambda prompt, text: '{"vocabulary": ["x"]}')
    with client:
        response = client.post("/api/profile/vocabulary", json={"target_role": " ", "experience": "\n"})
        assert response.status_code == 400
        assert response.json()["detail"] == "Write your experience, target role, or job description to suggest keywords."
        assert services.brain.sessions == []


def test_suggest_vocabulary_failure_is_a_502_with_the_reason(tmp_path):
    def down(prompt, text):
        raise BrainUnavailable("Usage limit reached")

    client, services = vocabulary_client(tmp_path, down)
    with client:
        response = client.post("/api/profile/vocabulary", json=VOCABULARY_BODY)
        assert response.status_code == 502
        assert "Could not suggest keywords: Usage limit reached" in response.json()["detail"]
        assert all(session.closed for session in services.brain.sessions)


# --- Pronunciation words API ---

def words_client(tmp_path):
    services = make_services(tmp_path)
    return TestClient(make_app(lambda: services)), services.store


def add_word(store, word="think", with_audio=True, categories=("th",)) -> int:
    session_id = store.create_session("conversation", "t", "haiku", "sonnet")
    turn_id = store.add_turn(session_id, 1, "q", "a", speech_wav(2.0) if with_audio else None)
    return store.add_pron_word(word, "/tɪŋk/", "/θɪŋk/", list(categories), turn_id, 0.5, 1.0).id


def test_words_api_lists_history_and_sounds(tmp_path):
    catalog = load_catalog()
    client, store = words_client(tmp_path)
    with client:
        think = add_word(store)
        add_word(store, "very", categories=("v_b", "th"))
        store.record_pron_attempt(think, True, "practice", "/θɪŋk/", [])  # 3 -> 6: goes after very
        body = client.get("/api/pronunciation/words").json()
    assert [w["word"] for w in body["words"]] == ["very", "think"]  # pending first, lowest to highest level
    very, think = body["words"]
    assert (think["level"], think["status"], think["produced_ipa"], think["times_practiced"]) == (6, "pending", "/tɪŋk/", 1)
    assert very["categories"] == [
        {"id": "v_b", "name": catalog.categories["v_b"].name, "explanation": catalog.categories["v_b"].explanation},
        {"id": "th", "name": catalog.categories["th"].name, "explanation": catalog.categories["th"].explanation},
    ]
    assert body["sounds"] == [
        {"category": "th", "words": 2, "pending": 2, "avg_level": 4.5, "status": "weak",
         "name": catalog.categories["th"].name},
        {"category": "v_b", "words": 1, "pending": 1, "avg_level": 3.0, "status": "weak",
         "name": catalog.categories["v_b"].name},
    ]


def test_word_json_without_the_category_in_the_catalog_uses_the_id_and_no_explanation(tmp_path):
    from app.main import _word_json

    _client, store = words_client(tmp_path)
    word = store.get_pron_word(add_word(store, categories=("th", "gone")))
    th = load_catalog().categories["th"]
    assert _word_json(word, load_catalog())["categories"] == [
        {"id": "th", "name": th.name, "explanation": th.explanation},
        {"id": "gone", "name": "gone", "explanation": ""},
    ]
    assert _word_json(word, None)["categories"] == [  # broken catalog (said-well after an attempt)
        {"id": "th", "name": "th", "explanation": ""}, {"id": "gone", "name": "gone", "explanation": ""},
    ]


def test_words_api_with_a_broken_catalog_is_a_500_with_the_reason(tmp_path, monkeypatch):
    import app.main as main_module

    def broken():
        raise ValueError("catalog.yaml: falta 'categories'")

    monkeypatch.setattr(main_module, "load_catalog", broken)
    client, _store = words_client(tmp_path)
    with client:
        response = client.get("/api/pronunciation/words")
    assert response.status_code == 500 and "falta 'categories'" in response.json()["detail"]


def test_said_well_from_the_list_removes_and_counts_a_false_alarm(tmp_path):
    client, store = words_client(tmp_path)
    with client:
        word_id = add_word(store, categories=("th", "v_b"))
        response = client.post(f"/api/pronunciation/words/{word_id}/said-well",
                               json={"context": "list", "categories": ["th", "v_b"]})
        assert response.json() == {"removed": True, "word": None}
        assert store.get_pron_word(word_id) is None
        assert store.false_alarm_counts("think") == {"th": 1, "v_b": 1}
        # Only the displayed sounds count.
        other = add_word(store, "very", categories=("v_b", "th"))
        client.post(f"/api/pronunciation/words/{other}/said-well", json={"context": "list", "categories": ["v_b"]})
        assert store.false_alarm_counts("very") == {"v_b": 1}


def test_said_well_still_accepts_the_old_single_category_or_none(tmp_path):
    client, store = words_client(tmp_path)
    with client:
        one = add_word(store, categories=("th", "v_b"))
        client.post(f"/api/pronunciation/words/{one}/said-well", json={"context": "list", "category": "v_b"})
        assert store.false_alarm_counts("think") == {"v_b": 1}
        every = add_word(store, "very", categories=("v_b", "th"))  # no sounds: all of the word's, as before
        client.post(f"/api/pronunciation/words/{every}/said-well", json={"context": "list", "category": None})
        assert store.false_alarm_counts("very") == {"v_b": 1, "th": 1}


def test_said_well_rejects_unknown_or_too_many_categories_with_422(tmp_path):
    client, store = words_client(tmp_path)
    with client:
        word_id = add_word(store)
        url = f"/api/pronunciation/words/{word_id}/said-well"
        unknown = client.post(url, json={"context": "list", "categories": ["th", "nope"]})
        assert unknown.status_code == 422 and "nope" in unknown.json()["detail"]
        assert client.post(url, json={"context": "list", "category": "nope"}).status_code == 422
        assert client.post(url, json={"context": "list", "categories": ["th"] * (SAID_WELL_CATEGORIES_MAX + 1)}).status_code == 422
        assert client.post(url, json={"context": "nope"}).status_code == 422
        assert client.post("/api/pronunciation/words/999/said-well", json={"context": "list"}).status_code == 404
        assert store.get_pron_word(word_id) is not None and store.false_alarm_counts("think") == {}
        assert client.post(url, json={"context": "list", "categories": ["th"] * SAID_WELL_CATEGORIES_MAX}).status_code == 200


def test_said_well_after_a_failed_attempt_cancels_it_and_gains_3(tmp_path):
    client, store = words_client(tmp_path)
    with client:
        word_id = add_word(store, categories=("th",))
        store.record_pron_attempt(word_id, False, "practice", "/tɪŋk/", ["th", "v_b"])  # attempt's ✗: 3 -> 1
        assert store.get_pron_word(word_id).categories == ("th", "v_b")
        body = client.post(f"/api/pronunciation/words/{word_id}/said-well",
                           json={"context": "attempt", "categories": ["th", "v_b"]}).json()
    # The ✗ is undone (returns to 3, without the sound added only by that attempt) and then adds 3.
    assert body["removed"] is False and (body["word"]["id"], body["word"]["level"]) == (word_id, 6)
    th = load_catalog().categories["th"]
    assert body["word"]["categories"] == [{"id": "th", "name": th.name, "explanation": th.explanation}]
    assert store.false_alarm_counts("think") == {"th": 1, "v_b": 1}
    assert store.get_pron_word(word_id).last_ok is True
    with sqlite3.connect(tmp_path / "app.db") as conn:
        rows = conn.execute("SELECT source, ok, delta, categories_json FROM pron_attempts ORDER BY id").fetchall()
    assert rows == [("said_well", 1, 3, "[]")]  # a success: no failed sounds


def test_quitar_deletes_the_word_and_rejects_other_origins_with_403(tmp_path):
    client, store = words_client(tmp_path)
    with client:
        word_id = add_word(store)
        evil = {"Origin": "http://evil.example"}
        assert client.delete(f"/api/pronunciation/words/{word_id}", headers=evil).status_code == 403
        said = {"context": "list", "categories": ["th"]}
        assert client.post(f"/api/pronunciation/words/{word_id}/said-well", json=said, headers=evil).status_code == 403
        assert store.get_pron_word(word_id) is not None and store.false_alarm_counts("think") == {}
        assert client.delete(f"/api/pronunciation/words/{word_id}").status_code == 204
        assert store.get_pron_word(word_id) is None
        assert client.delete(f"/api/pronunciation/words/{word_id}").status_code == 404


def test_clip_and_sound_endpoints_return_wav_or_404(tmp_path):
    client, store = words_client(tmp_path)
    with client:
        word_id = add_word(store)
        clip = client.get(f"/api/pronunciation/words/{word_id}/clip")
        assert clip.status_code == 200 and clip.headers["content-type"] == "audio/wav"
        samples, rate = sf.read(io.BytesIO(clip.content))
        assert len(samples) / rate == pytest.approx(0.7, abs=0.01)
        sound = client.get(f"/api/pronunciation/words/{word_id}/sound")
        assert sound.status_code == 200 and sound.headers["content-type"] == "audio/wav"
        assert sound.content == "WAV-PH:".encode() + "tɪŋk".encode()
        silent = add_word(store, "very", with_audio=False)
        assert client.get(f"/api/pronunciation/words/{silent}/clip").status_code == 404
        assert client.get("/api/pronunciation/words/999/clip").status_code == 404
        assert client.get("/api/pronunciation/words/999/sound").status_code == 404


def test_turn_clip_cuts_between_two_times_and_checks_them(tmp_path):
    services = make_services(tmp_path)
    store = services.store
    session = store.create_session("conversation", "", "haiku", "sonnet")
    turn = store.add_turn(session, 1, "", "x", speech_wav(2.0))
    silent = store.add_turn(session, 1, "", "x", None)
    gone = store.add_turn(session, 1, "", "x", speech_wav(1.0))
    Path(store.get_turn(gone)["audio_path"]).unlink()
    with TestClient(make_app(lambda: services)) as client:
        def seconds(url):
            response = client.get(url)
            assert response.headers["content-type"] == "audio/wav"
            samples, rate = sf.read(io.BytesIO(response.content))
            return len(samples) / rate
        assert seconds(f"/api/turns/{turn}/clip?start=0.5&end=0.9") == pytest.approx(0.6, abs=0.01)
        assert seconds(f"/api/turns/{turn}/clip?start=0&end=0") == pytest.approx(0.1, abs=0.01)  # clipped at start
        assert seconds(f"/api/turns/{turn}/clip?start=1.0&end=1.0") == pytest.approx(0.2, abs=0.01)
        assert seconds(f"/api/turns/{turn}/clip?start=1.8&end=2.5") == pytest.approx(0.3, abs=0.01)  # and at end
        for bad in ("start=3&end=3.5", "start=-1&end=0.5", "start=1&end=0.5", "start=nan&end=1", "start=0&end=inf"):
            response = client.get(f"/api/turns/{turn}/clip?{bad}")
            assert response.status_code == 422, bad
            assert response.json()["detail"] == "Those timestamps are outside the turn audio.", bad
        assert client.get(f"/api/turns/{silent}/clip?start=0&end=1").status_code == 404
        assert client.get(f"/api/turns/{gone}/clip?start=0&end=1").status_code == 404  # file is gone
        missing = client.get("/api/turns/999/clip?start=0&end=1")
        assert (missing.status_code, missing.json()["detail"]) == (404, "There is no saved audio for that turn.")
        assert client.get(f"/api/turns/{turn}/clip?start=0").status_code == 422  # missing a timestamp


def test_tts_endpoint_limits_the_text(tmp_path):
    client, _store = words_client(tmp_path)
    with client:
        ok = client.get("/api/tts", params={"text": "Hello there"})
        assert ok.status_code == 200 and ok.headers["content-type"] == "audio/wav" and ok.content == b"WAV:Hello there"
        assert client.get("/api/tts", params={"text": "x" * 200}).status_code == 200
        assert client.get("/api/tts", params={"text": "x" * 201}).status_code == 422
        assert client.get("/api/tts", params={"text": ""}).status_code == 422
        assert client.get("/api/tts", params={"text": "   "}).status_code == 422
        assert client.get("/api/tts").status_code == 422


# --- Practice sentences and attempts ---

SENTENCES = json.loads(VALID_SENTENCES)["sentences"]


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def add_sync(store) -> PronWord:
    return store.add_pron_word("sync", "/saɪŋk/", "/sɪŋk/", ["short_i"], None, None, None)


def test_sentence_endpoint_uses_the_cache_and_then_claude(tmp_path):
    services = make_services(tmp_path)
    with TestClient(make_app(lambda: services)) as client:
        word_id = add_sync(services.store).id
        first = client.post("/api/pronunciation/sentence", json={"word_id": word_id, "topic": "remote work"})
        assert first.status_code == 200
        assert first.json() == {"sentence": SENTENCES[0], "audio_b64": b64(b"WAV:" + SENTENCES[0].encode()),
                                "mime": "audio/wav", "visemes": [[0.0, 0.1, "aa"]]}
        [session] = services.brain.sessions  # cache was empty: Claude wrote 5 and the first one was used
        assert session.closed and '"sync"' in session.system_prompt and "remote work" in session.system_prompt
        assert services.store.count_pron_sentences(word_id) == 4
        second = client.post("/api/pronunciation/sentence", json={"word_id": word_id})
        assert second.json()["sentence"] == SENTENCES[1]
        assert len(services.brain.sessions) == 1  # from cache, without Claude
        assert services.store.count_pron_sentences(word_id) == 3
        assert client.post("/api/pronunciation/sentence", json={"word_id": 999}).status_code == 404


def test_sentence_endpoint_rejects_other_origins_with_403(tmp_path):
    services = make_services(tmp_path, pronouncer=fake_pronouncer())
    with TestClient(make_app(lambda: services)) as client:
        word_id = add_sync(services.store).id
        evil = {"Origin": "http://evil.example"}
        response = client.post("/api/pronunciation/sentence", json={"word_id": word_id}, headers=evil)
        assert (response.status_code, response.json()["detail"]) == (403, ORIGIN_REFUSED)
        attempt = client.post("/api/pronunciation/attempt", json=attempt_body(word_id), headers=evil)
        assert (attempt.status_code, attempt.json()["detail"]) == (403, ORIGIN_REFUSED)
        assert services.brain.sessions == [] and services.stt.vocabulary_seen == []
        same = client.post("/api/pronunciation/sentence", json={"word_id": word_id},
                           headers={"Origin": "http://testserver"})
        assert same.status_code == 200


def test_sentence_endpoint_is_a_502_when_claude_fails_and_the_cache_is_empty(tmp_path, caplog):
    def down(prompt, text):
        raise BrainUnavailable("Usage limit reached")

    services = make_services(tmp_path, responder=down)
    with TestClient(make_app(lambda: services)) as client:
        word_id = add_sync(services.store).id
        services.store.add_pron_sentences(word_id, ["We sync the invoices every night."])
        cached = client.post("/api/pronunciation/sentence", json={"word_id": word_id})
        # Cache still had one: returns it even if Claude is down; background refill fails and is only logged.
        assert (cached.status_code, cached.json()["sentence"]) == (200, "We sync the invoices every night.")
        empty = client.post("/api/pronunciation/sentence", json={"word_id": word_id})
        assert empty.status_code == 502
        assert empty.json()["detail"] == "Could not write practice sentences: Usage limit reached"
    assert len(services.brain.sessions) == 2 and all(session.closed for session in services.brain.sessions)
    assert "Could not refill practice sentences for 'sync'" in caplog.text


async def test_next_sentence_refills_in_the_background_once_per_word(tmp_path):
    services = make_services(tmp_path)
    word = add_sync(services.store)
    services.store.add_pron_sentences(word.id, ["Cached sync one.", "Cached sync two."])
    assert await next_sentence(services, word, "") == "Cached sync one."  # 1 left (< 2): refills in background
    assert await next_sentence(services, word, "") == "Cached sync two."  # refill still running: no second one
    [refill] = services.sentence_refills.values()
    await refill
    assert services.sentence_refills == {}
    assert len(services.brain.sessions) == 1 and services.brain.sessions[0].closed
    assert services.store.count_pron_sentences(word.id) == 5


async def test_next_sentence_waits_for_a_running_refill_instead_of_asking_claude_again(tmp_path):
    services = make_services(tmp_path)
    word = add_sync(services.store)
    services.store.add_pron_sentences(word.id, ["Cached sync one."])
    assert await next_sentence(services, word, "") == "Cached sync one."  # cache becomes empty: refills in background
    assert await next_sentence(services, word, "") == SENTENCES[0]  # waits for that refill instead of requesting another
    await asyncio.gather(*services.sentence_refills.values())  # let any pending refill finish
    assert len(services.brain.sessions) == 1
    assert services.store.count_pron_sentences(word.id) == 4


async def test_a_refill_for_a_word_removed_meanwhile_stores_nothing(tmp_path):
    services = make_services(tmp_path)
    word = add_sync(services.store)
    services.store.add_pron_sentences(word.id, ["Cached sync one."])
    await next_sentence(services, word, "")
    [refill] = services.sentence_refills.values()
    services.store.remove_pron_word(word.id)  # "Remove" while Claude is writing sentences
    await refill
    assert len(services.brain.sessions) == 1 and services.store.count_pron_sentences(word.id) == 0


def test_sentence_for_a_word_removed_while_claude_writes_is_a_404(tmp_path):
    def quitar_while_writing(prompt, text):
        services.store.remove_pron_word(word_id)  # "Remove" (or "I said it right" in the list) during the call
        return VALID_SENTENCES

    services = make_services(tmp_path, responder=quitar_while_writing)
    with TestClient(make_app(lambda: services)) as client:
        word_id = add_sync(services.store).id
        response = client.post("/api/pronunciation/sentence", json={"word_id": word_id})
    assert (response.status_code, response.json()["detail"]) == (404, "That word is not in your history.")
    assert [session.closed for session in services.brain.sessions] == [True]
    assert services.sentence_refills == {}  # neither saves sentences nor launches a refill
    with sqlite3.connect(tmp_path / "app.db") as conn:
        assert conn.execute("SELECT COUNT(*) FROM pron_sentences").fetchone()[0] == 0


def attempt_body(word_id: int, wav: bytes | None = None) -> dict:
    return {"word_id": word_id, "sentence": "We sync data with Postgres.", "audio_b64": b64(wav or speech_wav(2.0))}


def attempt_services(tmp_path, said: list[str], word: str = "sync", table: dict | None = None) -> Services:
    """Whisper hears "We <word> data" (word from 0.5 s to 0.9 s) and the phoneme model hears, on each attempt,
    the `said` form for the word; `table` adds words to the fake phonemizer."""
    stt = FakeSTT(f"We {word} data")
    words = stt.transcribe(None).words
    stt.vocabulary_seen.clear()
    script = [timed_phones(words, ["w iː", form, "d eɪ ɾ ə"]) for form in said]
    services = make_services(tmp_path, pronouncer=fake_pronouncer(script, table))
    services.stt = stt
    return services


def attempt_rows(tmp_path) -> list[tuple]:
    with sqlite3.connect(tmp_path / "app.db") as conn:
        return conn.execute(
            "SELECT source, ok, delta, produced_ipa, categories_json FROM pron_attempts ORDER BY id").fetchall()


def test_attempt_ok_gains_3_and_fail_loses_4_with_the_heard_sounds(tmp_path):
    services = attempt_services(tmp_path, ["s ɪ ŋ k", "s aɪ ŋ k"])
    short_i = load_catalog().categories["short_i"]
    with TestClient(make_app(lambda: services)) as client:
        word_id = add_sync(services.store).id
        ok = client.post("/api/pronunciation/attempt", json=attempt_body(word_id))
        fail = client.post("/api/pronunciation/attempt", json=attempt_body(word_id))
    assert ok.status_code == 200 and fail.status_code == 200
    ok, fail = ok.json(), fail.json()
    assert (ok["verdict"], ok["issues"], ok["level"], ok["delta"]) == ("ok", [], 6, 3)
    assert (ok["produced_ipa"], ok["expected_ipa"], ok["mime"]) == ("/sɪŋk/", "/sɪŋk/", "audio/wav")
    clip, rate = sf.read(io.BytesIO(base64.b64decode(ok["clip_b64"])))
    assert len(clip) / rate == pytest.approx(0.6, abs=0.01)  # sync (0.5-0.9 s) with 0.1 s padding on each side
    assert (fail["verdict"], fail["level"], fail["delta"]) == ("fail", 2, -4)
    assert (fail["produced_ipa"], fail["expected_ipa"]) == ("/saɪŋk/", "/sɪŋk/")
    assert fail["issues"] == [{"category": "short_i", "name": short_i.name, "explanation": short_i.explanation,
                               "expected": "ɪ", "produced": "aɪ"}]
    assert fail["clip_b64"] is not None
    assert services.stt.vocabulary_seen == [["sync", "Postgres"], ["sync", "Postgres"]]  # word and sentence
    assert attempt_rows(tmp_path) == [("practice", 1, 3, "/sɪŋk/", "[]"),
                                      ("practice", 0, -4, "/saɪŋk/", '["short_i"]')]


def test_attempt_returns_a_companion_line_that_never_repeats(tmp_path):
    services = attempt_services(tmp_path, ["s ɪ ŋ k"] * 4)
    book = lines.load_companion_lines([m.id for m in load_bond(DEFAULT_CHARACTER_PATH).moods])
    with TestClient(make_app(lambda: services)) as client:
        word_id = add_sync(services.store).id
        first = client.post("/api/pronunciation/attempt", json=attempt_body(word_id)).json()["companion_line"]
        second = client.post("/api/pronunciation/attempt", json=attempt_body(word_id)).json()["companion_line"]
        mood = standing_of(services.store, load_bond(DEFAULT_CHARACTER_PATH)).mood.id
        pro = client.post("/api/pronunciation/attempt",
                          json={**attempt_body(word_id), "context": "professional"}).json()["companion_line"]
        evil = client.post("/api/pronunciation/attempt", json={**attempt_body(word_id), "context": "evil"})
    pool = [{"text": line.text, "face": line.face} for line in book.reactions[mood]["ok"]]
    assert first in pool and second in pool and first["text"] != second["text"]
    assert pro in [{"text": line.text, "face": line.face} for line in book.professional["ok"]]
    assert evil.status_code == 422


def test_attempt_still_answers_when_lines_are_broken(tmp_path, monkeypatch):
    import app.companion_api as companion_api

    def broken(*args, **kwargs):
        raise ValueError("lines.yaml: broken")

    monkeypatch.setattr(companion_api, "load_companion_lines", broken)
    services = attempt_services(tmp_path, ["s ɪ ŋ k"])
    with TestClient(make_app(lambda: services)) as client:
        word_id = add_sync(services.store).id
        body = client.post("/api/pronunciation/attempt", json=attempt_body(word_id)).json()
    assert body["verdict"] == "ok" and body["companion_line"] is None


def test_attempt_still_answers_when_the_standing_cannot_be_computed(tmp_path, monkeypatch):
    import app.companion_api as companion_api

    def boom(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(companion_api, "standing_of", boom)
    services = attempt_services(tmp_path, ["s ɪ ŋ k"])
    with TestClient(make_app(lambda: services)) as client:
        word_id = add_sync(services.store).id
        body = client.post("/api/pronunciation/attempt", json=attempt_body(word_id)).json()
    assert body["verdict"] == "ok" and body["companion_line"] is None


def test_attempt_on_a_word_whisper_rewrote_is_evaluated_by_its_place_in_the_sentence(tmp_path):
    # Said /zaɪŋɡ/ and Whisper wrote "science" where the sentence says "sync": still evaluated as sync.
    services = attempt_services(tmp_path, ["z aɪ ŋ ɡ"], word="science")
    with TestClient(make_app(lambda: services)) as client:
        word_id = add_sync(services.store).id
        body = client.post("/api/pronunciation/attempt", json=attempt_body(word_id)).json()
    assert (body["verdict"], body["produced_ipa"], body["expected_ipa"]) == ("fail", "/zaɪŋɡ/", "/sɪŋk/")
    assert [i["category"] for i in body["issues"]] == ["short_i"]
    assert (body["level"], body["delta"]) == (1, -2) and body["clip_b64"] is not None
    assert attempt_rows(tmp_path) == [("practice", 0, -2, "/zaɪŋɡ/", '["short_i"]')]


def test_attempt_phonemes_and_evaluation_run_off_the_event_loop(tmp_path):
    def on_event_loop() -> bool:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return False
        return True

    services = attempt_services(tmp_path, ["s ɪ ŋ k"])
    pronouncer, seen = services.pronouncer, []
    phonemes, evaluate = pronouncer.phonemes, pronouncer.evaluate

    def recorded(name, method):
        def call(*args, **kwargs):
            seen.append((name, on_event_loop()))
            return method(*args, **kwargs)
        return call

    pronouncer.phonemes, pronouncer.evaluate = recorded("phonemes", phonemes), recorded("evaluate", evaluate)
    with TestClient(make_app(lambda: services)) as client:
        word_id = add_sync(services.store).id
        assert client.post("/api/pronunciation/attempt", json=attempt_body(word_id)).json()["verdict"] == "ok"
    assert seen == [("phonemes", False), ("evaluate", False)]


def test_the_word_is_said_written_and_evaluated_with_its_spelling(tmp_path):
    php = (("p", "iː", "eɪ", "tʃ", "p", "iː"),)
    services = attempt_services(tmp_path, ["p iː eɪ tʃ p iː"], word="PHP", table={"php": php})
    targets = []
    evaluate = services.pronouncer.evaluate

    def recorded(target, *args, **kwargs):
        targets.append(target)
        return evaluate(target, *args, **kwargs)

    services.pronouncer.evaluate = recorded
    with TestClient(make_app(lambda: services)) as client:
        word_id = services.store.add_pron_word("PHP", "/biːtʃpiː/", "/piːeɪtʃpiː/", ["p_b"], None, None, None).id
        listed = client.get("/api/pronunciation/words").json()["words"]
        attempt = client.post("/api/pronunciation/attempt", json=attempt_body(word_id)).json()
        client.post("/api/pronunciation/sentence", json={"word_id": word_id})
    assert [(w["word"], w["display"]) for w in listed] == [("php", "PHP")]
    assert attempt["verdict"] == "ok" and targets == ["PHP"]  # espeak reads "PHP" letter by letter, not "php"
    assert services.stt.vocabulary_seen == [["PHP", "Postgres"]]
    assert '"PHP"' in services.brain.sessions[0].system_prompt


def test_attempt_ignores_the_sounds_marked_twice_as_false_alarms(tmp_path):
    services = attempt_services(tmp_path, ["b aɪ z iː", "b aɪ s iː"], word="busy",
                                table={"busy": (("b", "ɪ", "z", "iː"),)})
    z = load_catalog().categories["z"]
    with TestClient(make_app(lambda: services)) as client:
        word_id = services.store.add_pron_word("busy", "/baɪziː/", "/bɪziː/", ["short_i"], None, None, None).id
        for _ in range(2):  # two "I said it right" for short_i: that category gets blocked on busy
            services.store.record_false_alarm("busy", "short_i")
        only_blocked = client.post("/api/pronunciation/attempt", json=attempt_body(word_id)).json()
        with_z = client.post("/api/pronunciation/attempt", json=attempt_body(word_id)).json()
    # Only short_i failed, which is blocked: counts as ok.
    assert (only_blocked["verdict"], only_blocked["issues"], only_blocked["level"], only_blocked["delta"]) == (
        "ok", [], 6, 3)
    # Failed both short_i and z: still a fail, but only for z.
    assert (with_z["verdict"], with_z["level"], with_z["delta"]) == ("fail", 2, -4)
    assert with_z["issues"] == [{"category": "z", "name": z.name, "explanation": z.explanation,
                                 "expected": "z", "produced": "s"}]
    assert attempt_rows(tmp_path) == [("practice", 1, 3, "/baɪziː/", "[]"), ("practice", 0, -4, "/baɪsiː/", '["z"]')]


def test_attempt_unclear_does_not_change_the_level(tmp_path):
    services = attempt_services(tmp_path, ["s ɛ m k"])  # two unexplained differences: not sync's phonemes
    with TestClient(make_app(lambda: services)) as client:
        word_id = add_sync(services.store).id
        noisy = client.post("/api/pronunciation/attempt", json=attempt_body(word_id)).json()
        services.stt = FakeSTT("We call data")  # Whisper did not hear the word
        missing = client.post("/api/pronunciation/attempt", json=attempt_body(word_id)).json()
    assert (noisy["verdict"], noisy["issues"], noisy["level"], noisy["delta"]) == ("unclear", [], 3, 0)
    assert noisy["produced_ipa"] == "/sɛmk/" and noisy["clip_b64"] is not None
    assert (missing["verdict"], missing["produced_ipa"], missing["level"], missing["delta"]) == ("unclear", "", 3, 0)
    assert missing["clip_b64"] is None
    assert services.store.get_pron_word(word_id).level == 3 and attempt_rows(tmp_path) == []


def test_attempt_with_silence_is_a_400(tmp_path):
    services = make_services(tmp_path, pronouncer=fake_pronouncer())
    with TestClient(make_app(lambda: services)) as client:
        word_id = add_sync(services.store).id
        silent = client.post("/api/pronunciation/attempt", json=attempt_body(word_id, silence_wav()))
        assert (silent.status_code, silent.json()["detail"]) == (400, "I didn't hear anything, please try again.")
        services.stt = FakeSTT("")  # voice is present, but Whisper recognizes nothing
        unheard = client.post("/api/pronunciation/attempt", json=attempt_body(word_id))
        assert (unheard.status_code, unheard.json()["detail"]) == (400, "I didn't hear anything, please try again.")
        damaged = client.post("/api/pronunciation/attempt", json={**attempt_body(word_id), "audio_b64": "%%no%%"})
        assert (damaged.status_code, damaged.json()["detail"]) == (400, "The audio was corrupted; please record again.")
        unreadable = client.post("/api/pronunciation/attempt", json={**attempt_body(word_id), "audio_b64": b64(b"no")})
        assert unreadable.status_code == 400 and unreadable.json()["detail"].startswith("Could not read the audio:")
        assert client.post("/api/pronunciation/attempt", json=attempt_body(999)).status_code == 404
    assert services.store.get_pron_word(word_id).level == 3 and attempt_rows(tmp_path) == []


def test_attempt_longer_than_the_cap_is_a_400(tmp_path):
    services = attempt_services(tmp_path, ["s ɪ ŋ k"])
    with TestClient(make_app(lambda: services)) as client:
        word_id = add_sync(services.store).id
        response = client.post("/api/pronunciation/attempt", json=attempt_body(word_id, speech_wav(MAX_ATTEMPT_S + 1)))
    assert (response.status_code, response.json()["detail"]) == (
        400, "The recording is too long: the maximum is 40 s per attempt. Record only the sentence.")
    assert services.stt.vocabulary_seen == [] and attempt_rows(tmp_path) == [] and MAX_ATTEMPT_S == 40.0


def test_attempt_without_pronouncer_is_a_503(tmp_path):
    services = make_services(tmp_path)
    with TestClient(make_app(lambda: services)) as client:
        word_id = add_sync(services.store).id
        response = client.post("/api/pronunciation/attempt", json=attempt_body(word_id))
    assert response.status_code == 503 and "Pronunciation is not available" in response.json()["detail"]
    assert services.stt.vocabulary_seen == []


def test_attempt_caps_the_sentence_and_the_audio_with_422(tmp_path):
    services = make_services(tmp_path, pronouncer=fake_pronouncer())
    with TestClient(make_app(lambda: services)) as client:
        word_id = add_sync(services.store).id
        silent = attempt_body(word_id, silence_wav())
        at_cap = client.post("/api/pronunciation/attempt", json={**silent, "sentence": "x" * ATTEMPT_SENTENCE_MAX})
        assert at_cap.status_code == 400  # passes validation and reaches silence check
        long = client.post("/api/pronunciation/attempt", json={**silent, "sentence": "x" * (ATTEMPT_SENTENCE_MAX + 1)})
        assert long.status_code == 422
        huge = client.post("/api/pronunciation/attempt", json={**silent, "audio_b64": "A" * (ATTEMPT_AUDIO_B64_MAX + 1)})
        assert huge.status_code == 422
    assert (ATTEMPT_SENTENCE_MAX, ATTEMPT_AUDIO_B64_MAX) == (300, 16 * 1024 * 1024)
    assert services.stt.vocabulary_seen == []


class BrokenModel:
    """Whisper, phoneme model, or Kokoro failing when used (e.g. out of GPU memory)."""

    def _fail(self, *args, **kwargs):
        raise RuntimeError("CUDA out of memory")

    transcribe = phonemes = synthesize = synthesize_timed = synthesize_phones = _fail


def test_model_failures_are_a_503_in_spanish(tmp_path, caplog):
    services = make_services(tmp_path, tts=BrokenModel(), pronouncer=fake_pronouncer())
    with TestClient(make_app(lambda: services)) as client:
        word_id = add_sync(services.store).id
        tts = client.post("/api/pronunciation/sentence", json={"word_id": word_id})
        assert (tts.status_code, tts.json()["detail"]) == (503, "Could not generate audio: CUDA out of memory.")
        services.stt = BrokenModel()
        whisper = client.post("/api/pronunciation/attempt", json=attempt_body(word_id))
        services.stt, services.pronouncer = FakeSTT("We sync data"), Pronouncer(BrokenModel(), FakePhonemizer())
        phonemes = client.post("/api/pronunciation/attempt", json=attempt_body(word_id))
    for response in (whisper, phonemes):
        assert (response.status_code, response.json()["detail"]) == (
            503, "Could not analyze the recording: CUDA out of memory.")
    assert caplog.text.count("CUDA out of memory") >= 3  # each failure is logged with its traceback
    assert services.store.get_pron_word(word_id).level == 3 and attempt_rows(tmp_path) == []


def wait_until(predicate, timeout: float = 3.0) -> bool:
    """Polls every 0.05 s: with TestClient the app loop runs on another thread and background tasks finish on their own."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


def memory_sessions(services) -> list:
    return [s for s in services.brain.sessions if s.system_prompt.startswith(MEMORIES_HEADER)]


def say(ws, times: int = 1) -> None:
    for _ in range(times):
        ws.send_json({"type": "turn", "retry": False, "audio_b64": base64.b64encode(speech_wav()).decode()})
        receive_until(ws, "feedback")


def test_conversation_end_saves_memories_in_the_background(tmp_path):
    services = make_services(tmp_path, ScriptedResponder(memories_replies=['{"memories": ["Le gusta el té."]}']))
    with TestClient(make_app(lambda: services)) as client:
        with client.websocket_connect("/ws/session") as ws:
            ws.send_json({"type": "start", "topic": "tea"})
            receive_until(ws, "reply_audio")
            say(ws, 2)
            ws.send_json({"type": "end"})
            receive_until(ws, "ended")
            assert wait_until(lambda: services.store.list_companion_memories(DEFAULT_CHARACTER_ID))
    [memory] = services.store.list_companion_memories(DEFAULT_CHARACTER_ID)
    assert memory.text == "Le gusta el té."
    assert memory.session_id is not None


def test_disconnect_or_a_new_session_remembers_once(tmp_path):
    services = make_services(tmp_path, ScriptedResponder(memories_replies=[
        '{"memories": ["Vive en Sevilla."]}', '{"memories": ["Tiene un gato."]}']))
    # Under heavy machine load, the memories background task can take over 3 s: wait up to 10 s.
    with TestClient(make_app(lambda: services)) as client:
        with client.websocket_connect("/ws/session") as ws:
            ws.send_json({"type": "start", "topic": "tea"})
            receive_until(ws, "reply_audio")
            say(ws, 2)
        assert wait_until(lambda: len(services.store.list_companion_memories(DEFAULT_CHARACTER_ID)) == 1, timeout=10.0)
        with client.websocket_connect("/ws/session") as ws:
            ws.send_json({"type": "start", "topic": "tea"})
            receive_until(ws, "reply_audio")
            say(ws, 2)
            ws.send_json({"type": "start", "topic": "coffee"})
            receive_until(ws, "reply_audio")
            assert wait_until(lambda: len(services.store.list_companion_memories(DEFAULT_CHARACTER_ID)) == 2, timeout=10.0)
    assert len(memory_sessions(services)) == 2


def test_two_conversations_closing_together_store_no_duplicate_memory(tmp_path, monkeypatch):
    import app.main as main_module
    services = make_services(tmp_path)
    store = services.store

    async def slow_remember(settings, brain, store_, session_id, *, character_id=DEFAULT_CHARACTER_ID,
                            companion_name="Companion", locale=None):
        known = [m.text for m in store_.list_companion_memories(character_id)]
        await asyncio.sleep(0.05)
        return store_.add_companion_memories(character_id, session_id, [t for t in ["Le gusta el té."] if t not in known])

    monkeypatch.setattr(main_module, "remember_conversation", slow_remember)

    async def both():
        await asyncio.gather(
            main_module._remember(services, 1, character_id="maya", companion_name="Maya Brooks"),
            main_module._remember(services, 2, character_id="maya", companion_name="Maya Brooks"),
        )

    asyncio.run(both())
    assert [m.text for m in store.list_companion_memories("maya")] == ["Le gusta el té."]


def test_no_memories_for_one_answer_or_professional_modes(tmp_path):
    services = make_services(tmp_path)
    with TestClient(make_app(lambda: services)) as client:
        with client.websocket_connect("/ws/session") as ws:
            ws.send_json({"type": "start", "topic": "tea"})
            receive_until(ws, "reply_audio")
            say(ws, 1)
            ws.send_json({"type": "end"})
            receive_until(ws, "ended")
        with client.websocket_connect("/ws/session") as ws:
            ws.send_json(INTERVIEW_START)
            receive_until(ws, "reply_audio")
            say(ws, 2)
            ws.send_json({"type": "end"})
            receive_until(ws, "ended")
        time.sleep(0.3)
    assert memory_sessions(services) == []
    assert services.store.list_companion_memories(DEFAULT_CHARACTER_ID) == []


def test_a_failed_memory_request_changes_nothing(tmp_path):
    services = make_services(tmp_path, ScriptedResponder(memories_error=True))
    with TestClient(make_app(lambda: services)) as client:
        with client.websocket_connect("/ws/session") as ws:
            ws.send_json({"type": "start", "topic": "tea"})
            receive_until(ws, "reply_audio")
            say(ws, 2)
            ws.send_json({"type": "end"})
            receive_until(ws, "ended")
            assert wait_until(lambda: len(memory_sessions(services)) == 1)
        time.sleep(0.2)
    assert services.store.list_companion_memories(DEFAULT_CHARACTER_ID) == []


def test_profile_language_round_trip_and_clear(client):
    body = {"target_role": "", "job_description": "", "experience": ""}
    assert client.get("/api/profile").json()["language"] is None
    assert client.put("/api/profile", json={**body, "language": "es"}).json()["language"] == "es"
    assert client.put("/api/profile", json=body).json()["language"] == "es"  # key missing: the stored one is kept
    assert client.put("/api/profile", json={**body, "language": None}).json()["language"] is None


def test_profile_language_without_a_locale_file_is_a_422(client):
    body = {"target_role": "", "job_description": "", "experience": "", "language": "fr"}
    response = client.put("/api/profile", json=body)
    assert response.status_code == 422
    assert response.json()["detail"] == "Language not available."
    assert client.get("/api/profile").json()["language"] is None  # nothing was saved


def test_profile_put_without_language_keeps_a_stored_one_without_a_locale_file(tmp_path):
    # e.g. its locale file was removed after it was chosen: a save that does not touch the language still works
    services = make_services(tmp_path)
    services.store.save_profile(Profile(language="fr"))
    with TestClient(make_app(lambda: services)) as client:
        response = client.put("/api/profile", json={"target_role": "dev", "job_description": "", "experience": ""})
        assert response.status_code == 200
        assert response.json()["language"] == "fr"
        assert response.json()["target_role"] == "dev"
    assert services.store.get_profile().language == "fr"


def test_start_class_sends_the_class_before_the_session(tmp_path):
    from tests.helpers import ready_class_in
    services = make_services(tmp_path)
    class_id = ready_class_in(services.store)[1].id
    with TestClient(make_app(lambda: services)) as client:
        with client.websocket_connect("/ws/session") as ws:
            ws.send_json({"type": "start", "mode": "class", "class": {"id": class_id}})
            kinds = [ws.receive_json()["type"] for _ in range(4)]
    assert kinds == ["class", "session", "reply_text", "reply_audio"]


def test_start_class_that_cannot_be_taught_is_a_spanish_error(tmp_path):
    services = make_services(tmp_path)
    with TestClient(make_app(lambda: services)) as client:
        with client.websocket_connect("/ws/session") as ws:
            ws.send_json({"type": "start", "mode": "class", "class": {"id": 999}})
            assert ws.receive_json() == {"type": "error", "message": "That class does not exist."}


@pytest.mark.parametrize("payload", [{}, {"class": {}}, {"class": {"id": "3"}}, {"class": {"id": True}}])
def test_start_class_without_an_id_is_refused(client, payload):
    with client.websocket_connect("/ws/session") as ws:
        ws.send_json({"type": "start", "mode": "class", **payload})
        assert ws.receive_json() == {"type": "error", "message": "Missing the class you want to open."}


def test_class_session_routes_sections_and_typed_doubts(tmp_path):
    services = make_services(tmp_path)
    class_id = ready_class_in(services.store)[1].id  # make_content: two sections, "Section 0" and "Section 1"
    with TestClient(make_app(lambda: services)) as client:
        with client.websocket_connect("/ws/session") as ws:
            for message in ({"type": "section", "index": 1}, {"type": "ask", "text": "Why?"}):
                ws.send_json(message)
                assert ws.receive_json() == {"type": "error", "message": "Start a session first."}
            ws.send_json({"type": "start", "mode": "class", "class": {"id": class_id}})
            receive_until(ws, "reply_audio")
            for bad in ({"type": "section", "index": "1"}, {"type": "section", "index": True}, {"type": "section"},
                        {"type": "ask", "text": 5}, {"type": "ask"}):
                ws.send_json(bad)
                assert ws.receive_json() == {"type": "error", "message": "Invalid message."}
            ws.send_json({"type": "section", "index": 1})  # no reply: next reply is for the doubt
            ws.send_json({"type": "ask", "text": "How do I read a header?"})
            events = receive_until(ws, "reply_audio")
    assert [e["type"] for e in events] == ["reply_text", "reply_audio"]
    assert services.store.get_class(class_id).section == 1
    instructor = services.brain.sessions[0]
    assert instructor.sent[-1] == "[TYPED] [SECTION 2/2: Section 1] How do I read a header?"
    assert "```ts" in events[0]["text"]  # chat keeps the code; voice does not
    spoken = base64.b64decode(events[1]["audio_b64"]).decode()
    assert spoken == "WAV:Good question. Here is a tiny example: Try it in your project."


# --- Brain selector (/api/brain) ---

def _switchable_services(tmp_path, *, agy_available: bool = True, claude_available: bool = True,
                         initial: str = "agy", responder: ScriptedResponder | None = None):
    services = make_services(tmp_path, responder=responder)
    agy_brain = FakeBrain(responder or ScriptedResponder(), agent_reads=ROUTE_READS)
    claude_brain = FakeBrain(responder or ScriptedResponder(), agent_reads=ROUTE_READS)
    services.brain = SwitchableBrain(
        [
            ProviderSpec("agy", PROVIDER_LABELS["agy"], agy_brain, lambda: agy_available),
            ProviderSpec("claude", PROVIDER_LABELS["claude"], claude_brain, lambda: claude_available),
        ],
        initial=initial,
    )
    return services, agy_brain, claude_brain


def test_get_and_put_brain_provider_switches_models_for_new_sessions_only(tmp_path):
    services, agy_brain, claude_brain = _switchable_services(tmp_path, initial="agy")
    with TestClient(make_app(lambda: services)) as client:
        got = client.get("/api/brain")
        assert got.status_code == 200
        assert got.json() == {
            "provider": "agy",
            "providers": [
                {"id": "agy", "label": PROVIDER_LABELS["agy"], "available": True},
                {"id": "claude", "label": PROVIDER_LABELS["claude"], "available": True},
            ],
        }
        with client.websocket_connect("/ws/session") as ws1:
            ws1.send_json({"type": "start", "topic": "remote work"})
            receive_until(ws1, "reply_audio")
            assert len(agy_brain.sessions) == 2 and len(claude_brain.sessions) == 0
            assert [s.model for s in agy_brain.sessions] == ["gemini-4-hydrogen-low", "gemini-4-carbon-low"]

            switched = client.put("/api/brain", json={"provider": "claude"})
            assert switched.status_code == 200
            assert switched.json()["provider"] == "claude"
            assert services.store.get_brain_provider() == "claude"

            # The open session stays on Antigravity without closing or sending turns to Claude.
            assert all(not s.closed for s in agy_brain.sessions)
            ws1.send_json({"type": "turn", "retry": False, "audio_b64": base64.b64encode(speech_wav()).decode()})
            receive_until(ws1, "feedback")
            assert len(claude_brain.sessions) == 0

            with client.websocket_connect("/ws/session") as ws2:
                ws2.send_json({"type": "start", "topic": "system design"})
                receive_until(ws2, "reply_audio")
                assert len(claude_brain.sessions) == 2
                assert [s.model for s in claude_brain.sessions] == ["claude-haiku-5-5", "sonnet"]
                ws2.send_json({"type": "end"})
                receive_until(ws2, "ended")

            ws1.send_json({"type": "end"})
            receive_until(ws1, "ended")

    with sqlite3.connect(tmp_path / "app.db") as conn:
        rows = conn.execute("SELECT topic, interlocutor_model, coach_model FROM sessions ORDER BY id").fetchall()
    assert rows == [
        ("remote work", "gemini-4-hydrogen-low", "gemini-4-carbon-low"),
        ("system design", "claude-haiku-5-5", "sonnet"),
    ]


def test_put_brain_rejects_unknown_provider_with_422(tmp_path):
    services, _, _ = _switchable_services(tmp_path, initial="agy")
    with TestClient(make_app(lambda: services)) as client:
        response = client.put("/api/brain", json={"provider": "unknown"})
        assert response.status_code == 422
        assert client.get("/api/brain").json()["provider"] == "agy"
    assert services.store.get_brain_provider() is None


def test_put_brain_unavailable_cli_returns_503_without_changing_active_or_db(tmp_path):
    services, _, _ = _switchable_services(tmp_path, initial="agy", agy_available=True, claude_available=False)
    services.store.set_brain_provider("agy")
    with TestClient(make_app(lambda: services)) as client:
        response = client.put("/api/brain", json={"provider": "claude"})
        assert response.status_code == 503
        got = client.get("/api/brain")
        assert got.status_code == 200
        assert got.json()["provider"] == "agy"
        assert next(p for p in got.json()["providers"] if p["id"] == "claude")["available"] is False
    assert services.store.get_brain_provider() == "agy"


def test_put_brain_requires_valid_origin(tmp_path):
    services, _, _ = _switchable_services(tmp_path, initial="agy")
    with TestClient(make_app(lambda: services)) as client:
        response = client.put("/api/brain", json={"provider": "claude"},
                              headers={"Origin": "http://evil.example"})
        assert response.status_code == 403 and response.json()["detail"] == ORIGIN_REFUSED
        assert client.get("/api/brain").json()["provider"] == "agy"
    assert services.store.get_brain_provider() is None


def test_brain_endpoints_handle_non_switchable_brain(tmp_path):
    services = make_services(tmp_path)
    with TestClient(make_app(lambda: services)) as client:
        got = client.get("/api/brain")
        assert got.status_code == 200
        assert got.json() == {
            "provider": "agy",
            "providers": [
                {"id": "agy", "label": PROVIDER_LABELS["agy"], "available": False},
                {"id": "claude", "label": PROVIDER_LABELS["claude"], "available": False},
                {"id": "openai", "label": PROVIDER_LABELS["openai"], "available": False},
            ],
        }
        put = client.put("/api/brain", json={"provider": "claude"})
        assert put.status_code == 503
    assert services.store.get_brain_provider() is None


def test_brain_provider_switches_models_across_rest_and_preparation(tmp_path):
    from app.classes.preparation import STEP_SETUP, run_preparation
    from app.coach.vocabulary import VOCABULARY_REQUEST
    from app.store.courses import NewClass

    base_responder = ScriptedResponder()

    def responder(prompt: str, text: str) -> str:
        if text == VOCABULARY_REQUEST:
            return '{"vocabulary": ["Python"]}'
        return base_responder(prompt, text)

    services, agy_brain, claude_brain = _switchable_services(tmp_path, initial="agy", responder=responder)
    with TestClient(make_app(lambda: services)) as client:
        assert client.post("/api/profile/vocabulary",
                           json={"target_role": "Backend", "job_description": "", "experience": "Python"}).status_code == 200
        assert agy_brain.sessions[-1].model == "gemini-4-hydrogen-low"

        story_id = client.post("/api/stories",
                               json={"category": "achievement", "telling": "Built a fast cache."}).json()["id"]
        assert client.post(f"/api/stories/{story_id}/questions").status_code == 200
        assert agy_brain.sessions[-1].model == "gemini-4-carbon-low"

        course_id = client.post("/api/courses",
                                json={"technology": "nestjs", "knowledge": "controllers"}).json()["id"]
        assert client.post(f"/api/courses/{course_id}/questions").status_code == 200
        assert agy_brain.sessions[-1].model == "gemini-4-carbon-low"

        assert client.put("/api/brain", json={"provider": "claude"}).status_code == 200
        assert client.post("/api/profile/vocabulary",
                           json={"target_role": "Backend", "job_description": "", "experience": "Python"}).status_code == 200
        assert claude_brain.sessions[-1].model == "claude-haiku-5-5"
        assert client.post(f"/api/stories/{story_id}/questions").status_code == 200
        assert claude_brain.sessions[-1].model == "sonnet"
        assert client.post(f"/api/courses/{course_id}/route", json={"answers": ["ok"]}).status_code == 200
        assert claude_brain.agents[-1].model == "sonnet"

        services.store.replace_route(course_id, [NewClass("Only admins", "", "new", (), ())])
        cls_id = services.store.get_course(course_id).classes[0].id
        prep_dir = tmp_path / "classes" / f"{cls_id}-0123abcd"
        prep_dir.mkdir(parents=True)
        services.store.begin_preparation(cls_id, f"{cls_id}-0123abcd", str(prep_dir), STEP_SETUP)

    agy_brain._responder = lambda _prompt, _text: "BLOCKED: stop"
    services.brain.set_provider("agy")
    asyncio.run(run_preparation(services, course_id, cls_id, f"{cls_id}-0123abcd"))
    assert agy_brain.agents[-1].model == "gemini-4-carbon-low"


def test_load_services_wires_switchable_brain_from_store_and_availability(tmp_path, monkeypatch):
    import app.brain.agy_cli as agy_cli
    import app.brain.claude_cli as claude_cli
    import app.main as main_module
    import app.voice.stt as stt_module
    import app.voice.tts as tts_module

    class Stub:
        warning = None
        device = "cpu"

        def __init__(self, *args, **kwargs) -> None:
            pass

        def pronunciations(self, word):
            return []

    monkeypatch.setattr(stt_module, "WhisperTranscriber", Stub)
    monkeypatch.setattr(tts_module, "KokoroSynthesizer", Stub)
    monkeypatch.setattr(main_module, "load_pronouncer", lambda settings, reference=None: (None, []))
    monkeypatch.setattr(agy_cli, "agy_available", lambda: True)
    monkeypatch.setattr(claude_cli, "claude_available", lambda: True)

    Store(tmp_path / "app.db", tmp_path / "audio").set_brain_provider("claude")
    services = main_module.load_services(Settings(data_dir=tmp_path))
    assert isinstance(services.brain, SwitchableBrain)
    assert services.brain.active_provider == "claude"
    assert services.brain_settings().coach_model == "sonnet"


async def test_recover_preparations_sweeps_agy_agents_and_old_sessions(tmp_path):
    from app.classes.preparation import recover_preparations

    services = make_services(tmp_path)
    old_agent = services.settings.agy_cwd / "agents" / "prepare-1-0123abcd"
    recent_agent = services.settings.agy_cwd / "agents" / "route-2-89abcdef"
    old_session = services.settings.agy_cwd / "sessions" / "0123456789abcdef0123456789abcdef"
    recent_session = services.settings.agy_cwd / "sessions" / "fedcba9876543210fedcba9876543210"
    loose_file = services.settings.agy_cwd / "sessions" / "keep.txt"
    for folder in (old_agent, recent_agent, old_session, recent_session):
        folder.mkdir(parents=True)
    loose_file.write_text("x", encoding="utf-8")
    os.utime(old_agent, (0, 0))
    os.utime(old_session, (0, 0))
    os.utime(loose_file, (0, 0))

    await recover_preparations(services)
    await asyncio.gather(*services.background)

    assert not old_agent.exists() and recent_agent.exists()
    assert not old_session.exists() and recent_session.exists()
    assert loose_file.exists()


def test_class_session_uses_active_brain_provider_settings(tmp_path):
    services, agy_brain, claude_brain = _switchable_services(tmp_path, initial="agy")
    class_id = ready_class_in(services.store)[1].id
    with TestClient(make_app(lambda: services)) as client:
        with client.websocket_connect("/ws/session") as ws:
            ws.send_json({"type": "start", "mode": "class", "class": {"id": class_id}})
            receive_until(ws, "reply_audio")
            assert len(agy_brain.sessions) == 2 and len(claude_brain.sessions) == 0
            assert [s.model for s in agy_brain.sessions] == ["gemini-4-hydrogen-low", "gemini-4-carbon-low"]
            ws.send_json({"type": "end"})
            receive_until(ws, "ended")


def test_put_brain_openai_configured_switches_and_unconfigured_returns_503(tmp_path):
    configured_dir = tmp_path / "configured"
    services = make_services(configured_dir)
    services.settings = Settings(
        data_dir=configured_dir,
        openai_base_url="https://api.example.com/v1",
        openai_interlocutor_model="gpt-4.1-mini",
        openai_coach_model="gpt-4.1",
    )
    agy_brain = FakeBrain(ScriptedResponder())
    claude_brain = FakeBrain(ScriptedResponder())
    openai_brain = FakeBrain(ScriptedResponder())
    services.brain = SwitchableBrain(
        [
            ProviderSpec("agy", PROVIDER_LABELS["agy"], agy_brain, lambda: False),
            ProviderSpec("claude", PROVIDER_LABELS["claude"], claude_brain, lambda: True),
            ProviderSpec("openai", PROVIDER_LABELS["openai"], openai_brain, services.settings.openai_available),
        ],
        initial="claude",
    )
    with TestClient(make_app(lambda: services)) as client:
        switched = client.put("/api/brain", json={"provider": "openai"})
        assert switched.status_code == 200
        assert switched.json()["provider"] == "openai"
        assert services.store.get_brain_provider() == "openai"
        effective = services.brain_settings()
        assert effective.interlocutor_model == "gpt-4.1-mini"
        assert effective.coach_model == "gpt-4.1"

    unconfigured_dir = tmp_path / "unconfigured"
    services_unavail = make_services(unconfigured_dir)
    services_unavail.store.set_brain_provider("claude")
    services_unavail.brain = SwitchableBrain(
        [
            ProviderSpec("agy", PROVIDER_LABELS["agy"], FakeBrain(ScriptedResponder()), lambda: False),
            ProviderSpec("claude", PROVIDER_LABELS["claude"], FakeBrain(ScriptedResponder()), lambda: True),
            ProviderSpec("openai", PROVIDER_LABELS["openai"], FakeBrain(ScriptedResponder()),
                         services_unavail.settings.openai_available),
        ],
        initial="claude",
    )
    with TestClient(make_app(lambda: services_unavail)) as client:
        res = client.put("/api/brain", json={"provider": "openai"})
        assert res.status_code == 503
        assert "not available or not configured" in res.json()["detail"]
        assert client.get("/api/brain").json()["provider"] == "claude"
    assert services_unavail.store.get_brain_provider() == "claude"


def test_load_services_auto_selects_openai_when_clis_unavailable(tmp_path, monkeypatch):
    import app.brain.agy_cli as agy_cli
    import app.brain.claude_cli as claude_cli
    import app.main as main_module
    import app.voice.stt as stt_module
    import app.voice.tts as tts_module

    class Stub:
        warning = None
        device = "cpu"

        def __init__(self, *args, **kwargs) -> None:
            pass

        def pronunciations(self, word):
            return []

    monkeypatch.setattr(stt_module, "WhisperTranscriber", Stub)
    monkeypatch.setattr(tts_module, "KokoroSynthesizer", Stub)
    monkeypatch.setattr(main_module, "load_pronouncer", lambda settings, reference=None: (None, []))
    monkeypatch.setattr(agy_cli, "agy_available", lambda: False)
    monkeypatch.setattr(claude_cli, "claude_available", lambda: False)

    services = main_module.load_services(
        Settings(
            data_dir=tmp_path,
            openai_base_url="https://api.example.com/v1",
            openai_api_key="sk-test",
            openai_interlocutor_model="gpt-4.1-mini",
            openai_coach_model="gpt-4.1",
        )
    )
    assert isinstance(services.brain, SwitchableBrain)
    assert services.brain.active_provider == "openai"
    assert services.brain.status()["providers"] == [
        {"id": "agy", "label": PROVIDER_LABELS["agy"], "available": False},
        {"id": "claude", "label": PROVIDER_LABELS["claude"], "available": False},
        {"id": "openai", "label": PROVIDER_LABELS["openai"], "available": True},
    ]
    effective = services.brain_settings()
    assert effective.interlocutor_model == "gpt-4.1-mini"
    assert effective.coach_model == "gpt-4.1"


async def test_recover_preparations_and_evaluations_sweep_openai_agents(tmp_path):
    from app.classes.evaluation import recover_evaluations
    from app.classes.preparation import recover_preparations

    services = make_services(tmp_path)
    agents_root = services.settings.openai_cwd / "agents"
    old_prep = agents_root / "prepare-1-0123abcd"
    recent_prep = agents_root / "route-2-89abcdef"
    loose_file = agents_root / "keep.txt"
    for folder in (old_prep, recent_prep):
        folder.mkdir(parents=True)
    loose_file.write_text("x", encoding="utf-8")
    os.utime(old_prep, (0, 0))
    os.utime(loose_file, (0, 0))

    await recover_preparations(services)
    await asyncio.gather(*services.background)

    assert not old_prep.exists()
    assert recent_prep.exists()
    assert loose_file.exists()

    old_eval = agents_root / "eval-3-0123abcd"
    recent_eval = agents_root / "eval-4-89abcdef"
    old_eval.mkdir(parents=True)
    recent_eval.mkdir(parents=True)
    os.utime(old_eval, (0, 0))

    await recover_evaluations(services)

    assert not old_eval.exists()
    assert recent_eval.exists()
    assert loose_file.exists()
