from __future__ import annotations

import string

BOT_TOKEN_ENV = "TELEGRAM_BOT_TOKEN"
SOURCE_CHANNELS_ENV = "SOURCE_CHANNELS"
GROQ_API_KEY_1_ENV = "GROQ_API_KEY_1"
FILTER_BASE_URL_ENV = "FILTER_BASE_URL"
FILTER_MODEL_ENV = "FILTER_MODEL"
FILTER_TAG_MODEL_ENV = "FILTER_TAG_MODEL"
DEFAULT_FILTER_BASE_URL = "https://api.groq.com/openai/v1"
DEFAULT_FILTER_MODEL = "openai/gpt-oss-20b"
DEFAULT_TAG_THRESHOLD = 0.8
DEFAULT_DEDUP_MAX_HAMMING = 14
DEFAULT_DEDUP_THRESHOLD = 0.89
VALID_INITIAL_MODES = ("new_only", "backfill")
USERNAME_CHARS = frozenset(string.ascii_letters + string.digits + "_")


def is_valid_username(username: str) -> bool:
    return bool(username) and all(
        character in USERNAME_CHARS for character in username
    )


__all__ = [
    "BOT_TOKEN_ENV",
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
    "is_valid_username",
]
