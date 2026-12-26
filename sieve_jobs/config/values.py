from __future__ import annotations

import string

BOT_TOKEN_ENV = "TELEGRAM_BOT_TOKEN"
SOURCES_ENV = "SOURCES"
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
VALID_DEDUP_MODES = ("off", "shadow", "enforce")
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
