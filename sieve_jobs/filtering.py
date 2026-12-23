from __future__ import annotations

import json
import math
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

import requests
from bs4 import BeautifulSoup

from .config import (
    DEFAULT_FILTER_BASE_URL,
    DEFAULT_FILTER_MODEL,
    DEFAULT_TAG_THRESHOLD,
    normalize_tag,
)
from .db import VALID_FILTER_CATEGORIES

FILTERED_CATEGORIES = frozenset({"resume", "ad", "commercial_offer"})
DEFAULT_CONFIDENCE_THRESHOLD = 0.8
MAX_CLASSIFIER_TEXT_CHARS = 2000
DEFAULT_TIMEOUT_SEC = 15.0
DEFAULT_MAX_RETRIES = 3
DEFAULT_RETRY_DELAY_SEC = 1.0
RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})

SYSTEM_PROMPT = (
    "Ты классифицируешь посты из Telegram-каналов с вакансиями. "
    "Определи намерение автора поста, а не ищи ключевые слова.\n"
    "Категории:\n"
    "- vacancy — автор предлагает вакансию или ищет сотрудника (работодатель);\n"
    "- resume — автор ищет работу и публикует резюме (соискатель);\n"
    "- ad — реклама, промо-воронки, продвижение каналов и партнёрские ссылки;\n"
    "- commercial_offer — коммерческое предложение, продажа услуг, курсов, "
    "менторства или фриланс-услуг;\n"
    "- other — непонятно или не относится к перечисленным категориям.\n"
    "Верни только короткий JSON без Markdown и пояснений: "
    '{"category": "vacancy|resume|ad|commercial_offer|other", '
    '"confidence": число от 0 до 1, '
    '"reason": "краткая причина на русском"}'
)

TAG_SYSTEM_PROMPT = (
    "Ты определяешь теги вакансий из Telegram-каналов. "
    "Теги — это языки программирования, технологии, роли и направления. "
    "Указывай только теги, которые явно следуют из текста вакансии, "
    "и не придумывай теги по догадке.\n"
    "Используй канонические теги из списка: python, php, java, javascript, "
    "typescript, c++, c#, go, rust, ruby, kotlin, swift, scala, 1c, devops, "
    "qa, data, ml, backend, frontend, mobile, embedded, security, analytics, "
    "management, support, other.\n"
    "Если подходящего тега нет, используй other. Верни не больше 5 тегов.\n"
    "Ответ — только короткий JSON без Markdown и пояснений: "
    '{"tags": [{"name": "python", "confidence": число от 0 до 1}], '
    '"reason": "краткая причина на русском"}'
)


class ClassificationError(RuntimeError):
    """Raised when a post cannot be classified by the filter provider."""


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
        seen: set[str] = set()

        for tag in self.tags:
            if tag.confidence < threshold:
                continue

            if tag.name in seen:
                continue

            seen.add(tag.name)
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
        return should_filter(
            self.category,
            self.confidence,
            threshold=threshold,
        )


def should_filter(
    category: str,
    confidence: float,
    *,
    threshold: float = DEFAULT_CONFIDENCE_THRESHOLD,
) -> bool:
    if category not in FILTERED_CATEGORIES:
        return False

    return confidence >= threshold


def clean_post_text(
    text_html: str,
    *,
    max_chars: int = MAX_CLASSIFIER_TEXT_CHARS,
) -> str:
    if max_chars <= 0:
        raise ValueError("max_chars must be greater than zero")

    soup = BeautifulSoup(text_html or "", "html.parser")
    raw_text = soup.get_text("\n", strip=True)
    lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
    cleaned = "\n".join(lines)

    if len(cleaned) <= max_chars:
        return cleaned

    return cleaned[:max_chars].rstrip()


def _parse_retry_after(headers: Mapping[str, str]) -> float | None:
    raw_value = headers.get("Retry-After")
    if raw_value is None:
        raw_value = headers.get("retry-after")

    if raw_value is None:
        return None

    try:
        value = float(raw_value)
    except ValueError:
        return None

    if not math.isfinite(value) or value < 0:
        return None

    return value


def _strip_code_fence(content: str) -> str:
    text = content.strip()
    if not text.startswith("```"):
        return text

    lines = text.splitlines()
    if lines and lines[0].strip().startswith("```"):
        lines = lines[1:]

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
    if not math.isfinite(confidence) or confidence < 0 or confidence > 1:
        raise ClassificationError(range_message)

    return confidence


def _parse_model_content(content: str) -> ClassificationResult:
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

    raw_reason = data.get("reason")
    if not isinstance(raw_reason, str):
        raise ClassificationError("classifier response has no reason")

    reason = raw_reason.strip()

    return ClassificationResult(
        category=category,
        confidence=confidence,
        reason=reason,
    )


def _parse_tag_mapping(item: dict[str, Any]) -> tuple[str, float]:
    raw_name = item.get("name")
    if not isinstance(raw_name, str):
        raise ClassificationError("tag classifier response has invalid tag name")

    confidence = _parse_confidence(
        item.get("confidence", 1.0),
        invalid_message="tag classifier response has invalid tag confidence",
        range_message="tag classifier confidence must be between 0 and 1",
    )

    return raw_name, confidence


def _parse_tag_item(item: Any) -> Tag:
    if isinstance(item, str):
        raw_name = item
        confidence = 1.0
    elif isinstance(item, dict):
        raw_name, confidence = _parse_tag_mapping(item)
    else:
        raise ClassificationError("tag classifier response has invalid tag item")

    name = normalize_tag(raw_name)
    if not name:
        raise ClassificationError("tag classifier response has empty tag name")

    return Tag(name=name, confidence=confidence)


def _parse_tags_content(content: str) -> TagClassificationResult:
    data = _parse_json_object(content, label="tag classifier")

    raw_tags = data.get("tags")
    if not isinstance(raw_tags, list):
        raise ClassificationError("tag classifier response has no tags")

    tags = tuple(_parse_tag_item(item) for item in raw_tags)
    raw_reason = data.get("reason")
    if not isinstance(raw_reason, str):
        raise ClassificationError("tag classifier response has no reason")

    return TagClassificationResult(
        tags=tags,
        reason=raw_reason.strip(),
    )


class GroqClassifier:
    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = DEFAULT_FILTER_BASE_URL,
        model: str = DEFAULT_FILTER_MODEL,
        tag_model: str | None = None,
        timeout: float = DEFAULT_TIMEOUT_SEC,
        max_retries: int = DEFAULT_MAX_RETRIES,
        retry_delay_sec: float = DEFAULT_RETRY_DELAY_SEC,
        session: requests.Session | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        normalized_api_key = api_key.strip()
        if not normalized_api_key:
            raise ValueError("api_key must not be empty")

        normalized_base_url = base_url.strip().rstrip("/")
        if not normalized_base_url:
            raise ValueError("base_url must not be empty")

        normalized_model = model.strip()
        if not normalized_model:
            raise ValueError("model must not be empty")

        normalized_tag_model = (
            tag_model.strip() if tag_model is not None else normalized_model
        )
        if not normalized_tag_model:
            raise ValueError("tag_model must not be empty")

        if timeout <= 0:
            raise ValueError("timeout must be greater than zero")

        if max_retries < 0:
            raise ValueError("max_retries must not be negative")

        if retry_delay_sec < 0:
            raise ValueError("retry_delay_sec must not be negative")

        self._api_key = normalized_api_key
        self._base_url = normalized_base_url
        self._model = normalized_model
        self._tag_model = normalized_tag_model
        self._timeout = timeout
        self._max_retries = max_retries
        self._retry_delay_sec = retry_delay_sec
        self._session = session if session is not None else requests.Session()
        self._sleep = sleep

    def classify(self, text_html: str) -> ClassificationResult:
        post_text = clean_post_text(text_html)
        if not post_text:
            raise ClassificationError("post text is empty after cleaning")

        content = self._complete(SYSTEM_PROMPT, self._model, post_text)
        return _parse_model_content(content)

    def classify_tags(self, text_html: str) -> TagClassificationResult:
        post_text = clean_post_text(text_html)
        if not post_text:
            raise ClassificationError("post text is empty after cleaning")

        content = self._complete(TAG_SYSTEM_PROMPT, self._tag_model, post_text)
        return _parse_tags_content(content)

    def _complete(self, system_prompt: str, model: str, post_text: str) -> str:
        url = f"{self._base_url}/chat/completions"
        payload = {
            "model": model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": post_text},
            ],
        }
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        attempt = 0

        while True:
            try:
                response = self._post_once(url, payload, headers)
            except requests.RequestException as exc:
                self._handle_request_error(exc, attempt)
                attempt += 1
                continue

            content = self._handle_response(response, attempt)
            if content is not None:
                return content

            attempt += 1

    def _post_once(
        self,
        url: str,
        payload: dict[str, object],
        headers: dict[str, str],
    ) -> Any:
        return self._session.post(
            url,
            json=payload,
            headers=headers,
            timeout=self._timeout,
        )

    def _handle_request_error(
        self,
        exc: requests.RequestException,
        attempt: int,
    ) -> None:
        if attempt >= self._max_retries:
            error_text = self._safe_exception_text(exc)
            raise ClassificationError(
                f"classification request failed: {error_text}"
            ) from exc

        self._wait_before_retry(attempt, None)

    def _handle_response(self, response: Any, attempt: int) -> str | None:
        if response.status_code == 200:
            return self._extract_content(response)

        if (
            response.status_code in RETRYABLE_STATUSES
            and attempt < self._max_retries
        ):
            retry_after = _parse_retry_after(response.headers)
            self._wait_before_retry(attempt, retry_after)
            return None

        raise ClassificationError(
            f"classification request failed with HTTP {response.status_code}"
        )

    def _extract_content(self, response: Any) -> str:
        try:
            payload = response.json()
        except ValueError as exc:
            raise ClassificationError(
                "classification response is not valid JSON"
            ) from exc

        if not isinstance(payload, dict):
            raise ClassificationError(
                "classification response is not a JSON object"
            )

        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ClassificationError("classification response has no choices")

        first_choice = choices[0]
        if not isinstance(first_choice, dict):
            raise ClassificationError("classification response has invalid choice")

        message = first_choice.get("message")
        if not isinstance(message, dict):
            raise ClassificationError("classification response has no message")

        content = message.get("content")
        if not isinstance(content, str) or not content.strip():
            raise ClassificationError("classification response has no content")

        return content

    def _wait_before_retry(self, attempt: int, retry_after: float | None) -> None:
        delay = self._retry_delay_sec * (2**attempt)
        if retry_after is not None:
            delay = max(delay, retry_after)

        if delay > 0:
            self._sleep(delay)

    def _safe_exception_text(self, exc: Exception) -> str:
        text = str(exc).replace(self._api_key, "<token>")
        return f"{type(exc).__name__}: {text}"
