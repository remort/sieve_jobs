from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable

from sieve_jobs.telegram import BotApiError, TelegramBotClient
from sieve_jobs.database import Database
from sieve_jobs.personal.storage import (
    cleanup_outbox,
    deactivate_subscriber,
    fetch_pending_deliveries,
    mark_delivery_failed,
    mark_delivery_sent,
)

DEFAULT_POLL_DELAY_SEC = 1.0
DEFAULT_CLEANUP_INTERVAL_SEC = 86400.0


async def deliver_pending(
    connection: Database,
    publisher: TelegramBotClient,
    *,
    limit: int = 100,
) -> int:
    deliveries = await fetch_pending_deliveries(connection, limit=limit)
    sent = 0

    for delivery in deliveries:
        reply_markup = (
            json.loads(delivery.reply_markup)
            if delivery.reply_markup is not None
            else None
        )

        try:
            target_message_id = await publisher.send_message(
                str(delivery.chat_id),
                delivery.message_text,
                reply_markup,
            )
        except BotApiError as exc:
            await mark_delivery_failed(connection, delivery.id, str(exc))
            if exc.error_code == 403:
                await deactivate_subscriber(connection, delivery.chat_id)
            continue

        await mark_delivery_sent(connection, delivery.id, target_message_id)
        sent += 1

    return sent


async def run_delivery_loop(
    connection: Database,
    publisher: TelegramBotClient,
    *,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    poll_delay: float = DEFAULT_POLL_DELAY_SEC,
    cleanup_interval_sec: float = DEFAULT_CLEANUP_INTERVAL_SEC,
    now: Callable[[], float] = time.monotonic,
) -> None:
    last_cleanup_at: float | None = None

    while True:
        await deliver_pending(connection, publisher)

        current_time = now()
        if (
            last_cleanup_at is None
            or current_time - last_cleanup_at >= cleanup_interval_sec
        ):
            await cleanup_outbox(connection)
            last_cleanup_at = current_time

        await sleep(poll_delay)
