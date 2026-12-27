from __future__ import annotations

import sqlite3

from sieve_jobs.database import Database, Transaction

PUBLISHED_POSTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS published_posts (
    post_key TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    target_message_id INTEGER,
    error TEXT,
    filter_category TEXT,
    tags TEXT,
    created_at TEXT NOT NULL,
    published_at TEXT,
    simhash TEXT,
    text_length INTEGER
);
"""

CHANNEL_STATE_SCHEMA = """
CREATE TABLE IF NOT EXISTS channel_state (
    channel_id TEXT PRIMARY KEY,
    last_seen_id INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
"""

SCHEMA = CHANNEL_STATE_SCHEMA + PUBLISHED_POSTS_SCHEMA


async def _table_exists(
    connection: Database | Transaction,
    table_name: str,
) -> bool:
    row = await connection.fetchone(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    )
    return row is not None


async def _table_columns(
    connection: Database | Transaction,
    table_name: str,
) -> set[str]:
    rows = await connection.fetchall(f"PRAGMA table_info({table_name})")
    return {str(row["name"]) for row in rows}


async def _migrate_channel_state(connection: Database | Transaction) -> None:
    if not await _table_exists(connection, "source_state"):
        return

    await connection.execute(
        """
        INSERT OR IGNORE INTO channel_state (
            channel_id, last_seen_id, updated_at
        )
        SELECT source, last_seen_id, updated_at FROM source_state
        """
    )
    await connection.execute("DROP TABLE source_state")


def _legacy_column(columns: set[str], name: str) -> str:
    return name if name in columns else "NULL"


async def _migrate_published_posts(connection: Database | Transaction) -> None:
    columns = await _table_columns(connection, "published_posts")
    if "source" not in columns and "source_message_id" not in columns:
        return

    if "source" not in columns or "source_message_id" not in columns:
        raise sqlite3.OperationalError(
            "published_posts has incomplete legacy source columns"
        )

    await connection.execute(
        "ALTER TABLE published_posts RENAME TO published_posts_legacy"
    )
    await connection.execute(PUBLISHED_POSTS_SCHEMA)
    await connection.execute(
        f"""
        INSERT INTO published_posts (
            post_key,
            status,
            target_message_id,
            error,
            filter_category,
            tags,
            created_at,
            published_at,
            simhash,
            text_length
        )
        SELECT
            source || '/' || source_message_id,
            status,
            {_legacy_column(columns, "target_message_id")},
            {_legacy_column(columns, "error")},
            {_legacy_column(columns, "filter_category")},
            {_legacy_column(columns, "tags")},
            created_at,
            {_legacy_column(columns, "published_at")},
            {_legacy_column(columns, "simhash")},
            {_legacy_column(columns, "text_length")}
        FROM published_posts_legacy
        """
    )
    await connection.execute("DROP TABLE published_posts_legacy")


async def init_db(connection: Database) -> None:
    await connection.executescript(SCHEMA)
    await _migrate_channel_state(connection)
    await _migrate_published_posts(connection)
    await connection.commit()
