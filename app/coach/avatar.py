"""Editable catalog for a character's avatar (`avatar.yaml`): faces (mixes of VRM expressions and model morphs), which
faces the character can show in each mode, and the clips for gestures and idle loops. Read on each new session."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from app.coach.character import DEFAULT_CHARACTER_ID, load_yaml_file

AVATAR_PATH = Path(__file__).resolve().parent.parent.parent / "characters" / DEFAULT_CHARACTER_ID / "avatar.yaml"
NEUTRAL_FACE = "neutral"
_ID_RE = re.compile(r"^[a-z_]+$")
_NAME_RE = re.compile(r"^[A-Za-z0-9_]+$")
_FILE_RE = re.compile(r"^[A-Za-z0-9_-]+\.(fbx|vrma)$")
_FACE_FIELDS = frozenset({"expressions", "morphs", "eyes_closed", "tongue", "while_speaking"})


@dataclass(frozen=True)
class FaceMix:
    """A face: weights (0-1) for VRM expressions (`happy`, `relaxed`...) and model morphs by suffix
    (`Fcl_EYE_Fun`). `eyes_closed`: she does not blink in this face. `tongue`: sticks out the tip of her tongue
    (drawn by the browser, since VRoid has no tongue). `while_speaking`: the face shown while speaking (and waiting for
    her voice); this one is shown while silent."""
    expressions: dict[str, float]
    morphs: dict[str, float]
    eyes_closed: bool = False
    tongue: bool = False
    while_speaking: str | None = None


@dataclass(frozen=True)
class AvatarConfig:
    faces: dict[str, FaceMix]
    conversation_faces: tuple[str, ...]
    professional_faces: tuple[str, ...]
    moves: dict[str, str]  # gesture -> clip file in the character pack's animations/ folder
    idles: tuple[str, ...]  # idle clips

    def faces_for(self, mode: str) -> tuple[str, ...]:
        """Free conversation has all faces; interview, lesson, and story round have the professional ones."""
        return self.conversation_faces if mode == "conversation" else self.professional_faces

    def animation_files(self) -> tuple[str, ...]:
        """The only clip files served: gesture and idle clips, deduplicated."""
        return tuple(dict.fromkeys([*self.moves.values(), *self.idles]))


def _error(message: str) -> ValueError:
    return ValueError(f"avatar.yaml: {message}")


def _weights(value: object, where: str) -> dict[str, float]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise _error(f"{where} must be a mapping of name to weight (name: 0.5).")
    weights: dict[str, float] = {}
    for name, weight in value.items():
        if not isinstance(name, str) or not _NAME_RE.match(name):
            raise _error(f"in {where}, name '{name}' may only contain letters, digits, and underscores.")
        if isinstance(weight, bool) or not isinstance(weight, (int, float)) or not 0 <= weight <= 1:
            raise _error(f"in {where}, weight for '{name}' must be a number between 0 and 1 (got {weight}).")
        weights[name] = float(weight)
    return weights


def _face(face_id: object, value: object) -> FaceMix:
    if not isinstance(face_id, str) or not _ID_RE.match(face_id):
        raise _error(f"face '{face_id}' must use lowercase letters and underscores.")
    value = value or {}
    if not isinstance(value, dict) or not set(value) <= _FACE_FIELDS:
        raise _error(f"face '{face_id}' only supports {', '.join(sorted(_FACE_FIELDS))}.")
    flags = {}
    for flag in ("eyes_closed", "tongue"):
        flags[flag] = value.get(flag, False)
        if not isinstance(flags[flag], bool):
            raise _error(f"in face '{face_id}', {flag} must be true or false.")
    while_speaking = value.get("while_speaking")
    if while_speaking is not None and not isinstance(while_speaking, str):
        raise _error(f"in face '{face_id}', while_speaking must be the name of another face.")
    return FaceMix(_weights(value.get("expressions"), f"faces.{face_id}.expressions"),
                   _weights(value.get("morphs"), f"faces.{face_id}.morphs"), **flags, while_speaking=while_speaking)


def _check_while_speaking(faces: dict[str, FaceMix]) -> None:
    """The while-speaking face exists and does not itself reference another one (preventing chains)."""
    for face_id, face in faces.items():
        other = face.while_speaking
        if other is None:
            continue
        if other not in faces:
            raise _error(f"face '{other}' in faces.{face_id}.while_speaking is not defined in faces.")
        if other == face_id or faces[other].while_speaking is not None:
            raise _error(f"face '{face_id}' uses '{other}' while speaking, which cannot be itself or have its own "
                         "while_speaking.")


def _file(name: object, where: str) -> str:
    if not isinstance(name, str) or not _FILE_RE.match(name):
        raise _error(f"file '{name}' in {where} must be an .fbx or .vrma filename without folders.")
    return name


def _face_list(modes: dict, mode: str, faces: dict[str, FaceMix]) -> tuple[str, ...]:
    ids = modes.get(mode)
    if not isinstance(ids, list) or not ids:
        raise _error(f"missing modes.{mode} list of available faces.")
    for face_id in ids:
        if not isinstance(face_id, str) or face_id not in faces:
            raise _error(f"face '{face_id}' in modes.{mode} is not defined in faces.")
    if NEUTRAL_FACE not in ids:
        raise _error(f"modes.{mode} must include '{NEUTRAL_FACE}'.")
    return tuple(dict.fromkeys(ids))


def load_avatar_config(path: Path = AVATAR_PATH) -> AvatarConfig:
    """Read and validate `avatar.yaml`. Raises ValueError starting with "avatar.yaml:" if broken."""
    data = load_yaml_file(path, label="avatar.yaml")
    if not isinstance(data, dict) or not isinstance(data.get("faces"), dict) or not data["faces"]:
        raise _error("must contain a non-empty faces section.")
    faces = {face_id: _face(face_id, value) for face_id, value in data["faces"].items()}
    _check_while_speaking(faces)
    modes = data.get("modes")
    if not isinstance(modes, dict):
        raise _error("must contain a modes section with conversation and professional lists.")
    moves_data = data.get("moves") or {}
    if not isinstance(moves_data, dict):
        raise _error("moves must be a mapping of gesture ids to files (nod: nod.fbx).")
    moves: dict[str, str] = {}
    for move_id, name in moves_data.items():
        if not isinstance(move_id, str) or not _ID_RE.match(move_id):
            raise _error(f"gesture '{move_id}' must use lowercase letters and underscores.")
        moves[move_id] = _file(name, f"moves.{move_id}")
    idles_data = data.get("idles") or []
    if not isinstance(idles_data, list):
        raise _error("idles must be a list of files.")
    idles = tuple(_file(name, "idles") for name in idles_data)
    return AvatarConfig(faces, _face_list(modes, "conversation", faces), _face_list(modes, "professional", faces),
                        moves, idles)


def available_moves(config: AvatarConfig, animations_dir: Path) -> tuple[str, ...]:
    """Gestures whose clip exists, in YAML order: a gesture without a file is not offered to the Interlocutor."""
    return tuple(move for move, name in config.moves.items() if (animations_dir / name).is_file())
