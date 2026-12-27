from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

import httpx

from sieve_jobs.config import DEFAULT_FILTER_BASE_URL, DEFAULT_FILTER_MODEL
from sieve_jobs.filtering.constants import (
    CLASSIFY_SYSTEM_PROMPT,
    DEFAULT_MAX_RETRIES,
    DEFAULT_RETRY_DELAY_SEC,
    DEFAULT_TIMEOUT_SEC,
    RETRYABLE_STATUSES,
    build_tag_system_prompt,
)
from sieve_jobs.filtering.models import (
    ClassificationError,
    ClassificationResult,
    TagClassificationResult,
    clean_post_text,
)
from sieve_jobs.filtering.parsing import parse_model_content, parse_tags_content
from sieve_jobs.filtering.rate_limit import NoopRateLimiter, RateLimiter, get_global_rate_limiter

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

    return _parse_delay_value(raw_value)


def _parse_delay_value(raw_value: Any) -> float | None:
    if isinstance(raw_value, bool):
        return None
    if isinstance(raw_value, (int, float)):
        value = float(raw_value)
        return value if math.isfinite(value) and value >= 0 else None
    if isinstance(raw_value, str):
        stripped = raw_value.strip()
        if stripped.endswith("s"):
            stripped = stripped[:-1]
        try:
            value = float(stripped)
        except ValueError:
            return None
        return value if math.isfinite(value) and value >= 0 else None
    return None


def _find_retry_delay(payload: Any) -> float | None:
    if isinstance(payload, list):
        for item in payload:
            found = _find_retry_delay(item)
            if found is not None:
                return found
        return None
    if not isinstance(payload, dict):
        return None

    for key in ("retryDelay", "retry_after"):
        found = _parse_delay_value(payload.get(key))
        if found is not None:
            return found

    for key in ("error", "details"):
        found = _find_retry_delay(payload.get(key))
        if found is not None:
            return found
    return None


def _response_retry_after(response: Any) -> float | None:
    header_value = _parse_retry_after(response.headers)
    if header_value is not None:
        return header_value

    try:
        payload = response.json()
    except ValueError:
        return None
    return _find_retry_delay(payload)


def _prepare_text(text_html: str) -> str:
    post_text = clean_post_text(text_html)
    if not post_text:
        raise ClassificationError("post text is empty after cleaning")
    return post_text


def _require_mapping(value: Any, message: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ClassificationError(message)
    return value


class OpenAICompatibleClassifier:
    def __init__(
        self,
        api_key: str,
        *,
        tags: tuple[str, ...],
        tag_aliases: Mapping[str, str],
        base_url: str = DEFAULT_FILTER_BASE_URL,
        model: str = DEFAULT_FILTER_MODEL,
        tag_model: str | None = None,
        provider: str = "",
        timeout: float = DEFAULT_TIMEOUT_SEC,
        max_retries: int = DEFAULT_MAX_RETRIES,
        retry_delay_sec: float = DEFAULT_RETRY_DELAY_SEC,
        retry_on_rate_limit: bool = True,
        session: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rate_limiter: RateLimiter | NoopRateLimiter | None = None,
    ) -> None:
        normalized_api_key = api_key.strip()
        normalized_base_url = base_url.strip().rstrip("/")
        normalized_model = model.strip()
        normalized_tag_model = (
            tag_model.strip() if tag_model is not None else normalized_model
        )
        normalized_provider = provider.strip()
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
        self._tag_names = tuple(tags)
        self._tag_aliases = dict(tag_aliases)
        self._tag_system_prompt = build_tag_system_prompt(tags)
        self._provider = normalized_provider
        self._timeout = timeout
        self._max_retries = max_retries
        self._retry_delay_sec = retry_delay_sec
        self._retry_on_rate_limit = retry_on_rate_limit
        self._session = session if session is not None else httpx.AsyncClient()
        self._sleep = sleep
        self._rate_limiter = (
            rate_limiter if rate_limiter is not None else get_global_rate_limiter()
        )
        self._request_lock = asyncio.Lock()

    @property
    def label(self) -> str:
        return self._display_model(self._model)

    def _display_model(self, model: str) -> str:
        if self._provider:
            return f"{self._provider}/{model}"
        return model

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(provider={self._provider!r}, "
            f"model={self._model!r}, base_url={self._base_url!r})"
        )

    async def classify(self, text_html: str) -> ClassificationResult:
        post_text = _prepare_text(text_html)
        content = await self.complete(CLASSIFY_SYSTEM_PROMPT, self._model, post_text)
        return parse_model_content(content)

    async def classify_tags(self, text_html: str) -> TagClassificationResult:
        post_text = _prepare_text(text_html)
        content = await self.complete(
            self._tag_system_prompt, self._tag_model, post_text
        )
        return parse_tags_content(
            content,
            tags=self._tag_names,
            aliases=self._tag_aliases,
        )

    async def complete(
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
        display_model = self._display_model(model)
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
                        display_model,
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
                    model=display_model,
                    reason=f"{type(exc).__name__}: {safe_error}",
                )
            else:
                content = await self._handle_response(
                    response, attempt, display_model
                )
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
        retry_after = _response_retry_after(response)
        should_retry = (
            response.status_code in RETRYABLE_STATUSES
            and attempt < self._max_retries
            and (
                response.status_code != 429 or self._retry_on_rate_limit
            )
        )
        if should_retry:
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
            f"classification request failed with HTTP {response.status_code}",
            status_code=response.status_code,
            retry_after=retry_after,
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


GroqClassifier = OpenAICompatibleClassifier
