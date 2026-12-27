from __future__ import annotations

from collections.abc import Iterable

from sieve_jobs.database import Database, Transaction, utc_now_iso, with_transaction


async def get_channel_states(
    connection: Database | Transaction,
) -> dict[str, int]:
    rows = await connection.fetchall(
        "SELECT channel_id, last_seen_id FROM channel_state ORDER BY channel_id"
    )

    return {
        str(row["channel_id"]): int(row["last_seen_id"])
        for row in rows
    }


@with_transaction
async def ensure_channels(
    connection: Transaction,
    channel_ids: Iterable[str],
) -> dict[str, int]:
    now = utc_now_iso()
    names = list(channel_ids)

    for channel_id in names:
        await connection.execute(
            """
            INSERT INTO channel_state (channel_id, last_seen_id, updated_at)
            VALUES (?, 0, ?)
            ON CONFLICT(channel_id) DO NOTHING
            """,
            (channel_id, now),
        )

    states: dict[str, int] = {}

    for channel_id in names:
        row = await connection.fetchone(
            "SELECT last_seen_id FROM channel_state WHERE channel_id = ?",
            (channel_id,),
        )
        states[channel_id] = int(row["last_seen_id"]) if row is not None else 0

    return states


async def update_channel_cursor(
    connection: Database | Transaction,
    channel_id: str,
    last_seen_id: int,
) -> None:
    await connection.execute(
        """
        UPDATE channel_state
        SET last_seen_id = ?, updated_at = ?
        WHERE channel_id = ?
        """,
        (last_seen_id, utc_now_iso(), channel_id),
    )
