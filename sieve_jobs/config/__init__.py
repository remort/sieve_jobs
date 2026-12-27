from __future__ import annotations

from sieve_jobs.config.loader import load_config
from sieve_jobs.config.models import Config, ConfigError, ClassifierBackendConfig, ChannelConfig
from sieve_jobs.config.values import (
    BOT_TOKEN_ENV,
    DEFAULT_DEDUP_MAX_HAMMING,
    DEFAULT_DEDUP_THRESHOLD,
    DEFAULT_FILTER_BASE_URL,
    DEFAULT_FILTER_MODEL,
    DEFAULT_TAG_THRESHOLD,
    FILTER_BASE_URL_ENV,
    FILTER_MODEL_ENV,
    FILTER_TAG_MODEL_ENV,
    GROQ_API_KEY_1_ENV,
    SOURCE_CHANNELS_ENV,
    USERNAME_CHARS,
    VALID_INITIAL_MODES,
    is_valid_username,
)
from sieve_jobs.tags import is_valid_tag_name, normalize_tag, normalize_tag_name

__all__ = [
    "BOT_TOKEN_ENV",
    "ClassifierBackendConfig",
    "ChannelConfig",
    "Config",
    "ConfigError",
    "DEFAULT_DEDUP_MAX_HAMMING",
    "DEFAULT_DEDUP_THRESHOLD",
    "DEFAULT_FILTER_BASE_URL",
    "DEFAULT_FILTER_MODEL",
    "DEFAULT_TAG_THRESHOLD",
    "FILTER_BASE_URL_ENV",
    "FILTER_MODEL_ENV",
    "FILTER_TAG_MODEL_ENV",
    "GROQ_API_KEY_1_ENV",
    "SOURCE_CHANNELS_ENV",
    "USERNAME_CHARS",
    "VALID_INITIAL_MODES",
    "is_valid_tag_name",
    "is_valid_username",
    "load_config",
    "normalize_tag",
    "normalize_tag_name",
]
