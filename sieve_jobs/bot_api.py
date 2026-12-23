from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Mapping
from typing import Any

import requests

from .message import ReplyMarkup

logger = logging.getLogger(__name__)

API_BASE_URL = "https://api.telegram.org"
DEFAULT_TIMEOUT_SEC = 15.0
DEFAULT_MAX_RETRIES = 3
DEFAULT_RETRY_DELAY_SEC = 1.0
DEFAULT_RATE_LIMIT_SEC = 1.0
RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})


class BotApiError(RuntimeError):
    """Raised when Telegram Bot API rejects or cannot deliver a message."""


def _decode_json(response: Any) -> dict[str, Any] | None:
    try:
        data = response.json()
    except ValueError:
        return None

    if not isinstance(data, dict):
        return None

    return data


def _non_negative_float(value: object) -> float | None:
    if isinstance(value, bool):
        return None

    if not isinstance(value, (int, float, str)):
        return None

    try:
        number = float(value)
    except ValueError:
        return None

    if number < 0 or number != number:
        return None

    return number


def _parse_retry_after(
    headers: Mapping[str, str],
    payload: dict[str, Any] | None,
) -> float | None:
    if payload is not None:
        parameters = payload.get("parameters")
        if isinstance(parameters, dict):
            retry_after = _non_negative_float(parameters.get("retry_after"))
            if retry_after is not None:
                return retry_after

    return _non_negative_float(headers.get("Retry-After"))


def _error_code(status_code: int, payload: dict[str, Any] | None) -> int:
    if payload is not None:
        raw_code = payload.get("error_code")
        if isinstance(raw_code, int) and not isinstance(raw_code, bool):
            return raw_code

    return status_code


def _error_description(payload: dict[str, Any] | None) -> str | None:
    if payload is None:
        return None

    description = payload.get("description")
    if isinstance(description, str) and description.strip():
        return description.strip()

    return None


def _is_success_response(
    status_code: int,
    payload: dict[str, Any] | None,
) -> bool:
    return status_code == 200 and payload is not None and payload.get("ok") is True


def _extract_message_id(payload: dict[str, Any]) -> int:
    result = payload.get("result")
    message_id = result.get("message_id") if isinstance(result, dict) else None
    is_valid_id = (
        isinstance(message_id, int)
        and not isinstance(message_id, bool)
        and message_id > 0
    )

    if not is_valid_id:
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
        session: requests.Session | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        normalized_token = token.strip()
        if not normalized_token:
            raise ValueError("token must not be empty")

        if timeout <= 0:
            raise ValueError("timeout must be greater than zero")

        if max_retries < 0:
            raise ValueError("max_retries must not be negative")

        if retry_delay_sec < 0:
            raise ValueError("retry_delay_sec must not be negative")

        if rate_limit_sec < 0:
            raise ValueError("rate_limit_sec must not be negative")

        self._token = normalized_token
        self._timeout = timeout
        self._max_retries = max_retries
        self._retry_delay_sec = retry_delay_sec
        self._rate_limit_sec = rate_limit_sec
        self._api_base_url = api_base_url.rstrip("/")
        self._session = session if session is not None else requests.Session()
        self._sleep = sleep
        self._monotonic = monotonic
        self._last_send_at: float | None = None

    def send_message(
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
        url = f"{self._api_base_url}/bot{self._token}/sendMessage"
        attempt = 0

        while True:
            response = self._send_once(url, payload, attempt)
            if response is not None:
                return response

            attempt += 1

    def _send_once(
        self,
        url: str,
        payload: dict[str, str],
        attempt: int,
    ) -> int | None:
        self._throttle()
        self._last_send_at = self._monotonic()

        try:
            response = self._session.post(
                url,
                data=payload,
                timeout=self._timeout,
            )
        except requests.RequestException as exc:
            self._handle_request_error(exc, attempt)
            return None

        return self._handle_response(response, attempt)

    def _handle_request_error(
        self,
        exc: requests.RequestException,
        attempt: int,
    ) -> None:
        if attempt >= self._max_retries:
            error_text = self._safe_exception_text(exc)
            raise BotApiError(f"sendMessage request failed: {error_text}") from exc

        self._wait_before_retry(attempt, None)

    def _handle_response(self, response: Any, attempt: int) -> int | None:
        body = _decode_json(response)
        if _is_success_response(response.status_code, body):
            return _extract_message_id(body)

        error_code = _error_code(response.status_code, body)
        description = _error_description(body)
        retryable = (
            response.status_code in RETRYABLE_STATUSES
            or error_code in RETRYABLE_STATUSES
        )

        if retryable and attempt < self._max_retries:
            retry_after = _parse_retry_after(response.headers, body)
            self._wait_before_retry(attempt, retry_after)
            return None

        suffix = f": {description}" if description else ""
        raise BotApiError(
            f"sendMessage failed with HTTP {response.status_code}{suffix}"
        )

    def _wait_before_retry(self, attempt: int, retry_after: float | None) -> None:
        delay = self._retry_delay_sec * (2**attempt)
        if retry_after is not None:
            delay = max(delay, retry_after)

        if delay > 0:
            self._sleep(delay)

    def _throttle(self) -> None:
        if self._last_send_at is None or self._rate_limit_sec <= 0:
            return

        elapsed = self._monotonic() - self._last_send_at
        wait_sec = self._rate_limit_sec - elapsed
        if wait_sec > 0:
            self._sleep(wait_sec)

    def _safe_exception_text(self, exc: Exception) -> str:
        text = str(exc).replace(self._token, "<token>")
        return f"{type(exc).__name__}: {text}"
