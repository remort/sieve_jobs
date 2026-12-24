from __future__ import annotations

import math
import time
from collections.abc import Callable, Mapping
from typing import Any

import requests

from ..config import DEFAULT_FILTER_BASE_URL, DEFAULT_FILTER_MODEL
from .constants import (
    DEFAULT_MAX_RETRIES,
    DEFAULT_RETRY_DELAY_SEC,
    DEFAULT_TIMEOUT_SEC,
    RETRYABLE_STATUSES,
    SYSTEM_PROMPT,
    TAG_SYSTEM_PROMPT,
)
from .models import (
    ClassificationError,
    ClassificationResult,
    TagClassificationResult,
    clean_post_text,
)
from .parsing import parse_model_content, parse_tags_content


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
    return value if math.isfinite(value) and value >= 0 else None


def _prepare_text(text_html: str) -> str:
    post_text = clean_post_text(text_html)
    if not post_text:
        raise ClassificationError("post text is empty after cleaning")
    return post_text


def _require_mapping(value: Any, message: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ClassificationError(message)
    return value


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
        normalized_base_url = base_url.strip().rstrip("/")
        normalized_model = model.strip()
        normalized_tag_model = (
            tag_model.strip() if tag_model is not None else normalized_model
        )
        checks = (
            (bool(normalized_api_key), "api_key must not be empty"),
            (bool(normalized_base_url), "base_url must not be empty"),
            (bool(normalized_model), "model must not be empty"),
            (bool(normalized_tag_model), "tag_model must not be empty"),
            (timeout > 0, "timeout must be greater than zero"),
            (max_retries >= 0, "max_retries must not be negative"),
            (retry_delay_sec >= 0, "retry_delay_sec must not be negative"),
        )
        for valid, message in checks:
            if not valid:
                raise ValueError(message)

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
        post_text = _prepare_text(text_html)
        content = self._complete(SYSTEM_PROMPT, self._model, post_text)
        return parse_model_content(content)

    def classify_tags(self, text_html: str) -> TagClassificationResult:
        post_text = _prepare_text(text_html)
        content = self._complete(TAG_SYSTEM_PROMPT, self._tag_model, post_text)
        return parse_tags_content(content)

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
                response = self._session.post(
                    url, json=payload, headers=headers, timeout=self._timeout
                )
            except requests.RequestException as exc:
                if attempt >= self._max_retries:
                    error_text = str(exc).replace(self._api_key, "<token>")
                    raise ClassificationError(
                        f"classification request failed: "
                        f"{type(exc).__name__}: {error_text}"
                    ) from exc
                self._wait_before_retry(attempt, None)
            else:
                content = self._handle_response(response, attempt)
                if content is not None:
                    return content
            attempt += 1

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

        body = _require_mapping(
            payload, "classification response is not a JSON object"
        )
        choices = body.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ClassificationError("classification response has no choices")

        first_choice = _require_mapping(
            choices[0], "classification response has invalid choice"
        )
        message = _require_mapping(
            first_choice.get("message"),
            "classification response has no message",
        )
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
