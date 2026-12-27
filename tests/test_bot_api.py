from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from sieve_jobs.telegram import BotApiError, TelegramBotClient


class FakeResponse:
    def __init__(
        self,
        payload: Any = None,
        *,
        status_code: int = 200,
        headers: dict[str, str] | None = None,
        invalid_json: bool = False,
    ) -> None:
        self.payload = payload
        self.status_code = status_code
        self.headers = headers or {}
        self.invalid_json = invalid_json

    def json(self) -> Any:
        if self.invalid_json:
            raise ValueError("invalid json")
        return self.payload


class FakeSession:
    def __init__(self, responses: list[Any]) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def post(self, url: str, **kwargs: Any) -> Any:
        self.calls.append((url, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def make_client(
    responses: list[Any],
    *,
    token: str = "secret-token",
    max_retries: int = 3,
    retry_delay_sec: float = 1.0,
    rate_limit_sec: float = 0.0,
    sleep: Any = None,
    monotonic: Any = None,
) -> tuple[TelegramBotClient, FakeSession, list[float]]:
    session = FakeSession(responses)
    sleeps: list[float] = []

    async def record_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    client = TelegramBotClient(
        token,
        timeout=12.0,
        max_retries=max_retries,
        retry_delay_sec=retry_delay_sec,
        rate_limit_sec=rate_limit_sec,
        session=session,  # type: ignore[arg-type]
        sleep=sleep if sleep is not None else record_sleep,
        monotonic=monotonic if monotonic is not None else (lambda: 0.0),
    )
    return client, session, sleeps


async def test_send_message_posts_expected_payload_and_returns_message_id() -> None:
    client, session, sleeps = make_client(
        [FakeResponse({"ok": True, "result": {"message_id": 777}})]
    )
    markup = {
        "inline_keyboard": [
            [{"text": "Подробнее", "url": "https://t.me/RunelloBot/runello"}]
        ]
    }

    message_id = await client.send_message("@target", "<b>Hello</b>", markup)

    assert message_id == 777
    assert sleeps == []
    assert len(session.calls) == 1
    url, kwargs = session.calls[0]
    assert url == "https://api.telegram.org/botsecret-token/sendMessage"
    assert kwargs["timeout"] == 12.0
    assert kwargs["data"] == {
        "chat_id": "@target",
        "text": "<b>Hello</b>",
        "parse_mode": "HTML",
        "disable_web_page_preview": "true",
        "reply_markup": json.dumps(markup, ensure_ascii=False),
    }


async def test_send_message_omits_reply_markup_when_not_provided() -> None:
    client, session, _ = make_client(
        [FakeResponse({"ok": True, "result": {"message_id": 1}})]
    )

    assert await client.send_message("@target", "plain") == 1
    _, kwargs = session.calls[0]
    assert "reply_markup" not in kwargs["data"]


async def test_retries_on_429_and_honors_retry_after() -> None:
    client, session, sleeps = make_client(
        [
            FakeResponse(
                {
                    "ok": False,
                    "error_code": 429,
                    "description": "Too Many Requests",
                    "parameters": {"retry_after": 3},
                },
                status_code=429,
            ),
            FakeResponse({"ok": True, "result": {"message_id": 2}}),
        ],
        max_retries=1,
        retry_delay_sec=1.0,
    )

    assert await client.send_message("@target", "hello") == 2
    assert len(session.calls) == 2
    assert sleeps == [3.0]


async def test_retries_on_5xx_with_exponential_backoff() -> None:
    client, session, sleeps = make_client(
        [
            FakeResponse(status_code=500),
            FakeResponse(status_code=502),
            FakeResponse({"ok": True, "result": {"message_id": 3}}),
        ],
        max_retries=2,
        retry_delay_sec=1.0,
    )

    assert await client.send_message("@target", "hello") == 3
    assert len(session.calls) == 3
    assert sleeps == [1.0, 2.0]


async def test_retries_network_errors_without_leaking_token() -> None:
    token = "12345:secret-token"
    client, session, sleeps = make_client(
        [
            httpx.ConnectError(
                f"cannot reach https://api.telegram.org/bot{token}/sendMessage"
            ),
            httpx.ConnectError(
                f"still down https://api.telegram.org/bot{token}/sendMessage"
            ),
        ],
        token=token,
        max_retries=1,
        retry_delay_sec=1.0,
    )

    with pytest.raises(BotApiError) as exc_info:
        await client.send_message("@target", "hello")

    error_text = str(exc_info.value)
    assert len(session.calls) == 2
    assert sleeps == [1.0]
    assert token not in error_text
    assert "<token>" in error_text


async def test_does_not_retry_non_retryable_error() -> None:
    client, session, sleeps = make_client(
        [
            FakeResponse(
                {
                    "ok": False,
                    "error_code": 400,
                    "description": "Bad Request: chat not found",
                },
                status_code=400,
            )
        ],
        max_retries=3,
    )

    with pytest.raises(BotApiError, match="HTTP 400"):
        await client.send_message("@target", "hello")

    assert len(session.calls) == 1
    assert sleeps == []


async def test_raises_on_malformed_success_response() -> None:
    client, _, _ = make_client([FakeResponse({"ok": True, "result": {}})])

    with pytest.raises(BotApiError, match="malformed"):
        await client.send_message("@target", "hello")

    client2, _, _ = make_client([FakeResponse(invalid_json=True)])

    with pytest.raises(BotApiError, match="HTTP 200"):
        await client2.send_message("@target", "hello")


async def test_rate_limits_consecutive_messages_to_one_per_second() -> None:
    session = FakeSession(
        [
            FakeResponse({"ok": True, "result": {"message_id": 10}}),
            FakeResponse({"ok": True, "result": {"message_id": 11}}),
        ]
    )
    current_time = 0.0
    sleeps: list[float] = []

    def fake_monotonic() -> float:
        return current_time

    async def fake_sleep(seconds: float) -> None:
        nonlocal current_time
        sleeps.append(seconds)
        current_time += seconds

    client = TelegramBotClient(
        "token",
        max_retries=0,
        rate_limit_sec=1.0,
        session=session,  # type: ignore[arg-type]
        sleep=fake_sleep,
        monotonic=fake_monotonic,
    )

    assert await client.send_message("@target", "one") == 10
    current_time += 0.25
    assert await client.send_message("@target", "two") == 11

    assert sleeps == [pytest.approx(0.75)]


async def test_validates_arguments() -> None:
    with pytest.raises(ValueError, match="token"):
        TelegramBotClient("   ")

    client, _, _ = make_client([])
    with pytest.raises(ValueError, match="chat_id"):
        await client.send_message("", "hello")
    with pytest.raises(ValueError, match="text"):
        await client.send_message("@target", "")
