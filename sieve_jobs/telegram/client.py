from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

import httpx

from sieve_jobs.telegram.models import ReplyMarkup

API_BASE_URL = "https://api.telegram.org"
DEFAULT_TIMEOUT_SEC = 15.0
DEFAULT_MAX_RETRIES = 3
DEFAULT_RETRY_DELAY_SEC = 1.0
DEFAULT_RATE_LIMIT_SEC = 1.0
DEFAULT_LONG_POLL_TIMEOUT_SEC = 5
RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})

logger = logging.getLogger(__name__)


class BotApiError(RuntimeError):
    """Raised when Telegram Bot API rejects or cannot deliver a message."""

    def __init__(self, message: str, *, error_code: int | None = None) -> None:
        super().__init__(message)
        self.error_code = error_code


def _decode_json(response: Any) -> dict[str, Any] | None:
    try:
        data = response.json()
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _non_negative_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = float(value)
    except ValueError:
        return None
    if not math.isfinite(number) or number < 0:
        return None
    return number


def _parse_retry_after(
    headers: Mapping[str, str],
    payload: dict[str, Any] | None,
) -> float | None:
    parameters = payload.get("parameters") if payload is not None else None
    if isinstance(parameters, dict):
        retry_after = _non_negative_float(parameters.get("retry_after"))
        if retry_after is not None:
            return retry_after
    return _non_negative_float(headers.get("Retry-After"))


def _error_code(status_code: int, payload: dict[str, Any] | None) -> int:
    raw_code = payload.get("error_code") if payload is not None else None
    if type(raw_code) is int:
        return raw_code
    return status_code


def _error_description(payload: dict[str, Any] | None) -> str | None:
    if payload is None:
        return None
    description = payload.get("description")
    if isinstance(description, str) and description.strip():
        return description.strip()
    return None


def _extract_message_id(result: Any) -> int:
    message_id = result.get("message_id") if isinstance(result, dict) else None
    if type(message_id) is not int or message_id <= 0:
        raise BotApiError("sendMessage returned malformed success response")
    return message_id


def _build_payload(
    chat_id: str,
    text: str,
    reply_markup: ReplyMarkup | None,
) -> dict[str, str]:
    payload: dict[str, str] = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": "true",
    }
    if reply_markup is not None:
        payload["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
    return payload


class TelegramBotClient:
    def __init__(
        self,
        token: str,
        *,
        timeout: float = DEFAULT_TIMEOUT_SEC,
        max_retries: int = DEFAULT_MAX_RETRIES,
        retry_delay_sec: float = DEFAULT_RETRY_DELAY_SEC,
        rate_limit_sec: float = DEFAULT_RATE_LIMIT_SEC,
        api_base_url: str = API_BASE_URL,
        session: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        normalized_token = token.strip()
        checks = (
            (bool(normalized_token), "token must not be empty"),
            (timeout > 0, "timeout must be greater than zero"),
            (max_retries >= 0, "max_retries must not be negative"),
            (retry_delay_sec >= 0, "retry_delay_sec must not be negative"),
            (rate_limit_sec >= 0, "rate_limit_sec must not be negative"),
        )
        for valid, message in checks:
            if not valid:
                raise ValueError(message)

        self._token = normalized_token
        self._timeout = timeout
        self._max_retries = max_retries
        self._retry_delay_sec = retry_delay_sec
        self._rate_limit_sec = rate_limit_sec
        self._api_base_url = api_base_url.rstrip("/")
        self._session = session if session is not None else httpx.AsyncClient()
        self._sleep = sleep
        self._monotonic = monotonic
        self._last_send_at: float | None = None
        self._send_lock = asyncio.Lock()

    async def send_message(
        self,
        chat_id: str,
        text: str,
        reply_markup: ReplyMarkup | None = None,
    ) -> int:
        normalized_chat_id = chat_id.strip()
        if not normalized_chat_id:
            raise ValueError("chat_id must not be empty")
        if not text:
            raise ValueError("text must not be empty")

        payload = _build_payload(normalized_chat_id, text, reply_markup)
        async with self._send_lock:
            result = await self._call_api("sendMessage", payload, throttle=True)
        return _extract_message_id(result)

    async def get_updates(
        self,
        offset: int | None = None,
        timeout: int = DEFAULT_LONG_POLL_TIMEOUT_SEC,
    ) -> list[dict[str, Any]]:
        if timeout < 0:
            raise ValueError("timeout must not be negative")

        payload: dict[str, str] = {"timeout": str(timeout)}
        if offset is not None:
            payload["offset"] = str(offset)

        request_timeout = max(self._timeout, timeout + 5.0)
        result = await self._call_api(
            "getUpdates",
            payload,
            timeout=request_timeout,
        )
        if not isinstance(result, list):
            raise BotApiError("getUpdates returned malformed success response")
        return [item for item in result if isinstance(item, dict)]

    async def answer_callback_query(
        self,
        callback_query_id: str,
        text: str | None = None,
    ) -> None:
        normalized_id = callback_query_id.strip()
        if not normalized_id:
            raise ValueError("callback_query_id must not be empty")

        payload = {"callback_query_id": normalized_id}
        if text is not None:
            payload["text"] = text
        await self._call_api("answerCallbackQuery", payload)

    async def edit_message_reply_markup(
        self,
        chat_id: str,
        message_id: int,
        reply_markup: ReplyMarkup,
    ) -> None:
        normalized_chat_id = chat_id.strip()
        if not normalized_chat_id:
            raise ValueError("chat_id must not be empty")
        if message_id <= 0:
            raise ValueError("message_id must be positive")

        payload = {
            "chat_id": normalized_chat_id,
            "message_id": str(message_id),
            "reply_markup": json.dumps(reply_markup, ensure_ascii=False),
        }
        await self._call_api("editMessageReplyMarkup", payload)

    async def _call_api(
        self,
        method: str,
        payload: dict[str, str],
        *,
        timeout: float | None = None,
        throttle: bool = False,
    ) -> Any:
        url = f"{self._api_base_url}/bot{self._token}/{method}"
        request_timeout = timeout if timeout is not None else self._timeout
        attempt = 0

        while True:
            if throttle:
                await self._throttle()
                self._last_send_at = self._monotonic()

            try:
                response = await self._session.post(
                    url,
                    data=payload,
                    timeout=request_timeout,
                )
            except httpx.HTTPError as exc:
                error_text = self._safe_exception_text(exc)
                if attempt >= self._max_retries:
                    logger.error(
                        "%s failed after %s attempts reason=%s",
                        method,
                        attempt + 1,
                        error_text,
                    )
                    raise BotApiError(
                        f"{method} request failed: {error_text}"
                    ) from exc
                await self._wait_before_retry(
                    attempt,
                    None,
                    method=method,
                    reason=error_text,
                )
                attempt += 1
                continue

            body = _decode_json(response)
            if (
                response.status_code == 200
                and body is not None
                and body.get("ok") is True
            ):
                return body.get("result")

            error_code = _error_code(response.status_code, body)
            retryable = (
                response.status_code in RETRYABLE_STATUSES
                or error_code in RETRYABLE_STATUSES
            )
            description = _error_description(body)
            suffix = f": {description}" if description else ""
            reason = f"HTTP {response.status_code}{suffix}"
            if retryable and attempt < self._max_retries:
                retry_after = _parse_retry_after(response.headers, body)
                await self._wait_before_retry(
                    attempt,
                    retry_after,
                    method=method,
                    reason=reason,
                )
                attempt += 1
                continue

            logger.error(
                "%s failed after %s attempts reason=%s",
                method,
                attempt + 1,
                reason,
            )
            raise BotApiError(
                f"{method} failed with {reason}",
                error_code=error_code,
            )

    async def _wait_before_retry(
        self,
        attempt: int,
        retry_after: float | None,
        *,
        method: str,
        reason: str,
    ) -> None:
        delay = self._retry_delay_sec * (2**attempt)
        if retry_after is not None:
            delay = max(delay, retry_after)
        logger.warning(
            "%s retry %s/%s reason=%s retry_after=%s delay=%.2fs",
            method,
            attempt + 1,
            self._max_retries,
            reason,
            retry_after,
            delay,
        )
        if delay > 0:
            await self._sleep(delay)

    async def _throttle(self) -> None:
        if self._last_send_at is None or self._rate_limit_sec <= 0:
            return
        elapsed = self._monotonic() - self._last_send_at
        wait_sec = self._rate_limit_sec - elapsed
        if wait_sec > 0:
            await self._sleep(wait_sec)

    def _safe_exception_text(self, exc: Exception) -> str:
        text = str(exc).replace(self._token, "<token>")
        return f"{type(exc).__name__}: {text}"
