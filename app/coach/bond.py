"""The companion's bond with the student: affection (0-200, based on days studied), mood, and relationship stage.
Numbers and prompt texts are editable in `character.yaml` (`affection`, `moods`, and `stages` sections). Mostly pure
calculation; only `standing_of` reads the database (studied days and conversations). A mood can bring its own
relationship stage (`Mood.stage`, e.g. "dating" from 150), which overrides the conversation-based stage while active."""
from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo
from pathlib import Path

from app.coach.character import DEFAULT_CHARACTER_ID, load_yaml_file
from app.i18n import localized_text
from app.store.db import Store

DEFAULT_CHARACTER_PATH = (
    Path(__file__).resolve().parent.parent.parent / "characters" / DEFAULT_CHARACTER_ID / "character.yaml"
)

AFFECTION_MIN, AFFECTION_MAX = 0, 200
COUNTED_ANSWERS = 4  # student answers required for a conversation to count toward the relationship
_ID_RE = re.compile(r"^[a-z_]+$")
MOOD_TONES: tuple[str, ...] = ("cool", "slate", "amber", "coral", "rose", "magenta", "crimson")
DEFAULT_MOOD_TONE = "amber"


@dataclass(frozen=True)
class AffectionRules:
    start: int  # affection on the first studied day
    study_gain: int  # amount added per subsequent studied day
    miss_step: int  # amount subtracted on the first missed day of a streak (k-th day subtracts miss_step * k)
    miss_max: int  # maximum subtracted per missed day
    high_from: int  # from this affection level, each studied day adds high_gain instead of study_gain
    high_gain: int


@dataclass(frozen=True)
class Stage:
    id: str
    label: str
    at: int  # conversations from which this stage applies (0 for a mood-based stage, which ignores conversations)
    prompt: str


@dataclass(frozen=True)
class Mood:
    id: str
    label: str
    start: int  # `from` in YAML: affection threshold where this tier starts
    face: str  # her idle face
    prompt: str
    stage: Stage | None = None  # active relationship stage during this tier, overriding conversation-based stage
    tone: str = DEFAULT_MOOD_TONE


@dataclass(frozen=True)
class BondConfig:
    affection: AffectionRules
    moods: tuple[Mood, ...]
    stages: tuple[Stage, ...]


@dataclass(frozen=True)
class Standing:
    streak: int
    studied_days: int
    days_away: int
    affection: int
    mood: Mood
    stage: Stage  # active relationship stage: mood's stage if present, otherwise conversation-based
    conversations: int
    next_at: int | None  # next conversation-based stage threshold
    base_stage: Stage  # conversation-based relationship stage


def _error(message: str) -> ValueError:
    return ValueError(f"character.yaml: {message}")


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def load_bond(path: Path = DEFAULT_CHARACTER_PATH, *, locale: str | None = None) -> BondConfig:
    """Read and validate the `affection`, `moods`, and `stages` sections of `character.yaml`. Raises ValueError starting
    with "character.yaml:"."""
    data = load_yaml_file(path, label="character.yaml")
    if not isinstance(data, dict):
        raise _error("must contain affection, moods, and stages sections.")
    rules = _rules(data.get("affection"))
    moods = tuple(Mood(e["id"], e["label"], e["from"], e["face"], e["prompt"], _mood_stage(e, locale=locale), e["tone"])
                  for e in _entries(data.get("moods"), "moods", "from", AFFECTION_MAX, face=True, tone=True, locale=locale))
    stages = tuple(Stage(e["id"], e["label"], e["at"], e["prompt"])
                   for e in _entries(data.get("stages"), "stages", "at", None, face=False, locale=locale))
    stage_ids = {stage.id for stage in stages}
    for mood in moods:
        if mood.stage is not None and mood.stage.id in stage_ids:
            raise _error(f"moods: stage '{mood.stage.id}' on '{mood.id}' duplicates an entry in stages.")
    return BondConfig(rules, moods, stages)


def _mood_stage(entry: dict, *, locale: str | None = None) -> Stage | None:
    """The relationship stage carried by a mood (`stage: {id, label, prompt}`), or None if absent."""
    data = entry.get("stage")
    if data is None:
        return None
    where = f"moods: stage on '{entry['id']}'"
    if not isinstance(data, dict):
        raise _error(f"{where} must provide id, label, and prompt.")
    stage_id = data.get("id")
    if not isinstance(stage_id, str) or not _ID_RE.match(stage_id):
        raise _error(f"{where} needs a lowercase underscore id (got {stage_id!r}).")
    label = localized_text(data.get("label"), locale=locale, field="label", where=f"character.yaml: {where}")
    prompt = data.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        raise _error(f"{where} needs a prompt.")
    return Stage(stage_id, label, 0, prompt.strip())


def _rules(data: object) -> AffectionRules:
    names = ("start", "study_gain", "miss_step", "miss_max", "high_from", "high_gain")
    if not isinstance(data, dict) or set(data) != set(names):
        raise _error(f"affection must provide {', '.join(names)}.")
    if not all(_is_int(data[name]) and data[name] >= 0 for name in names):
        raise _error(f"affection: {', '.join(names)} must be integers >= 0.")
    for name in ("start", "high_from"):
        if data[name] > AFFECTION_MAX:
            raise _error(f"affection.{name} cannot exceed {AFFECTION_MAX}.")
    if data["miss_step"] > data["miss_max"]:
        raise _error("affection.miss_step cannot exceed miss_max.")
    return AffectionRules(*(data[name] for name in names))


def _entries(
    entries: object,
    section: str,
    key: str,
    key_max: int | None,
    face: bool,
    *,
    tone: bool = False,
    locale: str | None = None,
) -> list[dict]:
    if not isinstance(entries, list) or not entries:
        raise _error(f"{section} must be a list with id, label, {key}{', face' if face else ''}, and prompt.")
    seen: set[str] = set()
    previous: int | None = None
    parsed: list[dict] = []
    for entry in entries:
        entry_id = entry.get("id") if isinstance(entry, dict) else None
        if not isinstance(entry_id, str) or not _ID_RE.match(entry_id):
            raise _error(f"{section}: id '{entry_id}' must use lowercase letters and underscores.")
        if entry_id in seen:
            raise _error(f"{section}: duplicate id '{entry_id}'.")
        seen.add(entry_id)
        label = localized_text(entry.get("label"), locale=locale, field="label", where=f"character.yaml: {section} '{entry_id}'")
        prompt = entry.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            raise _error(f"{section}: '{entry_id}' is missing prompt.")
        if face and (not isinstance(entry.get("face"), str) or not _ID_RE.match(entry["face"])):
            raise _error(f"{section}: face for '{entry_id}' must be an id from avatar.yaml.")
        extra: dict[str, object] = {}
        if tone:
            raw_tone = entry.get("tone")
            if raw_tone is None:
                extra["tone"] = DEFAULT_MOOD_TONE
            elif not isinstance(raw_tone, str) or raw_tone not in MOOD_TONES:
                raise _error(
                    f"{section}: tone for '{entry_id}' must be one of {', '.join(MOOD_TONES)} (got {raw_tone!r})."
                )
            else:
                extra["tone"] = raw_tone
        value = entry.get(key)
        limit = f" from 0 to {key_max}" if key_max is not None else " >= 0"
        if not _is_int(value) or value < 0 or (key_max is not None and value > key_max):
            raise _error(f"{section}: '{entry_id}' needs an integer {key}{limit}.")
        if previous is None and value != 0:
            raise _error(f"{section}: first entry ({entry_id}) must have {key}: 0.")
        if previous is not None and value <= previous:
            raise _error(f"{section}: {key} must be strictly increasing ('{entry_id}' is not greater than previous).")
        previous = value
        parsed.append({**entry, **extra, "label": label, "prompt": prompt.strip()})
    return parsed


def _past(days: Collection[date], today: date) -> list[date]:
    return sorted({day for day in days if day <= today})


def affection_of(days: Collection[date], today: date, rules: AffectionRules) -> int:
    """Today's affection: from the first studied day through today, +study_gain per studied day (+high_gain if
    affection was already at high_from or higher) and -min(miss_step * k, miss_max) per missed day (k: its position in
    the missed streak), clamped to 0-200 at each step. Today unstudied does not count."""
    studied = _past(days, today)
    if not studied:
        return rules.start
    studied_set = set(studied)
    affection, missed = rules.start, 0
    day = studied[0]
    while day <= today:
        if day in studied_set:
            if day != studied[0]:
                gain = rules.study_gain if affection < rules.high_from else rules.high_gain
                affection = min(AFFECTION_MAX, affection + gain)
            missed = 0
        elif day != today:
            missed += 1
            affection = max(AFFECTION_MIN, affection - min(rules.miss_step * missed, rules.miss_max))
        day += timedelta(days=1)
    return affection


def streak_of(days: Collection[date], today: date) -> int:
    """Consecutive studied days ending today, or yesterday if the student has not practiced today yet."""
    studied = set(_past(days, today))
    day = today if today in studied else today - timedelta(days=1)
    streak = 0
    while day in studied:
        streak += 1
        day -= timedelta(days=1)
    return streak


def days_away_of(days: Collection[date], today: date) -> int:
    """Days missed since the last studied day, excluding today."""
    studied = _past(days, today)
    if not studied:
        return 0
    return max(0, (today - studied[-1]).days - 1)


def mood_for(affection: int, moods: Sequence[Mood]) -> Mood:
    """The last tier with start <= affection."""
    return [mood for mood in moods if mood.start <= affection][-1]


def stage_for(conversations: int, stages: Sequence[Stage]) -> tuple[Stage, int | None]:
    """The stage for that conversation count and the threshold for the next one (None on the last stage)."""
    index = max(i for i, stage in enumerate(stages) if stage.at <= conversations)
    upcoming = stages[index + 1].at if index + 1 < len(stages) else None
    return stages[index], upcoming


def compute_standing(days: Collection[date], conversations: int, config: BondConfig, today: date) -> Standing:
    affection = affection_of(days, today, config.affection)
    mood = mood_for(affection, config.moods)
    base_stage, next_at = stage_for(conversations, config.stages)
    return Standing(streak_of(days, today), len(_past(days, today)), days_away_of(days, today), affection,
                    mood, mood.stage or base_stage, conversations, next_at, base_stage)


def standing_of(store: Store, config: BondConfig, today: date | None = None, tz: tzinfo | None = None) -> Standing:
    """The bond from the database: studied days and counted conversations. `today` defaults to today in `tz`."""
    if today is None:
        today = datetime.now(tz).date()
    return compute_standing(store.studied_days(tz), store.counted_conversations(COUNTED_ANSWERS), config, today)
