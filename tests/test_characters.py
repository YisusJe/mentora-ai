"""Tests for the built-in Maya Brooks character pack and verified CC0 VRM."""
from __future__ import annotations

import json
import os
import struct
from pathlib import Path

import pytest
import yaml

from app.coach.avatar import load_avatar_config
from app.coach.bond import DEFAULT_MOOD_TONE, MOOD_TONES, Mood, load_bond
from app.coach.lines import load_companion_lines
from app.coach.character import (
    CHARACTER_ID_RE,
    DEFAULT_CHARACTER_ID,
    MAX_YAML_BYTES,
    CharacterMeta,
    CharacterPack,
    CharacterSummary,
    CharacterVoices,
    Delivery,
    VoiceOption,
    discover_characters,
    find_character,
    is_valid_character_id,
    load_character_meta,
    load_character_voices,
    resolve_initial_character,
    resolve_voice_choice,
    summarize_character,
)
from app.config import Settings, load_settings
from app.voice.style import VoiceStyle

REPO_ROOT = Path(__file__).resolve().parent.parent
MAYA_DIR = REPO_ROOT / "characters" / "maya"
MAX_VRM_BYTES = 16 * 1024 * 1024
VALID_TONES = ("cool", "slate", "amber", "coral", "rose", "magenta", "crimson")
VRM0_TO_VRM1_EXPRESSIONS = {
    "neutral": "neutral",
    "a": "aa",
    "i": "ih",
    "u": "ou",
    "e": "ee",
    "o": "oh",
    "blink": "blink",
    "blink_l": "blinkLeft",
    "blink_r": "blinkRight",
    "angry": "angry",
    "fun": "relaxed",
    "joy": "happy",
    "sorrow": "sad",
}


def _read_glb_json(vrm_path: Path) -> tuple[bytes, int, dict]:
    raw = vrm_path.read_bytes()
    assert len(raw) >= 20, "VRM file too short to contain a glTF header"
    magic, version, total_length = struct.unpack("<4sII", raw[:12])
    assert version == 2, f"Expected glTF version 2, got {version}"
    assert total_length == len(raw), "glTF header length does not match file size"
    chunk_len, chunk_type = struct.unpack("<II", raw[12:20])
    assert chunk_type == 0x4E4F534A, "First glTF chunk must be JSON"
    gltf = json.loads(raw[20 : 20 + chunk_len].decode("utf-8"))
    return magic, len(raw), gltf


def _vrm_expressions_and_morphs(gltf: dict) -> tuple[set[str], set[str]]:
    extensions = gltf.get("extensions", {})
    expressions: set[str] = set()
    if "VRM" in extensions:
        for group in extensions["VRM"].get("blendShapeMaster", {}).get("blendShapeGroups", []):
            preset = (group.get("presetName") or "").lower()
            name = group.get("name") or ""
            if preset in VRM0_TO_VRM1_EXPRESSIONS:
                expressions.add(VRM0_TO_VRM1_EXPRESSIONS[preset])
            elif name:
                expressions.add(name)
    elif "VRMC_vrm" in extensions:
        preset_map = extensions["VRMC_vrm"].get("expressions", {}).get("preset", {})
        custom_map = extensions["VRMC_vrm"].get("expressions", {}).get("custom", {})
        expressions.update(preset_map.keys())
        expressions.update(custom_map.keys())

    morph_targets: set[str] = set()
    for mesh in gltf.get("meshes", []):
        mesh_names = mesh.get("extras", {}).get("targetNames")
        if isinstance(mesh_names, list):
            morph_targets.update(name for name in mesh_names if isinstance(name, str))
        for prim in mesh.get("primitives", []):
            prim_names = prim.get("extras", {}).get("targetNames")
            if isinstance(prim_names, list):
                morph_targets.update(name for name in prim_names if isinstance(name, str))
    return expressions, morph_targets


def _assert_bilingual_str(value: object, where: str) -> None:
    assert isinstance(value, dict), f"{where} must be a {{en, es}} mapping"
    for lang in ("en", "es"):
        text = value.get(lang)
        assert isinstance(text, str) and text.strip(), f"{where}.{lang} must be a non-empty string"


def test_maya_vrm_is_valid_gltf_under_size_limit_with_cc0_metadata() -> None:
    vrm_path = MAYA_DIR / "avatar.vrm"
    assert vrm_path.is_file(), "characters/maya/avatar.vrm must exist"

    magic, size, gltf = _read_glb_json(vrm_path)
    assert magic == b"glTF"
    assert size <= MAX_VRM_BYTES

    extensions = gltf.get("extensions", {})
    if "VRM" in extensions:
        vrm0 = extensions["VRM"]
        meta = vrm0.get("meta", {})
        assert meta.get("licenseName") == "CC0"
        bones = {
            entry.get("bone")
            for entry in vrm0.get("humanoid", {}).get("humanBones", [])
            if isinstance(entry, dict)
        }
        assert {"head", "hips"} <= bones
        presets = {
            (group.get("presetName") or "").lower()
            for group in vrm0.get("blendShapeMaster", {}).get("blendShapeGroups", [])
        }
        assert {"a", "i", "u", "e", "o", "blink"} <= presets
    elif "VRMC_vrm" in extensions:
        vrm1 = extensions["VRMC_vrm"]
        meta = vrm1.get("meta", {})
        license_url = (meta.get("licenseUrl") or "").lower()
        assert "creativecommons.org/publicdomain/zero/1.0" in license_url
        bones = set(vrm1.get("humanoid", {}).get("humanBones", {}).keys())
        assert {"head", "hips"} <= bones
        presets = set(vrm1.get("expressions", {}).get("preset", {}).keys())
        assert {"aa", "ih", "ou", "ee", "oh", "blink"} <= presets
    else:
        raise AssertionError("VRM metadata must use VRM (0.x) or VRMC_vrm (1.0)")


def test_maya_pack_files_are_complete_bilingual_and_aligned_with_vrm() -> None:
    for filename in ("character.yaml", "persona.md", "lines.yaml", "avatar.yaml", "LICENSE.txt"):
        assert (MAYA_DIR / filename).is_file(), f"Missing {filename} in characters/maya/"

    char_data = yaml.safe_load((MAYA_DIR / "character.yaml").read_text(encoding="utf-8"))
    assert char_data["name"] == "Maya Brooks"
    assert char_data["short_name"] == "Maya"
    _assert_bilingual_str(char_data.get("description"), "description")
    _assert_bilingual_str(char_data.get("bond_hint"), "bond_hint")

    moods = char_data.get("moods", [])
    assert [m["id"] for m in moods] == [
        "rusty",
        "catching_up",
        "friendly",
        "enthusiastic",
        "in_sync",
    ]
    for mood in moods:
        assert mood.get("tone") in VALID_TONES
        assert "stage" not in mood
        _assert_bilingual_str(mood.get("label"), f"moods.{mood['id']}.label")

    stages = char_data.get("stages", [])
    assert [s["id"] for s in stages] == [
        "new_acquaintances",
        "practice_partners",
        "friends",
        "good_friends",
        "trusted_friends",
    ]
    for stage in stages:
        _assert_bilingual_str(stage.get("label"), f"stages.{stage['id']}.label")

    persona_text = (MAYA_DIR / "persona.md").read_text(encoding="utf-8")
    assert persona_text.strip()
    assert "$" not in persona_text

    avatar_cfg = load_avatar_config(MAYA_DIR / "avatar.yaml")
    assert "neutral" in avatar_cfg.conversation_faces
    assert "neutral" in avatar_cfg.professional_faces
    assert "kiss" not in avatar_cfg.faces
    assert all(not face.tongue for face in avatar_cfg.faces.values())

    for mood in moods:
        assert mood["face"] in avatar_cfg.faces
    for face_id in char_data.get("voice", {}).get("deliveries", {}):
        assert face_id in avatar_cfg.faces

    lines_data = yaml.safe_load((MAYA_DIR / "lines.yaml").read_text(encoding="utf-8"))
    mood_ids = [m["id"] for m in moods]
    assert set(lines_data["greetings"].keys()) == set(mood_ids)
    assert set(lines_data["reactions"].keys()) == set(mood_ids)

    conv_faces = set(avatar_cfg.conversation_faces)
    prof_faces = set(avatar_cfg.professional_faces)
    for mood_id in mood_ids:
        greetings = lines_data["greetings"][mood_id]
        assert len(greetings) >= 3
        for item in greetings:
            assert len(item["text"].split()) <= 10
            assert item["face"] in conv_faces
        for verdict in ("ok", "fail", "unclear"):
            bucket = lines_data["reactions"][mood_id][verdict]
            assert len(bucket) >= 3
            for item in bucket:
                assert len(item["text"].split()) <= 10
                assert item["face"] in conv_faces

    for verdict in ("ok", "fail", "unclear"):
        bucket = lines_data["professional"][verdict]
        assert len(bucket) >= 3
        for item in bucket:
            assert len(item["text"].split()) <= 10
            assert item["face"] in prof_faces

    _, _, gltf = _read_glb_json(MAYA_DIR / "avatar.vrm")
    vrm_expressions, vrm_morph_targets = _vrm_expressions_and_morphs(gltf)
    for face_id, face in avatar_cfg.faces.items():
        for expr_name in face.expressions:
            assert expr_name in vrm_expressions, (
                f"Face {face_id!r} references missing VRM expression {expr_name!r}"
            )
        for morph_suffix in face.morphs:
            assert any(name.endswith(morph_suffix) for name in vrm_morph_targets), (
                f"Face {face_id!r} references missing VRM morph suffix {morph_suffix!r}"
            )


_MINIMAL_VOICE_BOND_YAML = """voice:
  sample: "Hi, let's practice."
  speed_min: 0.85
  speed_max: 1.15
  ranges:
    pitch: [-3, 3]
    timbre: [0, 15]
    expressiveness: [0.8, 1.5]
    pauses: [0, 0.8]
  defaults: {speed: 1.0, pitch: 0.0, timbre: 0, expressiveness: 1.0, pauses: 0.2}
  candidates:
    - {id: af_heart, label: "Heart"}
affection: {start: 50, study_gain: 10, high_from: 100, high_gain: 5, miss_step: 5, miss_max: 15}
moods:
  - {id: steady, label: "Steady", from: 0, face: neutral, tone: amber, prompt: "Steady."}
stages:
  - {id: peers, label: "Peers", at: 0, prompt: "Peers."}
"""


def _write_minimal_pack(
    root: Path,
    char_id: str,
    *,
    name: str = "Sample Partner",
    description: object = "Friendly English partner.",
    extra_yaml: str = _MINIMAL_VOICE_BOND_YAML,
    persona: str | None = "You are a helpful practice partner.",
    avatar: bool = False,
) -> Path:
    pack_dir = root / char_id
    pack_dir.mkdir(parents=True, exist_ok=True)
    yaml_lines = [
        f"name: {json.dumps(name)}",
        f"description: {json.dumps(description)}",
    ]
    if extra_yaml:
        yaml_lines.append(extra_yaml.rstrip())
    (pack_dir / "character.yaml").write_text("\n".join(yaml_lines) + "\n", encoding="utf-8")
    if persona is not None:
        (pack_dir / "persona.md").write_text(persona, encoding="utf-8")
    if avatar:
        (pack_dir / "avatar.vrm").write_bytes(b"glTF")
    return pack_dir


def test_discover_characters_ordering_and_local_override(tmp_path: Path) -> None:
    builtin_dir = tmp_path / "builtin"
    local_dir = tmp_path / "local"
    _write_minimal_pack(builtin_dir, "zeta", name="Zeta Builtin")
    _write_minimal_pack(builtin_dir, "beta", name="Beta Builtin")
    _write_minimal_pack(builtin_dir, "maya", name="Maya Builtin", avatar=True)

    _write_minimal_pack(local_dir, "alpha", name="Alpha Local")
    _write_minimal_pack(local_dir, "beta", name="Beta Local Override", avatar=True)
    _write_minimal_pack(local_dir, "broken", name="Broken Pack")
    (local_dir / "broken" / "character.yaml").write_text("name: [\n", encoding="utf-8")
    (local_dir / "Bad_ID").mkdir(parents=True)
    (local_dir / "Bad_ID" / "character.yaml").write_text("name: Bad\n", encoding="utf-8")
    (local_dir / "no_yaml").mkdir(parents=True)
    (local_dir / "file_entry").write_text("not a dir", encoding="utf-8")

    assert is_valid_character_id("maya")
    assert is_valid_character_id("a_1-b")
    assert not is_valid_character_id("")
    assert not is_valid_character_id("Maya")
    assert not is_valid_character_id("1abc")
    assert not is_valid_character_id("a" * 33)
    assert not is_valid_character_id("../maya")
    assert CHARACTER_ID_RE.match("a" * 32)

    discovered = discover_characters(builtin_dir, local_dir)
    assert [p.id for p in discovered] == ["maya", "beta", "zeta", "alpha", "broken"]
    by_id = {p.id: p for p in discovered}
    assert by_id["maya"].source == "builtin"
    assert by_id["beta"].source == "local"
    assert by_id["beta"].root == local_dir / "beta"
    assert by_id["zeta"].source == "builtin"
    assert by_id["alpha"].source == "local"
    assert by_id["broken"].source == "local"

    found = find_character("beta", builtin_dir, local_dir)
    assert found is not None and found.source == "local" and found.root == local_dir / "beta"
    assert find_character("../beta", builtin_dir, local_dir) is None
    assert find_character("unknown", builtin_dir, local_dir) is None

    summary_ok = summarize_character(by_id["beta"])
    assert summary_ok == CharacterSummary(
        id="beta",
        name="Beta Local Override",
        description="Friendly English partner.",
        has_avatar=True,
        source="local",
        error=None,
    )
    summary_broken = summarize_character(by_id["broken"])
    assert summary_broken.id == "broken"
    assert summary_broken.name == "broken"
    assert summary_broken.error and summary_broken.error.startswith("character.yaml:")

    assert discover_characters(tmp_path / "missing_a", tmp_path / "missing_b") == []


def test_discover_and_resolve_reject_traversal_and_symlinks(tmp_path: Path) -> None:
    builtin_dir = tmp_path / "builtin"
    local_dir = tmp_path / "local"
    outside = tmp_path / "outside"
    _write_minimal_pack(builtin_dir, "maya", name="Maya", avatar=True)
    _write_minimal_pack(outside, "escaped", name="Escaped", avatar=True)
    (outside / "animations").mkdir(exist_ok=True)
    (outside / "animations" / "wave.vrma").write_bytes(b"clip")

    # Symlink tests (guarded where OS privileges restrict symlinks).
    symlink_supported = True
    try:
        (builtin_dir / "sym_pack").symlink_to(outside / "escaped", target_is_directory=True)
    except (OSError, NotImplementedError):
        symlink_supported = False

    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(outside / "escaped"), str(builtin_dir / "junc_pack"))

    discovered_ids = [p.id for p in discover_characters(builtin_dir, local_dir)]
    assert discovered_ids == ["maya"]

    maya_pack = find_character("maya", builtin_dir, local_dir)
    assert maya_pack is not None
    assert maya_pack.has_avatar() is True
    assert maya_pack.read_persona() == "You are a helpful practice partner."
    assert maya_pack.character_yaml == maya_pack.root / "character.yaml"
    assert maya_pack.persona_md == maya_pack.root / "persona.md"
    assert maya_pack.lines_yaml == maya_pack.root / "lines.yaml"
    assert maya_pack.avatar_yaml == maya_pack.root / "avatar.yaml"
    assert maya_pack.avatar_vrm == maya_pack.root / "avatar.vrm"
    assert maya_pack.animations_dir == maya_pack.root / "animations"

    assert maya_pack.safe_path("../outside/escaped/character.yaml") is None
    assert maya_pack.safe_path("missing.txt") is None
    assert maya_pack.safe_path("avatar.vrm\x00.txt") is None
    assert maya_pack.safe_path("animations/idle.vrma:stream") is None
    assert maya_pack.safe_path("character.yaml::$DATA") is None
    assert maya_pack.safe_animation_path("../wave.vrma") is None
    assert maya_pack.safe_animation_path("sub/wave.vrma") is None
    assert maya_pack.safe_animation_path("sub\\wave.vrma") is None
    assert maya_pack.safe_animation_path("idle.vrma\x00.txt") is None
    assert maya_pack.safe_animation_path("idle.vrma:stream") is None
    assert maya_pack.safe_animation_path("idle.vrma.") is None
    assert maya_pack.safe_animation_path("idle.vrma ") is None
    assert CharacterPack("bad", Path("bad\x00dir"), "local").has_avatar() is False

    (maya_pack.root / "animations").mkdir()
    (maya_pack.root / "animations" / "idle.vrma").write_bytes(b"ok")
    assert maya_pack.safe_animation_path("idle.vrma") is not None

    if os.name == "nt":
        import _winapi

        _write_minimal_pack(local_dir, "junc_anim", name="Junc Anim")
        _winapi.CreateJunction(str(outside / "animations"), str(local_dir / "junc_anim" / "animations"))
        junc_pack = CharacterPack("junc_anim", local_dir / "junc_anim", "local")
        assert junc_pack.safe_animation_path("wave.vrma") is None
        junc_root_pack = CharacterPack("junc_pack", builtin_dir / "junc_pack", "builtin")
        assert junc_root_pack.has_avatar() is False
        with pytest.raises(ValueError, match="persona\\.md:"):
            junc_root_pack.read_persona()

    if symlink_supported:
        sym_yaml_pack = local_dir / "sym_yaml"
        sym_yaml_pack.mkdir(parents=True)
        (sym_yaml_pack / "character.yaml").symlink_to(outside / "escaped" / "character.yaml")
        assert find_character("sym_yaml", builtin_dir, local_dir) is None

        (maya_pack.root / "avatar.vrm").unlink()
        (maya_pack.root / "avatar.vrm").symlink_to(outside / "escaped" / "avatar.vrm")
        assert maya_pack.has_avatar() is False

    # Missing, empty, and invalid UTF-8 persona.md raise ValueError.
    no_persona = CharacterPack("no_p", _write_minimal_pack(local_dir, "no_p", persona=None), "local")
    with pytest.raises(ValueError, match="persona\\.md:"):
        no_persona.read_persona()
    empty_persona = CharacterPack("empty_p", _write_minimal_pack(local_dir, "empty_p", persona="   \n"), "local")
    with pytest.raises(ValueError, match="persona\\.md:"):
        empty_persona.read_persona()
    bad_utf8 = _write_minimal_pack(local_dir, "bad_utf8", persona="ok")
    (bad_utf8 / "persona.md").write_bytes(b"\xff\xfe")
    with pytest.raises(ValueError, match="persona\\.md:"):
        CharacterPack("bad_utf8", bad_utf8, "local").read_persona()


def test_resolve_initial_character_precedence_and_keeps_broken_active_pack(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    builtin_dir = tmp_path / "builtin"
    local_dir = tmp_path / "local"
    _write_minimal_pack(builtin_dir, "maya", name="Maya")
    _write_minimal_pack(local_dir, "alpha", name="Alpha")
    _write_minimal_pack(local_dir, "broken", name="Broken")
    (local_dir / "broken" / "character.yaml").write_text("not: [valid\n", encoding="utf-8")

    discovered = discover_characters(builtin_dir, local_dir)
    assert resolve_initial_character("maya", "alpha", True, discovered) == "alpha"
    with caplog.at_level("WARNING"):
        assert resolve_initial_character("alpha", "missing", True, discovered) == "alpha"
    assert "missing" in caplog.text
    assert resolve_initial_character("alpha", "maya", False, discovered) == "alpha"
    assert resolve_initial_character("missing", "alpha", False, discovered) == DEFAULT_CHARACTER_ID
    assert resolve_initial_character("broken", "maya", False, discovered) == "broken"
    assert resolve_initial_character("maya", "broken", True, discovered) == "broken"

    no_maya = [p for p in discovered if p.id != DEFAULT_CHARACTER_ID]
    assert resolve_initial_character(None, DEFAULT_CHARACTER_ID, False, no_maya) == no_maya[0].id

    with pytest.raises(RuntimeError, match="No character packs found"):
        resolve_initial_character(None, DEFAULT_CHARACTER_ID, False, [])


def test_voice_precedence_and_cross_character_isolation(tmp_path: Path) -> None:
    meta_en = load_character_meta(MAYA_DIR / "character.yaml", locale="en")
    meta_es = load_character_meta(MAYA_DIR / "character.yaml", locale="es")
    assert meta_en.name == "Maya Brooks"
    assert meta_en.short_name == "Maya"
    assert meta_en.whisper_names == ("Maya", "Brooks")
    assert meta_en.bond_hint and meta_es.bond_hint and meta_en.bond_hint != meta_es.bond_hint
    assert meta_en.description != meta_es.description
    assert "guilt" in meta_en.conversation_rules

    minimal_yaml = tmp_path / "character.yaml"
    minimal_yaml.write_text('name: "Alex Rivera"\ndescription: "Peer engineer."\n', encoding="utf-8")
    minimal_meta = load_character_meta(minimal_yaml)
    assert minimal_meta == CharacterMeta(
        name="Alex Rivera",
        short_name="Alex",
        description="Peer engineer.",
        whisper_names=("Alex", "Rivera"),
        bond_hint=None,
        conversation_rules="",
    )

    bad_meta = tmp_path / "bad_meta.yaml"
    bad_meta.write_text('name: ""\ndescription: "x"\n', encoding="utf-8")
    with pytest.raises(ValueError, match=r"^character\.yaml:"):
        load_character_meta(bad_meta)

    maya_voices = load_character_voices(MAYA_DIR / "character.yaml", locale="en")
    assert isinstance(maya_voices, CharacterVoices)
    assert maya_voices.default_voice == "af_heart"
    assert maya_voices.allows("af_bella", 1.0)
    assert maya_voices.allows_knobs({"pitch": 0.0, "timbre": 0.0, "expressiveness": 1.0, "pauses": 0.25})
    assert isinstance(maya_voices.delivery("happy"), Delivery)

    # default_voice validation: must match _VOICE_RE and belong to candidates.
    char_yaml_text = (MAYA_DIR / "character.yaml").read_text(encoding="utf-8")
    bad_default = tmp_path / "bad_default_voice.yaml"
    bad_default.write_text(char_yaml_text.replace("default_voice: af_heart", "default_voice: af_missing"), encoding="utf-8")
    with pytest.raises(ValueError, match=r"^character\.yaml:"):
        load_character_voices(bad_default)

    bad_voice_nl = tmp_path / "bad_voice_nl.yaml"
    bad_voice_nl.write_text(char_yaml_text.replace("- {id: af_heart, label: \"Heart\"}", '- {id: "af_heart\\n", label: "Heart"}'), encoding="utf-8")
    with pytest.raises(ValueError, match=r"^character\.yaml:"):
        load_character_voices(bad_voice_nl)

    bad_face_nl = tmp_path / "bad_face_nl.yaml"
    bad_face_nl.write_text(char_yaml_text.replace("    happy: ", '    "happy\\n": '), encoding="utf-8")
    with pytest.raises(ValueError, match=r"^character\.yaml:"):
        load_character_voices(bad_face_nl)

    # Voice resolution precedence: saved_voice > explicit env > voices.default_voice > settings.tts_voice.
    custom_voices = CharacterVoices(
        candidates=(VoiceOption("af_nova", "Nova"), VoiceOption("bf_emma", "Emma")),
        sample="Hello there.",
        speed_min=0.8,
        speed_max=1.2,
        ranges={"pitch": (-4.0, 6.0), "timbre": (0.0, 25.0), "expressiveness": (0.8, 1.6), "pauses": (0.0, 1.0)},
        default_speed=1.05,
        defaults={"pitch": 1.0, "timbre": 2.0, "expressiveness": 1.1, "pauses": 0.2},
        default_voice="af_nova",
    )
    settings_default = load_settings({})
    settings_explicit = load_settings({"COACH_TTS_VOICE": "bf_emma"})
    assert settings_default.tts_voice_explicit is False
    assert settings_explicit.tts_voice_explicit is True

    v1, s1, st1 = resolve_voice_choice(("af_bella", 1.15), None, custom_voices, settings_explicit)
    assert (v1, s1) == ("af_bella", 1.15)
    assert st1 == VoiceStyle(pitch=1.0, timbre=2.0, expressiveness=1.1, pauses=0.2)

    v2, s2, _ = resolve_voice_choice(None, None, custom_voices, settings_explicit)
    assert (v2, s2) == ("bf_emma", 1.05)

    v3, s3, _ = resolve_voice_choice(None, None, custom_voices, settings_default)
    assert (v3, s3) == ("af_nova", 1.05)

    no_default_voices = CharacterVoices(
        candidates=custom_voices.candidates,
        sample=custom_voices.sample,
        speed_min=custom_voices.speed_min,
        speed_max=custom_voices.speed_max,
        ranges=custom_voices.ranges,
        default_speed=1.0,
        defaults=custom_voices.defaults,
        default_voice=None,
    )
    v4, s4, _ = resolve_voice_choice(None, None, no_default_voices, settings_default)
    assert (v4, s4) == ("af_heart", 1.0)

    v5, s5, st5 = resolve_voice_choice(None, None, None, settings_default)
    assert (v5, s5, st5) == ("af_heart", 1.0, VoiceStyle())

    # Mood.tone validation and default.
    assert DEFAULT_MOOD_TONE == "amber"
    assert MOOD_TONES == ("cool", "slate", "amber", "coral", "rose", "magenta", "crimson")
    assert Mood("m", "M", 0, "neutral", "Prompt").tone == DEFAULT_MOOD_TONE
    maya_bond = load_bond(MAYA_DIR / "character.yaml")
    assert [m.tone for m in maya_bond.moods] == ["cool", "slate", "amber", "coral", "rose"]

    no_tone_yaml = tmp_path / "no_tone.yaml"
    no_tone_yaml.write_text(
        "affection: {start: 50, study_gain: 10, miss_step: 5, miss_max: 20, high_from: 100, high_gain: 5}\n"
        "moods:\n"
        "  - {id: steady, label: 'Steady', from: 0, face: neutral, prompt: 'Keep steady.'}\n"
        "stages:\n"
        "  - {id: start, label: 'Start', at: 0, prompt: 'Start.'}\n",
        encoding="utf-8",
    )
    assert load_bond(no_tone_yaml).moods[0].tone == DEFAULT_MOOD_TONE

    bad_tone_yaml = tmp_path / "bad_tone.yaml"
    bad_tone_yaml.write_text(
        "affection: {start: 50, study_gain: 10, miss_step: 5, miss_max: 20, high_from: 100, high_gain: 5}\n"
        "moods:\n"
        "  - {id: steady, label: 'Steady', from: 0, face: neutral, tone: neon, prompt: 'Keep steady.'}\n"
        "stages:\n"
        "  - {id: start, label: 'Start', at: 0, prompt: 'Start.'}\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="steady") as exc_info:
        load_bond(bad_tone_yaml)
    assert "neon" in str(exc_info.value)

    # Settings character env vars.
    s_env = load_settings({
        "COACH_DATA_DIR": str(tmp_path / "data"),
        "COACH_CHARACTERS_DIR": str(tmp_path / "chars"),
        "COACH_CHARACTER": " alex ",
        "COACH_TTS_VOICE": "   ",
    })
    assert isinstance(s_env, Settings)
    assert s_env.characters_dir == tmp_path / "chars"
    assert s_env.local_characters_dir == tmp_path / "data" / "characters"
    assert s_env.character == "alex"
    assert s_env.character_explicit is True
    assert s_env.tts_voice == "af_heart"
    assert s_env.tts_voice_explicit is False

    s_empty_char = load_settings({"COACH_CHARACTER": "   "})
    assert s_empty_char.character == "maya"
    assert s_empty_char.character_explicit is False


def test_summarize_character_validates_voice_and_bond(tmp_path: Path) -> None:
    base = yaml.safe_load((MAYA_DIR / "character.yaml").read_text(encoding="utf-8"))
    cases = {
        "bad_voice": lambda d: d.__setitem__("voice", {}),
        "bad_affection": lambda d: d.__setitem__("affection", {}),
        "bad_moods": lambda d: d.__setitem__("moods", []),
        "bad_tone": lambda d: d["moods"][0].__setitem__("tone", "neon"),
        "bad_stages": lambda d: d.__setitem__("stages", []),
    }
    for cid, mutate in cases.items():
        data = yaml.safe_load(yaml.safe_dump(base, allow_unicode=True))
        mutate(data)
        pack_dir = tmp_path / cid
        pack_dir.mkdir()
        (pack_dir / "character.yaml").write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
        summary = summarize_character(CharacterPack(cid, pack_dir, "local"))
        assert summary.error is not None, cid
        assert summary.error.startswith("character.yaml:"), cid


@pytest.mark.parametrize("bad_char", ["\n", "\r", "\x00"])
def test_load_character_meta_rejects_control_characters(tmp_path: Path, bad_char: str) -> None:
    def write_meta(filename: str, payload: dict) -> Path:
        path = tmp_path / filename
        lines = [f"{key}: {json.dumps(val)}" for key, val in payload.items()]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    bad_name = write_meta("bad_name.yaml", {"name": f"Maya{bad_char}Brooks", "description": "Partner."})
    with pytest.raises(ValueError, match="control characters"):
        load_character_meta(bad_name)

    bad_short = write_meta(
        "bad_short.yaml",
        {"name": "Maya Brooks", "short_name": f"Ma{bad_char}ya", "description": "Partner."},
    )
    with pytest.raises(ValueError, match="control characters"):
        load_character_meta(bad_short)

    bad_whisper = write_meta(
        "bad_whisper.yaml",
        {"name": "Maya Brooks", "description": "Partner.", "whisper_names": ["Maya", f"Bro{bad_char}oks"]},
    )
    with pytest.raises(ValueError, match="control characters"):
        load_character_meta(bad_whisper)


def test_yaml_loaders_reject_deep_nesting_and_oversized_files(tmp_path: Path) -> None:
    deep_text = "[" * 1200 + "]" * 1200
    deep_dir = tmp_path / "deep"
    deep_dir.mkdir()
    deep_char = deep_dir / "character.yaml"
    deep_lines = deep_dir / "lines.yaml"
    deep_avatar = deep_dir / "avatar.yaml"
    for path in (deep_char, deep_lines, deep_avatar):
        path.write_text(deep_text, encoding="utf-8")

    with pytest.raises(ValueError, match=r"^character\.yaml:"):
        load_character_meta(deep_char)
    with pytest.raises(ValueError, match=r"^character\.yaml:"):
        load_bond(deep_char)
    with pytest.raises(ValueError, match=r"^lines\.yaml:"):
        load_companion_lines(["friendly"], deep_lines)
    with pytest.raises(ValueError, match=r"^avatar\.yaml:"):
        load_avatar_config(deep_avatar)

    summary = summarize_character(CharacterPack("deep", deep_dir, "local"))
    assert summary.error is not None and summary.error.startswith("character.yaml:")

    big_text = "x: " + ("a" * (MAX_YAML_BYTES + 64))
    big_dir = tmp_path / "big"
    big_dir.mkdir()
    big_char = big_dir / "character.yaml"
    big_lines = big_dir / "lines.yaml"
    big_avatar = big_dir / "avatar.yaml"
    for path in (big_char, big_lines, big_avatar):
        path.write_text(big_text, encoding="utf-8")

    with pytest.raises(ValueError, match=r"^character\.yaml:.*maximum size"):
        load_character_meta(big_char)
    with pytest.raises(ValueError, match=r"^character\.yaml:.*maximum size"):
        load_bond(big_char)
    with pytest.raises(ValueError, match=r"^lines\.yaml:.*maximum size"):
        load_companion_lines(["friendly"], big_lines)
    with pytest.raises(ValueError, match=r"^avatar\.yaml:.*maximum size"):
        load_avatar_config(big_avatar)


def test_load_avatar_config_rejects_unhashable_mode_face(tmp_path: Path) -> None:
    bad_avatar = tmp_path / "avatar.yaml"
    bad_avatar.write_text(
        "faces:\n"
        "  neutral: {}\n"
        "modes:\n"
        "  conversation: [neutral, {a: 1}]\n"
        "  professional: [neutral]\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match=r"^avatar\.yaml:"):
        load_avatar_config(bad_avatar)

