from __future__ import annotations

from sieve_jobs.publication.models import ChannelMessage
from sieve_jobs.publication.reader import ChannelReader


async def fetch_new_messages(
    reader: ChannelReader,
    channel_id: str,
    cursor: int,
) -> list[ChannelMessage]:
    by_id: dict[int, ChannelMessage] = {}

    async for page in reader.iter_history(channel_id):
        if not page:
            break

        reached_cursor = False
        for message in page:
            if message.channel_message_id <= cursor:
                reached_cursor = True
                continue

            by_id.setdefault(message.channel_message_id, message)

        if reached_cursor:
            break

    return [
        by_id[channel_message_id]
        for channel_message_id in sorted(by_id)
    ]


async def fetch_backfill_messages(
    reader: ChannelReader,
    channel_id: str,
    count: int,
) -> list[ChannelMessage]:
    all_messages: dict[int, ChannelMessage] = {}
    publishable_ids: set[int] = set()

    async for page in reader.iter_history(channel_id):
        if not page:
            break

        for message in page:
            all_messages[message.channel_message_id] = message
            if message.is_publishable:
                publishable_ids.add(message.channel_message_id)

        if len(publishable_ids) >= count:
            break

    if not all_messages:
        return []

    if not publishable_ids:
        return sorted(
            all_messages.values(),
            key=lambda message: message.channel_message_id,
        )

    selected_ids = set(sorted(publishable_ids, reverse=True)[:count])
    min_selected_id = min(selected_ids)
    window = [
        message
        for message in all_messages.values()
        if message.channel_message_id >= min_selected_id
    ]

    return sorted(window, key=lambda message: message.channel_message_id)
