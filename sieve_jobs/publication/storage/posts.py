from __future__ import annotations

from sieve_jobs.categories import VALID_FILTER_CATEGORIES
from sieve_jobs.database import Database, Transaction, utc_now_iso

VALID_POST_STATUSES = frozenset({"sent", "skipped", "failed"})


async def get_post_status(
    connection: Database | Transaction,
    post_key: str,
) -> str | None:
    row = await connection.fetchone(
        "SELECT status FROM published_posts WHERE post_key = ?",
        (post_key,),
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
    post_key: str,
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
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(post_key) DO UPDATE SET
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
            post_key,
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
