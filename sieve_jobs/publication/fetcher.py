from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from urllib.parse import quote

import httpx

DEFAULT_USER_AGENT = "sieve-jobs/0.1.0 (+https://t.me/s)"
RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})

logger = logging.getLogger(__name__)


class FetchError(RuntimeError):
    """Raised when a Telegram web preview page cannot be fetched."""


def _parse_retry_after(headers: Mapping[str, str]) -> float | None:
    raw_value = headers.get("Retry-After")
    if raw_value is None:
        return None

    try:
        value = float(raw_value)
    except ValueError:
        return None

    if value < 0:
        return None

    return value


class TelegramWebFetcher:
    def __init__(
        self,
        *,
        timeout: float = 15.0,
        max_retries: int = 3,
        retry_delay_sec: float = 1.0,
        request_delay_sec: float = 1.5,
        user_agent: str = DEFAULT_USER_AGENT,
        session: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if timeout <= 0:
            raise ValueError("timeout must be greater than zero")

        if max_retries < 0:
            raise ValueError("max_retries must not be negative")

        if retry_delay_sec < 0:
            raise ValueError("retry_delay_sec must not be negative")

        if request_delay_sec < 0:
            raise ValueError("request_delay_sec must not be negative")

        self._timeout = timeout
        self._max_retries = max_retries
        self._retry_delay_sec = retry_delay_sec
        self._request_delay_sec = request_delay_sec
        self._user_agent = user_agent
        self._session = session if session is not None else httpx.AsyncClient()
        self._sleep = sleep
        self._requested_once = False
        self._request_lock = asyncio.Lock()

    async def fetch_page(self, username: str, *, before: int | None = None) -> str:
        normalized_username = username.strip().lstrip("@")
        if not normalized_username:
            raise ValueError("username must not be empty")

        if before is not None:
            is_valid_before = (
                not isinstance(before, bool)
                and isinstance(before, int)
                and before > 0
            )
            if not is_valid_before:
                raise ValueError("before must be a positive integer")

        url = f"https://t.me/s/{quote(normalized_username, safe='')}"
        params = {"before": str(before)} if before is not None else None

        async with self._request_lock:
            return await self._get_text(url, params)

    async def _get_text(self, url: str, params: dict[str, str] | None) -> str:
        attempt = 0

        while True:
            try:
                response = await self._request_page(url, params)
            except httpx.HTTPError as exc:
                await self._handle_request_error(exc, url, attempt)
                attempt += 1
                continue

            content = await self._handle_response(response, url, attempt)
            if content is not None:
                return content

            attempt += 1

    async def _request_page(
        self,
        url: str,
        params: dict[str, str] | None,
    ) -> httpx.Response:
        if self._requested_once and self._request_delay_sec > 0:
            await self._sleep(self._request_delay_sec)

        self._requested_once = True

        return await self._session.get(
            url,
            params=params,
            timeout=self._timeout,
            headers={"User-Agent": self._user_agent},
        )

    async def _handle_request_error(
        self,
        exc: httpx.HTTPError,
        url: str,
        attempt: int,
    ) -> None:
        if attempt >= self._max_retries:
            logger.error(
                "fetch request failed after %s attempts url=%s reason=%s: %s",
                attempt + 1,
                url,
                type(exc).__name__,
                exc,
            )
            raise FetchError(f"request failed for {url}: {exc}") from exc

        await self._wait_before_retry(
            attempt,
            None,
            url=url,
            reason=f"{type(exc).__name__}: {exc}",
        )

    async def _handle_response(
        self,
        response: httpx.Response,
        url: str,
        attempt: int,
    ) -> str | None:
        if response.status_code == 200:
            return response.content.decode("utf-8", errors="replace")

        if (
            response.status_code in RETRYABLE_STATUSES
            and attempt < self._max_retries
        ):
            retry_after = _parse_retry_after(response.headers)
            await self._wait_before_retry(
                attempt,
                retry_after,
                url=url,
                reason=f"HTTP {response.status_code}",
            )
            return None

        logger.error(
            "fetch request failed after %s attempts url=%s reason=HTTP %s",
            attempt + 1,
            url,
            response.status_code,
        )
        raise FetchError(f"HTTP {response.status_code} for {url}")

    async def _wait_before_retry(
        self,
        attempt: int,
        retry_after: float | None,
        *,
        url: str,
        reason: str,
    ) -> None:
        delay = self._retry_delay_sec * (2**attempt)
        if retry_after is not None:
            delay = max(delay, retry_after)

        logger.warning(
            "fetch request retry %s/%s url=%s reason=%s "
            "retry_after=%s delay=%.2fs",
            attempt + 1,
            self._max_retries,
            url,
            reason,
            retry_after,
            delay,
        )
        if delay > 0:
            await self._sleep(delay)
