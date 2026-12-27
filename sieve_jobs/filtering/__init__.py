from __future__ import annotations

from sieve_jobs.categories import (
    CATEGORY_DESCRIPTIONS,
    FILTERED_CATEGORIES,
    VALID_FILTER_CATEGORIES,
)
from sieve_jobs.config import (
    DEFAULT_FILTER_BASE_URL,
    DEFAULT_FILTER_MODEL,
    DEFAULT_TAG_THRESHOLD,
)
from sieve_jobs.filtering.client import GroqClassifier, OpenAICompatibleClassifier
from sieve_jobs.filtering.constants import (
    CLASSIFY_SYSTEM_PROMPT,
    DEFAULT_CONFIDENCE_THRESHOLD,
    DEFAULT_MAX_RETRIES,
    DEFAULT_RATE_LIMIT_REQUESTS,
    DEFAULT_RATE_LIMIT_WINDOW_SEC,
    DEFAULT_RETRY_DELAY_SEC,
    DEFAULT_TIMEOUT_SEC,
    MAX_CLASSIFIER_TEXT_CHARS,
    RETRYABLE_STATUSES,
    build_tag_system_prompt,
)
from sieve_jobs.filtering.rate_limit import NoopRateLimiter, RateLimiter, get_global_rate_limiter
from sieve_jobs.filtering.models import (
    ClassificationError,
    ClassificationResult,
    Tag,
    TagClassificationResult,
    clean_post_text,
    should_filter,
)
from sieve_jobs.filtering.router import RouterClassifier

Classifier = OpenAICompatibleClassifier | RouterClassifier
