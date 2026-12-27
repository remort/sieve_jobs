from __future__ import annotations

from collections.abc import AsyncIterator, Callable

from sieve_jobs.publication.fetcher import TelegramWebFetcher
from sieve_jobs.publication.models import ChannelMessage
from sieve_jobs.publication.parser import parse_channel_page

ParserFunction = Callable[[str], list[ChannelMessage]]


class ChannelReader:
    def __init__(
        self,
        fetcher: TelegramWebFetcher,
        *,
        parser: ParserFunction = parse_channel_page,
    ) -> None:
        self._fetcher = fetcher
        self._parser = parser

    async def fetch_page(
        self, username: str, *, before: int | None = None
    ) -> list[ChannelMessage]:
        html = await self._fetcher.fetch_page(username, before=before)
        return self._parser(html)

    async def iter_history(
        self,
        username: str,
        *,
        before: int | None = None,
        max_pages: int | None = None,
    ) -> AsyncIterator[list[ChannelMessage]]:
        if max_pages is not None and max_pages <= 0:
            return

        cursor = before
        pages_read = 0

        while max_pages is None or pages_read < max_pages:
            messages = await self.fetch_page(username, before=cursor)
            if not messages:
                break

            min_id = min(message.channel_message_id for message in messages)
            if cursor is not None and min_id >= cursor:
                break

            yield messages

            pages_read += 1
            cursor = min_id
