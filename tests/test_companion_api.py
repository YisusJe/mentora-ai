import asyncio
import base64
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.coach import avatar, lines
from app.coach.bond import DEFAULT_CHARACTER_PATH, load_bond
from app.coach.character import CharacterPack, load_character_voices
from app.companion_api import MEMORY_NOT_FOUND, MODEL_MISSING
from app.main import initial_voice
from app.store.db import Profile
from app.voice.style import VoiceStyle
from tests.helpers import (
    FAKE_VISEMES,
    FakeTTS,
    ScriptedResponder,
    approved_story,
    make_app,
    make_services,
    ready_class_in,
    speech_wav,
)

FOREIGN = {"Origin": "http://evil.example"}
NEUTRAL_KNOBS = {"pitch": 0.0, "timbre": 0.0, "expressiveness": 1.0, "pauses": 0.0}
MAYA_KNOBS = {"pitch": 2.5, "timbre": 10.0, "expressiveness": 1.2, "pauses": 0.35}
SAMPLE_AVATAR_YAML = """faces:
  neutral: {}
  happy: {expressions: {happy: 0.8}}
modes:
  conversation: [neutral, happy]
  professional: [neutral]
moves:
  nod: nod.fbx
  waving: waving.fbx
idles: [idle.fbx]
"""
CUSTOM_CHARACTER_YAML = """name: "Sam Rivera"
short_name: "Sam"
description:
  en: "Direct, cheerful backend engineer."
  es: "Ingeniero backend directo y alegre."
whisper_names: ["Sam", "Rivera"]
bond_hint:
  en: "Rapport grows with every session."
  es: "La confianza crece en cada sesión."
conversation_rules: "- Keep things light and practical."
voice:
  default_voice: bf_emma
  sample: "Hi, I'm Sam! Let's practice."
  speed_min: 0.85
  speed_max: 1.15
  ranges:
    pitch: [-3, 3]
    timbre: [0, 15]
    expressiveness: [0.8, 1.5]
    pauses: [0, 0.8]
  defaults: {speed: 1.05, pitch: -1.0, timbre: 5, expressiveness: 1.1, pauses: 0.2}
  question_tags:
    words: [okay, right]
    rise: 3
    stretch: 1.1
  candidates:
    - {id: bf_emma, label: {en: "Emma (British)", es: "Emma (británica)"}}
    - {id: af_bella, label: "Bella"}
  deliveries:
    happy: {speed: 1.05, pitch: 0.5, expressiveness: 1.1}
affection: {start: 50, study_gain: 10, high_from: 100, high_gain: 5, miss_step: 5, miss_max: 15}
moods:
  - id: steady
    label: {en: "steady", es: "constante"}
    from: 0
    face: neutral
    tone: cool
    prompt: "Steady and helpful."
stages:
  - id: peers
    label: {en: "peers", es: "compañeros"}
    at: 0
    prompt: "Friendly peers."
"""
CUSTOM_LINES_YAML = """greetings:
  steady:
    - {text: "Hey, I'm Sam! Ready?", face: neutral}
reactions:
  steady:
    ok:
      - {text: "Clean and clear.", face: happy}
      - {text: "Great work!", face: neutral}
    fail:
      - {text: "Try that one again.", face: neutral}
    unclear:
      - {text: "Missed that, repeat?", face: neutral}
professional:
  ok:
    - {text: "Clear.", face: neutral}
  fail:
    - {text: "Please try again.", face: neutral}
  unclear:
    - {text: "Repeat please.", face: neutral}
"""


def write_pack(
    root: Path,
    cid: str,
    *,
    character_yaml: str | None = CUSTOM_CHARACTER_YAML,
    lines_yaml: str | None = CUSTOM_LINES_YAML,
    persona_md: str | None = "You are Sam Rivera.",
    avatar_yaml: str | None = None,
    with_vrm: bool = False,
) -> Path:
    pack_dir = root / cid
    pack_dir.mkdir(parents=True, exist_ok=True)
    if character_yaml is not None:
        (pack_dir / "character.yaml").write_text(character_yaml, encoding="utf-8")
    if lines_yaml is not None:
        (pack_dir / "lines.yaml").write_text(lines_yaml, encoding="utf-8")
    if persona_md is not None:
        (pack_dir / "persona.md").write_text(persona_md, encoding="utf-8")
    if avatar_yaml is not None:
        (pack_dir / "avatar.yaml").write_text(avatar_yaml, encoding="utf-8")
    if with_vrm:
        (pack_dir / "avatar.vrm").write_bytes(b"glTF-test")
    return pack_dir


def make_client(tmp_path, tts=None, responder=None, *, local_packs=None):
    services = make_services(tmp_path, responder=responder, tts=tts)
    for cid, kwargs in (local_packs or {}).items():
        write_pack(services.settings.local_characters_dir, cid, **kwargs)
    return TestClient(make_app(lambda: services)), services


def wait_until(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return bool(predicate())


def receive_until(ws, target_type):
    seen = []
    while True:
        event = ws.receive_json()
        seen.append(event)
        if event["type"] == target_type:
            return seen


def say(ws, count):
    wav_b64 = base64.b64encode(speech_wav()).decode("ascii")
    for _ in range(count):
        ws.send_json({"type": "turn", "audio_b64": wav_b64})
        receive_until(ws, "reply_audio")


def test_get_characters_lists_maya_and_local_packs_and_put_character_switches_voice_and_state(tmp_path):
    client, services = make_client(tmp_path, local_packs={"sam": {"with_vrm": True}})
    services.last_companion_line = "Previous line"
    with client:
        listed = client.get("/api/characters").json()
        assert listed["active"] == "maya"
        ids = [c["id"] for c in listed["characters"]]
        assert ids == ["maya", "sam"]
        assert listed["characters"][0]["source"] == "builtin"
        assert listed["characters"][1]["source"] == "local"
        assert listed["characters"][1]["has_avatar"] is True

        switched = client.put("/api/character", json={"character_id": "sam"})
        assert switched.status_code == 200
        body = switched.json()
        assert body["active"] == "sam"
        assert services.character_id == "sam"
        assert services.store.get_character_id() == "sam"
        assert services.last_companion_line is None
        assert (services.tts.voice, services.tts.speed) == ("bf_emma", 1.05)
        assert services.tts.style.knobs() == {"pitch": -1.0, "timbre": 5.0, "expressiveness": 1.1, "pauses": 0.2}

        status = client.get("/api/companion").json()
        assert status["id"] == "sam" and status["name"] == "Sam Rivera"
        assert status["mood"]["tone"] == "cool" and status["greeting"]["text"] == "Hey, I'm Sam! Ready?"
        assert client.get("/api/avatar/config").json()["character_id"] == "sam"


def test_put_character_rolls_back_on_tts_failure(tmp_path):
    client, services = make_client(tmp_path, tts=FakeTTS(fail_voices={"bf_emma"}), local_packs={"sam": {}})
    services.last_companion_line = "Keep me"
    with client:
        failed = client.put("/api/character", json={"character_id": "sam"})
        assert failed.status_code == 503
        assert failed.json()["detail"].startswith("Could not load that voice")
        assert services.character_id == "maya"
        assert services.store.get_character_id() is None
        assert services.last_companion_line == "Keep me"
        assert services.tts.voice == "af_heart"


def test_broken_character_degrades_at_startup_and_blocks_switch(tmp_path):
    client, services = make_client(
        tmp_path,
        local_packs={"broken": {"character_yaml": "name: [", "lines_yaml": None, "persona_md": None}},
    )
    # Startup fallback when saved/env points to broken pack: degrades cleanly to neutral voice.
    broken_dir = services.settings.local_characters_dir / "broken"
    broken_pack = CharacterPack("broken", broken_dir, "local")
    assert initial_voice(services.store, services.settings, broken_pack) == ("af_heart", 1.0, VoiceStyle())

    with client:
        listed = client.get("/api/characters").json()
        broken_entry = next(c for c in listed["characters"] if c["id"] == "broken")
        assert broken_entry["error"] and broken_entry["error"].startswith("character.yaml:")

        res = client.put("/api/character", json={"character_id": "broken"})
        assert res.status_code == 422
        assert "Character pack error:" in res.json()["detail"]
        assert services.character_id == "maya"

        # If broken pack is somehow active, /api/companion degrades cleanly with error.
        services.character_id = "broken"
        status = client.get("/api/companion")
        assert status.status_code == 200
        data = status.json()
        assert data["mood"] is None and data["stage"] is None and data["greeting"] is None
        assert data["error"].startswith("character.yaml:")


def test_missing_persona_fails_only_free_conversation(tmp_path):
    client, services = make_client(tmp_path, local_packs={"nopersona": {"persona_md": None}})
    services.store.save_profile(Profile("Backend Dev", "", "", "Alex"))
    story = approved_story(services.store)
    _course, cls = ready_class_in(services.store)
    with client:
        assert client.put("/api/character", json={"character_id": "nopersona"}).status_code == 200
        # Free conversation fails with a clear error event.
        with client.websocket_connect("/ws/session") as ws:
            ws.send_json({"type": "start", "mode": "conversation", "topic": "tea"})
            err = ws.receive_json()
            assert err["type"] == "error" and "persona.md" in err["message"]
        # Interview, lesson, story, and class all still start cleanly without persona.md.
        with client.websocket_connect("/ws/session") as ws:
            ws.send_json({"type": "start", "mode": "interview", "interview": {"persona": "recruiter", "kind": "mixed", "questions": 3}})
            events = receive_until(ws, "reply_audio")
            assert any(e["type"] == "session" for e in events)
        with client.websocket_connect("/ws/session") as ws:
            ws.send_json({"type": "start", "mode": "lesson", "lesson": {"id": "star"}})
            events = receive_until(ws, "reply_audio")
            assert any(e["type"] == "session" for e in events)
        with client.websocket_connect("/ws/session") as ws:
            ws.send_json({"type": "start", "mode": "story", "story": {"id": story.id}})
            events = receive_until(ws, "reply_audio")
            assert any(e["type"] == "session" for e in events)
        with client.websocket_connect("/ws/session") as ws:
            ws.send_json({"type": "start", "mode": "class", "class": {"id": cls.id}})
            events = receive_until(ws, "reply_audio")
            assert any(e["type"] == "session" for e in events)


def test_delete_memory_cannot_cross_character_boundary(tmp_path):
    client, services = make_client(tmp_path, local_packs={"sam": {}})
    [maya_mem] = services.store.add_companion_memories("maya", None, ["Maya memory"])
    [sam_mem] = services.store.add_companion_memories("sam", None, ["Sam memory"])
    with client:
        assert client.delete(f"/api/companion/memories/{sam_mem.id}").status_code == 404
        assert [m.id for m in services.store.list_companion_memories("sam")] == [sam_mem.id]
        assert client.put("/api/character", json={"character_id": "sam"}).status_code == 200
        assert client.delete(f"/api/companion/memories/{maya_mem.id}").status_code == 404
        assert [m.id for m in services.store.list_companion_memories("maya")] == [maya_mem.id]
        assert client.delete(f"/api/companion/memories/{sam_mem.id}").status_code == 204
        assert services.store.list_companion_memories("sam") == []


def test_companion_api_rejects_traversal_and_symlink_escape(tmp_path, monkeypatch):
    client, services = make_client(
        tmp_path,
        local_packs={"sam": {"avatar_yaml": SAMPLE_AVATAR_YAML, "with_vrm": True}},
    )
    sam_dir = services.settings.local_characters_dir / "sam"
    anim_dir = sam_dir / "animations"
    anim_dir.mkdir(parents=True)
    secret = tmp_path / "secret.bin"
    secret.write_bytes(b"SECRET")
    nod_path = anim_dir / "nod.fbx"
    nod_path.write_bytes(b"nod-fbx")

    with client:
        # Invalid character IDs rejected with 422; unknown valid ID returns 404.
        for bad_id in ("../maya", "Sam", "a/b", "a\\b", "1abc", "", "x" * 40):
            assert client.put("/api/character", json={"character_id": bad_id}).status_code == 422, bad_id
        assert client.put("/api/character", json={"character_id": "missing"}).status_code == 404

        # Foreign Origin rejected with 403 on all mutating companion endpoints.
        assert client.put("/api/character", json={"character_id": "sam"}, headers=FOREIGN).status_code == 403
        assert client.put("/api/companion/voice", json={"voice": "af_bella", "speed": 1.0}, headers=FOREIGN).status_code == 403
        [mem] = services.store.add_companion_memories("maya", None, ["Keep"])
        assert client.delete(f"/api/companion/memories/{mem.id}", headers=FOREIGN).status_code == 403

        # Switch to sam and verify traversal / symlink escapes return 404.
        assert client.put("/api/character", json={"character_id": "sam"}).status_code == 200
        assert client.get("/api/avatar/animations/..%2F..%2Fsecret.bin").status_code == 404
        assert client.get("/api/avatar/animations/waving.fbx").status_code == 404

        real_is_symlink = Path.is_symlink

        def fake_is_symlink(self: Path) -> bool:
            if self in (sam_dir / "avatar.vrm", nod_path):
                return True
            return real_is_symlink(self)

        monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)
        assert client.get("/api/avatar/model").status_code == 404
        assert client.get("/api/avatar/animations/nod.fbx").status_code == 404
        cfg = client.get("/api/avatar/config").json()
        assert cfg["model"] is False
        assert cfg["moves"] == {}


def test_session_memories_saved_to_session_character_not_switched_character(tmp_path, monkeypatch):
    import app.main as main_module

    services = make_services(
        tmp_path,
        responder=ScriptedResponder(memories_replies=['{"memories": ["Likes green tea."]}']),
    )
    write_pack(services.settings.local_characters_dir, "sam")
    orig_remember = main_module.remember_conversation
    seen: list[tuple[str, str]] = []

    async def delayed_remember(settings, brain, store, session_id, *, character_id, companion_name, locale=None):
        seen.append((character_id, companion_name))
        await asyncio.sleep(0.1)
        return await orig_remember(
            settings, brain, store, session_id,
            character_id=character_id, companion_name=companion_name, locale=locale,
        )

    import asyncio
    monkeypatch.setattr(main_module, "remember_conversation", delayed_remember)

    with TestClient(make_app(lambda: services)) as client:
        with client.websocket_connect("/ws/session") as ws:
            ws.send_json({"type": "start", "mode": "conversation", "topic": "tea"})
            receive_until(ws, "reply_audio")
            say(ws, 2)
            ws.send_json({"type": "end"})
            receive_until(ws, "ended")
        # Immediately switch to sam while maya's background memory task is still in flight.
        assert client.put("/api/character", json={"character_id": "sam"}).status_code == 200
        assert wait_until(lambda: len(services.store.list_companion_memories("maya")) == 1, timeout=5.0)

    assert seen == [("maya", "Maya Brooks")]
    assert services.store.list_companion_memories("sam") == []
    assert [m.text for m in services.store.list_companion_memories("maya")] == ["Likes green tea."]


def test_avatar_model_is_404_without_file_and_served_with_it(tmp_path):
    client, services = make_client(tmp_path, local_packs={"sam": {}})
    sam_dir = services.settings.local_characters_dir / "sam"
    with client:
        assert client.put("/api/character", json={"character_id": "sam"}).status_code == 200
        missing = client.get("/api/avatar/model")
        assert missing.status_code == 404 and missing.json()["detail"] == MODEL_MISSING
        (sam_dir / "avatar.vrm").write_bytes(b"glTF-test")
        served = client.get("/api/avatar/model")
        assert served.status_code == 200 and served.content == b"glTF-test"
        assert served.headers["cache-control"] == "no-cache"
        assert client.get("/api/avatar/config").json()["model"] is True


def test_missing_avatar_yaml_returns_neutral_without_error(tmp_path):
    client, _services = make_client(tmp_path, local_packs={"sam": {"avatar_yaml": None}})
    with client:
        assert client.put("/api/character", json={"character_id": "sam"}).status_code == 200
        config = client.get("/api/avatar/config").json()
    assert config["character_id"] == "sam"
    assert config["faces"] == {
        "neutral": {"expressions": {}, "morphs": {}, "eyes_closed": False, "tongue": False, "while_speaking": None}
    }
    assert config["moves"] == {} and config["idles"] == []
    assert "error" not in config


def test_avatar_config_lists_only_existing_animations(tmp_path):
    client, services = make_client(tmp_path, local_packs={"sam": {"avatar_yaml": SAMPLE_AVATAR_YAML}})
    folder = services.settings.local_characters_dir / "sam" / "animations"
    folder.mkdir(parents=True)
    (folder / "nod.fbx").write_bytes(b"nod-fbx")
    (folder / "idle.fbx").write_bytes(b"idle-fbx")
    (folder / "secret.fbx").write_bytes(b"secret")
    with client:
        assert client.put("/api/character", json={"character_id": "sam"}).status_code == 200
        config = client.get("/api/avatar/config").json()
        assert config["moves"] == {"nod": "/api/avatar/animations/nod.fbx"}
        assert config["idles"] == ["/api/avatar/animations/idle.fbx"]
        clip = client.get("/api/avatar/animations/nod.fbx")
        assert clip.status_code == 200 and clip.content == b"nod-fbx"
        assert clip.headers["cache-control"] == "no-cache"
        assert client.get("/api/avatar/animations/secret.fbx").status_code == 404
        assert client.get("/api/avatar/animations/waving.fbx").status_code == 404


def test_broken_avatar_yaml_keeps_neutral_with_reason(tmp_path):
    client, _services = make_client(tmp_path, local_packs={"sam": {"avatar_yaml": "faces: [", "with_vrm": True}})
    with client:
        assert client.put("/api/character", json={"character_id": "sam"}).status_code == 200
        config = client.get("/api/avatar/config").json()
    assert config["model"] is True
    assert config["faces"] == {
        "neutral": {"expressions": {}, "morphs": {}, "eyes_closed": False, "tongue": False, "while_speaking": None}
    }
    assert config["moves"] == {} and config["idles"] == []
    assert config["error"].startswith("avatar.yaml:")


def test_put_voice_applies_and_saves_per_character(tmp_path):
    client, services = make_client(tmp_path)
    with client:
        assert client.get("/api/companion/voices").json()["current"] == {"voice": "af_heart", "speed": 1.0, **NEUTRAL_KNOBS}
        res = client.put("/api/companion/voice", json={"voice": "af_bella", "speed": 1.1, **MAYA_KNOBS})
        assert res.status_code == 200 and res.json() == {"voice": "af_bella", "speed": 1.1, **MAYA_KNOBS}
        assert (services.tts.voice, services.tts.speed) == ("af_bella", 1.1)
        assert services.tts.style == load_character_voices(DEFAULT_CHARACTER_PATH).style(MAYA_KNOBS)
        assert services.store.get_companion_voice("maya") == ("af_bella", 1.1)
        assert services.store.get_companion_knobs("maya") == MAYA_KNOBS

        # Omitted knobs remain unchanged.
        res2 = client.put("/api/companion/voice", json={"voice": "af_sky", "speed": 1.0})
        assert res2.status_code == 200 and res2.json() == {"voice": "af_sky", "speed": 1.0, **MAYA_KNOBS}
        assert services.store.get_companion_knobs("maya") == MAYA_KNOBS


def test_put_voice_validation_and_rollback(tmp_path):
    client, services = make_client(tmp_path, tts=FakeTTS(fail_voices={"af_sky"}))
    with client:
        for wrong in ({"pitch": 20.0}, {"timbre": -1.0}, {"expressiveness": 0.0}, {"pauses": 5.0}):
            assert client.put("/api/companion/voice", json={"voice": "af_bella", "speed": 1.0, **wrong}).status_code == 422
        for wrong in ({"pitch": True}, {"speed": True}, {"pauses": False}):
            assert client.put("/api/companion/voice", json={"voice": "af_bella", "speed": 1.0, **wrong}).status_code == 422
        assert client.put("/api/companion/voice", json={"voice": "xx_evil", "speed": 1.0}).status_code == 422
        assert client.put("/api/companion/voice", json={"voice": "af_bella", "speed": 1.5}).status_code == 422
        failed = client.put("/api/companion/voice", json={"voice": "af_sky", "speed": 1.0})
        assert failed.status_code == 503
        assert failed.json()["detail"].startswith("Could not load that voice")
        assert services.store.get_companion_voice("maya") is None and services.tts.voice == "af_heart"

        # If character.yaml narrowed a range after saving, omitted out-of-range saved values stay valid until changed.
        services.tts.style = VoiceStyle(pitch=20.0)
        res = client.put("/api/companion/voice", json={"voice": "af_bella", "speed": 1.0, "timbre": 10.0})
        assert res.status_code == 200
        assert services.store.get_companion_knobs("maya") == {**NEUTRAL_KNOBS, "pitch": 20.0, "timbre": 10.0}


def test_tts_and_companion_say(tmp_path):
    client, services = make_client(tmp_path, tts=FakeTTS(fail_voices={"af_sky"}))
    delivery = load_character_voices(DEFAULT_CHARACTER_PATH).delivery("happy")
    with client:
        assert client.get("/api/tts", params={"text": "hi", "voice": "af_bella", "speed": 1.1}).status_code == 200
        assert services.tts.calls[-1] == ("af_bella", 1.1)
        assert client.get("/api/tts", params={"text": "hi", "voice": "xx_evil"}).status_code == 422
        assert client.get("/api/tts", params={"text": "hi", "speed": 3}).status_code == 422
        assert client.get("/api/tts", params={"text": "hi", "pitch": 3, "pauses": 0.5}).status_code == 200
        assert services.tts.styles[-1] == load_character_voices(DEFAULT_CHARACTER_PATH).style(
            {**NEUTRAL_KNOBS, "pitch": 3.0, "pauses": 0.5}
        )
        assert client.get("/api/tts", params={"text": "hi", "voice": "af_sky"}).status_code == 503

        said_res = client.get("/api/companion/say", params={"text": "Yay!", "face": "happy"})
        assert said_res.status_code == 200
        said = said_res.json()
        assert said["mime"] == "audio/wav" and base64.b64decode(said["audio_b64"]) == b"WAV:Yay!"
        assert said["visemes"] == [list(seg) for seg in FAKE_VISEMES]
        assert services.tts.timed_calls[-1] == delivery.apply(1.0, VoiceStyle())
        assert client.get("/api/companion/say", params={"text": "hi", "face": "nope"}).status_code == 200
        assert services.tts.timed_calls[-1] == (1.0, VoiceStyle())
        assert services.tts.timed_voices[-1] == "af_heart"
        assert client.get("/api/companion/say", params={"text": "  "}).status_code == 422

        services.tts.fail_timed = True
        assert client.get("/api/companion/say", params={"text": "hi"}).status_code == 503


def test_companion_status_new_user_high_affection_and_broken_lines(tmp_path):
    client, services = make_client(tmp_path, local_packs={"sam": {"lines_yaml": "greetings: ["}})
    with client:
        data = client.get("/api/companion").json()
        greetings = lines.load_companion_lines([m.id for m in load_bond(DEFAULT_CHARACTER_PATH).moods]).greetings["friendly"]
        assert (data["id"], data["name"]) == ("maya", "Maya Brooks")
        assert (data["streak"], data["studied_days"], data["days_away"], data["affection"]) == (0, 0, 0, 50)
        assert data["mood"] == {"id": "friendly", "label": "friendly", "face": "neutral", "tone": "amber"}
        assert data["stage"] == {
            "id": "new_acquaintances",
            "label": "just met",
            "conversations": 0,
            "next_at": 3,
            "by_affection": False,
            "base_label": "just met",
            "affection_from": None,
        }
        assert data["affection_max"] == 200 and data["avatar"] is True and "error" not in data
        assert data["greeting"] in [{"text": g.text, "face": g.face} for g in greetings]

        word = services.store.add_pron_word("very", "/v/", "/v/", [], None, None, None)
        for n in range(-19, 1):
            day = datetime.combine(date.today() + timedelta(days=n), datetime.min.time()).replace(hour=12)
            services.store.record_pron_attempt(word.id, True, "practice", "/v/", [], now=day)
        session_id = services.store.create_session("conversation", "", "haiku", "sonnet")
        for _ in range(4):
            services.store.add_turn(session_id, 1, "q", "a", None)
        high = client.get("/api/companion").json()
        assert (high["affection"], high["mood"]["id"], high["mood"]["tone"]) == (170, "in_sync", "rose")
        assert high["stage"]["conversations"] == 1 and high["stage"]["id"] == "new_acquaintances"

        # Broken lines.yaml keeps mood/stage and adds error.
        assert client.put("/api/character", json={"character_id": "sam"}).status_code == 200
        no_greeting = client.get("/api/companion").json()
        assert no_greeting["greeting"] is None and no_greeting["error"].startswith("lines.yaml:")


def test_companion_and_voices_follow_request_locale(tmp_path):
    client, services = make_client(tmp_path, tts=FakeTTS(fail_voices={"af_sky"}))
    with client:
        word = services.store.add_pron_word("very", "/v/", "/v/", [], None, None, None)
        for delta in (-1, 0):
            day = datetime.combine(date.today() + timedelta(days=delta), datetime.min.time()).replace(hour=12)
            services.store.record_pron_attempt(word.id, True, "practice", "/v/", [], now=day)

        en_status = client.get("/api/companion").json()
        assert en_status["mood"]["label"] == "friendly"
        assert en_status["stage"]["label"] == "just met"
        en_voices = client.get("/api/companion/voices").json()
        assert {"id": "bf_lily", "label": "Lily (British)"} in en_voices["candidates"]
        assert client.delete("/api/companion/memories/999").json()["detail"] == MEMORY_NOT_FOUND
        assert client.put("/api/companion/voice", json={"voice": "xx_evil", "speed": 1.0}).json()["detail"] == (
            "That voice, speed, or adjustment is not among those in character.yaml."
        )

        es_headers = {"Accept-Language": "es-ES"}
        es_status = client.get("/api/companion", headers=es_headers).json()
        assert es_status["mood"]["label"] == "amigable"
        assert es_status["stage"]["label"] == "recién conocidos"
        es_voices = client.get("/api/companion/voices", headers=es_headers).json()
        assert {"id": "bf_lily", "label": "Lily (británica)"} in es_voices["candidates"]
        assert client.delete("/api/companion/memories/999", headers=es_headers).json()["detail"] == "Ese recuerdo no existe."

        services.store.save_profile(Profile("", "", "", "", language="es"))
        en_headers = {"Accept-Language": "en-US"}
        assert client.get("/api/companion", headers=en_headers).json()["mood"]["label"] == "amigable"
        assert client.put(
            "/api/companion/voice", json={"voice": "xx_evil", "speed": 1.0}, headers=en_headers
        ).json()["detail"] == "Esa voz, esa velocidad o esos ajustes no están entre los de character.yaml."
        assert client.put(
            "/api/companion/voice", json={"voice": "af_sky", "speed": 1.0}, headers=en_headers
        ).json()["detail"].startswith("No se pudo cargar esa voz:")


def test_concurrent_put_voice_and_put_character_are_serialized(tmp_path):
    entered_bella = threading.Event()
    release_bella = threading.Event()
    saw_sam_during_bella = threading.Event()

    class BlockingTTS(FakeTTS):
        def set_voice(self, voice: str, speed: float, style: VoiceStyle | None = None) -> None:
            if voice == "af_bella":
                entered_bella.set()
                release_bella.wait(timeout=5.0)
            elif voice == "bf_emma" and entered_bella.is_set() and not release_bella.is_set():
                saw_sam_during_bella.set()
            super().set_voice(voice, speed, style)

    services = make_services(tmp_path, tts=BlockingTTS())
    write_pack(services.settings.local_characters_dir, "sam")
    app = make_app(lambda: services)

    async def run():
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
                voice_task = asyncio.create_task(
                    ac.put("/api/companion/voice", json={"voice": "af_bella", "speed": 1.1})
                )
                assert await asyncio.to_thread(entered_bella.wait, 2.0)
                switch_task = asyncio.create_task(
                    ac.put("/api/character", json={"character_id": "sam"})
                )
                await asyncio.sleep(0.1)
                release_bella.set()
                voice_res, switch_res = await asyncio.gather(voice_task, switch_task)
                return voice_res, switch_res

    voice_res, switch_res = asyncio.run(run())
    assert voice_res.status_code == 200
    assert switch_res.status_code == 200
    assert not saw_sam_during_bella.is_set()
    assert services.character_id == "sam"
    assert services.store.get_companion_voice("maya") == ("af_bella", 1.1)
    assert services.store.get_companion_voice("sam") is None
    assert (services.tts.voice, services.tts.speed) == ("bf_emma", 1.05)


def test_sqlite_failure_rolls_back_tts_on_switch_and_voice_update(tmp_path, monkeypatch):
    services = make_services(tmp_path)
    write_pack(services.settings.local_characters_dir, "sam")
    initial_style = VoiceStyle(pitch=1.5, timbre=5.0, expressiveness=1.1, pauses=0.2)
    services.tts.set_voice("af_heart", 0.95, initial_style)
    services.last_companion_line = "Keep me"

    def fail_set_character(_cid: str) -> None:
        raise sqlite3.OperationalError("disk full")

    def fail_set_voice(*_args, **_kwargs) -> None:
        raise sqlite3.OperationalError("disk full")

    with TestClient(make_app(lambda: services), raise_server_exceptions=False) as client:
        monkeypatch.setattr(services.store, "set_character_id", fail_set_character)
        res = client.put("/api/character", json={"character_id": "sam"})
        assert res.status_code == 500
        assert services.character_id == "maya"
        assert services.last_companion_line == "Keep me"
        assert (services.tts.voice, services.tts.speed, services.tts.style) == ("af_heart", 0.95, initial_style)

        monkeypatch.setattr(services.store, "set_companion_voice", fail_set_voice)
        res2 = client.put("/api/companion/voice", json={"voice": "af_bella", "speed": 1.1, **MAYA_KNOBS})
        assert res2.status_code == 500
        assert (services.tts.voice, services.tts.speed, services.tts.style) == ("af_heart", 0.95, initial_style)


def test_removed_active_pack_fails_closed_without_falling_back_to_maya(tmp_path):
    client, services = make_client(tmp_path, local_packs={"sam": {}})
    sam_yaml = services.settings.local_characters_dir / "sam" / "character.yaml"
    with client:
        assert client.put("/api/character", json={"character_id": "sam"}).status_code == 200
        sam_yaml.unlink()

        status = client.get("/api/companion")
        assert status.status_code == 200
        data = status.json()
        assert data["id"] == "sam"
        assert data["mood"] is None and data["stage"] is None and data["greeting"] is None
        assert data["error"].startswith("character.yaml:")

        voice_res = client.put("/api/companion/voice", json={"voice": "af_heart", "speed": 1.0})
        assert voice_res.status_code == 500
        assert services.store.get_companion_voice("sam") is None
        assert services.tts.voice == "bf_emma"

        avatar_cfg = client.get("/api/avatar/config").json()
        assert avatar_cfg["character_id"] == "sam"
        assert avatar_cfg["model"] is False
        assert avatar_cfg["moves"] == {}


def test_invalid_utf8_preserves_yaml_filename_prefix(tmp_path):
    bad_avatar = tmp_path / "avatar.yaml"
    bad_char = tmp_path / "character.yaml"
    bad_lines = tmp_path / "lines.yaml"
    for path in (bad_avatar, bad_char, bad_lines):
        path.write_bytes(b"\xff\xfe")

    with pytest.raises(ValueError, match=r"^avatar\.yaml:"):
        avatar.load_avatar_config(bad_avatar)
    with pytest.raises(ValueError, match=r"^character\.yaml:"):
        load_bond(bad_char)
    with pytest.raises(ValueError, match=r"^lines\.yaml:"):
        lines.load_companion_lines(["friendly"], bad_lines)


def test_put_character_rejects_invalid_bond_and_lists_error(tmp_path):
    moods_block = (
        "moods:\n"
        "  - id: steady\n"
        "    label: {en: \"steady\", es: \"constante\"}\n"
        "    from: 0\n"
        "    face: neutral\n"
        "    tone: cool\n"
        "    prompt: \"Steady and helpful.\""
    )
    empty_moods_yaml = CUSTOM_CHARACTER_YAML.replace(moods_block, "moods: []")
    bad_tone_yaml = CUSTOM_CHARACTER_YAML.replace("tone: cool", "tone: neon")
    assert empty_moods_yaml != CUSTOM_CHARACTER_YAML
    assert bad_tone_yaml != CUSTOM_CHARACTER_YAML

    client, services = make_client(
        tmp_path,
        local_packs={
            "emptymoods": {"character_yaml": empty_moods_yaml},
            "badtone": {"character_yaml": bad_tone_yaml},
        },
    )
    with client:
        listed = client.get("/api/characters").json()
        by_id = {c["id"]: c for c in listed["characters"]}
        assert by_id["emptymoods"]["error"] is not None
        assert by_id["emptymoods"]["error"].startswith("character.yaml:")
        assert by_id["badtone"]["error"] is not None
        assert by_id["badtone"]["error"].startswith("character.yaml:")

        for bad_id in ("emptymoods", "badtone"):
            res = client.put("/api/character", json={"character_id": bad_id})
            assert res.status_code == 422
            assert services.character_id == "maya"
            assert services.store.get_character_id() is None


def test_deep_character_yaml_and_unhashable_avatar_degrade_without_500(tmp_path):
    unhashable_avatar = (
        "faces:\n"
        "  neutral: {}\n"
        "modes:\n"
        "  conversation: [neutral, {a: 1}]\n"
        "  professional: [neutral]\n"
    )
    client, _services = make_client(
        tmp_path,
        local_packs={
            "deep": {"character_yaml": "[" * 1200 + "]" * 1200},
            "unhash": {"avatar_yaml": unhashable_avatar},
        },
    )
    with client:
        listed = client.get("/api/characters")
        assert listed.status_code == 200
        by_id = {c["id"]: c for c in listed.json()["characters"]}
        assert by_id["deep"]["error"] is not None
        assert by_id["deep"]["error"].startswith("character.yaml:")

        assert client.put("/api/character", json={"character_id": "unhash"}).status_code == 200
        cfg = client.get("/api/avatar/config")
        assert cfg.status_code == 200
        body = cfg.json()
        assert body["character_id"] == "unhash"
        assert list(body["faces"]) == ["neutral"]
        assert body["error"].startswith("avatar.yaml:")


def test_voice_endpoints_include_character_id_and_reject_stale_save(tmp_path):
    client, services = make_client(tmp_path, local_packs={"sam": {}})
    with client:
        assert client.get("/api/companion/voices").json()["character_id"] == "maya"
        assert client.put("/api/character", json={"character_id": "sam"}).status_code == 200
        assert client.get("/api/companion/voices").json()["character_id"] == "sam"

        en_res = client.put(
            "/api/companion/voice",
            json={"character_id": "maya", "voice": "af_heart", "speed": 1.0},
            headers={"Accept-Language": "en"},
        )
        assert en_res.status_code == 409
        assert "changed" in en_res.json()["detail"].lower()

        es_res = client.put(
            "/api/companion/voice",
            json={"character_id": "maya", "voice": "af_heart", "speed": 1.0},
            headers={"Accept-Language": "es"},
        )
        assert es_res.status_code == 409
        assert "cambió" in es_res.json()["detail"].lower()

        assert services.store.get_companion_voice("sam") is None
        assert services.tts.voice == "bf_emma"


def test_concurrent_switch_keeps_voices_tts_and_say_consistent(tmp_path):
    entered_sam = threading.Event()
    release_sam = threading.Event()

    class GatedTTS(FakeTTS):
        def set_voice(self, voice: str, speed: float, style: VoiceStyle | None = None) -> None:
            super().set_voice(voice, speed, style)
            if voice == "bf_emma":
                entered_sam.set()
                release_sam.wait(timeout=5.0)

    services = make_services(tmp_path, tts=GatedTTS())
    write_pack(services.settings.local_characters_dir, "sam")
    app = make_app(lambda: services)

    async def run():
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
                switch_task = asyncio.create_task(ac.put("/api/character", json={"character_id": "sam"}))
                assert await asyncio.to_thread(entered_sam.wait, 2.0)
                voices_task = asyncio.create_task(ac.get("/api/companion/voices"))
                tts_task = asyncio.create_task(ac.get("/api/tts", params={"text": "hello", "speed": 1.0}))
                say_task = asyncio.create_task(ac.get("/api/companion/say", params={"text": "hi", "face": "happy"}))
                await asyncio.sleep(0.1)
                release_sam.set()
                return await asyncio.gather(switch_task, voices_task, tts_task, say_task)

    switch_res, voices_res, tts_res, say_res = asyncio.run(run())
    assert switch_res.status_code == 200
    assert voices_res.status_code == 200
    voices_data = voices_res.json()
    assert voices_data["character_id"] == "sam"
    assert voices_data["current"]["voice"] == "bf_emma"
    assert "bf_emma" in [c["id"] for c in voices_data["candidates"]]
    assert tts_res.status_code == 200
    assert say_res.status_code == 200
    assert services.tts.timed_voices[-1] == "bf_emma"


def test_delete_memory_huge_id_returns_404_not_500(tmp_path):
    client, _services = make_client(tmp_path)
    with client:
        res = client.delete("/api/companion/memories/999999999999999999999999999999")
        assert res.status_code == 404
        assert res.json()["detail"] == MEMORY_NOT_FOUND
