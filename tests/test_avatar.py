import pytest

from app.coach.avatar import available_moves, load_avatar_config
from app.coach.bond import DEFAULT_CHARACTER_PATH
from app.coach.character import load_character_voices

VALID_AVATAR = """
faces:
  neutral: {}
  happy: {expressions: {happy: 0.8}}
  laugh: {expressions: {happy: 1.0}, morphs: {Fcl_MTH_A: 0.4}, eyes_closed: true, tongue: true, while_speaking: happy}
  kiss: {morphs: {Fcl_MTH_U: 0.9, Fcl_EYE_Close: 1.0}, eyes_closed: true, while_speaking: happy}
modes:
  conversation: [neutral, happy, laugh, kiss]
  professional: [neutral]
moves:
  nod: nod.fbx
  wave: waving.fbx
idles: [idle.fbx]
"""


def write(tmp_path, text: str, name: str = "avatar.yaml"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_shipped_avatar_config_is_valid():
    config = load_avatar_config()
    assert "neutral" in config.faces_for("conversation")
    assert "neutral" in config.faces_for("interview")
    assert config.faces_for("lesson") == config.faces_for("story") == config.professional_faces
    for face in (*config.conversation_faces, *config.professional_faces):
        assert face in config.faces


def test_avatar_config_reads_mixes_moves_and_idles(tmp_path):
    config = load_avatar_config(write(tmp_path, VALID_AVATAR))
    assert config.faces["laugh"].morphs == {"Fcl_MTH_A": 0.4}
    assert config.faces["laugh"].eyes_closed is True
    assert config.faces["laugh"].tongue is True
    assert config.faces["happy"].tongue is False
    assert config.faces["laugh"].while_speaking == "happy"
    assert config.faces["happy"].while_speaking is None
    assert config.faces["neutral"].expressions == {}
    assert config.faces["kiss"].eyes_closed is True
    assert config.faces["kiss"].while_speaking == "happy"
    assert config.moves == {"nod": "nod.fbx", "wave": "waving.fbx"}
    assert config.animation_files() == ("nod.fbx", "waving.fbx", "idle.fbx")


@pytest.mark.parametrize("broken, needle", [
    (VALID_AVATAR.replace("conversation: [neutral, happy, laugh, kiss]", "conversation: [neutral, happy, cold]"), "cold"),
    (VALID_AVATAR.replace("nod: nod.fbx", "nod: ../x.fbx"), "../x.fbx"),
    (VALID_AVATAR.replace("happy: 0.8", "happy: 1.5"), "1.5"),
    (VALID_AVATAR.replace("tongue: true", "tongue: yes please"), "tongue"),
    (VALID_AVATAR.replace("professional: [neutral]", "professional: [happy]"), "neutral"),
    (VALID_AVATAR.replace("while_speaking: happy", "while_speaking: cold"), "cold"),
    (VALID_AVATAR.replace("while_speaking: happy", "while_speaking: 3"), "while_speaking"),
    (VALID_AVATAR.replace("while_speaking: happy", "while_speaking: laugh"), "laugh"),
    (VALID_AVATAR.replace("happy: {expressions: {happy: 0.8}}",
                          "happy: {expressions: {happy: 0.8}, while_speaking: neutral}"), "happy"),
    ("faces: [", "YAML"),
])
def test_broken_avatar_config_names_the_problem(tmp_path, broken, needle):
    with pytest.raises(ValueError) as error:
        load_avatar_config(write(tmp_path, broken))
    assert str(error.value).startswith("avatar.yaml:")
    assert needle in str(error.value)


def test_tongue_and_kiss_faces_wait_until_silent_in_synthetic_pack(tmp_path):
    config = load_avatar_config(write(tmp_path, VALID_AVATAR))
    tongue_faces = [face for face in config.faces.values() if face.tongue]
    assert tongue_faces
    for face in tongue_faces:
        assert face.while_speaking in config.faces and not config.faces[face.while_speaking].tongue
    kiss = config.faces["kiss"]
    assert "kiss" in config.conversation_faces and "kiss" not in config.professional_faces
    assert kiss.while_speaking == "happy" and kiss.eyes_closed and not kiss.tongue
    assert kiss.morphs["Fcl_MTH_U"] > 0 and kiss.morphs["Fcl_EYE_Close"] == 1.0


def test_available_moves_only_lists_existing_files(tmp_path):
    config = load_avatar_config(write(tmp_path, VALID_AVATAR))
    animations = tmp_path / "animations"
    assert available_moves(config, animations) == ()
    animations.mkdir()
    (animations / "nod.fbx").write_bytes(b"fbx")
    assert available_moves(config, animations) == ("nod",)


def test_shipped_character_voices_are_valid():
    voices = load_character_voices(DEFAULT_CHARACTER_PATH)
    assert "af_heart" in [option.id for option in voices.candidates]
    assert (voices.speed_min, voices.speed_max) == (0.8, 1.2)
    assert voices.sample.strip()


def test_voices_allow_only_candidates_in_range():
    voices = load_character_voices(DEFAULT_CHARACTER_PATH)
    assert voices.allows("af_bella", 1.0)
    assert voices.allows("af_heart,af_sky", 0.8)
    assert not voices.allows("af_bella", 1.3)
    assert not voices.allows("xx_evil", 1.0)
    assert not voices.allows("af_bella;rm", 1.0)


def test_broken_character_voices_names_the_problem(tmp_path):
    path = write(
        tmp_path,
        "voice:\n  sample: hi\n  speed_min: 0.8\n  speed_max: 1.2\n  candidates:\n    - {id: 'af bella', label: x}\n",
        "character.yaml",
    )
    with pytest.raises(ValueError) as error:
        load_character_voices(path)
    assert str(error.value).startswith("character.yaml:")
    assert "af bella" in str(error.value)


def test_shipped_character_voice_starts_with_the_chosen_style():
    voices = load_character_voices(DEFAULT_CHARACTER_PATH)
    assert voices.default_speed == 1.0
    assert voices.ranges == {
        "pitch": (-4.0, 6.0),
        "timbre": (0.0, 25.0),
        "expressiveness": (0.8, 1.6),
        "pauses": (0.0, 1.0),
    }
    style = voices.style()
    assert style.knobs() == {"pitch": 0.0, "timbre": 0.0, "expressiveness": 1.05, "pauses": 0.25}
    assert (style.tag_rise, style.tag_stretch) == (4.0, 1.15)
    assert {"okay", "right", "yeah"} <= set(style.tag_words)


def test_style_keeps_the_saved_knobs_and_the_question_tags_of_the_yaml():
    voices = load_character_voices(DEFAULT_CHARACTER_PATH)
    saved = {"pitch": 3.0, "timbre": 10.0, "expressiveness": 1.0, "pauses": 0.0}
    style = voices.style(saved)
    assert style.knobs() == saved
    assert style.tag_words == voices.style().tag_words and style.tag_rise == 4.0


def test_knobs_are_allowed_only_complete_and_in_range():
    voices = load_character_voices(DEFAULT_CHARACTER_PATH)
    good = {"pitch": 6.0, "timbre": 0.0, "expressiveness": 0.8, "pauses": 1.0}
    assert voices.allows_knobs(good)
    assert not voices.allows_knobs({**good, "pitch": 9.5})
    assert not voices.allows_knobs({**good, "pauses": -0.1})
    assert not voices.allows_knobs({**good, "timbre": float("nan")})
    assert not voices.allows_knobs({**good, "expressiveness": True})
    assert not voices.allows_knobs({key: value for key, value in good.items() if key != "pauses"})


VOICE_HEAD = "voice:\n  sample: hi\n  speed_min: 0.8\n  speed_max: 1.2\n  candidates:\n    - {id: af_heart, label: x}\n"
RANGES = "  ranges: {pitch: [0, 9], timbre: [0, 25], expressiveness: [0.8, 1.6], pauses: [0, 1]}\n"
DEFAULTS = "  defaults: {speed: 0.92, pitch: 5.5, timbre: 14, expressiveness: 1.3, pauses: 0.35}\n"
TAGS = "  question_tags: {words: [okay], rise: 8, stretch: 1.3}\n"


@pytest.mark.parametrize("text, problem", [
    (VOICE_HEAD + DEFAULTS + TAGS, "voice.ranges"),
    (VOICE_HEAD + RANGES.replace("[0, 9]", "[9, 0]") + DEFAULTS + TAGS, "pitch"),
    (VOICE_HEAD + RANGES.replace("[0, 25]", "[0, 80]") + DEFAULTS + TAGS, "timbre"),
    (VOICE_HEAD + RANGES + TAGS, "voice.defaults"),
    (VOICE_HEAD + RANGES + DEFAULTS.replace("speed: 0.92", "speed: 2") + TAGS, "speed"),
    (VOICE_HEAD + RANGES + DEFAULTS.replace("pauses: 0.35", "pauses: 4") + TAGS, "pauses"),
    (VOICE_HEAD + RANGES + DEFAULTS + TAGS.replace("rise: 8", "rise: 30"), "question_tags"),
    (VOICE_HEAD + RANGES + DEFAULTS + TAGS.replace("[okay]", "[ok ay]"), "ok ay"),
], ids=["no ranges", "reversed range", "out of limits", "no defaults", "bad speed",
        "bad knob", "excess rise", "multiword tag"])
def test_broken_voice_style_in_character_yaml_names_the_problem(tmp_path, text, problem):
    with pytest.raises(ValueError) as error:
        load_character_voices(write(tmp_path, text, "character.yaml"))
    assert str(error.value).startswith("character.yaml:") and problem in str(error.value)


def test_question_tags_are_optional(tmp_path):
    voices = load_character_voices(write(tmp_path, VOICE_HEAD + RANGES + DEFAULTS, "character.yaml"))
    assert voices.style().tag_words == () and voices.style().tag_rise == 0.0


DELIVERIES = "  deliveries:\n    happy: {speed: 1.1, pitch: 1, expressiveness: 1.2}\n    cold: {expressiveness: 0.7}\n"


def test_a_face_delivery_changes_speed_pitch_and_expressiveness_over_the_voice(tmp_path):
    voices = load_character_voices(write(tmp_path, VOICE_HEAD + RANGES + DEFAULTS + TAGS + DELIVERIES, "character.yaml"))
    style = voices.style()
    speed, happy = voices.delivery("happy").apply(0.92, style)
    assert speed == pytest.approx(0.92 * 1.1)
    assert happy.pitch == pytest.approx(6.5) and happy.expressiveness == pytest.approx(1.3 * 1.2)
    assert (happy.timbre, happy.pauses, happy.tag_words) == (style.timbre, style.pauses, style.tag_words)
    speed, cold = voices.delivery("cold").apply(0.92, style)
    assert speed == pytest.approx(0.92) and cold.pitch == 5.5 and cold.expressiveness == pytest.approx(1.3 * 0.7)
    assert voices.delivery("sad") is None and voices.delivery(None) is None


def test_a_delivery_never_pushes_the_voice_past_the_knob_limits(tmp_path):
    voices = load_character_voices(
        write(tmp_path, VOICE_HEAD + RANGES + DEFAULTS + DELIVERIES.replace("pitch: 1", "pitch: 6"), "character.yaml")
    )
    _speed, style = voices.delivery("happy").apply(1.0, voices.style({"pitch": 9.0, "expressiveness": 2.8}))
    assert style.pitch == 12.0 and style.expressiveness == 3.0


def test_deliveries_are_optional(tmp_path):
    voices = load_character_voices(write(tmp_path, VOICE_HEAD + RANGES + DEFAULTS, "character.yaml"))
    assert voices.delivery("happy") is None


@pytest.mark.parametrize("deliveries, problem", [
    ("  deliveries: [happy]\n", "voice.deliveries"),
    ("  deliveries:\n    happy: {speed: 2}\n", "happy"),
    ("  deliveries:\n    happy: {pitch: -9}\n", "happy"),
    ("  deliveries:\n    happy: {volume: 1}\n", "happy"),
    ("  deliveries:\n    happy: {}\n", "happy"),
    ("  deliveries:\n    Happy Face: {speed: 1}\n", "Happy Face"),
], ids=["not a map", "excess speed", "excess pitch", "unknown key", "empty", "bad id"])
def test_broken_deliveries_name_the_problem(tmp_path, deliveries, problem):
    with pytest.raises(ValueError) as error:
        load_character_voices(write(tmp_path, VOICE_HEAD + RANGES + DEFAULTS + deliveries, "character.yaml"))
    assert str(error.value).startswith("character.yaml:") and problem in str(error.value)


def test_shipped_deliveries_make_happy_lively_and_sad_subdued():
    voices = load_character_voices(DEFAULT_CHARACTER_PATH)
    style = voices.style()
    speed, happy = voices.delivery("happy").apply(1.0, style)
    assert speed > 1.0 and happy.pitch > style.pitch and happy.expressiveness > style.expressiveness
    speed, sad = voices.delivery("sad").apply(1.0, style)
    assert speed < 1.0 and sad.expressiveness < style.expressiveness


def test_shipped_deliveries_are_faces_of_the_avatar():
    assert set(load_character_voices(DEFAULT_CHARACTER_PATH).deliveries) <= set(load_avatar_config().faces)


def test_character_voice_labels_localize_with_fallback_and_plain_strings(tmp_path):
    voices_en = load_character_voices(DEFAULT_CHARACTER_PATH, locale="en")
    voices_es = load_character_voices(DEFAULT_CHARACTER_PATH, locale="es")
    voices_fr = load_character_voices(DEFAULT_CHARACTER_PATH, locale="fr")
    assert voices_en == voices_fr
    en_labels = {c.id: c.label for c in voices_en.candidates}
    es_labels = {c.id: c.label for c in voices_es.candidates}
    assert es_labels["af_nicole"] == "Nicole (suave)"
    assert en_labels["af_nicole"] == "Nicole (soft)"
    assert es_labels["bf_lily"] == "Lily (británica)"
    assert en_labels["bf_lily"] == "Lily (British)"
    assert es_labels["af_heart,af_sky"] == "Mezcla: Heart + Sky"
    assert en_labels["af_heart,af_sky"] == "Blend: Heart + Sky"

    plain_path = write(tmp_path, VOICE_HEAD + RANGES + DEFAULTS, "character.yaml")
    for loc in ("en", "es", "fr"):
        assert load_character_voices(plain_path, locale=loc).candidates[0].label == "x"
