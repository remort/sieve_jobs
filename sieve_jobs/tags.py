from __future__ import annotations

from collections.abc import Mapping

OTHER_TAG = "other"
# Leaves room for "tag:"/"untag:" in Telegram callback_data (<= 64 bytes).
MAX_TAG_NAME_BYTES = 48


def normalize_tag_name(raw_tag: str) -> str:
    lowered = raw_tag.strip().lower()
    chars = [
        "_" if character == "-" or character.isspace() else character
        for character in lowered
    ]
    normalized = "".join(chars)

    while "__" in normalized:
        normalized = normalized.replace("__", "_")

    return normalized.strip("_")


def normalize_tag(raw_tag: str, aliases: Mapping[str, str]) -> str:
    normalized = normalize_tag_name(raw_tag)
    return aliases.get(normalized, normalized)


def is_valid_tag_name(tag: str) -> bool:
    if not tag or len(tag.encode("utf-8")) > MAX_TAG_NAME_BYTES:
        return False
    return all(
        character.isalnum() or character in "+#_"
        for character in tag
    )


def subscribable_tags(tags: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(tag for tag in tags if tag != OTHER_TAG)
