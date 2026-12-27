from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sieve_jobs.database import (
    Database,
    Transaction,
    utc_now_iso,
    with_transaction,
)
from sieve_jobs.telegram.models import ReplyMarkup

SCHEMA = """
CREATE TABLE IF NOT EXISTS subscribers (
    chat_id INTEGER PRIMARY KEY,
    tags TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS personal_posts (
    post_key TEXT PRIMARY KEY,
    message_text TEXT NOT NULL,
    reply_markup TEXT,
    tags TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS personal_deliveries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    post_key TEXT NOT NULL,
    chat_id INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    target_message_id INTEGER,
    error TEXT,
    created_at TEXT NOT NULL,
    sent_at TEXT,
    UNIQUE (post_key, chat_id),
    FOREIGN KEY (post_key)
        REFERENCES personal_posts(post_key)
        ON DELETE CASCADE
);
"""


@dataclass(frozen=True, slots=True)
class Subscriber:
    chat_id: int
    tags: tuple[str, ...]
    active: bool


@dataclass(frozen=True, slots=True)
class PendingDelivery:
    id: int
    chat_id: int
    post_key: str
    message_text: str
    reply_markup: str | None


def _parse_tags(raw_tags: str) -> tuple[str, ...]:
    return tuple(tag for tag in raw_tags.split(",") if tag)


def _join_tags(tags: tuple[str, ...]) -> str:
    return ",".join(dict.fromkeys(tags))


def _filter_tags(
    tags: Iterable[str],
    available_tags: tuple[str, ...] | None,
) -> tuple[str, ...]:
    tag_set = set(tags)
    if available_tags is None:
        return tuple(sorted(tag_set))
    return tuple(tag for tag in available_tags if tag in tag_set)


def _subscriber_from_row(
    row: Any,
    *,
    available_tags: tuple[str, ...] | None = None,
) -> Subscriber:
    return Subscriber(
        chat_id=int(row["chat_id"]),
        tags=_filter_tags(
            _parse_tags(str(row["tags"])),
            available_tags,
        ),
        active=bool(row["active"]),
    )


async def init_storage(connection: Database) -> None:
    await connection.executescript(SCHEMA)
    await connection.commit()


async def activate_subscriber(connection: Database, chat_id: int) -> None:
    now = utc_now_iso()
    await connection.execute(
        """
        INSERT INTO subscribers (chat_id, active, created_at, updated_at)
        VALUES (?, 1, ?, ?)
        ON CONFLICT(chat_id) DO UPDATE SET
            active = 1,
            updated_at = excluded.updated_at
        """,
        (chat_id, now, now),
    )


async def deactivate_subscriber(connection: Database, chat_id: int) -> None:
    await connection.execute(
        "UPDATE subscribers SET active = 0, updated_at = ? WHERE chat_id = ?",
        (utc_now_iso(), chat_id),
    )


async def get_subscriber(
    connection: Database | Transaction,
    chat_id: int,
    *,
    available_tags: tuple[str, ...] | None = None,
) -> Subscriber | None:
    row = await connection.fetchone(
        "SELECT chat_id, tags, active FROM subscribers WHERE chat_id = ?",
        (chat_id,),
    )
    if row is None:
        return None
    return _subscriber_from_row(row, available_tags=available_tags)


async def get_subscriber_tags(
    connection: Database | Transaction,
    chat_id: int,
    *,
    available_tags: tuple[str, ...] | None = None,
) -> tuple[str, ...] | None:
    subscriber = await get_subscriber(
        connection,
        chat_id,
        available_tags=available_tags,
    )
    return subscriber.tags if subscriber is not None else None


@with_transaction
async def update_subscriber_tags(
    connection: Transaction,
    chat_id: int,
    *,
    add: str | None = None,
    remove: str | None = None,
    clear: bool = False,
    available_tags: tuple[str, ...] | None = None,
) -> tuple[str, ...]:
    allowed = set(available_tags) if available_tags is not None else None
    if add is not None and allowed is not None and add not in allowed:
        add = None

    row = await connection.fetchone(
        "SELECT tags FROM subscribers WHERE chat_id = ?",
        (chat_id,),
    )
    now = utc_now_iso()

    if row is None:
        tags = (add,) if add is not None else ()
        ordered = _filter_tags(tags, available_tags)
        await connection.execute(
            """
            INSERT INTO subscribers (
                chat_id, tags, active, created_at, updated_at
            )
            VALUES (?, ?, 1, ?, ?)
            """,
            (chat_id, _join_tags(ordered), now, now),
        )
        return ordered

    current_tags = set(
        _filter_tags(_parse_tags(str(row["tags"])), available_tags)
    )
    if clear:
        current_tags.clear()
    if add is not None:
        current_tags.add(add)
    if remove is not None:
        current_tags.discard(remove)

    ordered = _filter_tags(current_tags, available_tags)
    await connection.execute(
        "UPDATE subscribers SET tags = ?, updated_at = ? WHERE chat_id = ?",
        (_join_tags(ordered), now, chat_id),
    )
    return ordered


async def clear_subscriber_tags(
    connection: Database,
    chat_id: int,
) -> tuple[str, ...]:
    return await update_subscriber_tags(connection, chat_id, clear=True)


async def enqueue_post(
    connection: Database,
    *,
    post_key: str,
    message_text: str,
    reply_markup: ReplyMarkup | None,
    tags: tuple[str, ...],
    allowed_tags: tuple[str, ...] | None = None,
) -> int:
    if not tags:
        return 0

    async with connection.transaction() as tx:
        subscriber_rows = await tx.fetchall(
            "SELECT chat_id, tags FROM subscribers WHERE active = 1"
        )
        wanted_tags = set(
            _filter_tags(tags, allowed_tags)
        )
        if not wanted_tags:
            return 0
        matched_chat_ids = [
            int(row["chat_id"])
            for row in subscriber_rows
            if wanted_tags.intersection(
                _filter_tags(_parse_tags(str(row["tags"])), allowed_tags)
            )
        ]

        if not matched_chat_ids:
            return 0

        now = utc_now_iso()
        markup_json = (
            json.dumps(reply_markup, ensure_ascii=False)
            if reply_markup is not None
            else None
        )
        await tx.execute(
            """
            INSERT OR IGNORE INTO personal_posts (
                post_key, message_text, reply_markup, tags, created_at
            )
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                post_key,
                message_text,
                markup_json,
                _join_tags(tags),
                now,
            ),
        )

        created = 0
        for chat_id in matched_chat_ids:
            cursor = await tx.execute(
                """
                INSERT OR IGNORE INTO personal_deliveries (
                    post_key, chat_id, status, created_at
                )
                VALUES (?, ?, 'pending', ?)
                """,
                (post_key, chat_id, now),
            )
            created += max(cursor.rowcount, 0)

        return created


async def fetch_pending_deliveries(
    connection: Database,
    *,
    limit: int = 100,
) -> list[PendingDelivery]:
    rows = await connection.fetchall(
        """
        SELECT
            d.id,
            d.chat_id,
            d.post_key,
            p.message_text,
            p.reply_markup
        FROM personal_deliveries AS d
        JOIN personal_posts AS p
          ON p.post_key = d.post_key
        WHERE d.status = 'pending'
        ORDER BY d.id
        LIMIT ?
        """,
        (limit,),
    )
    return [
        PendingDelivery(
            id=int(row["id"]),
            chat_id=int(row["chat_id"]),
            post_key=str(row["post_key"]),
            message_text=str(row["message_text"]),
            reply_markup=row["reply_markup"],
        )
        for row in rows
    ]


async def mark_delivery_sent(
    connection: Database,
    delivery_id: int,
    target_message_id: int,
) -> None:
    await connection.execute(
        """
        UPDATE personal_deliveries
        SET status = 'sent',
            attempts = attempts + 1,
            target_message_id = ?,
            error = NULL,
            sent_at = ?
        WHERE id = ? AND status = 'pending'
        """,
        (target_message_id, utc_now_iso(), delivery_id),
    )


async def mark_delivery_failed(
    connection: Database,
    delivery_id: int,
    error_text: str,
) -> None:
    await connection.execute(
        """
        UPDATE personal_deliveries
        SET status = 'failed',
            attempts = attempts + 1,
            error = ?
        WHERE id = ? AND status = 'pending'
        """,
        (error_text, delivery_id),
    )


async def cleanup_outbox(
    connection: Database,
    *,
    now: datetime | None = None,
    retention_days: int = 7,
) -> int:
    current = now if now is not None else datetime.now(timezone.utc)
    cutoff = (current - timedelta(days=retention_days)).isoformat(
        timespec="seconds"
    )
    cursor = await connection.execute(
        """
        DELETE FROM personal_posts
        WHERE created_at < ?
          AND NOT EXISTS (
              SELECT 1
              FROM personal_deliveries AS d
              WHERE d.post_key = personal_posts.post_key
                AND d.status = 'pending'
          )
        """,
        (cutoff,),
    )
    return max(cursor.rowcount, 0)
