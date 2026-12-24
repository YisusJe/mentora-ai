"""Character pack engine: discovery, path safety, metadata, voice configuration, and voice resolution."""
from __future__ import annotations

import logging
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import yaml

from app.i18n import localized_text
from app.voice.style import KNOBS, VoiceStyle

if TYPE_CHECKING:
    from app.config import Settings

log = logging.getLogger(__name__)

DEFAULT_CHARACTER_ID = "maya"
CHARACTER_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}\Z")
MAX_YAML_BYTES = 256 * 1024
# Maximum range allowed for each knob in character.yaml: beyond this, Kokoro sounds broken.
KNOB_LIMITS = {"pitch": (-12.0, 12.0), "timbre": (0.0, 50.0), "expressiveness": (0.1, 3.0), "pauses": (0.0, 3.0)}
TAG_RISE_MAX = 12.0
TAG_STRETCH_MAX = 2.0
# How far a face's delivery may shift a voice: speed and expressiveness multiply, pitch adds semitones.
DELIVERY_LIMITS = {"speed": (0.7, 1.3), "pitch": (-6.0, 6.0), "expressiveness": (0.5, 2.0)}

# A Kokoro voice or a comma-separated blend of several (Kokoro averages them): "af_bella" or "af_bella,af_sky".
_VOICE_RE = re.compile(r"^[a-z]{2}_[a-z]+(,[a-z]{2}_[a-z]+)*\Z")
_TAG_RE = re.compile(r"^[a-z']+\Z")
_FACE_RE = re.compile(r"^[a-z][a-z_]*\Z")


def _is_link(path: Path) -> bool:
    """Return True if path is a symlink, Windows junction, or cannot be inspected safely."""
    try:
        return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())
    except (OSError, ValueError):
        return True


def _is_number(value: object) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _error(message: str) -> ValueError:
    return ValueError(f"character.yaml: {message}")


@dataclass(frozen=True)
class VoiceOption:
    id: str
    label: str


@dataclass(frozen=True)
class Delivery:
    """Per-face delivery adjustment on top of a voice: `speed` and `expressiveness` multiply, `pitch` adds."""

    speed: float = 1.0
    pitch: float = 0.0
    expressiveness: float = 1.0

    def apply(self, speed: float, style: VoiceStyle) -> tuple[float, VoiceStyle]:
        """Return speed and style with this delivery applied, clamped to `KNOB_LIMITS`."""
        pitch = min(max(style.pitch + self.pitch, KNOB_LIMITS["pitch"][0]), KNOB_LIMITS["pitch"][1])
        spread = min(
            max(style.expressiveness * self.expressiveness, KNOB_LIMITS["expressiveness"][0]),
            KNOB_LIMITS["expressiveness"][1],
        )
        return speed * self.speed, replace(style, pitch=pitch, expressiveness=spread)


@dataclass(frozen=True)
class CharacterVoices:
    candidates: tuple[VoiceOption, ...]
    sample: str
    speed_min: float
    speed_max: float
    ranges: dict[str, tuple[float, float]]
    default_speed: float
    defaults: dict[str, float]
    tag_words: tuple[str, ...] = ()
    tag_rise: float = 0.0
    tag_stretch: float = 1.0
    deliveries: dict[str, Delivery] = field(default_factory=dict)
    default_voice: str | None = None

    def delivery(self, face: str | None) -> Delivery | None:
        """Return delivery tone for that face, or None if not configured."""
        return self.deliveries.get(face) if face else None

    def allows(self, voice: str, speed: float) -> bool:
        """Allow only candidate voices with a speed within the configured range."""
        return (
            any(option.id == voice for option in self.candidates)
            and _is_number(speed)
            and self.speed_min <= speed <= self.speed_max
        )

    def allows_knobs(self, knobs: Mapping[str, object]) -> bool:
        """Verify all four voice knobs are present and within their configured ranges."""
        return set(knobs) == set(KNOBS) and all(
            _is_number(knobs[name]) and self.ranges[name][0] <= knobs[name] <= self.ranges[name][1] for name in KNOBS
        )

    def style(self, knobs: Mapping[str, float] | None = None) -> VoiceStyle:
        """Build a VoiceStyle using the given knobs (falling back to defaults) and question tags."""
        values = {**self.defaults, **(knobs or {})}
        return VoiceStyle(
            **{name: float(values[name]) for name in KNOBS},
            tag_words=self.tag_words,
            tag_rise=self.tag_rise,
            tag_stretch=self.tag_stretch,
        )


@dataclass(frozen=True)
class CharacterMeta:
    name: str
    short_name: str
    description: str
    whisper_names: tuple[str, ...]
    bond_hint: str | None = None
    conversation_rules: str = ""


@dataclass(frozen=True)
class CharacterPack:
    id: str
    root: Path
    source: Literal["builtin", "local"]

    @property
    def character_yaml(self) -> Path:
        return self.root / "character.yaml"

    @property
    def persona_md(self) -> Path:
        return self.root / "persona.md"

    @property
    def lines_yaml(self) -> Path:
        return self.root / "lines.yaml"

    @property
    def avatar_yaml(self) -> Path:
        return self.root / "avatar.yaml"

    @property
    def avatar_vrm(self) -> Path:
        return self.root / "avatar.vrm"

    @property
    def animations_dir(self) -> Path:
        return self.root / "animations"

    def _safe_child(self, rel: str) -> Path | None:
        """Resolve a relative child path inside `self.root`, rejecting symlinks, junctions, and traversal."""
        if not isinstance(rel, str) or not rel or "\x00" in rel or _is_link(self.root):
            return None
        normalized = rel.replace("\\", "/")
        parts = normalized.split("/")
        if (
            Path(rel).is_absolute()
            or any(part in ("", ".", "..") for part in parts)
            or any(":" in part for part in parts)
        ):
            return None
        try:
            root_resolved = self.root.resolve()
        except (OSError, ValueError):
            return None
        current = self.root
        for part in parts:
            current = current / part
            if _is_link(current):
                return None
        try:
            resolved = current.resolve()
        except (OSError, ValueError):
            return None
        if not resolved.is_relative_to(root_resolved):
            return None
        return current

    def safe_path(self, name: str) -> Path | None:
        """Return a safe existing path inside `self.root`, or None if missing or unsafe."""
        path = self._safe_child(name)
        if path is None or not path.exists():
            return None
        return path

    def has_avatar(self) -> bool:
        """Return True when `avatar.vrm` exists as a regular non-linked file inside `self.root`."""
        path = self._safe_child("avatar.vrm")
        return path is not None and path.is_file()

    def safe_animation_path(self, name: str) -> Path | None:
        """Return a safe regular animation clip path inside `self.root / 'animations'`, or None."""
        if (
            not isinstance(name, str)
            or not name
            or "\x00" in name
            or "/" in name
            or "\\" in name
            or ".." in name
            or ":" in name
            or name == "."
            or name.endswith((".", " "))
        ):
            return None
        anim_dir = self._safe_child("animations")
        if anim_dir is None or not anim_dir.is_dir():
            return None
        target = self._safe_child(f"animations/{name}")
        if target is None or not target.is_file():
            return None
        try:
            if not target.resolve().is_relative_to(anim_dir.resolve()):
                return None
        except OSError:
            return None
        return target

    def read_persona(self) -> str:
        """Read `persona.md` safely; raises ValueError if missing, unsafe, empty, or invalid UTF-8."""
        path = self._safe_child("persona.md")
        if path is None or not path.is_file():
            raise ValueError(f"persona.md: missing or unreadable for character '{self.id}'.")
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise ValueError(f"persona.md: missing or unreadable for character '{self.id}'.") from exc
        if not text.strip():
            raise ValueError(f"persona.md: missing or unreadable for character '{self.id}'.")
        return text.strip()


@dataclass(frozen=True)
class CharacterSummary:
    id: str
    name: str
    description: str
    has_avatar: bool
    source: str
    error: str | None = None


def is_valid_character_id(value: str) -> bool:
    """Return True when `value` matches the strict lowercase character pack ID syntax."""
    return isinstance(value, str) and bool(CHARACTER_ID_RE.match(value))


def _scan_root(root_dir: Path, source: Literal["builtin", "local"]) -> dict[str, CharacterPack]:
    if not root_dir.exists() or _is_link(root_dir) or not root_dir.is_dir():
        return {}
    try:
        root_resolved = root_dir.resolve()
        entries = sorted(root_dir.iterdir(), key=lambda p: p.name)
    except OSError:
        return {}
    found: dict[str, CharacterPack] = {}
    for entry in entries:
        if not is_valid_character_id(entry.name):
            continue
        if _is_link(entry) or not entry.is_dir():
            continue
        try:
            resolved = entry.resolve()
        except OSError:
            continue
        if not resolved.is_relative_to(root_resolved):
            continue
        pack = CharacterPack(id=entry.name, root=entry, source=source)
        char_yaml = pack._safe_child("character.yaml")
        if char_yaml is None or _is_link(char_yaml) or not char_yaml.is_file():
            continue
        found[entry.name] = pack
    return found


def discover_characters(builtin_dir: Path, local_dir: Path) -> list[CharacterPack]:
    """Discover built-in and local character packs, overriding built-ins by ID with local packs."""
    builtin = _scan_root(builtin_dir, "builtin")
    local = _scan_root(local_dir, "local")
    packs: dict[str, CharacterPack] = {**builtin, **local}

    ordered: list[CharacterPack] = []
    if DEFAULT_CHARACTER_ID in packs:
        ordered.append(packs[DEFAULT_CHARACTER_ID])
    for cid in sorted(cid for cid in builtin if cid != DEFAULT_CHARACTER_ID):
        ordered.append(packs[cid])
    for cid in sorted(cid for cid in packs if cid not in builtin and cid != DEFAULT_CHARACTER_ID):
        ordered.append(packs[cid])
    return ordered


def find_character(character_id: str, builtin_dir: Path, local_dir: Path) -> CharacterPack | None:
    """Find a discovered character pack by ID, or return None if invalid or missing."""
    if not is_valid_character_id(character_id):
        return None
    for pack in discover_characters(builtin_dir, local_dir):
        if pack.id == character_id:
            return pack
    return None


def resolve_initial_character(
    saved_id: str | None,
    env_id: str,
    env_explicit: bool,
    discovered: Sequence[CharacterPack],
) -> str:
    """Resolve the active character ID from env override, saved DB choice, default, or first discovered."""
    if not discovered:
        raise RuntimeError("No character packs found.")
    discovered_ids = {pack.id for pack in discovered}
    if env_explicit:
        if env_id in discovered_ids:
            return env_id
        log.warning("Configured COACH_CHARACTER %r was not found among discovered character packs.", env_id)
    if saved_id and saved_id in discovered_ids:
        return saved_id
    if DEFAULT_CHARACTER_ID in discovered_ids:
        return DEFAULT_CHARACTER_ID
    return discovered[0].id


def load_yaml_file(path: Path, *, label: str) -> object:
    """Safely load a YAML file with symlink/junction rejection, byte cap, and RecursionError guard."""
    if _is_link(path):
        raise ValueError(f"{label}: cannot read symlink or junction.")
    try:
        with path.open("rb") as fh:
            raw_bytes = fh.read(MAX_YAML_BYTES + 1)
    except OSError as exc:
        raise ValueError(f"{label}: could not read ({exc}).") from exc
    if len(raw_bytes) > MAX_YAML_BYTES:
        raise ValueError(f"{label}: file exceeds maximum size ({MAX_YAML_BYTES} bytes).")
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"{label}: could not read ({exc}).") from exc
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ValueError(f"{label}: not valid YAML: {exc}") from exc
    except RecursionError as exc:
        raise ValueError(f"{label}: YAML nesting is too deep.") from exc


def _load_yaml_dict(path: Path) -> dict:
    data = load_yaml_file(path, label="character.yaml")
    if not isinstance(data, dict):
        raise _error("must be a YAML mapping.")
    return data


def load_character_meta(path: Path, *, locale: str | None = None) -> CharacterMeta:
    """Read and validate companion metadata from `character.yaml`."""
    data = _load_yaml_dict(path)
    raw_name = data.get("name")
    if not isinstance(raw_name, str) or not raw_name.strip():
        raise _error("name must be a non-empty string.")
    if _has_control_chars(raw_name):
        raise _error("name must not contain control characters.")
    name = raw_name.strip()

    raw_short = data.get("short_name")
    if raw_short is None:
        short_name = name.split()[0]
    else:
        if not isinstance(raw_short, str) or not raw_short.strip():
            raise _error("short_name must be a non-empty string.")
        if _has_control_chars(raw_short):
            raise _error("short_name must not contain control characters.")
        short_name = raw_short.strip()

    description = localized_text(data.get("description"), locale=locale, field="description", where="character.yaml")

    raw_whisper = data.get("whisper_names")
    if raw_whisper is None:
        whisper_names = tuple(dict.fromkeys(name.split()))
    else:
        if not isinstance(raw_whisper, list) or not all(isinstance(item, str) and item.strip() for item in raw_whisper):
            raise _error("whisper_names must be a list of non-empty strings.")
        if any(_has_control_chars(item) for item in raw_whisper):
            raise _error("whisper_names must not contain control characters.")
        whisper_names = tuple(dict.fromkeys(item.strip() for item in raw_whisper))

    raw_hint = data.get("bond_hint")
    bond_hint = (
        localized_text(raw_hint, locale=locale, field="bond_hint", where="character.yaml")
        if raw_hint is not None
        else None
    )

    raw_rules = data.get("conversation_rules")
    if raw_rules is None:
        conversation_rules = ""
    else:
        if not isinstance(raw_rules, str):
            raise _error("conversation_rules must be a string.")
        conversation_rules = raw_rules.strip()

    return CharacterMeta(
        name=name,
        short_name=short_name,
        description=description,
        whisper_names=whisper_names,
        bond_hint=bond_hint,
        conversation_rules=conversation_rules,
    )


def load_character_voices(path: Path, *, locale: str | None = None) -> CharacterVoices:
    """Read and validate the `voice` section of `character.yaml`."""
    data = _load_yaml_dict(path)
    voice = data.get("voice")
    if not isinstance(voice, dict):
        raise _error("must contain a voice section with sample, speed_min, speed_max, candidates, ranges, and defaults.")
    sample = voice.get("sample")
    if not isinstance(sample, str) or not sample.strip():
        raise _error("voice.sample must be a non-empty sample sentence.")
    speed_min, speed_max = voice.get("speed_min"), voice.get("speed_max")
    if not (_is_number(speed_min) and _is_number(speed_max) and 0 < speed_min < speed_max):
        raise _error("voice.speed_min and voice.speed_max must be numbers with 0 < speed_min < speed_max.")
    candidates = _candidates(voice.get("candidates"), locale=locale)
    default_voice = voice.get("default_voice")
    if default_voice is not None:
        if not isinstance(default_voice, str) or not _VOICE_RE.match(default_voice):
            raise _error(f"voice.default_voice '{default_voice}' is not a valid Kokoro voice id.")
        if not any(option.id == default_voice for option in candidates):
            raise _error(f"voice.default_voice '{default_voice}' must be one of voice.candidates.")
    ranges = _ranges(voice.get("ranges"))
    default_speed, defaults = _defaults(voice.get("defaults"), ranges, float(speed_min), float(speed_max))
    tag_words, tag_rise, tag_stretch = _question_tags(voice.get("question_tags"))
    return CharacterVoices(
        candidates,
        sample.strip(),
        float(speed_min),
        float(speed_max),
        ranges,
        default_speed,
        defaults,
        tag_words,
        tag_rise,
        tag_stretch,
        _deliveries(voice.get("deliveries")),
        default_voice,
    )


def _candidates(entries: object, *, locale: str | None = None) -> tuple[VoiceOption, ...]:
    if not isinstance(entries, list) or not entries:
        raise _error("voice.candidates must be a non-empty list of voices with id and label.")
    candidates: list[VoiceOption] = []
    for entry in entries:
        voice_id = entry.get("id") if isinstance(entry, dict) else None
        if not isinstance(voice_id, str) or not _VOICE_RE.match(voice_id):
            raise _error(f"voice '{voice_id}' is not a valid Kokoro voice id (e.g. af_bella or af_bella,af_sky).")
        label = localized_text(entry.get("label"), locale=locale, field="label", where=f"character.yaml: voice '{voice_id}'")
        if any(option.id == voice_id for option in candidates):
            raise _error(f"duplicate voice '{voice_id}'.")
        candidates.append(VoiceOption(voice_id, label))
    return tuple(candidates)


def _ranges(data: object) -> dict[str, tuple[float, float]]:
    if not isinstance(data, dict) or set(data) != set(KNOBS):
        raise _error(f"voice.ranges must provide [min, max] for {', '.join(KNOBS)}.")
    ranges: dict[str, tuple[float, float]] = {}
    for name in KNOBS:
        pair = data[name]
        low, high = KNOB_LIMITS[name]
        if not (
            isinstance(pair, list)
            and len(pair) == 2
            and all(_is_number(v) for v in pair)
            and low <= pair[0] < pair[1] <= high
        ):
            raise _error(f"voice.ranges.{name} must be [min, max] with min < max, between {low:g} and {high:g}.")
        ranges[name] = (float(pair[0]), float(pair[1]))
    return ranges


def _defaults(
    data: object, ranges: dict[str, tuple[float, float]], speed_min: float, speed_max: float
) -> tuple[float, dict[str, float]]:
    if not isinstance(data, dict) or set(data) != {"speed", *KNOBS}:
        raise _error(f"voice.defaults must provide speed, {', '.join(KNOBS)}.")
    speed = data["speed"]
    if not (_is_number(speed) and speed_min <= speed <= speed_max):
        raise _error("voice.defaults.speed must be between speed_min and speed_max.")
    for name in KNOBS:
        value = data[name]
        if not (_is_number(value) and ranges[name][0] <= value <= ranges[name][1]):
            raise _error(f"voice.defaults.{name} must be within voice.ranges.{name}.")
    return float(speed), {name: float(data[name]) for name in KNOBS}


def _question_tags(data: object) -> tuple[tuple[str, ...], float, float]:
    if data is None:
        return (), 0.0, 1.0
    if not isinstance(data, dict) or set(data) != {"words", "rise", "stretch"}:
        raise _error("voice.question_tags must provide words, rise, and stretch.")
    words, rise, stretch = data["words"], data["rise"], data["stretch"]
    if not (_is_number(rise) and 0 <= rise <= TAG_RISE_MAX and _is_number(stretch) and 1 <= stretch <= TAG_STRETCH_MAX):
        raise _error(
            f"voice.question_tags: rise must be 0 to {TAG_RISE_MAX:g} semitones and stretch 1 to {TAG_STRETCH_MAX:g}."
        )
    if not isinstance(words, list):
        raise _error("voice.question_tags.words must be a list of words.")
    clean: list[str] = []
    for word in words:
        if not isinstance(word, str) or not _TAG_RE.match(word.strip().lower()):
            raise _error(f"question tag '{word}' must be a single English word.")
        normalized = word.strip().lower()
        if normalized not in clean:
            clean.append(normalized)
    return tuple(clean), float(rise), float(stretch)


def _deliveries(data: object) -> dict[str, Delivery]:
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise _error("voice.deliveries must map each face to speed, pitch, and expressiveness.")
    deliveries: dict[str, Delivery] = {}
    for face, values in data.items():
        if not isinstance(face, str) or not _FACE_RE.match(face):
            raise _error(f"voice.deliveries: '{face}' is not a valid face id from avatar.yaml.")
        if not isinstance(values, dict) or not values or not set(values) <= set(DELIVERY_LIMITS):
            raise _error(f"voice.deliveries.{face} must provide speed, pitch, or expressiveness.")
        for name, value in values.items():
            low, high = DELIVERY_LIMITS[name]
            if not (_is_number(value) and low <= value <= high):
                raise _error(f"voice.deliveries.{face}.{name} must be from {low:g} to {high:g}.")
        deliveries[face] = Delivery(**{name: float(value) for name, value in values.items()})
    return deliveries


def summarize_character(pack: CharacterPack, *, locale: str | None = None) -> CharacterSummary:
    """Summarize a character pack safely, capturing YAML validation errors in `error`."""
    has_avatar = pack.has_avatar()
    char_yaml = pack._safe_child("character.yaml")
    if char_yaml is None:
        return CharacterSummary(
            id=pack.id,
            name=pack.id,
            description="",
            has_avatar=has_avatar,
            source=pack.source,
            error=f"character.yaml: missing or unsafe for character '{pack.id}'.",
        )
    try:
        from app.coach.bond import load_bond

        meta = load_character_meta(char_yaml, locale=locale)
        load_character_voices(char_yaml, locale=locale)
        load_bond(char_yaml, locale=locale)
    except ValueError as exc:
        return CharacterSummary(
            id=pack.id,
            name=pack.id,
            description="",
            has_avatar=has_avatar,
            source=pack.source,
            error=str(exc),
        )
    return CharacterSummary(
        id=pack.id,
        name=meta.name,
        description=meta.description,
        has_avatar=has_avatar,
        source=pack.source,
        error=None,
    )


def resolve_voice_choice(
    saved_voice: tuple[str, float] | None,
    saved_knobs: dict[str, float] | None,
    voices: CharacterVoices | None,
    settings: Settings,
) -> tuple[str, float, VoiceStyle]:
    """Resolve effective Kokoro voice, speed, and VoiceStyle using per-character and env precedence."""
    if saved_voice is not None:
        voice, speed = saved_voice
    else:
        if settings.tts_voice_explicit:
            voice = settings.tts_voice
        elif voices is not None and voices.default_voice:
            voice = voices.default_voice
        else:
            voice = settings.tts_voice
        speed = voices.default_speed if voices is not None else 1.0
    style = voices.style(saved_knobs) if voices is not None else VoiceStyle()
    return voice, speed, style
