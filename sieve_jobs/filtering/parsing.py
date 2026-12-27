from __future__ import annotations

import json
import math
from collections.abc import Mapping
from typing import Any

from sieve_jobs.categories import VALID_FILTER_CATEGORIES
from sieve_jobs.tags import OTHER_TAG, normalize_tag
from sieve_jobs.filtering.models import (
    ClassificationError,
    ClassificationResult,
    Tag,
    TagClassificationResult,
)


def _strip_code_fence(content: str) -> str:
    text = content.strip()
    if not text.startswith("```"):
        return text

    lines = text.splitlines()[1:]
    if lines and lines[-1].strip() == "```":
        lines = lines[:-1]
    return "\n".join(lines).strip()


def _parse_json_object(content: str, *, label: str) -> dict[str, Any]:
    text = _strip_code_fence(content)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ClassificationError(f"{label} returned invalid JSON") from exc
    if not isinstance(data, dict):
        raise ClassificationError(f"{label} returned a non-object JSON value")
    return data


def _parse_confidence(
    raw_confidence: Any,
    *,
    invalid_message: str,
    range_message: str,
) -> float:
    if isinstance(raw_confidence, bool) or not isinstance(
        raw_confidence, (int, float)
    ):
        raise ClassificationError(invalid_message)

    confidence = float(raw_confidence)
    if not (math.isfinite(confidence) and 0 <= confidence <= 1):
        raise ClassificationError(range_message)
    return confidence


def _parse_reason(data: dict[str, Any], *, label: str) -> str:
    raw_reason = data.get("reason")
    if not isinstance(raw_reason, str):
        raise ClassificationError(f"{label} response has no reason")
    return raw_reason.strip()


def parse_model_content(content: str) -> ClassificationResult:
    data = _parse_json_object(content, label="classifier")

    raw_category = data.get("category")
    if not isinstance(raw_category, str):
        raise ClassificationError("classifier response has no category")
    category = raw_category.strip().lower()
    if category not in VALID_FILTER_CATEGORIES:
        raise ClassificationError(
            f"classifier returned unknown category: {raw_category!r}"
        )

    confidence = _parse_confidence(
        data.get("confidence"),
        invalid_message="classifier response has invalid confidence",
        range_message="classifier confidence must be between 0 and 1",
    )
    return ClassificationResult(
        category=category,
        confidence=confidence,
        reason=_parse_reason(data, label="classifier"),
    )


def _parse_tag_item(
    item: Any,
    *,
    tags: tuple[str, ...],
    aliases: Mapping[str, str],
) -> Tag:
    if isinstance(item, str):
        raw_name, confidence = item, 1.0
    elif isinstance(item, dict):
        raw_name = item.get("name")
        if not isinstance(raw_name, str):
            raise ClassificationError(
                "tag classifier response has invalid tag name"
            )
        confidence = _parse_confidence(
            item.get("confidence", 1.0),
            invalid_message="tag classifier response has invalid tag confidence",
            range_message="tag classifier confidence must be between 0 and 1",
        )
    else:
        raise ClassificationError("tag classifier response has invalid tag item")

    name = normalize_tag(raw_name, aliases)
    if not name:
        raise ClassificationError("tag classifier response has empty tag name")
    if name not in tags:
        name = OTHER_TAG
    return Tag(name=name, confidence=confidence)


def parse_tags_content(
    content: str,
    *,
    tags: tuple[str, ...],
    aliases: Mapping[str, str],
) -> TagClassificationResult:
    data = _parse_json_object(content, label="tag classifier")

    raw_tags = data.get("tags")
    if not isinstance(raw_tags, list):
        raise ClassificationError("tag classifier response has no tags")

    parsed = tuple(
        _parse_tag_item(item, tags=tags, aliases=aliases)
        for item in raw_tags
    )
    return TagClassificationResult(
        tags=parsed,
        reason=_parse_reason(data, label="tag classifier"),
    )
