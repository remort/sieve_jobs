from __future__ import annotations

from dataclasses import dataclass

from bs4 import BeautifulSoup

from sieve_jobs.categories import FILTERED_CATEGORIES
from sieve_jobs.config import DEFAULT_TAG_THRESHOLD
from sieve_jobs.filtering.constants import (
    DEFAULT_CONFIDENCE_THRESHOLD,
    MAX_CLASSIFIER_TEXT_CHARS,
)


class ClassificationError(RuntimeError):
    """Raised when a post cannot be classified by the filter provider."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after


@dataclass(frozen=True, slots=True)
class Tag:
    name: str
    confidence: float


@dataclass(frozen=True, slots=True)
class TagClassificationResult:
    tags: tuple[Tag, ...]
    reason: str

    def confident_tags(
        self,
        *,
        threshold: float = DEFAULT_TAG_THRESHOLD,
    ) -> tuple[str, ...]:
        names: list[str] = []
        for tag in self.tags:
            if tag.confidence >= threshold and tag.name not in names:
                names.append(tag.name)
        return tuple(names)


@dataclass(frozen=True, slots=True)
class ClassificationResult:
    category: str
    confidence: float
    reason: str

    def should_filter(
        self,
        *,
        threshold: float = DEFAULT_CONFIDENCE_THRESHOLD,
    ) -> bool:
        return should_filter(self.category, self.confidence, threshold=threshold)


def should_filter(
    category: str,
    confidence: float,
    *,
    threshold: float = DEFAULT_CONFIDENCE_THRESHOLD,
) -> bool:
    return category in FILTERED_CATEGORIES and confidence >= threshold


def clean_post_text(
    text_html: str,
    *,
    max_chars: int = MAX_CLASSIFIER_TEXT_CHARS,
) -> str:
    if max_chars <= 0:
        raise ValueError("max_chars must be greater than zero")

    soup = BeautifulSoup(text_html or "", "html.parser")
    lines = [
        line.strip()
        for line in soup.get_text("\n").splitlines()
        if line.strip()
    ]
    cleaned = "\n".join(lines)
    return cleaned if len(cleaned) <= max_chars else cleaned[:max_chars].rstrip()
