from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path

VALID_POST_STATUSES = frozenset({"sent", "skipped", "failed"})
VALID_FILTER_CATEGORIES = frozenset(
    {"vacancy", "resume", "ad", "commercial_offer", "other"}
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS source_state (
    source TEXT PRIMARY KEY,
    last_seen_id INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS published_posts (
    source TEXT NOT NULL,
    source_message_id INTEGER NOT NULL,
    content_hash TEXT NOT NULL,
    status TEXT NOT NULL,
    target_message_id INTEGER,
    error TEXT,
    filter_category TEXT,
    tags TEXT,
    created_at TEXT NOT NULL,
    published_at TEXT,
    PRIMARY KEY (source, source_message_id)
);
"""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect_db(path: str | Path) -> sqlite3.Connection:
    db_path = Path(path).expanduser()

    if str(db_path) != ":memory:":
        db_path.parent.mkdir(parents=True, exist_ok=True)
        target = str(db_path)
    else:
        target = ":memory:"

    connection = sqlite3.connect(target)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")

    return connection


def _migrate_published_posts(connection: sqlite3.Connection) -> None:
    columns = {
        row[1]
        for row in connection.execute("PRAGMA table_info(published_posts)").fetchall()
    }

    if "filter_category" not in columns:
        connection.execute(
            "ALTER TABLE published_posts ADD COLUMN filter_category TEXT"
        )

    if "tags" not in columns:
        connection.execute("ALTER TABLE published_posts ADD COLUMN tags TEXT")


def init_db(connection: sqlite3.Connection) -> None:
    connection.executescript(SCHEMA)
    _migrate_published_posts(connection)
    connection.commit()


def get_source_states(connection: sqlite3.Connection) -> dict[str, int]:
    rows = connection.execute(
        "SELECT source, last_seen_id FROM source_state ORDER BY source"
    ).fetchall()

    return {row["source"]: row["last_seen_id"] for row in rows}


def ensure_sources(
    connection: sqlite3.Connection, usernames: Iterable[str]
) -> dict[str, int]:
    now = utc_now_iso()
    names = list(usernames)

    with connection:
        for username in names:
            connection.execute(
                """
                INSERT INTO source_state (source, last_seen_id, updated_at)
                VALUES (?, 0, ?)
                ON CONFLICT(source) DO NOTHING
                """,
                (username, now),
            )

    states: dict[str, int] = {}

    for username in names:
        row = connection.execute(
            "SELECT last_seen_id FROM source_state WHERE source = ?",
            (username,),
        ).fetchone()
        states[username] = int(row["last_seen_id"]) if row is not None else 0

    return states


def get_post_status(
    connection: sqlite3.Connection,
    source: str,
    source_message_id: int,
) -> str | None:
    row = connection.execute(
        """
        SELECT status
        FROM published_posts
        WHERE source = ? AND source_message_id = ?
        """,
        (source, source_message_id),
    ).fetchone()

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


def upsert_published_post(
    connection: sqlite3.Connection,
    *,
    source: str,
    source_message_id: int,
    content_hash: str,
    status: str,
    target_message_id: int | None = None,
    error: str | None = None,
    filter_category: str | None = None,
    tags: str | None = None,
    created_at: str | None = None,
    published_at: str | None = None,
) -> None:
    _validate_post_fields(status, filter_category)

    normalized_tags = tags.strip() if tags is not None else None
    if normalized_tags == "":
        normalized_tags = None

    timestamp = created_at if created_at is not None else utc_now_iso()
    connection.execute(
        """
        INSERT INTO published_posts (
            source,
            source_message_id,
            content_hash,
            status,
            target_message_id,
            error,
            filter_category,
            tags,
            created_at,
            published_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(source, source_message_id) DO UPDATE SET
            content_hash = excluded.content_hash,
            status = excluded.status,
            target_message_id = excluded.target_message_id,
            error = excluded.error,
            filter_category = excluded.filter_category,
            tags = excluded.tags,
            published_at = excluded.published_at
        """,
        (
            source,
            source_message_id,
            content_hash,
            status,
            target_message_id,
            error,
            filter_category,
            normalized_tags,
            timestamp,
            published_at,
        ),
    )


def update_source_cursor(
    connection: sqlite3.Connection,
    source: str,
    last_seen_id: int,
) -> None:
    connection.execute(
        """
        UPDATE source_state
        SET last_seen_id = ?, updated_at = ?
        WHERE source = ?
        """,
        (last_seen_id, utc_now_iso(), source),
    )
