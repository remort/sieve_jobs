from __future__ import annotations

from ..config import (
    DEFAULT_FILTER_BASE_URL,
    DEFAULT_FILTER_MODEL,
    DEFAULT_TAG_THRESHOLD,
    normalize_tag,
)
from ..db import VALID_FILTER_CATEGORIES
from .client import GroqClassifier, OpenAICompatibleClassifier
from .constants import (
    DEFAULT_CONFIDENCE_THRESHOLD,
    DEFAULT_MAX_RETRIES,
    DEFAULT_RATE_LIMIT_REQUESTS,
    DEFAULT_RATE_LIMIT_WINDOW_SEC,
    DEFAULT_RETRY_DELAY_SEC,
    DEFAULT_TIMEOUT_SEC,
    FILTERED_CATEGORIES,
    MAX_CLASSIFIER_TEXT_CHARS,
    RETRYABLE_STATUSES,
    SYSTEM_PROMPT,
    TAG_SYSTEM_PROMPT,
)
from .rate_limit import NoopRateLimiter, RateLimiter, get_global_rate_limiter
from .models import (
    ClassificationError,
    ClassificationResult,
    Tag,
    TagClassificationResult,
    clean_post_text,
    should_filter,
)
from .router import RouterClassifier

Classifier = OpenAICompatibleClassifier | RouterClassifier
