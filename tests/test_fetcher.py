from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest

from sieve_jobs.publication.fetcher import DEFAULT_USER_AGENT, FetchError, TelegramWebFetcher
from sieve_jobs.publication.reader import ChannelReader


class FakeResponse:
    def __init__(
        self,
        content: str = "<html>ok</html>",
        *,
        status_code: int = 200,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.content = content.encode("utf-8")
        self.status_code = status_code
        self.headers = headers or {}


class FakeSession:
    def __init__(self, responses: list[Any]) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def get(self, url: str, **kwargs: Any) -> Any:
        self.calls.append((url, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def make_fetcher(
    responses: list[Any],
    *,
    max_retries: int = 3,
    retry_delay_sec: float = 1.0,
    request_delay_sec: float = 1.5,
) -> tuple[TelegramWebFetcher, FakeSession, list[float]]:
    session = FakeSession(responses)
    sleeps: list[float] = []

    async def record_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    fetcher = TelegramWebFetcher(
        timeout=12.0,
        max_retries=max_retries,
        retry_delay_sec=retry_delay_sec,
        request_delay_sec=request_delay_sec,
        session=session,  # type: ignore[arg-type]
        sleep=record_sleep,
    )
    return fetcher, session, sleeps


async def test_fetch_page_builds_url_and_passes_headers() -> None:
    fetcher, session, sleeps = make_fetcher(
        [FakeResponse("<html>one</html>"), FakeResponse("<html>two</html>")],
        request_delay_sec=2.5,
    )

    assert await fetcher.fetch_page("pythonrabota") == "<html>one</html>"
    assert await fetcher.fetch_page("@devs_it", before=2476) == "<html>two</html>"

    first_url, first_kwargs = session.calls[0]
    assert first_url == "https://t.me/s/pythonrabota"
    assert first_kwargs == {
        "params": None,
        "timeout": 12.0,
        "headers": {"User-Agent": DEFAULT_USER_AGENT},
    }

    second_url, second_kwargs = session.calls[1]
    assert second_url == "https://t.me/s/devs_it"
    assert second_kwargs["params"] == {"before": "2476"}
    assert sleeps == [2.5]


async def test_retries_transient_http_errors_with_backoff() -> None:
    fetcher, session, sleeps = make_fetcher(
        [
            FakeResponse(status_code=500),
            FakeResponse(status_code=502),
            FakeResponse("<html>ok</html>"),
        ],
        max_retries=2,
        retry_delay_sec=1.0,
        request_delay_sec=0,
    )

    assert await fetcher.fetch_page("pythonrabota") == "<html>ok</html>"
    assert len(session.calls) == 3
    assert sleeps == [1.0, 2.0]


async def test_honors_retry_after_header_on_429() -> None:
    fetcher, session, sleeps = make_fetcher(
        [
            FakeResponse(status_code=429, headers={"Retry-After": "5"}),
            FakeResponse("<html>ok</html>"),
        ],
        max_retries=1,
        retry_delay_sec=1.0,
        request_delay_sec=0,
    )

    assert await fetcher.fetch_page("pythonrabota") == "<html>ok</html>"
    assert len(session.calls) == 2
    assert sleeps == [5.0]


async def test_retries_network_errors() -> None:
    fetcher, session, sleeps = make_fetcher(
        [httpx.ConnectError("boom"), FakeResponse("<html>ok</html>")],
        max_retries=1,
        retry_delay_sec=1.0,
        request_delay_sec=0,
    )

    assert await fetcher.fetch_page("pythonrabota") == "<html>ok</html>"
    assert len(session.calls) == 2
    assert sleeps == [1.0]


async def test_raises_after_retries_are_exhausted() -> None:
    fetcher, session, sleeps = make_fetcher(
        [FakeResponse(status_code=503), FakeResponse(status_code=503)],
        max_retries=1,
        retry_delay_sec=1.0,
        request_delay_sec=0,
    )

    with pytest.raises(FetchError, match="HTTP 503"):
        await fetcher.fetch_page("pythonrabota")

    assert len(session.calls) == 2
    assert sleeps == [1.0]


async def test_does_not_retry_non_retryable_status() -> None:
    fetcher, session, sleeps = make_fetcher(
        [FakeResponse(status_code=404), FakeResponse("<html>unused</html>")],
        max_retries=3,
        retry_delay_sec=1.0,
        request_delay_sec=0,
    )

    with pytest.raises(FetchError, match="HTTP 404"):
        await fetcher.fetch_page("pythonrabota")

    assert len(session.calls) == 1
    assert sleeps == []


async def test_validates_username_and_before() -> None:
    fetcher, _, _ = make_fetcher([FakeResponse()])

    with pytest.raises(ValueError, match="username"):
        await fetcher.fetch_page("  @ ")
    with pytest.raises(ValueError, match="before"):
        await fetcher.fetch_page("pythonrabota", before=0)


@dataclass
class StubFetcher:
    pages: dict[int | None, str]
    calls: list[tuple[str, int | None]] = field(default_factory=list)

    async def fetch_page(self, username: str, *, before: int | None = None) -> str:
        self.calls.append((username, before))
        return self.pages.get(before, "")


async def test_channel_reader_walks_pages_with_before_cursor() -> None:
    fixtures = Path(__file__).resolve().parent / "fixtures"
    page1 = (fixtures / "pythonrabota_page1.html").read_text(encoding="utf-8")
    page2 = (fixtures / "pythonrabota_page2.html").read_text(encoding="utf-8")
    stub = StubFetcher({None: page1, 2476: page2})
    reader = ChannelReader(stub)  # type: ignore[arg-type]

    pages = [page async for page in reader.iter_history("pythonrabota")]

    assert len(pages) == 2
    assert min(message.channel_message_id for message in pages[0]) == 2476
    assert min(message.channel_message_id for message in pages[1]) == 2456
    assert max(message.channel_message_id for message in pages[1]) == 2475
    assert stub.calls == [
        ("pythonrabota", None),
        ("pythonrabota", 2476),
        ("pythonrabota", 2456),
    ]


async def test_channel_reader_uses_min_id_and_tolerates_id_gaps() -> None:
    def page(*ids: int) -> str:
        return "".join(
            f'<div class="tgme_widget_message" data-post="demo/{message_id}">'
            f'<div class="tgme_widget_message_text">post {message_id}</div></div>'
            for message_id in ids
        )

    stub = StubFetcher(
        {
            None: page(120, 105, 100),
            100: page(90, 80),
            80: "",
        }
    )
    reader = ChannelReader(stub)  # type: ignore[arg-type]

    pages = [page async for page in reader.iter_history("demo")]

    assert [[message.channel_message_id for message in messages] for messages in pages] == [
        [120, 105, 100],
        [90, 80],
    ]
    assert stub.calls == [("demo", None), ("demo", 100), ("demo", 80)]


async def test_channel_reader_respects_max_pages_and_stops_on_repeated_page() -> None:
    html = (
        '<div class="tgme_widget_message" data-post="demo/50">'
        '<div class="tgme_widget_message_text">post</div></div>'
    )
    stub = StubFetcher({None: html, 50: html})
    reader = ChannelReader(stub)  # type: ignore[arg-type]

    pages = [page async for page in reader.iter_history("demo")]

    assert len(pages) == 1
    assert stub.calls == [("demo", None), ("demo", 50)]

    stub2 = StubFetcher({None: html})
    reader2 = ChannelReader(stub2)  # type: ignore[arg-type]
    assert len([page async for page in reader2.iter_history("demo", max_pages=1)]) == 1
    assert stub2.calls == [("demo", None)]
