from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

import httpx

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
from .rate_limit import RateLimiter, get_global_rate_limiter

logger = logging.getLogger(__name__)


def _response_error_text(response: Any) -> str:
    try:
        payload = response.json()
    except ValueError:
        return ""
    if not isinstance(payload, dict):
        return ""

    error = payload.get("error")
    if isinstance(error, dict):
        message = error.get("message")
        if isinstance(message, str) and message.strip():
            return message.strip()

    for key in ("message", "description"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()

    return ""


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
        session: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rate_limiter: RateLimiter | None = None,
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
        self._session = session if session is not None else httpx.AsyncClient()
        self._sleep = sleep
        self._rate_limiter = (
            rate_limiter if rate_limiter is not None else get_global_rate_limiter()
        )
        self._request_lock = asyncio.Lock()

    async def classify(self, text_html: str) -> ClassificationResult:
        post_text = _prepare_text(text_html)
        content = await self._complete(SYSTEM_PROMPT, self._model, post_text)
        return parse_model_content(content)

    async def classify_tags(self, text_html: str) -> TagClassificationResult:
        post_text = _prepare_text(text_html)
        content = await self._complete(TAG_SYSTEM_PROMPT, self._tag_model, post_text)
        return parse_tags_content(content)

    async def _complete(
        self, system_prompt: str, model: str, post_text: str
    ) -> str:
        async with self._request_lock:
            return await self._complete_serialized(system_prompt, model, post_text)

    async def _complete_serialized(
        self, system_prompt: str, model: str, post_text: str
    ) -> str:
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
            await self._rate_limiter.acquire()
            try:
                response = await self._session.post(
                    url, json=payload, headers=headers, timeout=self._timeout
                )
            except httpx.HTTPError as exc:
                safe_error = str(exc).replace(self._api_key, "<token>")
                if attempt >= self._max_retries:
                    logger.error(
                        "classification request failed after %s attempts "
                        "model=%s reason=%s: %s",
                        attempt + 1,
                        model,
                        type(exc).__name__,
                        safe_error,
                    )
                    raise ClassificationError(
                        f"classification request failed: "
                        f"{type(exc).__name__}: {safe_error}"
                    ) from exc
                await self._wait_before_retry(
                    attempt,
                    None,
                    model=model,
                    reason=f"{type(exc).__name__}: {safe_error}",
                )
            else:
                content = await self._handle_response(response, attempt, model)
                if content is not None:
                    return content
            attempt += 1

    async def _handle_response(
        self, response: Any, attempt: int, model: str
    ) -> str | None:
        if response.status_code == 200:
            return self._extract_content(response)
        reason = f"HTTP {response.status_code}"
        error_text = _response_error_text(response)
        if error_text:
            reason = f"{reason}: {error_text}"
        if (
            response.status_code in RETRYABLE_STATUSES
            and attempt < self._max_retries
        ):
            retry_after = _parse_retry_after(response.headers)
            await self._wait_before_retry(
                attempt,
                retry_after,
                model=model,
                reason=reason,
            )
            return None
        logger.error(
            "classification request failed after %s attempts model=%s reason=%s",
            attempt + 1,
            model,
            reason,
        )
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

    async def _wait_before_retry(
        self,
        attempt: int,
        retry_after: float | None,
        *,
        model: str,
        reason: str,
    ) -> None:
        delay = self._retry_delay_sec * (2**attempt)
        if retry_after is not None:
            delay = max(delay, retry_after)
        logger.warning(
            "classification request retry %s/%s model=%s reason=%s "
            "retry_after=%s delay=%.2fs",
            attempt + 1,
            self._max_retries,
            model,
            reason,
            retry_after,
            delay,
        )
        if delay > 0:
            await self._sleep(delay)
