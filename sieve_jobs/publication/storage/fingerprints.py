from __future__ import annotations

from sieve_jobs.database import Database, Transaction
from sieve_jobs.dedup.models import FingerprintRecord


async def fetch_post_fingerprints(
    connection: Database | Transaction,
) -> list[FingerprintRecord]:
    rows = await connection.fetchall(
        """
        SELECT post_key, simhash, text_length
        FROM published_posts
        WHERE simhash IS NOT NULL
        """
    )
    return [
        FingerprintRecord(
            post_key=str(row["post_key"]),
            simhash=str(row["simhash"]),
            text_length=int(row["text_length"] or 0),
        )
        for row in rows
    ]


async def fetch_vacancies_missing_fingerprint(
    connection: Database | Transaction,
) -> list[str]:
    rows = await connection.fetchall(
        """
        SELECT post_key
        FROM published_posts
        WHERE filter_category = 'vacancy'
          AND status != 'failed'
          AND (simhash IS NULL OR text_length IS NULL)
        ORDER BY post_key
        """
    )
    return [str(row["post_key"]) for row in rows]


async def update_post_fingerprint(
    connection: Database | Transaction,
    *,
    post_key: str,
    simhash: str,
    text_length: int,
) -> None:
    await connection.execute(
        """
        UPDATE published_posts
        SET simhash = ?, text_length = ?
        WHERE post_key = ?
        """,
        (simhash, text_length, post_key),
    )
