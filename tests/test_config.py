import math
import os
from pathlib import Path

import pytest

from app.config import (
    DOTENV_MAX_BYTES,
    OPENAI_MAX_TOOL_ROUNDS_MAX,
    OPENAI_MAX_TOOL_ROUNDS_MIN,
    Settings,
    VALID_BRAIN_PROVIDERS,
    load_dotenv_file,
    load_settings,
    normalize_openai_base_url,
    resolve_agy_model,
)


def test_defaults():
    s = load_settings({})
    assert (s.interlocutor_model, s.interlocutor_effort) == ("claude-haiku-5-5", "low")
    assert (s.coach_model, s.coach_effort) == ("sonnet", "low")
    assert s.claude_timeout_s == 20.0
    assert s.db_path.name == "app.db"
    assert s.claude_cwd.name == "claude_cwd"


def test_env_overrides(tmp_path):
    s = load_settings({
        "COACH_COACH_MODEL": "opus",
        "COACH_WHISPER_DEVICE": "cpu",
        "COACH_DATA_DIR": str(tmp_path),
        "COACH_CLAUDE_TIMEOUT_S": "30",
    })
    assert s.coach_model == "opus"
    assert s.whisper_device == "cpu"
    assert s.db_path == tmp_path / "app.db"
    assert s.claude_timeout_s == 30.0


def test_phoneme_device_comes_from_the_environment():
    assert load_settings({}).phoneme_device == "cuda"
    assert load_settings({"COACH_PHONEME_DEVICE": "cpu"}).phoneme_device == "cpu"


def test_classes_dir_comes_from_the_environment(tmp_path):
    from pathlib import Path

    default = load_settings({})
    assert default.classes_dir == Path.home() / "Desktop" / "coach-classes"
    assert default.classes_data_dir == default.data_dir / "classes"
    custom = load_settings({"COACH_CLASSES_DIR": str(tmp_path / "c"), "COACH_DATA_DIR": str(tmp_path / "d")})
    assert custom.classes_dir == tmp_path / "c" and custom.classes_data_dir == tmp_path / "d" / "classes"
    assert not (tmp_path / "c").exists()


def test_agy_defaults_and_for_provider():
    s = load_settings({})
    assert isinstance(s, Settings)
    assert s.brain_provider == "agy" and s.brain_provider_explicit is False
    assert (s.agy_interlocutor_model, s.agy_interlocutor_effort) == ("gemini-4-hydrogen", "low")
    assert (s.agy_coach_model, s.agy_coach_effort) == ("gemini-4-carbon", "low")
    assert s.agy_timeout_s == 30.0
    assert s.agy_cwd.name == "agy_cwd"
    assert s.for_provider("claude") == s
    agy_s = s.for_provider("agy")
    assert (agy_s.interlocutor_model, agy_s.interlocutor_effort) == ("gemini-4-hydrogen-low", "low")
    assert (agy_s.coach_model, agy_s.coach_effort) == ("gemini-4-carbon-low", "low")


def test_agy_env_overrides_and_resolve_agy_model():
    s = load_settings({
        "COACH_BRAIN_PROVIDER": "claude",
        "COACH_AGY_INTERLOCUTOR_MODEL": "gemini-4-neon-high",
        "COACH_AGY_INTERLOCUTOR_EFFORT": "medium",
        "COACH_AGY_COACH_MODEL": "claude-sonnet-5-5",
        "COACH_AGY_COACH_EFFORT": "high",
        "COACH_AGY_TIMEOUT_S": "45",
    })
    assert s.brain_provider == "claude" and s.brain_provider_explicit is True
    assert s.agy_timeout_s == 45.0
    assert resolve_agy_model("gemini-4-carbon", "medium") == ("gemini-4-carbon-medium", None)
    assert resolve_agy_model("gemini-4-carbon-medium", "high") == ("gemini-4-carbon-high", None)
    assert resolve_agy_model("custom-model", "low") == ("custom-model", "low")
    assert resolve_agy_model("custom-model-high", "low") == ("custom-model-high", None)


def test_invalid_brain_provider_raises():
    assert VALID_BRAIN_PROVIDERS == ("agy", "claude", "openai")
    with pytest.raises(ValueError):
        load_settings({"COACH_BRAIN_PROVIDER": "unknown"})
    with pytest.raises(ValueError):
        load_settings({}).for_provider("unknown")
    normalized = load_settings({"COACH_BRAIN_PROVIDER": " CLAUDE "})
    assert normalized.brain_provider == "claude" and normalized.brain_provider_explicit is True
    openai_norm = load_settings({"COACH_BRAIN_PROVIDER": " OpenAI "})
    assert openai_norm.brain_provider == "openai" and openai_norm.brain_provider_explicit is True


def test_load_dotenv_file_parses_supported_syntax_and_missing(tmp_path):
    assert load_dotenv_file(tmp_path / "missing.env") == {}

    env_file = tmp_path / ".env"
    env_file.write_bytes(
        (
            "\ufeff# Header comment\n"
            "\n"
            "  # Indented comment\n"
            "EMPTY_UNQUOTED=\n"
            "EMPTY_COMMENT= # trailing comment\n"
            "PLAIN=hello world  # inline comment\n"
            "HASH_IN_VAL=abc#def # real comment\n"
            "export EXPORTED=yes\n"
            "SINGLE='literal \\n \\t # not a comment'\n"
            'DOUBLE="line1\\nline2\\r\\t\\"quote\\"\\\\slash" # comment\n'
            "OVERRIDDEN=first\n"
            "OVERRIDDEN=second\n"
        ).encode("utf-8")
    )
    parsed = load_dotenv_file(env_file)
    assert parsed == {
        "EMPTY_UNQUOTED": "",
        "EMPTY_COMMENT": "",
        "PLAIN": "hello world",
        "HASH_IN_VAL": "abc#def",
        "EXPORTED": "yes",
        "SINGLE": "literal \\n \\t # not a comment",
        "DOUBLE": 'line1\nline2\r\t"quote"\\slash',
        "OVERRIDDEN": "second",
    }


def test_load_dotenv_file_rejects_malformed_lines_without_leaking_secrets(tmp_path):
    secret = "sk-super-secret-value-12345"
    for idx, content in enumerate(
        [
            f"NO_EQUALS_{secret}\n",
            f"1BAD_KEY={secret}\n",
            f"BAD-KEY={secret}\n",
            f"UNCLOSED_SINGLE='{secret}\n",
            f'UNCLOSED_DOUBLE="{secret}\n',
            f"TRAILING_JUNK='ok' {secret}\n",
            f'TRAILING_DOUBLE="ok" {secret}\n',
        ],
        start=1,
    ):
        bad = tmp_path / f"bad_{idx}.env"
        bad.write_text(content, encoding="utf-8")
        with pytest.raises(ValueError) as exc_info:
            load_dotenv_file(bad)
        msg = str(exc_info.value)
        assert "1" in msg
        assert secret not in msg


def test_load_dotenv_file_rejects_oversized_invalid_utf8_dir_symlink_and_junction(tmp_path):
    big = tmp_path / "big.env"
    big.write_bytes(b"A=1\n" * (DOTENV_MAX_BYTES // 4 + 10))
    with pytest.raises(ValueError):
        load_dotenv_file(big)

    bad_utf8 = tmp_path / "bad_utf8.env"
    bad_utf8.write_bytes(b"KEY=\xff\xfe\n")
    with pytest.raises(ValueError):
        load_dotenv_file(bad_utf8)

    dir_path = tmp_path / "dir.env"
    dir_path.mkdir()
    with pytest.raises(ValueError):
        load_dotenv_file(dir_path)

    target = tmp_path / "real.env"
    target.write_text("KEY=value\n", encoding="utf-8")
    link = tmp_path / "link.env"
    try:
        link.symlink_to(target)
    except OSError:
        pass
    else:
        with pytest.raises(ValueError):
            load_dotenv_file(link)

    if os.name == "nt":
        import _winapi

        outside = tmp_path / "outside"
        outside.mkdir()
        junc = tmp_path / "junc.env"
        _winapi.CreateJunction(str(outside), str(junc))
        with pytest.raises(ValueError):
            load_dotenv_file(junc)


def test_load_settings_dotenv_isolation_precedence_and_non_mutation(tmp_path, monkeypatch):
    dotenv_file = tmp_path / ".env"
    dotenv_file.write_text(
        "COACH_OPENAI_BASE_URL=https://dotenv.example/v1\n"
        "COACH_OPENAI_API_KEY=sk-dotenv-only\n"
        "COACH_OPENAI_MODEL=dotenv-model\n",
        encoding="utf-8",
    )
    # load_settings({}) never touches repo .env and only reads dotenv_path when explicitly passed.
    empty = load_settings({})
    assert empty.openai_base_url == ""
    assert empty.openai_api_key == ""

    # Explicit env wins case-insensitively over dotenv_path.
    with_env = load_settings(
        {"coach_openai_api_key": "sk-env-wins"},
        dotenv_path=dotenv_file,
    )
    assert with_env.openai_base_url == "https://dotenv.example/v1"
    assert with_env.openai_api_key == "sk-env-wins"
    assert with_env.openai_interlocutor_model == "dotenv-model"
    assert with_env.openai_coach_model == "dotenv-model"

    # When env is None, os.environ wins case-insensitively and os.environ is never mutated.
    monkeypatch.setenv("COACH_OPENAI_API_KEY", "sk-os-environ")
    before = dict(os.environ)
    from_os = load_settings(dotenv_path=dotenv_file)
    assert dict(os.environ) == before
    assert "COACH_OPENAI_BASE_URL" not in os.environ
    assert from_os.openai_base_url == "https://dotenv.example/v1"
    assert from_os.openai_api_key == "sk-os-environ"


def test_normalize_openai_base_url():
    assert normalize_openai_base_url("") == ""
    assert normalize_openai_base_url("   \t ") == ""
    assert normalize_openai_base_url("https://api.openai.com/v1") == "https://api.openai.com/v1"
    assert normalize_openai_base_url("  https://api.openai.com/v1/  ") == "https://api.openai.com/v1"
    assert normalize_openai_base_url("https://api.openai.com/v1/chat/completions") == "https://api.openai.com/v1"
    assert normalize_openai_base_url("https://api.openai.com/v1/chat/completions/") == "https://api.openai.com/v1"
    assert normalize_openai_base_url("http://localhost:11434/v1/chat/completions") == "http://localhost:11434/v1"
    assert normalize_openai_base_url("https://example.com/chat/completions/") == "https://example.com"

    for bad in (
        "ftp://example.com/v1",
        "https:///v1",
        "https://user:pass@example.com/v1",
        "https://user@example.com/v1",
        "https://example.com/v1?foo=bar",
        "https://example.com/v1?",
        "https://example.com/v1#frag",
        "https://example.com/v1#",
        "https://example.com/v1\\chat",
        "https://example.com/bad path",
        "https://example.com/v1\n",
        "https://example.com/v1\x7f",
        "https://example.com/v1\u0085",
        "https://example.com/v1\u0090",
        "https://example.com/v1\u00a0",
        "\u00a0",
        "\u2003",
        "http://localhost:0/v1",
        "https://example.com:0",
        "not-a-url",
    ):
        with pytest.raises(ValueError):
            normalize_openai_base_url(bad)


def test_openai_settings_defaults_blanks_validation_and_projection():
    defaults = load_settings({})
    assert defaults.openai_base_url == ""
    assert defaults.openai_api_key == ""
    assert defaults.openai_interlocutor_model == ""
    assert defaults.openai_interlocutor_effort == ""
    assert defaults.openai_coach_model == ""
    assert defaults.openai_coach_effort == ""
    assert defaults.openai_timeout_s == 60.0
    assert defaults.openai_max_tool_rounds == 40
    assert defaults.openai_cwd.name == "openai_cwd"
    assert defaults.openai_available() is False

    # Blank template values cleanly fall back to defaults.
    blanks = load_settings(
        {
            "COACH_BRAIN_PROVIDER": "   ",
            "COACH_OPENAI_TIMEOUT_S": "",
            "COACH_OPENAI_MAX_TOOL_ROUNDS": "  ",
        }
    )
    assert blanks.brain_provider == "agy"
    assert blanks.brain_provider_explicit is False
    assert blanks.openai_timeout_s == 60.0
    assert blanks.openai_max_tool_rounds == 40

    configured = load_settings(
        {
            "COACH_BRAIN_PROVIDER": "openai",
            "COACH_OPENAI_BASE_URL": "https://openrouter.ai/api/v1/chat/completions",
            "COACH_OPENAI_API_KEY": "sk-secret-key-999",
            "COACH_OPENAI_MODEL": "fallback-model",
            "COACH_OPENAI_INTERLOCUTOR_MODEL": "fast-model",
            "COACH_OPENAI_INTERLOCUTOR_EFFORT": " LOW ",
            "COACH_OPENAI_COACH_EFFORT": "medium_1",
            "COACH_OPENAI_TIMEOUT_S": "90.5",
            "COACH_OPENAI_MAX_TOOL_ROUNDS": "120",
        }
    )
    assert configured.openai_base_url == "https://openrouter.ai/api/v1"
    assert "sk-secret-key-999" not in repr(configured)
    assert configured.openai_interlocutor_model == "fast-model"
    assert configured.openai_coach_model == "fallback-model"
    assert configured.openai_interlocutor_effort == "low"
    assert configured.openai_coach_effort == "medium_1"
    assert configured.openai_timeout_s == 90.5
    assert configured.openai_max_tool_rounds == 120
    assert configured.openai_available() is True

    projected = configured.for_provider("openai")
    assert projected.interlocutor_model == "fast-model"
    assert projected.interlocutor_effort == "low"
    assert projected.coach_model == "fallback-model"
    assert projected.coach_effort == "medium_1"

    # openai_available checks both models and valid base URL.
    assert Settings(openai_base_url="http://localhost:11434/v1", openai_interlocutor_model="m1", openai_coach_model="m2").openai_available() is True
    assert Settings(openai_base_url="http://localhost:11434/v1", openai_interlocutor_model="m1", openai_coach_model="").openai_available() is False
    assert Settings(openai_base_url="bad-url", openai_interlocutor_model="m1", openai_coach_model="m2").openai_available() is False

    # Control characters in API key rejected without echoing the secret.
    secret = "sk-bad-\nsecret"
    with pytest.raises(ValueError) as exc_info:
        load_settings({"COACH_OPENAI_API_KEY": secret})
    assert "sk-bad" not in str(exc_info.value)

    # Invalid models, efforts, timeout, and max_tool_rounds fail fast.
    for bad_env in (
        {"COACH_OPENAI_MODEL": "bad\nmodel"},
        {"COACH_OPENAI_INTERLOCUTOR_MODEL": "bad\x00model"},
        {"COACH_OPENAI_COACH_MODEL": "bad\x7fmodel"},
        {"COACH_OPENAI_INTERLOCUTOR_EFFORT": "invalid effort"},
        {"COACH_OPENAI_COACH_EFFORT": "x" * 33},
        {"COACH_OPENAI_TIMEOUT_S": "0"},
        {"COACH_OPENAI_TIMEOUT_S": "-5"},
        {"COACH_OPENAI_TIMEOUT_S": "nan"},
        {"COACH_OPENAI_TIMEOUT_S": "inf"},
        {"COACH_OPENAI_TIMEOUT_S": "abc"},
        {"COACH_OPENAI_MAX_TOOL_ROUNDS": "0"},
        {"COACH_OPENAI_MAX_TOOL_ROUNDS": str(OPENAI_MAX_TOOL_ROUNDS_MIN - 1)},
        {"COACH_OPENAI_MAX_TOOL_ROUNDS": str(OPENAI_MAX_TOOL_ROUNDS_MAX + 1)},
        {"COACH_OPENAI_MAX_TOOL_ROUNDS": "40.5"},
        {"COACH_OPENAI_MAX_TOOL_ROUNDS": "40.0"},
        {"COACH_OPENAI_MAX_TOOL_ROUNDS": "true"},
        {"COACH_OPENAI_MAX_TOOL_ROUNDS": True},
    ):
        with pytest.raises(ValueError):
            load_settings(bad_env)

    assert math.isfinite(configured.openai_timeout_s)
