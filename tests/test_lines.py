import random

import pytest
import yaml

from app.coach import lines
from app.coach.avatar import load_avatar_config
from app.coach.bond import load_bond
from app.coach.lines import CompanionLines, Line, load_companion_lines


def _ids():
    return [m.id for m in load_bond().moods]


def test_shipped_lines_cover_every_mood_and_verdict():
    ids = _ids()
    data = load_companion_lines(ids, lines.LINES_PATH)
    avatar = load_avatar_config()
    every = []
    for mood in ids:
        assert len(data.greetings[mood]) >= 3
        for line in data.greetings[mood]:
            assert line.face in avatar.conversation_faces
            every.append(line)
        for verdict in lines.VERDICTS:
            assert len(data.reactions[mood][verdict]) >= 3
            for line in data.reactions[mood][verdict]:
                assert line.face in avatar.conversation_faces
                every.append(line)
    for verdict in lines.VERDICTS:
        assert len(data.professional[verdict]) >= 3
        for line in data.professional[verdict]:
            assert line.face in avatar.professional_faces
            every.append(line)
    assert all(0 < len(line.text.split()) <= lines.LINE_MAX_WORDS for line in every)


def test_reaction_never_repeats_the_last_line():
    a, b = Line("One.", "happy"), Line("Two.", "happy")
    pro = {v: (Line("Pro.", "smile"),) for v in lines.VERDICTS}
    two = CompanionLines({}, {"friendly": {"ok": (a, b), "fail": (a,), "unclear": (a,)}}, pro)
    rng = random.Random(1)
    last = None
    for _ in range(50):
        got = two.reaction("friendly", "ok", avoid=last.text if last else None, rng=rng)
        assert last is None or got.text != last.text
        last = got
    assert two.reaction("friendly", "fail", avoid=a.text) == a


def test_professional_reaction_ignores_the_mood():
    data = load_companion_lines(_ids(), lines.LINES_PATH)
    assert data.reaction(None, "fail") in data.professional["fail"]


def _shipped():
    return yaml.safe_load(lines.LINES_PATH.read_text(encoding="utf-8"))


def _load_with(tmp_path, data):
    path = tmp_path / "lines.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return load_companion_lines(_ids(), path)


def test_broken_lines_name_the_problem(tmp_path):
    data = _shipped()
    del data["greetings"]["friendly"]
    with pytest.raises(ValueError, match=r"^lines\.yaml:.*friendly"):
        _load_with(tmp_path, data)

    data = _shipped()
    data["greetings"]["rusty"][0]["text"] = "one two three four five six seven eight nine ten eleven"
    with pytest.raises(ValueError, match=r"^lines\.yaml:"):
        _load_with(tmp_path, data)

    data = _shipped()
    del data["reactions"]["rusty"]["unclear"]
    with pytest.raises(ValueError, match=r"^lines\.yaml:"):
        _load_with(tmp_path, data)

    data = _shipped()
    data["greetings"]["angry"] = data["greetings"]["rusty"]
    with pytest.raises(ValueError, match=r"^lines\.yaml:.*angry"):
        _load_with(tmp_path, data)
