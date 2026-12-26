from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from typing import Any, TypeVar

import aiosqlite

from .dedup.models import FingerprintRecord

VALID_POST_STATUSES = frozenset({"sent", "skipped", "failed"})
VALID_FILTER_CATEGORIES = frozenset(
    {"vacancy", "resume", "ad", "commercial_offer", "other"}
)

PUBLISHED_POSTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS published_posts (
    source TEXT NOT NULL,
    source_message_id INTEGER NOT NULL,
    status TEXT NOT NULL,
    target_message_id INTEGER,
    error TEXT,
    filter_category TEXT,
    tags TEXT,
    created_at TEXT NOT NULL,
    published_at TEXT,
    simhash TEXT,
    text_length INTEGER,
    PRIMARY KEY (source, source_message_id)
);
"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS source_state (
    source TEXT PRIMARY KEY,
    last_seen_id INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
""" + PUBLISHED_POSTS_SCHEMA

_F = TypeVar("_F", bound=Callable[..., Any])


class Transaction:
    """Unlocked connection wrapper used inside `Database.transaction()`."""

    def __init__(self, connection: aiosqlite.Connection) -> None:
        self._connection = connection

    async def execute(
        self,
        sql: str,
        parameters: tuple[Any, ...] = (),
    ) -> aiosqlite.Cursor:
        return await self._connection.execute(sql, parameters)

    async def fetchone(
        self,
        sql: str,
        parameters: tuple[Any, ...] = (),
    ) -> sqlite3.Row | None:
        cursor = await self.execute(sql, parameters)
        return await cursor.fetchone()

    async def fetchall(
        self,
        sql: str,
        parameters: tuple[Any, ...] = (),
    ) -> list[sqlite3.Row]:
        cursor = await self.execute(sql, parameters)
        return await cursor.fetchall()


class Database:
    """Single aiosqlite connection serialized by one asyncio lock."""

    def __init__(self, connection: aiosqlite.Connection) -> None:
        self._connection = connection
        self._lock = asyncio.Lock()

    @property
    def in_transaction(self) -> bool:
        return bool(self._connection.in_transaction)

    async def execute(
        self,
        sql: str,
        parameters: tuple[Any, ...] = (),
    ) -> aiosqlite.Cursor:
        async with self._lock:
            return await self._connection.execute(sql, parameters)

    async def executescript(self, script: str) -> None:
        async with self._lock:
            await self._connection.executescript(script)

    async def fetchone(
        self,
        sql: str,
        parameters: tuple[Any, ...] = (),
    ) -> sqlite3.Row | None:
        async with self._lock:
            cursor = await self._connection.execute(sql, parameters)
            return await cursor.fetchone()

    async def fetchall(
        self,
        sql: str,
        parameters: tuple[Any, ...] = (),
    ) -> list[sqlite3.Row]:
        async with self._lock:
            cursor = await self._connection.execute(sql, parameters)
            return await cursor.fetchall()

    async def commit(self) -> None:
        async with self._lock:
            await self._connection.commit()

    async def close(self) -> None:
        async with self._lock:
            await self._connection.close()

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[Transaction]:
        async with self._lock:
            await self._connection.execute("BEGIN")
            tx = Transaction(self._connection)
            try:
                yield tx
                await self._connection.execute("COMMIT")
            except BaseException:
                await self._connection.execute("ROLLBACK")
                raise


def with_transaction(func: _F) -> _F:
    @wraps(func)
    async def wrapper(connection: Database, *args: Any, **kwargs: Any) -> Any:
        async with connection.transaction() as tx:
            return await func(tx, *args, **kwargs)

    return wrapper  # type: ignore[return-value]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


async def connect_db(path: str | Path) -> Database:
    db_path = Path(path).expanduser()

    if str(db_path) != ":memory:":
        db_path.parent.mkdir(parents=True, exist_ok=True)
        target = str(db_path)
    else:
        target = ":memory:"

    connection = await aiosqlite.connect(target, isolation_level=None)
    connection.row_factory = sqlite3.Row
    await connection.execute("PRAGMA foreign_keys = ON")
    await connection.execute("PRAGMA busy_timeout = 5000")

    return Database(connection)


async def _drop_content_hash_column(connection: Database | Transaction) -> None:
    try:
        await connection.execute(
            "ALTER TABLE published_posts DROP COLUMN content_hash"
        )
    except sqlite3.OperationalError:
        await _recreate_published_posts_without_content_hash(connection)


async def _recreate_published_posts_without_content_hash(
    connection: Database | Transaction,
) -> None:
    await connection.execute(
        "ALTER TABLE published_posts RENAME TO published_posts_legacy"
    )
    await connection.execute(PUBLISHED_POSTS_SCHEMA)
    await connection.execute(
        """
        INSERT INTO published_posts (
            source,
            source_message_id,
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
            source,
            source_message_id,
            status,
            target_message_id,
            error,
            filter_category,
            tags,
            created_at,
            published_at,
            simhash,
            text_length
        FROM published_posts_legacy
        """
    )
    await connection.execute("DROP TABLE published_posts_legacy")


async def _migrate_published_posts(connection: Database | Transaction) -> None:
    rows = await connection.fetchall("PRAGMA table_info(published_posts)")
    columns = {row["name"] for row in rows}

    if "filter_category" not in columns:
        await connection.execute(
            "ALTER TABLE published_posts ADD COLUMN filter_category TEXT"
        )

    if "tags" not in columns:
        await connection.execute("ALTER TABLE published_posts ADD COLUMN tags TEXT")

    if "simhash" not in columns:
        await connection.execute(
            "ALTER TABLE published_posts ADD COLUMN simhash TEXT"
        )

    if "text_length" not in columns:
        await connection.execute(
            "ALTER TABLE published_posts ADD COLUMN text_length INTEGER"
        )

    if "content_hash" in columns:
        await _drop_content_hash_column(connection)


async def init_db(connection: Database) -> None:
    await connection.executescript(SCHEMA)
    await _migrate_published_posts(connection)
    await connection.commit()


async def get_source_states(
    connection: Database | Transaction,
) -> dict[str, int]:
    rows = await connection.fetchall(
        "SELECT source, last_seen_id FROM source_state ORDER BY source"
    )

    return {row["source"]: row["last_seen_id"] for row in rows}


@with_transaction
async def ensure_sources(
    connection: Transaction, usernames: Iterable[str]
) -> dict[str, int]:
    now = utc_now_iso()
    names = list(usernames)

    for username in names:
        await connection.execute(
            """
            INSERT INTO source_state (source, last_seen_id, updated_at)
            VALUES (?, 0, ?)
            ON CONFLICT(source) DO NOTHING
            """,
            (username, now),
        )

    states: dict[str, int] = {}

    for username in names:
        row = await connection.fetchone(
            "SELECT last_seen_id FROM source_state WHERE source = ?",
            (username,),
        )
        states[username] = int(row["last_seen_id"]) if row is not None else 0

    return states


async def get_post_status(
    connection: Database | Transaction,
    source: str,
    source_message_id: int,
) -> str | None:
    row = await connection.fetchone(
        """
        SELECT status
        FROM published_posts
        WHERE source = ? AND source_message_id = ?
        """,
        (source, source_message_id),
    )

    if row is None:
        return None

    return str(row["status"])


def _validate_post_fields(
    status: str,
    filter_category: str | None,
) -> None:
    if status not in VALID_POST_STATUSES:
        raise ValueError(f"invalid post status: {status!r}")

    if (
        filter_category is not None
        and filter_category not in VALID_FILTER_CATEGORIES
    ):
        raise ValueError(f"invalid filter category: {filter_category!r}")


async def upsert_published_post(
    connection: Database | Transaction,
    *,
    source: str,
    source_message_id: int,
    status: str,
    target_message_id: int | None = None,
    error: str | None = None,
    filter_category: str | None = None,
    tags: str | None = None,
    created_at: str | None = None,
    published_at: str | None = None,
    simhash: str | None = None,
    text_length: int | None = None,
) -> None:
    _validate_post_fields(status, filter_category)

    normalized_tags = tags.strip() if tags is not None else None
    if normalized_tags == "":
        normalized_tags = None

    timestamp = created_at if created_at is not None else utc_now_iso()
    await connection.execute(
        """
        INSERT INTO published_posts (
            source,
            source_message_id,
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
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(source, source_message_id) DO UPDATE SET
            status = excluded.status,
            target_message_id = excluded.target_message_id,
            error = excluded.error,
            filter_category = excluded.filter_category,
            tags = excluded.tags,
            published_at = excluded.published_at,
            simhash = excluded.simhash,
            text_length = excluded.text_length
        """,
        (
            source,
            source_message_id,
            status,
            target_message_id,
            error,
            filter_category,
            normalized_tags,
            timestamp,
            published_at,
            simhash,
            text_length,
        ),
    )


async def update_source_cursor(
    connection: Database | Transaction,
    source: str,
    last_seen_id: int,
) -> None:
    await connection.execute(
        """
        UPDATE source_state
        SET last_seen_id = ?, updated_at = ?
        WHERE source = ?
        """,
        (last_seen_id, utc_now_iso(), source),
    )


async def fetch_post_fingerprints(
    connection: Database | Transaction,
) -> list[FingerprintRecord]:
    rows = await connection.fetchall(
        """
        SELECT source, source_message_id, simhash, text_length
        FROM published_posts
        WHERE simhash IS NOT NULL
        """
    )
    return [
        FingerprintRecord(
            source=str(row["source"]),
            source_message_id=int(row["source_message_id"]),
            simhash=str(row["simhash"]),
            text_length=int(row["text_length"] or 0),
        )
        for row in rows
    ]


async def fetch_vacancies_missing_fingerprint(
    connection: Database | Transaction,
) -> list[tuple[str, int]]:
    rows = await connection.fetchall(
        """
        SELECT source, source_message_id
        FROM published_posts
        WHERE filter_category = 'vacancy'
          AND status != 'failed'
          AND (simhash IS NULL OR text_length IS NULL)
        ORDER BY source, source_message_id
        """
    )
    return [
        (str(row["source"]), int(row["source_message_id"]))
        for row in rows
    ]


async def update_post_fingerprint(
    connection: Database | Transaction,
    *,
    source: str,
    source_message_id: int,
    simhash: str,
    text_length: int,
) -> None:
    await connection.execute(
        """
        UPDATE published_posts
        SET simhash = ?, text_length = ?
        WHERE source = ? AND source_message_id = ?
        """,
        (simhash, text_length, source, source_message_id),
    )
