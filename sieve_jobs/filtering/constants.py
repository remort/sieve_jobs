from __future__ import annotations

from sieve_jobs.categories import (
    CATEGORY_DESCRIPTIONS,
    FILTERED_CATEGORIES,
    VALID_FILTER_CATEGORIES,
)

DEFAULT_CONFIDENCE_THRESHOLD = 0.8
MAX_CLASSIFIER_TEXT_CHARS = 2000
DEFAULT_TIMEOUT_SEC = 15.0
DEFAULT_MAX_RETRIES = 3
DEFAULT_RETRY_DELAY_SEC = 1.0
DEFAULT_RATE_LIMIT_REQUESTS = 10
DEFAULT_RATE_LIMIT_WINDOW_SEC = 60.0
DEFAULT_RATE_LIMIT_COOLDOWN_SEC = 60.0
RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})

_CATEGORY_LINES = "\n".join(
    f"- {name} — {description};"
    for name, description in CATEGORY_DESCRIPTIONS.items()
)
_CATEGORY_VALUES = "|".join(CATEGORY_DESCRIPTIONS)

CLASSIFY_SYSTEM_PROMPT = (
    "Ты классифицируешь посты из Telegram-каналов с вакансиями. "
    "Определи намерение автора поста, а не ищи ключевые слова.\n"
    f"Категории:\n{_CATEGORY_LINES}\n"
    "Верни только короткий JSON без Markdown и пояснений: "
    f'{{"category": "{_CATEGORY_VALUES}", '
    '"confidence": число от 0 до 1, '
    '"reason": "краткая причина на русском"}'
)

def build_tag_system_prompt(tags: tuple[str, ...]) -> str:
    return (
        "Ты определяешь теги вакансий из Telegram-каналов. "
        "Теги — это языки программирования, технологии, роли и направления. "
        "Указывай только теги, которые явно следуют из текста вакансии, "
        "и не придумывай теги по догадке.\n"
        "Используй канонические теги из списка: "
        f"{', '.join(tags)}.\n"
        "Если подходящего тега нет, используй other. Верни не больше 5 тегов.\n"
        "Ответ — только короткий JSON без Markdown и пояснений: "
        '{"tags": [{"name": "python", "confidence": число от 0 до 1}], '
        '"reason": "краткая причина на русском"}'
    )

__all__ = [
    "CLASSIFY_SYSTEM_PROMPT",
    "DEFAULT_CONFIDENCE_THRESHOLD",
    "DEFAULT_MAX_RETRIES",
    "DEFAULT_RATE_LIMIT_COOLDOWN_SEC",
    "DEFAULT_RATE_LIMIT_REQUESTS",
    "DEFAULT_RATE_LIMIT_WINDOW_SEC",
    "DEFAULT_RETRY_DELAY_SEC",
    "DEFAULT_TIMEOUT_SEC",
    "FILTERED_CATEGORIES",
    "MAX_CLASSIFIER_TEXT_CHARS",
    "RETRYABLE_STATUSES",
    "VALID_FILTER_CATEGORIES",
    "build_tag_system_prompt",
]
