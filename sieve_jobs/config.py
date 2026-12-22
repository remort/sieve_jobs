from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

BOT_TOKEN_ENV = "TELEGRAM_BOT_TOKEN"
FILTER_API_KEY_ENV = "FILTER_API_KEY"
FILTER_BASE_URL_ENV = "FILTER_BASE_URL"
FILTER_MODEL_ENV = "FILTER_MODEL"
DEFAULT_FILTER_BASE_URL = "https://api.groq.com/openai/v1"
DEFAULT_FILTER_MODEL = "openai/gpt-oss-20b"
VALID_INITIAL_MODES = ("new_only", "backfill")
VALID_FILTER_MODES = ("off", "shadow", "enforce")
USERNAME_RE = re.compile(r"^[A-Za-z0-9_]+$")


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
        if not USERNAME_RE.fullmatch(username):
            raise ConfigError(
                f"sources[{index}].username contains invalid characters: {username!r}"
            )

        key = username.casefold()
        if key in seen:
            raise ConfigError(f"duplicate source username: {username}")

        seen.add(key)
        sources.append(SourceConfig(username=username))

    return tuple(sources)


def load_config(path: str | Path, *, require_bot_token: bool = False) -> Config:
    config_path = Path(path).expanduser()
    if not config_path.is_file():
        raise ConfigError(f"config file not found: {config_path}")

    try:
        raw_text = config_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"cannot read config file {config_path}: {exc}") from exc

    try:
        data = yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid YAML in {config_path}: {exc}") from exc

    if not isinstance(data, dict):
        raise ConfigError("config root must be a mapping")

    target_channel = data.get("target_channel")
    if not isinstance(target_channel, str) or not target_channel.strip():
        raise ConfigError("target_channel must be a non-empty string")
    target_channel = target_channel.strip()

    sources = _parse_sources(data.get("sources"))

    raw_database_path = data.get("database_path", "data/sieve_jobs.sqlite3")
    if not isinstance(raw_database_path, str) or not raw_database_path.strip():
        raise ConfigError("database_path must be a non-empty string")
    database_path = Path(raw_database_path.strip()).expanduser()
    if not database_path.is_absolute():
        database_path = config_path.parent / database_path
    database_path = database_path.resolve()

    poll_interval_sec = _positive_number(
        data.get("poll_interval_sec", 120), "poll_interval_sec"
    )
    request_delay_sec = _non_negative_number(
        data.get("request_delay_sec", 1.5), "request_delay_sec"
    )

    initial_mode = data.get("initial_mode", "new_only")
    if initial_mode not in VALID_INITIAL_MODES:
        raise ConfigError(
            "initial_mode must be one of: " + ", ".join(VALID_INITIAL_MODES)
        )

    backfill_posts = _non_negative_int(data.get("backfill_posts", 50), "backfill_posts")

    filter_mode = data.get("filter_mode", "off")
    if filter_mode is False:
        filter_mode = "off"
    if not isinstance(filter_mode, str) or filter_mode not in VALID_FILTER_MODES:
        raise ConfigError(
            "filter_mode must be one of: " + ", ".join(VALID_FILTER_MODES)
        )

    raw_token = os.environ.get(BOT_TOKEN_ENV)
    bot_token = raw_token.strip() if raw_token and raw_token.strip() else None

    if require_bot_token and bot_token is None:
        raise ConfigError(f"environment variable {BOT_TOKEN_ENV} is not set")

    raw_filter_api_key = os.environ.get(FILTER_API_KEY_ENV)
    filter_api_key = (
        raw_filter_api_key.strip()
        if raw_filter_api_key and raw_filter_api_key.strip()
        else None
    )
    if filter_mode != "off" and filter_api_key is None:
        raise ConfigError(f"environment variable {FILTER_API_KEY_ENV} is not set")

    raw_filter_base_url = os.environ.get(FILTER_BASE_URL_ENV)
    filter_base_url = (
        raw_filter_base_url.strip()
        if raw_filter_base_url and raw_filter_base_url.strip()
        else DEFAULT_FILTER_BASE_URL
    )
    raw_filter_model = os.environ.get(FILTER_MODEL_ENV)
    filter_model = (
        raw_filter_model.strip()
        if raw_filter_model and raw_filter_model.strip()
        else DEFAULT_FILTER_MODEL
    )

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
    )
