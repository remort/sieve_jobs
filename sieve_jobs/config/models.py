from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from sieve_jobs.config.values import (
    DEFAULT_DEDUP_MAX_HAMMING,
    DEFAULT_DEDUP_THRESHOLD,
    DEFAULT_FILTER_BASE_URL,
    DEFAULT_FILTER_MODEL,
    DEFAULT_TAG_THRESHOLD,
)


class ConfigError(ValueError):
    """Raised when the application configuration is missing or invalid."""


@dataclass(frozen=True, slots=True)
class ChannelConfig:
    username: str


@dataclass(frozen=True, slots=True)
class ClassifierBackendConfig:
    provider: str
    base_url: str
    model: str
    api_key: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class Config:
    target_channel: str
    channels: tuple[ChannelConfig, ...]
    database_path: Path
    poll_interval_sec: float
    request_delay_sec: float
    initial_mode: str
    backfill_posts: int
    tags: tuple[str, ...]
    bot_token: str | None = field(default=None, repr=False)
    groq_api_key_1: str | None = field(default=None, repr=False)
    filter_base_url: str = DEFAULT_FILTER_BASE_URL
    filter_model: str = DEFAULT_FILTER_MODEL
    filter_tag_model: str | None = None
    target_channel_tags: tuple[str, ...] = ()
    tag_threshold: float = DEFAULT_TAG_THRESHOLD
    personal_deliveries_enabled: bool = False
    tag_aliases: dict[str, str] = field(default_factory=dict)
    dedup_max_hamming: int = DEFAULT_DEDUP_MAX_HAMMING
    dedup_threshold: float = DEFAULT_DEDUP_THRESHOLD
    classifier_classify: tuple[ClassifierBackendConfig, ...] = ()
    classifier_tags: tuple[ClassifierBackendConfig, ...] = ()
