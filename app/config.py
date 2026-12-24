"""Environment variable configuration with the COACH_ prefix (e.g. COACH_COACH_MODEL=opus)."""
from __future__ import annotations

import math
import os
import re
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parent.parent

VALID_BRAIN_PROVIDERS = ("agy", "claude", "openai")
DOTENV_MAX_BYTES = 64 * 1024
OPENAI_MAX_TOOL_ROUNDS_MIN = 1
OPENAI_MAX_TOOL_ROUNDS_MAX = 200

_DOTENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\Z")
_OPENAI_EFFORT_RE = re.compile(r"^[a-z0-9_-]{1,32}\Z")
_INT_RE = re.compile(r"^[+-]?[0-9]+\Z")
_DOUBLE_QUOTE_ESCAPES: dict[str, str] = {
    '"': '"',
    "\\": "\\",
    "n": "\n",
    "r": "\r",
    "t": "\t",
}
AGY_EFFORT_FAMILIES = (
    "gemini-4-hydrogen",
    "gemini-4-carbon",
    "gemini-4-neon",
    "claude-sonnet-5-5",
    "claude-opus-5-5",
)
AGY_EFFORT_LEVELS = ("low", "medium", "high", "xhigh")


def _parse_dotenv_value(raw_val: str, line_no: int) -> str:
    """Parse a dotenv value (single-quoted literal, double-quoted with escapes, or unquoted)."""
    val = raw_val.lstrip()
    if not val:
        return ""
    if val.startswith("'"):
        end = val.find("'", 1)
        if end == -1:
            raise ValueError(f"Unclosed single quote on dotenv line {line_no}.")
        trailing = val[end + 1:].strip()
        if trailing and not trailing.startswith("#"):
            raise ValueError(f"Malformed dotenv line {line_no}.")
        return val[1:end]
    if val.startswith('"'):
        out: list[str] = []
        i = 1
        length = len(val)
        while i < length:
            ch = val[i]
            if ch == "\\":
                if i + 1 >= length:
                    raise ValueError(f"Unclosed double quote on dotenv line {line_no}.")
                nxt = val[i + 1]
                out.append(_DOUBLE_QUOTE_ESCAPES.get(nxt, "\\" + nxt))
                i += 2
                continue
            if ch == '"':
                trailing = val[i + 1:].strip()
                if trailing and not trailing.startswith("#"):
                    raise ValueError(f"Malformed dotenv line {line_no}.")
                return "".join(out)
            out.append(ch)
            i += 1
        raise ValueError(f"Unclosed double quote on dotenv line {line_no}.")
    for idx, ch in enumerate(raw_val):
        if ch == "#" and idx > 0 and raw_val[idx - 1].isspace():
            raw_val = raw_val[:idx]
            break
    return raw_val.strip()


def load_dotenv_file(path: Path) -> dict[str, str]:
    """Load key=value pairs from a regular UTF-8 dotenv file without mutating `os.environ`."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise ValueError(f"Cannot inspect dotenv file {path.name}: {exc}") from exc

    reparse_attr = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    is_reparse = bool(getattr(st, "st_reparse_tag", 0)) or (
        bool(reparse_attr) and bool(getattr(st, "st_file_attributes", 0) & reparse_attr)
    )
    if (
        stat.S_ISLNK(st.st_mode)
        or is_reparse
        or path.is_symlink()
        or (hasattr(path, "is_junction") and path.is_junction())
    ):
        raise ValueError(f"Refusing to load dotenv symlink or reparse point: {path.name}.")
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"Refusing to load non-regular dotenv file: {path.name}.")
    if st.st_size > DOTENV_MAX_BYTES:
        raise ValueError(f"Dotenv file exceeds {DOTENV_MAX_BYTES} bytes: {path.name}.")

    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ValueError(f"Cannot read dotenv file {path.name}: {exc}") from exc
    if len(raw) > DOTENV_MAX_BYTES:
        raise ValueError(f"Dotenv file exceeds {DOTENV_MAX_BYTES} bytes: {path.name}.")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError(f"Invalid UTF-8 in dotenv file {path.name}.") from exc

    values: dict[str, str] = {}
    for line_no, raw_line in enumerate(text.splitlines(), 1):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("export") and len(stripped) > 6 and stripped[6].isspace():
            stripped = stripped[6:].lstrip()
        if "=" not in stripped:
            raise ValueError(f"Malformed dotenv line {line_no}.")
        raw_key, raw_val = stripped.split("=", 1)
        key = raw_key.strip()
        if not _DOTENV_KEY_RE.fullmatch(key):
            raise ValueError(f"Invalid dotenv variable name on line {line_no}.")
        values[key] = _parse_dotenv_value(raw_val, line_no)
    return values


def _has_forbidden_url_char(text: str, *, allow_ascii_space_tab: bool) -> bool:
    for c in text:
        code = ord(c)
        if code < 0x20 or code == 0x7F or (0x80 <= code <= 0x9F):
            return True
        if c.isspace():
            if not allow_ascii_space_tab or c not in (" ", "\t"):
                return True
    return False


def normalize_openai_base_url(raw: str) -> str:
    """Validate and normalize `COACH_OPENAI_BASE_URL` to a base URL without `/chat/completions`."""
    if not isinstance(raw, str):
        raise ValueError("COACH_OPENAI_BASE_URL must be a string.")
    if not raw.strip() and all(c in (" ", "\t") for c in raw):
        return ""
    if _has_forbidden_url_char(raw, allow_ascii_space_tab=True):
        raise ValueError("COACH_OPENAI_BASE_URL contains invalid control or whitespace characters.")
    candidate = raw.strip()
    if not candidate:
        return ""
    if _has_forbidden_url_char(candidate, allow_ascii_space_tab=False) or "\\" in candidate:
        raise ValueError("COACH_OPENAI_BASE_URL contains invalid whitespace, backslash, or control characters.")
    if "?" in candidate or "#" in candidate:
        raise ValueError("COACH_OPENAI_BASE_URL must not contain a query string or fragment.")
    parsed = urlsplit(candidate)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError("COACH_OPENAI_BASE_URL must use http or https.")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("COACH_OPENAI_BASE_URL must not contain credentials.")
    if not parsed.hostname:
        raise ValueError("COACH_OPENAI_BASE_URL must include a hostname.")
    port = parsed.port
    if port is not None and port <= 0:
        raise ValueError("COACH_OPENAI_BASE_URL port must be positive.")
    path = parsed.path.rstrip("/")
    if path.endswith("/chat/completions"):
        path = path[:-len("/chat/completions")].rstrip("/")
    return urlunsplit((scheme, parsed.netloc, path, "", ""))


def resolve_agy_model(model: str, effort: str) -> tuple[str, str | None]:
    """Normalize model and effort for `agy`, avoiding conflict when the slug already encodes the effort."""
    if effort in AGY_EFFORT_LEVELS:
        for family in AGY_EFFORT_FAMILIES:
            if model == family or any(model == f"{family}-{level}" for level in AGY_EFFORT_LEVELS):
                return f"{family}-{effort}", None
    if any(model.endswith(f"-{level}") for level in AGY_EFFORT_LEVELS):
        return model, None
    return model, effort


@dataclass(frozen=True)
class Settings:
    data_dir: Path = ROOT / "data"
    level: str = "B2"
    interlocutor_model: str = "claude-haiku-5-5"
    interlocutor_effort: str = "low"
    coach_model: str = "sonnet"
    coach_effort: str = "low"
    claude_timeout_s: float = 20.0
    whisper_model: str = "large-v3-turbo"
    whisper_device: str = "cuda"
    tts_voice: str = "af_heart"
    phoneme_device: str = "cuda"
    classes_dir: Path = Path.home() / "Desktop" / "coach-classes"
    brain_provider: str = "agy"
    agy_interlocutor_model: str = "gemini-4-hydrogen"
    agy_interlocutor_effort: str = "low"
    agy_coach_model: str = "gemini-4-carbon"
    agy_coach_effort: str = "low"
    agy_timeout_s: float = 30.0
    brain_provider_explicit: bool = False
    characters_dir: Path = ROOT / "characters"
    character: str = "maya"
    character_explicit: bool = False
    tts_voice_explicit: bool = False
    openai_base_url: str = ""
    openai_api_key: str = field(default="", repr=False)
    openai_interlocutor_model: str = ""
    openai_interlocutor_effort: str = ""
    openai_coach_model: str = ""
    openai_coach_effort: str = ""
    openai_timeout_s: float = 60.0
    openai_max_tool_rounds: int = 40

    @property
    def db_path(self) -> Path:
        return self.data_dir / "app.db"

    @property
    def local_characters_dir(self) -> Path:
        return self.data_dir / "characters"

    @property
    def audio_dir(self) -> Path:
        return self.data_dir / "audio"

    @property
    def classes_data_dir(self) -> Path:
        """What the app saves for classes (images, logs...), inside `data/`."""
        return self.data_dir / "classes"

    @property
    def claude_cwd(self) -> Path:
        return self.data_dir / "claude_cwd"

    @property
    def agy_cwd(self) -> Path:
        return self.data_dir / "agy_cwd"

    @property
    def openai_cwd(self) -> Path:
        return self.data_dir / "openai_cwd"

    def openai_available(self) -> bool:
        """Return True iff OpenAI base URL is valid/non-empty and both role models are set."""
        try:
            base_url = normalize_openai_base_url(self.openai_base_url)
        except ValueError:
            return False
        return bool(
            base_url
            and self.openai_interlocutor_model.strip()
            and self.openai_coach_model.strip()
        )

    def for_provider(self, provider: str) -> Settings:
        """Return a copy with the effective models and efforts for the given provider."""
        if provider not in VALID_BRAIN_PROVIDERS:
            raise ValueError(
                f"Invalid brain provider: {provider!r}. Valid values: {', '.join(VALID_BRAIN_PROVIDERS)}."
            )
        if provider == "claude":
            return self
        if provider == "openai":
            return replace(
                self,
                interlocutor_model=self.openai_interlocutor_model,
                interlocutor_effort=self.openai_interlocutor_effort,
                coach_model=self.openai_coach_model,
                coach_effort=self.openai_coach_effort,
            )
        interlocutor_model, _ = resolve_agy_model(self.agy_interlocutor_model, self.agy_interlocutor_effort)
        coach_model, _ = resolve_agy_model(self.agy_coach_model, self.agy_coach_effort)
        return replace(
            self,
            interlocutor_model=interlocutor_model,
            interlocutor_effort=self.agy_interlocutor_effort,
            coach_model=coach_model,
            coach_effort=self.agy_coach_effort,
        )


def _clean_no_control(raw: object, name: str) -> str:
    if not isinstance(raw, str):
        raise ValueError(f"{name} must be a string.")
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in raw):
        raise ValueError(f"{name} contains invalid control characters.")
    return raw.strip()


def _parse_openai_effort(raw: object, name: str) -> str:
    cleaned = _clean_no_control(raw, name).lower()
    if cleaned and not _OPENAI_EFFORT_RE.fullmatch(cleaned):
        raise ValueError(f"{name} must match ^[a-z0-9_-]{{1,32}}$ when set.")
    return cleaned


def _parse_positive_float(raw: object, name: str, default: float) -> float:
    if raw is None:
        return default
    if isinstance(raw, bool):
        raise ValueError(f"{name} must be a positive finite number.")
    if isinstance(raw, (int, float)):
        val = float(raw)
    elif isinstance(raw, str):
        cleaned = raw.strip()
        if not cleaned:
            return default
        try:
            val = float(cleaned)
        except ValueError as exc:
            raise ValueError(f"{name} must be a positive finite number.") from exc
    else:
        raise ValueError(f"{name} must be a positive finite number.")
    if not math.isfinite(val) or val <= 0:
        raise ValueError(f"{name} must be a positive finite number.")
    return val


def _parse_tool_rounds(raw: object, default: int) -> int:
    if raw is None:
        return default
    if isinstance(raw, (bool, float)):
        raise ValueError(
            f"COACH_OPENAI_MAX_TOOL_ROUNDS must be an integer in {OPENAI_MAX_TOOL_ROUNDS_MIN}..{OPENAI_MAX_TOOL_ROUNDS_MAX}."
        )
    if isinstance(raw, int):
        val = raw
    elif isinstance(raw, str):
        cleaned = raw.strip()
        if not cleaned:
            return default
        if not _INT_RE.fullmatch(cleaned):
            raise ValueError(
                f"COACH_OPENAI_MAX_TOOL_ROUNDS must be an integer in {OPENAI_MAX_TOOL_ROUNDS_MIN}..{OPENAI_MAX_TOOL_ROUNDS_MAX}."
            )
        val = int(cleaned)
    else:
        raise ValueError(
            f"COACH_OPENAI_MAX_TOOL_ROUNDS must be an integer in {OPENAI_MAX_TOOL_ROUNDS_MIN}..{OPENAI_MAX_TOOL_ROUNDS_MAX}."
        )
    if not (OPENAI_MAX_TOOL_ROUNDS_MIN <= val <= OPENAI_MAX_TOOL_ROUNDS_MAX):
        raise ValueError(
            f"COACH_OPENAI_MAX_TOOL_ROUNDS must be between {OPENAI_MAX_TOOL_ROUNDS_MIN} and {OPENAI_MAX_TOOL_ROUNDS_MAX}."
        )
    return val


def load_settings(env: Mapping[str, str] | None = None, *, dotenv_path: Path | None = None) -> Settings:
    """Load validated settings from `env` (or `os.environ`) overlaid on optional `.env` without mutating `os.environ`."""
    if env is None:
        effective_dotenv = dotenv_path if dotenv_path is not None else ROOT / ".env"
        dotenv_values = load_dotenv_file(effective_dotenv)
        source_env: Mapping[str, str] = os.environ
    else:
        dotenv_values = load_dotenv_file(dotenv_path) if dotenv_path is not None else {}
        source_env = env

    merged: dict[str, object] = {k.upper(): v for k, v in dotenv_values.items()}
    for k, v in source_env.items():
        merged[k.upper()] = v

    d = Settings()

    def get(name: str, default: object) -> str:
        val = merged.get(f"COACH_{name.upper()}")
        return str(default) if val is None else str(val)

    raw_brain_provider = str(merged.get("COACH_BRAIN_PROVIDER") or "").strip()
    brain_provider_explicit = bool(raw_brain_provider)
    brain_provider = raw_brain_provider.lower() if brain_provider_explicit else d.brain_provider
    if brain_provider not in VALID_BRAIN_PROVIDERS:
        raise ValueError(
            f"Invalid brain provider: {brain_provider!r}. Valid values: {', '.join(VALID_BRAIN_PROVIDERS)}."
        )

    raw_character = str(merged.get("COACH_CHARACTER") or "").strip()
    character_explicit = bool(raw_character)
    raw_tts_voice = str(merged.get("COACH_TTS_VOICE") or "").strip()
    tts_voice_explicit = bool(raw_tts_voice)

    openai_base_url = normalize_openai_base_url(merged.get("COACH_OPENAI_BASE_URL", ""))
    openai_api_key = _clean_no_control(merged.get("COACH_OPENAI_API_KEY", ""), "COACH_OPENAI_API_KEY")
    openai_fallback_model = _clean_no_control(merged.get("COACH_OPENAI_MODEL", ""), "COACH_OPENAI_MODEL")
    openai_interlocutor_model = (
        _clean_no_control(merged.get("COACH_OPENAI_INTERLOCUTOR_MODEL", ""), "COACH_OPENAI_INTERLOCUTOR_MODEL")
        or openai_fallback_model
    )
    openai_coach_model = (
        _clean_no_control(merged.get("COACH_OPENAI_COACH_MODEL", ""), "COACH_OPENAI_COACH_MODEL")
        or openai_fallback_model
    )
    openai_interlocutor_effort = _parse_openai_effort(
        merged.get("COACH_OPENAI_INTERLOCUTOR_EFFORT", ""),
        "COACH_OPENAI_INTERLOCUTOR_EFFORT",
    )
    openai_coach_effort = _parse_openai_effort(
        merged.get("COACH_OPENAI_COACH_EFFORT", ""),
        "COACH_OPENAI_COACH_EFFORT",
    )
    openai_timeout_s = _parse_positive_float(
        merged.get("COACH_OPENAI_TIMEOUT_S"),
        "COACH_OPENAI_TIMEOUT_S",
        d.openai_timeout_s,
    )
    openai_max_tool_rounds = _parse_tool_rounds(
        merged.get("COACH_OPENAI_MAX_TOOL_ROUNDS"),
        d.openai_max_tool_rounds,
    )

    return Settings(
        data_dir=Path(get("data_dir", d.data_dir)),
        level=get("level", d.level),
        interlocutor_model=get("interlocutor_model", d.interlocutor_model),
        interlocutor_effort=get("interlocutor_effort", d.interlocutor_effort),
        coach_model=get("coach_model", d.coach_model),
        coach_effort=get("coach_effort", d.coach_effort),
        claude_timeout_s=float(get("claude_timeout_s", d.claude_timeout_s)),
        whisper_model=get("whisper_model", d.whisper_model),
        whisper_device=get("whisper_device", d.whisper_device),
        tts_voice=raw_tts_voice if tts_voice_explicit else d.tts_voice,
        phoneme_device=get("phoneme_device", d.phoneme_device),
        classes_dir=Path(get("classes_dir", d.classes_dir)),
        brain_provider=brain_provider,
        agy_interlocutor_model=get("agy_interlocutor_model", d.agy_interlocutor_model),
        agy_interlocutor_effort=get("agy_interlocutor_effort", d.agy_interlocutor_effort),
        agy_coach_model=get("agy_coach_model", d.agy_coach_model),
        agy_coach_effort=get("agy_coach_effort", d.agy_coach_effort),
        agy_timeout_s=float(get("agy_timeout_s", d.agy_timeout_s)),
        brain_provider_explicit=brain_provider_explicit,
        characters_dir=Path(get("characters_dir", d.characters_dir)),
        character=raw_character if character_explicit else d.character,
        character_explicit=character_explicit,
        tts_voice_explicit=tts_voice_explicit,
        openai_base_url=openai_base_url,
        openai_api_key=openai_api_key,
        openai_interlocutor_model=openai_interlocutor_model,
        openai_interlocutor_effort=openai_interlocutor_effort,
        openai_coach_model=openai_coach_model,
        openai_coach_effort=openai_coach_effort,
        openai_timeout_s=openai_timeout_s,
        openai_max_tool_rounds=openai_max_tool_rounds,
    )
