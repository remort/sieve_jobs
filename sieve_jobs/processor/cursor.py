from __future__ import annotations

from ..db import Database, Transaction, update_source_cursor


async def advance_cursor(
    connection: Database | Transaction,
    source: str,
    current_cursor: int,
    message_id: int,
) -> int:
    new_cursor = max(current_cursor, message_id)
    if new_cursor <= current_cursor:
        return current_cursor

    await update_source_cursor(connection, source, new_cursor)
    return new_cursor
