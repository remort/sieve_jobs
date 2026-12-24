from __future__ import annotations

from ..models import ChannelMessage
from ..reader import ChannelReader


async def fetch_new_messages(
    reader: ChannelReader,
    username: str,
    cursor: int,
) -> list[ChannelMessage]:
    by_id: dict[int, ChannelMessage] = {}

    async for page in reader.iter_history(username):
        if not page:
            break

        reached_cursor = False
        for message in page:
            if message.message_id <= cursor:
                reached_cursor = True
                continue

            by_id.setdefault(message.message_id, message)

        if reached_cursor:
            break

    return [by_id[message_id] for message_id in sorted(by_id)]


async def fetch_backfill_messages(
    reader: ChannelReader,
    username: str,
    count: int,
) -> list[ChannelMessage]:
    all_messages: dict[int, ChannelMessage] = {}
    publishable_ids: set[int] = set()

    async for page in reader.iter_history(username):
        if not page:
            break

        for message in page:
            all_messages[message.message_id] = message
            if message.is_publishable:
                publishable_ids.add(message.message_id)

        if len(publishable_ids) >= count:
            break

    if not all_messages:
        return []

    if not publishable_ids:
        return sorted(
            all_messages.values(),
            key=lambda message: message.message_id,
        )

    selected_ids = set(sorted(publishable_ids, reverse=True)[:count])
    min_selected_id = min(selected_ids)
    window = [
        message
        for message in all_messages.values()
        if message.message_id >= min_selected_id
    ]

    return sorted(window, key=lambda message: message.message_id)
