from datetime import date, timedelta

import pytest
import yaml

from app.coach.bond import (
    DEFAULT_CHARACTER_PATH,
    AffectionRules,
    affection_of,
    compute_standing,
    days_away_of,
    load_bond,
    mood_for,
    stage_for,
    standing_of,
    streak_of,
)
from app.coach.character import load_character_voices
from app.store.db import Store

TODAY = date(2026, 10, 28)
MAYA_RULES = AffectionRules(50, 10, 5, 15, 100, 5)


def D(n: int) -> date:
    return TODAY + timedelta(days=n)


def span(first: int, last: int) -> set[date]:
    return {D(n) for n in range(first, last + 1)}


@pytest.mark.parametrize("days, expected", [
    (set(), 50),
    ({D(0)}, 50),
    (span(-1, 0), 60),
    (span(-5, 0), 100),
    (span(-9, 0), 120),
    (span(-6, 0), 105),
    (span(-7, -2) | {D(0)}, 105),
    (span(-19, 0), 170),
    (span(-29, 0), 200),
    (span(-20, -4), 125),
    (span(-7, -2), 95),
    (span(-9, -4), 70),
    (span(-11, -6), 30),
    (span(-13, -8), 0),
    (span(-13, -8) | {D(0)}, 10),
    ({D(-4), D(-2), D(0)}, 60),
    ({D(-1)}, 50),
])
def test_affection_table(days, expected):
    rules = AffectionRules(50, 10, 5, 20, 100, 5)
    assert affection_of(days, TODAY, rules) == expected


def test_days_after_today_are_ignored():
    days = {D(0), D(1)}
    assert affection_of(days, TODAY, MAYA_RULES) == 50
    assert streak_of(days, TODAY) == 1
    assert days_away_of(days, TODAY) == 0


@pytest.mark.parametrize("days, expected", [
    (span(-2, 0), (3, 0)),
    (span(-3, -1), (3, 0)),
    (span(-5, -4), (0, 3)),
    (set(), (0, 0)),
])
def test_streak_and_days_away(days, expected):
    assert (streak_of(days, TODAY), days_away_of(days, TODAY)) == expected


def test_shipped_moods_and_their_boundaries():
    config = load_bond()
    assert config.affection == MAYA_RULES
    expected = [
        ("rusty", "out of touch", "thinking", "cool", (0, 24)),
        ("catching_up", "catching up", "curious", "slate", (25, 44)),
        ("friendly", "friendly", "neutral", "amber", (45, 79)),
        ("enthusiastic", "enthusiastic", "happy", "coral", (80, 129)),
        ("in_sync", "in sync", "smile", "rose", (130, 200)),
    ]
    for mood_id, label, face, tone, edges in expected:
        for affection in edges:
            mood = mood_for(affection, config.moods)
            assert (mood.id, mood.label, mood.face, mood.tone) == (mood_id, label, face, tone)
            assert mood.prompt.strip()
    assert [mood for mood in config.moods if mood.stage is not None] == []


def test_shipped_stages_and_next_threshold():
    config = load_bond()
    expected = {
        0: ("new_acquaintances", "just met", 3),
        2: ("new_acquaintances", "just met", 3),
        3: ("practice_partners", "practice partners", 10),
        10: ("friends", "friends", 25),
        25: ("good_friends", "good friends", 50),
        50: ("trusted_friends", "trusted friends", None),
        200: ("trusted_friends", "trusted friends", None),
    }
    for conversations, (stage_id, label, next_at) in expected.items():
        stage, upcoming = stage_for(conversations, config.stages)
        assert (stage.id, stage.label, upcoming) == (stage_id, label, next_at)
        assert stage.prompt.strip()


def _broken(tmp_path, old: str, new: str, name: str = "character.yaml"):
    text = DEFAULT_CHARACTER_PATH.read_text(encoding="utf-8")
    assert old in text
    path = tmp_path / name
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    return path


@pytest.mark.parametrize("old, new, section", [
    ("    from: 0\n", "    from: 10\n", "moods"),
    ("    at: 3\n", "    at: 0\n", "stages"),
    ('    prompt: "You are in your usual friendly mood', '    notprompt: "You are in your usual friendly mood', "moods"),
    ("affection: {start: 50,", "affection: {start: 250,", "affection"),
    ("high_from: 100", "high_from: 300", "affection"),
    ("    tone: cool\n", "    tone: neon\n", "moods"),
])
def test_broken_bond_sections_name_the_problem(tmp_path, old, new, section):
    path = _broken(tmp_path, old, new)
    with pytest.raises(ValueError, match=r"^character\.yaml:") as error:
        load_bond(path)
    assert section in str(error.value)


def test_mood_stage_override_and_duplicate_stage_validation(tmp_path):
    custom = tmp_path / "character.yaml"
    custom.write_text(
        'affection: {start: 50, study_gain: 10, miss_step: 5, miss_max: 20, high_from: 100, high_gain: 5}\n'
        'moods:\n'
        '  - id: calm\n'
        '    label: "calm"\n'
        '    from: 0\n'
        '    face: neutral\n'
        '    tone: cool\n'
        '    prompt: "Calm."\n'
        '  - id: close\n'
        '    label: "close"\n'
        '    from: 150\n'
        '    face: smile\n'
        '    tone: rose\n'
        '    prompt: "Close."\n'
        '    stage: {id: best_friends, label: "best friends", prompt: "Best friends."}\n'
        'stages:\n'
        '  - id: start\n'
        '    label: "start"\n'
        '    at: 0\n'
        '    prompt: "Start."\n'
        '  - id: friends\n'
        '    label: "friends"\n'
        '    at: 5\n'
        '    prompt: "Friends."\n',
        encoding="utf-8",
    )
    cfg = load_bond(custom)
    high = compute_standing(span(-19, 0), 9, cfg, TODAY)
    assert (high.affection, high.mood.id, high.stage.id, high.stage.label) == (170, "close", "best_friends", "best friends")
    assert (high.base_stage.id, high.next_at) == ("friends", None)
    low = compute_standing(span(-20, -4), 9, cfg, TODAY)
    assert (low.affection, low.mood.id, low.stage.id) == (125, "calm", "friends")
    assert low.stage is low.base_stage

    dup = tmp_path / "dup.yaml"
    dup.write_text(custom.read_text(encoding="utf-8").replace("id: best_friends", "id: friends"), encoding="utf-8")
    with pytest.raises(ValueError, match=r"^character\.yaml:.*duplicates"):
        load_bond(dup)


def test_voice_section_still_loads_when_bond_sections_are_broken(tmp_path):
    text = DEFAULT_CHARACTER_PATH.read_text(encoding="utf-8")
    path = tmp_path / "character.yaml"
    path.write_text(text[:text.index("\nmoods:")], encoding="utf-8")
    assert load_character_voices(path).candidates
    with pytest.raises(ValueError, match=r"^character\.yaml:"):
        load_bond(path)


def test_compute_standing():
    standing = compute_standing({D(-1), D(0)}, 9, load_bond(), TODAY)
    assert (standing.streak, standing.studied_days, standing.days_away, standing.affection) == (2, 2, 0, 60)
    assert standing.mood.id == "friendly"
    assert standing.stage.id == "practice_partners"
    assert (standing.conversations, standing.next_at) == (9, 10)


def test_standing_of_a_store(tmp_path):
    store = Store(tmp_path / "app.db", tmp_path / "audio")
    config = load_bond(DEFAULT_CHARACTER_PATH)
    empty = standing_of(store, config)
    assert (empty.streak, empty.affection) == (0, 50)
    sid = store.create_session("conversation", "", "haiku", "sonnet")
    for _ in range(4):
        store.add_turn(sid, 1, "q", "a", None)
    standing = standing_of(store, config)
    assert (standing.streak, standing.studied_days, standing.affection) == (1, 1, 50)
    assert (standing.mood.id, standing.stage.id) == ("friendly", "new_acquaintances")
    assert (standing.conversations, standing.next_at) == (1, 3)


def test_bond_labels_localize_with_fallback_and_plain_strings(tmp_path):
    bond_en = load_bond(locale="en")
    bond_es = load_bond(locale="es")
    bond_fr = load_bond(locale="fr")
    assert bond_en == bond_fr
    assert next(m for m in bond_es.moods if m.id == "rusty").label == "desconectada"
    assert next(s for s in bond_es.stages if s.id == "new_acquaintances").label == "recién conocidos"

    plain_path = tmp_path / "character.yaml"
    plain_path.write_text(
        'affection: {start: 50, study_gain: 10, miss_step: 5, miss_max: 20, high_from: 100, high_gain: 5}\n'
        'moods:\n'
        '  - id: normal\n'
        '    label: "Plain mood"\n'
        '    from: 0\n'
        '    face: neutral\n'
        '    prompt: "Normal mood"\n'
        '    stage: {id: special, label: "Plain mood stage", prompt: "Special stage"}\n'
        'stages:\n'
        '  - id: start\n'
        '    label: "Plain stage"\n'
        '    at: 0\n'
        '    prompt: "Start stage"\n',
        encoding="utf-8",
    )
    for loc in ("en", "es", "fr"):
        bond = load_bond(plain_path, locale=loc)
        assert (bond.moods[0].label, bond.moods[0].stage.label, bond.stages[0].label) == (
            "Plain mood", "Plain mood stage", "Plain stage"
        )


def test_shipped_character_yaml_has_en_es_parity():
    data = yaml.safe_load(DEFAULT_CHARACTER_PATH.read_text(encoding="utf-8"))
    for entry in data["voice"]["candidates"]:
        label = entry["label"]
        if isinstance(label, dict):
            assert {"en", "es"} <= set(label), entry["id"]
            assert all(isinstance(text, str) and text.strip() for text in label.values())
    for section in ("moods", "stages"):
        for entry in data[section]:
            label = entry["label"]
            assert isinstance(label, dict) and {"en", "es"} <= set(label), (section, entry["id"])
            assert all(isinstance(text, str) and text.strip() for text in label.values())
            if "stage" in entry:
                st_label = entry["stage"]["label"]
                assert isinstance(st_label, dict) and {"en", "es"} <= set(st_label), entry["stage"]["id"]
                assert all(isinstance(text, str) and text.strip() for text in st_label.values())

    bond_en, bond_es = load_bond(locale="en"), load_bond(locale="es")
    assert [m.id for m in bond_en.moods] == [m.id for m in bond_es.moods]
    assert [s.id for s in bond_en.stages] == [s.id for s in bond_es.stages]
    assert [m.label for m in bond_en.moods] != [m.label for m in bond_es.moods]
    assert [s.label for s in bond_en.stages] != [s.label for s in bond_es.stages]

    voices_en, voices_es = load_character_voices(DEFAULT_CHARACTER_PATH, locale="en"), load_character_voices(
        DEFAULT_CHARACTER_PATH, locale="es"
    )
    assert [c.id for c in voices_en.candidates] == [c.id for c in voices_es.candidates]
    assert dict((c.id, c.label) for c in voices_en.candidates)["bf_lily"] == "Lily (British)"
    assert dict((c.id, c.label) for c in voices_es.candidates)["bf_lily"] == "Lily (británica)"
