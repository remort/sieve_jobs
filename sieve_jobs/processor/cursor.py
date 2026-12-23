from __future__ import annotations

import sqlite3

from ..db import update_source_cursor


def advance_cursor(
    connection: sqlite3.Connection,
    source: str,
    current_cursor: int,
    message_id: int,
) -> int:
    new_cursor = max(current_cursor, message_id)
    if new_cursor <= current_cursor:
        return current_cursor

    update_source_cursor(connection, source, new_cursor)
    return new_cursor
