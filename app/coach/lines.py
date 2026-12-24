"""Short companion lines (greetings by mood and reactions to a word attempt), editable in `lines.yaml`.
Read and validate only: the browser shows them as a speech bubble and speaks them aloud."""
from __future__ import annotations

import random
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from app.coach.character import DEFAULT_CHARACTER_ID, load_yaml_file

LINES_PATH = Path(__file__).resolve().parent.parent.parent / "characters" / DEFAULT_CHARACTER_ID / "lines.yaml"
LINE_MAX_WORDS = 10
VERDICTS = ("ok", "fail", "unclear")
_FACE_RE = re.compile(r"^[a-z_]+$")


@dataclass(frozen=True)
class Line:
    text: str
    face: str


@dataclass(frozen=True)
class CompanionLines:
    greetings: dict[str, tuple[Line, ...]]  # mood tier id -> greetings
    reactions: dict[str, dict[str, tuple[Line, ...]]]  # mood tier id -> verdict -> lines
    professional: dict[str, tuple[Line, ...]]  # verdict -> lines

    def greeting(self, mood_id: str, rng: random.Random | None = None) -> Line:
        return (rng or random).choice(self.greetings[mood_id])

    def reaction(self, mood_id: str | None, verdict: str, avoid: str | None = None,
                 rng: random.Random | None = None) -> Line:
        """A random line for that verdict (`mood_id` None: professional mode), avoiding `avoid` if another exists."""
        pool = self.professional[verdict] if mood_id is None else self.reactions[mood_id][verdict]
        options = [line for line in pool if line.text != avoid] or list(pool)
        return (rng or random).choice(options)


def _error(message: str) -> ValueError:
    return ValueError(f"lines.yaml: {message}")


def load_companion_lines(mood_ids: Sequence[str], path: Path = LINES_PATH) -> CompanionLines:
    """Read and validate the YAML against mood tier ids. Raises ValueError starting with "lines.yaml:"."""
    data = load_yaml_file(path, label="lines.yaml")
    if not isinstance(data, dict) or set(data) != {"greetings", "reactions", "professional"}:
        raise _error("must contain greetings, reactions, and professional sections.")
    ids = list(mood_ids)
    greetings = _by_mood(data["greetings"], "greetings", ids, _pool)
    reactions = _by_mood(data["reactions"], "reactions", ids, _verdicts)
    return CompanionLines(greetings, reactions, _verdicts(data["professional"], "professional"))


def _by_mood(section: object, name: str, ids: list[str], parse) -> dict:
    if not isinstance(section, dict):
        raise _error(f"{name} must map each mood tier id.")
    extra = [key for key in section if key not in ids]
    if extra:
        raise _error(f"{name}: mood tier '{extra[0]}' does not exist in character.yaml.")
    for mood in ids:
        if mood not in section:
            raise _error(f"{name}: missing mood tier '{mood}'.")
    return {mood: parse(section[mood], f"{name}.{mood}") for mood in ids}


def _verdicts(block: object, where: str) -> dict[str, tuple[Line, ...]]:
    if not isinstance(block, dict) or set(block) != set(VERDICTS):
        raise _error(f"{where} must provide {', '.join(VERDICTS)}.")
    return {verdict: _pool(block[verdict], f"{where}.{verdict}") for verdict in VERDICTS}


def _pool(entries: object, where: str) -> tuple[Line, ...]:
    if not isinstance(entries, list) or not entries:
        raise _error(f"{where} needs at least one line.")
    result = []
    for entry in entries:
        text = entry.get("text") if isinstance(entry, dict) else None
        face = entry.get("face") if isinstance(entry, dict) else None
        if not isinstance(text, str) or not text.strip():
            raise _error(f"{where}: each line needs a text field.")
        if len(text.split()) > LINE_MAX_WORDS:
            raise _error(f"{where}: '{text}' exceeds {LINE_MAX_WORDS} words.")
        if not isinstance(face, str) or not _FACE_RE.match(face):
            raise _error(f"{where}: face for '{text}' must be an id from avatar.yaml.")
        result.append(Line(text.strip(), face))
    return tuple(result)
