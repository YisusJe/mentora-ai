"""Companion REST API: character discovery and switching, bond status, memories, 3D avatar config/assets,
and per-character Kokoro voice configuration."""
from __future__ import annotations

import asyncio
import base64
import logging
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field, field_validator

from app.coach import avatar
from app.coach.avatar import AvatarConfig, FaceMix
from app.coach.bond import AFFECTION_MAX, Standing, days_away_of, load_bond, standing_of, streak_of
from app.coach.character import (
    CharacterPack,
    CharacterVoices,
    discover_characters,
    find_character,
    is_valid_character_id,
    load_character_meta,
    load_character_voices,
    resolve_voice_choice,
    summarize_character,
)
from app.coach.lines import load_companion_lines
from app.i18n import DEFAULT_LOCALE, t
from app.model_errors import AUDIO_FAILED, model_failure
from app.origin import require_origin
from app.voice.style import KNOBS

if TYPE_CHECKING:
    from app.main import Services

log = logging.getLogger(__name__)
router = APIRouter()
ANIMATIONS_URL = "/api/avatar/animations/"
REVALIDATE = {"Cache-Control": "no-cache"}
TTS_TEXT_MAX = 200
MODEL_MISSING = t("companion.no_model", locale=DEFAULT_LOCALE)
ANIMATION_MISSING = t("companion.animation_missing", locale=DEFAULT_LOCALE)
VOICE_NOT_ALLOWED = t("companion.voice_not_allowed", locale=DEFAULT_LOCALE)
VOICE_LOAD_FAILED = t("companion.voice_load_failed", locale=DEFAULT_LOCALE)
MEMORY_NOT_FOUND = t("companion.memory_not_found", locale=DEFAULT_LOCALE)

# When avatar.yaml is missing (optional) or broken, the avatar renders in neutral without gestures or clips.
NEUTRAL_ONLY = AvatarConfig({avatar.NEUTRAL_FACE: FaceMix({}, {})}, (avatar.NEUTRAL_FACE,), (avatar.NEUTRAL_FACE,), {}, ())


class CharacterIn(BaseModel):
    character_id: Annotated[str, Field(max_length=100)]


class VoiceIn(BaseModel):
    voice: Annotated[str, Field(max_length=100)]
    speed: float
    # Optional guard so a stale Profile save cannot overwrite a newly selected character's voice.
    character_id: Annotated[str | None, Field(max_length=100)] = None
    # Companion voice knobs; omitted ones remain unchanged.
    pitch: float | None = None
    timbre: float | None = None
    expressiveness: float | None = None
    pauses: float | None = None

    @field_validator("speed", *KNOBS, mode="before")
    @classmethod
    def _not_a_bool(cls, value: object) -> object:
        """pydantic reads true as 1.0: a boolean is neither a speed nor a knob."""
        if isinstance(value, bool):
            raise ValueError(t("companion.knob_not_number"))
        return value


def _services(request: Request) -> Services:
    return request.app.state.services


def _is_link(path: Path) -> bool:
    """Return True if path is a symlink, Windows junction, or cannot be inspected safely."""
    try:
        return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())
    except (OSError, ValueError):
        return True


def _characters_payload(services: Services) -> dict:
    packs = discover_characters(services.settings.characters_dir, services.settings.local_characters_dir)
    return {
        "active": services.character_id,
        "characters": [asdict(summarize_character(p)) for p in packs],
    }


def _avatar_config(pack: CharacterPack) -> tuple[AvatarConfig, str | None]:
    if _is_link(pack.root):
        return NEUTRAL_ONLY, "avatar.yaml: unsafe character directory."
    path = pack.safe_path("avatar.yaml")
    if path is None:
        if _is_link(pack.avatar_yaml):
            return NEUTRAL_ONLY, "avatar.yaml: cannot read symlink or junction."
        return NEUTRAL_ONLY, None
    if not path.is_file():
        return NEUTRAL_ONLY, "avatar.yaml: must be a regular file."
    try:
        return avatar.load_avatar_config(path), None
    except ValueError as exc:
        log.warning("%s Companion stays in neutral.", exc)
        return NEUTRAL_ONLY, str(exc)


def standing_json(standing: Standing) -> dict:
    """The bond for the browser: streak, days, affection (and its max), mood (with tone), and stage."""
    mood, stage = standing.mood, standing.stage
    by_affection = stage is not standing.base_stage
    return {
        "streak": standing.streak,
        "studied_days": standing.studied_days,
        "days_away": standing.days_away,
        "affection": standing.affection,
        "affection_max": AFFECTION_MAX,
        "mood": {"id": mood.id, "label": mood.label, "face": mood.face, "tone": mood.tone},
        "stage": {
            "id": stage.id,
            "label": stage.label,
            "conversations": standing.conversations,
            "next_at": standing.next_at,
            "by_affection": by_affection,
            "base_label": standing.base_stage.label,
            "affection_from": mood.start if by_affection else None,
        },
    }


def companion_line(services: Services, verdict: str, professional: bool) -> dict | None:
    """Reaction to a pronunciation attempt without repeating the previous line; None with warning if YAML is broken."""
    pack = services.active_character()
    char_yaml = pack.safe_path("character.yaml")
    lines_yaml = pack.safe_path("lines.yaml")
    if char_yaml is None or not char_yaml.is_file() or lines_yaml is None or not lines_yaml.is_file():
        log.warning("Missing or unsafe character.yaml or lines.yaml for '%s'. Skipping reaction.", pack.id)
        return None
    try:
        config = load_bond(char_yaml)
        lines = load_companion_lines([mood.id for mood in config.moods], lines_yaml)
    except ValueError as exc:
        log.warning("%s Companion will not react to the attempt.", exc)
        return None
    try:
        mood_id = None if professional else standing_of(services.store, config).mood.id
    except Exception:  # the attempt is already saved: a database error does not break it
        log.exception("Could not compute companion mood; skipping reaction to the attempt.")
        return None
    line = lines.reaction(mood_id, verdict, avoid=services.last_companion_line)
    services.last_companion_line = line.text
    return {"text": line.text, "face": line.face}


def companion_voices(services: Services, pack: CharacterPack | None = None) -> CharacterVoices:
    """Load `voice` config from the active character pack's `character.yaml`; 500 if missing, unsafe, or broken."""
    active_pack = pack if pack is not None else services.active_character()
    char_yaml = active_pack.safe_path("character.yaml")
    if char_yaml is None or not char_yaml.is_file():
        raise HTTPException(
            status_code=500,
            detail=t(
                "companion.character_broken",
                reason=f"character.yaml: missing or unsafe for character '{active_pack.id}'.",
            ),
        )
    try:
        return load_character_voices(char_yaml)
    except ValueError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


def requested_knobs(
    current: dict[str, float], given: dict[str, float | None], options: CharacterVoices
) -> dict[str, float]:
    """Current knobs overlaid with incoming ones; 422 if any incoming knob is out of range (omitted ones
    are not validated: if character.yaml changed the range, they stay valid until changed)."""
    sent = {name: value for name, value in given.items() if value is not None}
    if sent and not options.allows_knobs({**options.defaults, **sent}):
        raise HTTPException(status_code=422, detail=t("companion.voice_not_allowed"))
    return {**current, **sent}


def current_voice(tts) -> dict:
    return {"voice": tts.voice, "speed": tts.speed, **tts.style.knobs()}


def _degraded_status(services: Services, data: dict, error: str) -> dict:
    days = services.store.studied_days()
    today = datetime.now().date()
    data.update({
        "streak": streak_of(days, today),
        "studied_days": len([d for d in days if d <= today]),
        "days_away": days_away_of(days, today),
        "affection": None,
        "affection_max": AFFECTION_MAX,
        "mood": None,
        "stage": None,
        "greeting": None,
        "error": error,
    })
    return data


@router.get("/api/characters")
async def list_characters(request: Request) -> dict:
    return _characters_payload(_services(request))


async def _rollback_tts(tts, voice: str, speed: float, style) -> None:
    try:
        await asyncio.to_thread(tts.set_voice, voice, speed, style)
    except Exception:
        log.exception("Failed to roll back TTS voice to %s after persistence error", voice)


@router.put("/api/character")
async def switch_character(body: CharacterIn, request: Request) -> dict:
    """Switch active companion pack atomically: validate ID, existence, meta+voices+bond, and apply TTS voice before
    persisting DB state or updating `services.character_id`."""
    require_origin(request)
    if not is_valid_character_id(body.character_id):
        raise HTTPException(status_code=422, detail=t("companion.character_invalid"))
    services = _services(request)
    async with services.companion_lock:
        pack = find_character(body.character_id, services.settings.characters_dir, services.settings.local_characters_dir)
        if pack is None:
            raise HTTPException(status_code=404, detail=t("companion.character_not_found"))
        char_yaml = pack.safe_path("character.yaml")
        if char_yaml is None or not char_yaml.is_file():
            raise HTTPException(
                status_code=422,
                detail=t("companion.character_broken", reason=f"character.yaml: missing or unsafe for character '{pack.id}'."),
            )
        try:
            load_character_meta(char_yaml)
            voices = load_character_voices(char_yaml)
            load_bond(char_yaml)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=t("companion.character_broken", reason=str(exc))) from exc
        target_voice, target_speed, target_style = resolve_voice_choice(
            services.store.get_companion_voice(pack.id),
            services.store.get_companion_knobs(pack.id),
            voices,
            services.settings,
        )
        prev_voice, prev_speed, prev_style = services.tts.voice, services.tts.speed, services.tts.style
        try:
            await asyncio.to_thread(services.tts.set_voice, target_voice, target_speed, target_style)
        except Exception as exc:
            log.exception("Could not load voice %s for character %s", target_voice, pack.id)
            reason = str(exc).rstrip(".") or type(exc).__name__
            raise HTTPException(status_code=503, detail=f"{t('companion.voice_load_failed')}: {reason}.") from exc
        try:
            services.store.set_character_id(pack.id)
        except Exception:
            await _rollback_tts(services.tts, prev_voice, prev_speed, prev_style)
            raise
        services.character_id = pack.id
        services.last_companion_line = None
        return _characters_payload(services)


@router.get("/api/companion")
async def companion_status(request: Request) -> dict:
    """Active companion status: identity, streak, affection, mood (with tone), stage, and greeting.
    Degrades cleanly with `error` when character.yaml or lines.yaml is missing, unsafe, or broken."""
    services = _services(request)
    pack = services.active_character()
    data: dict = {
        "id": pack.id,
        "name": pack.id,
        "avatar": pack.has_avatar(),
        "bond_hint": None,
    }
    char_yaml = pack.safe_path("character.yaml")
    if char_yaml is None or not char_yaml.is_file():
        return _degraded_status(services, data, f"character.yaml: missing or unsafe for character '{pack.id}'.")
    try:
        meta = load_character_meta(char_yaml)
    except ValueError as exc:
        log.warning("%s Companion status has no metadata or mood.", exc)
        return _degraded_status(services, data, str(exc))
    data["name"] = meta.name
    data["bond_hint"] = meta.bond_hint
    try:
        config = load_bond(char_yaml)
    except ValueError as exc:
        log.warning("%s Companion status has no mood.", exc)
        return _degraded_status(services, data, str(exc))
    standing = standing_of(services.store, config)
    data.update(standing_json(standing))
    data["greeting"] = None
    lines_yaml = pack.safe_path("lines.yaml")
    if lines_yaml is None or not lines_yaml.is_file():
        data["error"] = f"lines.yaml: missing or unsafe for character '{pack.id}'."
        return data
    try:
        lines = load_companion_lines([mood.id for mood in config.moods], lines_yaml)
    except ValueError as exc:
        log.warning("%s Companion status has no greeting.", exc)
        data["error"] = str(exc)
        return data
    greeting = lines.greeting(standing.mood.id)
    data["greeting"] = {"text": greeting.text, "face": greeting.face}
    return data


@router.get("/api/companion/memories")
async def memories(request: Request) -> dict:
    services = _services(request)
    return {
        "memories": [
            {"id": item.id, "text": item.text, "created_at": item.created_at}
            for item in services.store.list_companion_memories(services.character_id)
        ]
    }


@router.delete("/api/companion/memories/{memory_id}", status_code=204)
async def delete_memory(memory_id: int, request: Request) -> Response:
    require_origin(request)
    services = _services(request)
    if not services.store.remove_companion_memory(services.character_id, memory_id):
        raise HTTPException(status_code=404, detail=t("companion.memory_not_found"))
    return Response(status_code=204)


@router.get("/api/avatar/config")
async def avatar_config(request: Request) -> dict:
    """Data needed by the browser to render the active character: id, model flag, faces, and safe existing clips."""
    pack = _services(request).active_character()
    config, error = _avatar_config(pack)
    data = {
        "character_id": pack.id,
        "model": pack.has_avatar(),
        "faces": {
            face_id: {
                "expressions": face.expressions,
                "morphs": face.morphs,
                "eyes_closed": face.eyes_closed,
                "tongue": face.tongue,
                "while_speaking": face.while_speaking,
            }
            for face_id, face in config.faces.items()
        },
        "moves": {
            move: ANIMATIONS_URL + name
            for move, name in config.moves.items()
            if pack.safe_animation_path(name) is not None
        },
        "idles": [
            ANIMATIONS_URL + name
            for name in config.idles
            if pack.safe_animation_path(name) is not None
        ],
    }
    if error:
        data["error"] = error
    return data


@router.get("/api/avatar/model")
async def avatar_model(request: Request) -> FileResponse:
    pack = _services(request).active_character()
    path = pack.safe_path("avatar.vrm")
    if path is None or not path.is_file():
        raise HTTPException(status_code=404, detail=t("companion.no_model"))
    return FileResponse(path, media_type="model/gltf-binary", headers=REVALIDATE)


@router.get("/api/avatar/animations/{name}")
async def avatar_animation(name: str, request: Request) -> FileResponse:
    """Serve a clip only if listed in the active pack's avatar.yaml and safely inside its animations/ directory."""
    pack = _services(request).active_character()
    files = {file: file for file in _avatar_config(pack)[0].animation_files()}
    file = files.get(name)
    path = pack.safe_animation_path(file) if file else None
    if path is None:
        raise HTTPException(status_code=404, detail=t("companion.animation_missing"))
    return FileResponse(path, media_type="application/octet-stream", headers=REVALIDATE)


@router.get("/api/companion/voices")
async def voices(request: Request) -> dict:
    services = _services(request)
    async with services.companion_lock:
        pack = services.active_character()
        options = companion_voices(services, pack)
        current = current_voice(services.tts)
    return {
        "character_id": pack.id,
        "candidates": [{"id": option.id, "label": option.label} for option in options.candidates],
        "current": current,
        "sample": options.sample,
        "speed_min": options.speed_min,
        "speed_max": options.speed_max,
        "knobs": {name: {"min": options.ranges[name][0], "max": options.ranges[name][1]} for name in KNOBS},
    }


@router.put("/api/companion/voice")
async def put_voice(body: VoiceIn, request: Request) -> dict:
    """Change the active companion's voice (and knobs) and persist them per character.
    If Kokoro cannot load it, return 503 and leave the previous voice active and saved."""
    require_origin(request)
    services = _services(request)
    async with services.companion_lock:
        character_id = services.character_id
        if body.character_id is not None and body.character_id != character_id:
            raise HTTPException(status_code=409, detail=t("companion.character_changed"))
        pack = services.active_character()
        options = companion_voices(services, pack)
        if not options.allows(body.voice, body.speed):
            raise HTTPException(status_code=422, detail=t("companion.voice_not_allowed"))
        knobs = requested_knobs(services.tts.style.knobs(), {name: getattr(body, name) for name in KNOBS}, options)
        prev_voice, prev_speed, prev_style = services.tts.voice, services.tts.speed, services.tts.style
        try:
            await asyncio.to_thread(services.tts.set_voice, body.voice, body.speed, options.style(knobs))
        except Exception as exc:
            log.exception("Could not load voice %s", body.voice)
            reason = str(exc).rstrip(".") or type(exc).__name__
            raise HTTPException(status_code=503, detail=f"{t('companion.voice_load_failed')}: {reason}.") from exc
        try:
            services.store.set_companion_voice(character_id, body.voice, body.speed, knobs)
        except Exception:
            await _rollback_tts(services.tts, prev_voice, prev_speed, prev_style)
            raise
        return current_voice(services.tts)


@router.get("/api/companion/say")
async def companion_say(
    request: Request,
    text: Annotated[str, Query(max_length=TTS_TEXT_MAX)] = "",
    face: Annotated[str | None, Query(max_length=40)] = None,
) -> dict:
    """Speak a short companion line with a face delivery (`voice.deliveries` in character.yaml) and viseme timeline.
    Falls back to the companion's plain voice when the face has no delivery or character.yaml is broken/unsafe."""
    if not text.strip():
        raise HTTPException(status_code=422, detail=t("main.missing_text"))
    services = _services(request)
    synthesizer = services.tts
    speed, style = None, None
    async with services.companion_lock:
        pack = services.active_character()
        char_yaml = pack.safe_path("character.yaml")
        delivery = None
        if char_yaml is not None and char_yaml.is_file():
            try:
                delivery = load_character_voices(char_yaml).delivery(face)
            except ValueError as exc:
                log.warning("%s Companion speaks without facial delivery tone.", exc)
        base_voice, base_speed, base_style = synthesizer.voice, synthesizer.speed, synthesizer.style
    if delivery is not None:
        speed, style = delivery.apply(base_speed, base_style)
    else:
        speed, style = base_speed, base_style
    try:
        speech = await asyncio.to_thread(synthesizer.synthesize_timed, text, speed, style, voice=base_voice)
    except Exception as exc:
        raise model_failure(AUDIO_FAILED, exc) from exc
    return {
        "mime": "audio/wav",
        "audio_b64": base64.b64encode(speech.wav).decode("ascii"),
        "visemes": [list(segment) for segment in speech.visemes],
    }
