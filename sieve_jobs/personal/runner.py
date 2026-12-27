from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from sieve_jobs.telegram import TelegramBotClient
from sieve_jobs.database import Database
from sieve_jobs.personal.delivery import DEFAULT_POLL_DELAY_SEC, run_delivery_loop
from sieve_jobs.personal.updates import DEFAULT_LONG_POLL_TIMEOUT_SEC, run_updates_loop


def start_personal_tasks(
    connection: Database,
    publisher: TelegramBotClient,
    *,
    tags: tuple[str, ...],
    updates_timeout: int = DEFAULT_LONG_POLL_TIMEOUT_SEC,
    delivery_poll_delay: float = DEFAULT_POLL_DELAY_SEC,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> list[asyncio.Task[None]]:
    return [
        asyncio.create_task(
            run_updates_loop(
                connection,
                publisher,
                tags=tags,
                timeout=updates_timeout,
                sleep=sleep,
            ),
            name="personal-updates",
        ),
        asyncio.create_task(
            run_delivery_loop(
                connection,
                publisher,
                sleep=sleep,
                poll_delay=delivery_poll_delay,
            ),
            name="personal-delivery",
        ),
    ]


async def stop_personal_tasks(tasks: list[asyncio.Task[None]]) -> None:
    for task in tasks:
        task.cancel()

    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
