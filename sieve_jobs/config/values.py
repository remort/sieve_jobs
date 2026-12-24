from __future__ import annotations

import string

BOT_TOKEN_ENV = "TELEGRAM_BOT_TOKEN"
SOURCES_ENV = "SOURCES"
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
