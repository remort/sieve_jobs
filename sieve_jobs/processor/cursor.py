from __future__ import annotations

from sieve_jobs.database import Database, Transaction
from sieve_jobs.publication.storage import update_channel_cursor


async def advance_cursor(
    connection: Database | Transaction,
    channel_id: str,
    current_cursor: int,
    channel_message_id: int,
) -> int:
    new_cursor = max(current_cursor, channel_message_id)
    if new_cursor <= current_cursor:
        return current_cursor

    await update_channel_cursor(connection, channel_id, new_cursor)
    return new_cursor
