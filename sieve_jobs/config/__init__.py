from __future__ import annotations

from .loader import load_config
from .models import Config, ConfigError, ClassifierBackendConfig, SourceConfig
from .values import (
    BOT_TOKEN_ENV,
    DEFAULT_DEDUP_MAX_HAMMING,
    DEFAULT_DEDUP_THRESHOLD,
    DEFAULT_FILTER_BASE_URL,
    DEFAULT_FILTER_MODEL,
    DEFAULT_TAG_THRESHOLD,
    GROQ_API_KEY_1_ENV,
    FILTER_BASE_URL_ENV,
    FILTER_MODEL_ENV,
    FILTER_TAG_MODEL_ENV,
    SOURCES_ENV,
    TAG_ALIASES,
    USERNAME_CHARS,
    VALID_DEDUP_MODES,
    VALID_INITIAL_MODES,
    is_valid_username,
    normalize_tag,
)
