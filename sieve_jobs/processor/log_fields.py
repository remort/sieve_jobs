from __future__ import annotations

import logging

from sieve_jobs.filtering import ClassificationResult, TagClassificationResult

logger = logging.getLogger("sieve_jobs.processor")


def classification_log_fields(
    classification: ClassificationResult | None,
    *,
    reason: str | None = None,
) -> str:
    if classification is None:
        log_reason = reason if reason is not None else "none"
        return f"category=none confidence=none reason={log_reason!r}"

    log_reason = reason if reason is not None else classification.reason
    return (
        f"category={classification.category} "
        f"confidence={classification.confidence:.2f} "
        f"reason={log_reason!r}"
    )


def tags_log_fields(
    tags: str | None,
    tag_result: TagClassificationResult | None = None,
    *,
    error: str | None = None,
) -> str:
    if error is not None:
        return f"tags=unknown tag_error={error!r}"
    if tags is None:
        return "tags=none"
    if tag_result is None:
        return f"tags={tags}"

    details = ",".join(
        f"{tag.name}:{tag.confidence:.2f}" for tag in tag_result.tags
    )
    return (
        f"tags={tags} tag_details={details!r} "
        f"tag_reason={tag_result.reason!r}"
    )
