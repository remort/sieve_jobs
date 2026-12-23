from __future__ import annotations

import os
import string
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

BOT_TOKEN_ENV = "TELEGRAM_BOT_TOKEN"
FILTER_API_KEY_ENV = "FILTER_API_KEY"
FILTER_BASE_URL_ENV = "FILTER_BASE_URL"
FILTER_MODEL_ENV = "FILTER_MODEL"
FILTER_TAG_MODEL_ENV = "FILTER_TAG_MODEL"
DEFAULT_FILTER_BASE_URL = "https://api.groq.com/openai/v1"
DEFAULT_FILTER_MODEL = "openai/gpt-oss-20b"
DEFAULT_TAG_THRESHOLD = 0.8
VALID_INITIAL_MODES = ("new_only", "backfill")
VALID_FILTER_MODES = ("off", "shadow", "enforce")
VALID_TAG_MODES = ("off", "shadow", "enforce")
USERNAME_CHARS = frozenset(string.ascii_letters + string.digits + "_")
TAG_ALIASES = {
    "python3": "python",
    "js": "javascript",
    "ts": "typescript",
    "golang": "go",
    "cpp": "c++",
    "cplusplus": "c++",
    "csharp": "c#",
    "dev_ops": "devops",
    "techsupport": "support",
    "tech_support": "support",
}


def normalize_tag(raw_tag: str) -> str:
    lowered = raw_tag.strip().lower()
    chars = [
        "_" if character == "-" or character.isspace() else character
        for character in lowered
    ]
    normalized = "".join(chars)

    while "__" in normalized:
        normalized = normalized.replace("__", "_")

    normalized = normalized.strip("_")

    return TAG_ALIASES.get(normalized, normalized)


def is_valid_username(username: str) -> bool:
    return bool(username) and all(
        character in USERNAME_CHARS for character in username
    )


class ConfigError(ValueError):
    """Raised when the application configuration is missing or invalid."""


@dataclass(frozen=True, slots=True)
class SourceConfig:
    username: str


@dataclass(frozen=True, slots=True)
class Config:
    target_channel: str
    sources: tuple[SourceConfig, ...]
    database_path: Path
    poll_interval_sec: float
    request_delay_sec: float
    initial_mode: str
    backfill_posts: int
    bot_token: str | None = field(default=None, repr=False)
    filter_mode: str = "off"
    filter_api_key: str | None = field(default=None, repr=False)
    filter_base_url: str = DEFAULT_FILTER_BASE_URL
    filter_model: str = DEFAULT_FILTER_MODEL
    filter_tag_model: str | None = None
    tag_mode: str = "off"
    target_tags: tuple[str, ...] = ()
    tag_threshold: float = DEFAULT_TAG_THRESHOLD


def _positive_number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{name} must be a number")

    if value <= 0:
        raise ConfigError(f"{name} must be greater than zero")

    return float(value)


def _non_negative_number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{name} must be a number")

    if value < 0:
        raise ConfigError(f"{name} must not be negative")

    return float(value)


def _non_negative_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{name} must be an integer")

    if value < 0:
        raise ConfigError(f"{name} must not be negative")

    return value


def _probability(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{name} must be a number")

    if value < 0 or value > 1:
        raise ConfigError(f"{name} must be between 0 and 1")

    return float(value)


def _parse_choice(value: Any, *, name: str, valid_values: tuple[str, ...]) -> str:
    if not isinstance(value, str) or value not in valid_values:
        raise ConfigError(f"{name} must be one of: " + ", ".join(valid_values))

    return value


def _parse_target_tags(raw_tags: Any) -> tuple[str, ...]:
    if raw_tags is None:
        return ()

    if not isinstance(raw_tags, list):
        raise ConfigError("target_tags must be a list of strings")

    tags: list[str] = []
    seen: set[str] = set()

    for index, item in enumerate(raw_tags, start=1):
        if not isinstance(item, str) or not item.strip():
            raise ConfigError(f"target_tags[{index}] must be a non-empty string")

        tag = normalize_tag(item)
        if not tag:
            raise ConfigError(f"target_tags[{index}] must be a non-empty string")

        if tag in seen:
            continue

        seen.add(tag)
        tags.append(tag)

    return tuple(tags)


def _parse_sources(raw_sources: Any) -> tuple[SourceConfig, ...]:
    if not isinstance(raw_sources, list) or not raw_sources:
        raise ConfigError("sources must be a non-empty list")

    sources: list[SourceConfig] = []
    seen: set[str] = set()

    for index, item in enumerate(raw_sources, start=1):
        if not isinstance(item, dict):
            raise ConfigError(f"sources[{index}] must be a mapping with a username")

        raw_username = item.get("username")
        if not isinstance(raw_username, str):
            raise ConfigError(f"sources[{index}].username must be a string")

        username = raw_username.strip().lstrip("@")
        if not username:
            raise ConfigError(f"sources[{index}].username must not be empty")

        if not is_valid_username(username):
            raise ConfigError(
                f"sources[{index}].username contains invalid characters: {username!r}"
            )

        key = username.casefold()
        if key in seen:
            raise ConfigError(f"duplicate source username: {username}")

        seen.add(key)
        sources.append(SourceConfig(username=username))

    return tuple(sources)


def _read_config_text(config_path: Path) -> str:
    try:
        return config_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"cannot read config file {config_path}: {exc}") from exc


def _load_yaml(raw_text: str, config_path: Path) -> Any:
    try:
        return yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid YAML in {config_path}: {exc}") from exc


def _parse_target_channel(data: dict[str, Any]) -> str:
    target_channel = data.get("target_channel")
    if not isinstance(target_channel, str) or not target_channel.strip():
        raise ConfigError("target_channel must be a non-empty string")

    return target_channel.strip()


def _parse_database_path(data: dict[str, Any], config_path: Path) -> Path:
    raw_database_path = data.get("database_path", "data/sieve_jobs.sqlite3")
    if not isinstance(raw_database_path, str) or not raw_database_path.strip():
        raise ConfigError("database_path must be a non-empty string")

    database_path = Path(raw_database_path.strip()).expanduser()
    if not database_path.is_absolute():
        database_path = config_path.parent / database_path

    return database_path.resolve()


def _parse_initial_mode(data: dict[str, Any]) -> str:
    initial_mode = data.get("initial_mode", "new_only")

    return _parse_choice(
        initial_mode,
        name="initial_mode",
        valid_values=VALID_INITIAL_MODES,
    )


def _parse_filter_mode(data: dict[str, Any]) -> str:
    filter_mode = data.get("filter_mode", "off")
    if filter_mode is False:
        filter_mode = "off"

    return _parse_choice(
        filter_mode,
        name="filter_mode",
        valid_values=VALID_FILTER_MODES,
    )


def _parse_tag_mode(data: dict[str, Any]) -> str:
    tag_mode = data.get("tag_mode", "off")
    if tag_mode is False:
        tag_mode = "off"

    return _parse_choice(
        tag_mode,
        name="tag_mode",
        valid_values=VALID_TAG_MODES,
    )


def _validate_tag_config(
    *,
    filter_mode: str,
    tag_mode: str,
    target_tags: tuple[str, ...],
) -> None:
    if tag_mode != "off" and filter_mode == "off":
        raise ConfigError(
            "tag_mode requires filter_mode to be shadow or enforce"
        )

    if tag_mode != "off" and not target_tags:
        raise ConfigError("target_tags must not be empty when tag_mode is not off")


def _env_value(name: str) -> str | None:
    raw_value = os.environ.get(name)
    if raw_value is None:
        return None

    value = raw_value.strip()
    return value or None


def _parse_bot_token(require_bot_token: bool) -> str | None:
    bot_token = _env_value(BOT_TOKEN_ENV)

    if require_bot_token and bot_token is None:
        raise ConfigError(f"environment variable {BOT_TOKEN_ENV} is not set")

    return bot_token


def _parse_filter_api_key(filter_mode: str) -> str | None:
    filter_api_key = _env_value(FILTER_API_KEY_ENV)

    if filter_mode != "off" and filter_api_key is None:
        raise ConfigError(f"environment variable {FILTER_API_KEY_ENV} is not set")

    return filter_api_key


def load_config(path: str | Path, *, require_bot_token: bool = False) -> Config:
    config_path = Path(path).expanduser()
    if not config_path.is_file():
        raise ConfigError(f"config file not found: {config_path}")

    raw_text = _read_config_text(config_path)
    data = _load_yaml(raw_text, config_path)
    if not isinstance(data, dict):
        raise ConfigError("config root must be a mapping")

    target_channel = _parse_target_channel(data)
    sources = _parse_sources(data.get("sources"))
    database_path = _parse_database_path(data, config_path)

    poll_interval_sec = _positive_number(
        data.get("poll_interval_sec", 120), "poll_interval_sec"
    )
    request_delay_sec = _non_negative_number(
        data.get("request_delay_sec", 1.5), "request_delay_sec"
    )

    initial_mode = _parse_initial_mode(data)
    backfill_posts = _non_negative_int(
        data.get("backfill_posts", 50), "backfill_posts"
    )

    filter_mode = _parse_filter_mode(data)
    tag_mode = _parse_tag_mode(data)
    target_tags = _parse_target_tags(data.get("target_tags", []))
    tag_threshold = _probability(
        data.get("tag_threshold", DEFAULT_TAG_THRESHOLD),
        "tag_threshold",
    )
    _validate_tag_config(
        filter_mode=filter_mode,
        tag_mode=tag_mode,
        target_tags=target_tags,
    )

    bot_token = _parse_bot_token(require_bot_token)
    filter_api_key = _parse_filter_api_key(filter_mode)
    filter_base_url = _env_value(FILTER_BASE_URL_ENV) or DEFAULT_FILTER_BASE_URL
    filter_model = _env_value(FILTER_MODEL_ENV) or DEFAULT_FILTER_MODEL
    filter_tag_model = _env_value(FILTER_TAG_MODEL_ENV)

    return Config(
        target_channel=target_channel,
        sources=sources,
        database_path=database_path,
        poll_interval_sec=poll_interval_sec,
        request_delay_sec=request_delay_sec,
        initial_mode=initial_mode,
        backfill_posts=backfill_posts,
        bot_token=bot_token,
        filter_mode=filter_mode,
        filter_api_key=filter_api_key,
        filter_base_url=filter_base_url,
        filter_model=filter_model,
        filter_tag_model=filter_tag_model,
        tag_mode=tag_mode,
        target_tags=target_tags,
        tag_threshold=tag_threshold,
    )
