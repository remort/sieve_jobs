from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from sieve_jobs.telegram import BotApiError, TelegramBotClient
from sieve_jobs.config import Config
from sieve_jobs.database import Database
from sieve_jobs.publication.storage import ensure_channels
from sieve_jobs.publication.fetcher import FetchError
from sieve_jobs.filtering import Classifier
from sieve_jobs.publication.reader import ChannelReader
from sieve_jobs.processor.channels import process_channel
from sieve_jobs.processor.log_fields import logger
from sieve_jobs.processor.models import ChannelResult, PassResult


async def process_pass(
    *,
    connection: Database,
    config: Config,
    reader: ChannelReader,
    publisher: TelegramBotClient | None,
    classifier: Classifier | None = None,
    dry_run: bool = False,
    force_backfill: bool = False,
) -> PassResult:
    _validate_processing_config(config, classifier)

    states = await ensure_channels(
        connection,
        (channel.username for channel in config.channels),
    )
    results: list[ChannelResult] = []

    for channel_config in config.channels:
        channel_id = channel_config.username
        result = ChannelResult(channel_id=channel_id)
        cursor = states.get(channel_id, 0)

        await _run_channel_pass(
            connection=connection,
            config=config,
            reader=reader,
            publisher=publisher,
            classifier=classifier,
            channel_id=channel_id,
            cursor=cursor,
            dry_run=dry_run,
            force_backfill=force_backfill,
            result=result,
        )
        results.append(result)

    return PassResult(
        channel_results=tuple(results),
        dry_run=dry_run,
    )


def _validate_processing_config(
    config: Config,
    classifier: Classifier | None,
) -> None:
    if classifier is None:
        raise ValueError("classifier is required")

    if not 0 <= config.dedup_max_hamming <= 128:
        raise ValueError("dedup_max_hamming must be between 0 and 128")

    if not 0 <= config.dedup_threshold <= 1:
        raise ValueError("dedup_threshold must be between 0 and 1")


async def _run_channel_pass(
    *,
    connection: Database,
    config: Config,
    reader: ChannelReader,
    publisher: TelegramBotClient | None,
    classifier: Classifier | None,
    channel_id: str,
    cursor: int,
    dry_run: bool,
    force_backfill: bool,
    result: ChannelResult,
) -> None:
    try:
        await process_channel(
            connection,
            config,
            reader,
            publisher,
            classifier,
            channel_id,
            cursor,
            dry_run=dry_run,
            force_backfill=force_backfill,
            result=result,
        )
    except FetchError as exc:
        _record_channel_error(result, channel_id, str(exc))
    except BotApiError as exc:
        _record_channel_error(result, channel_id, str(exc))
    except Exception as exc:
        result.error = str(exc)
        logger.exception(
            "channel_id=%s result=failed error=%s",
            channel_id,
            exc,
        )


def _record_channel_error(
    result: ChannelResult,
    channel_id: str,
    error_text: str,
) -> None:
    result.error = error_text
    logger.error(
        "channel_id=%s result=failed error=%s",
        channel_id,
        error_text,
    )


async def run_poll(
    *,
    connection: Database,
    config: Config,
    reader: ChannelReader,
    publisher: TelegramBotClient | None,
    classifier: Classifier | None = None,
    dry_run: bool = False,
    force_backfill: bool = False,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    on_pass: Callable[[PassResult], Awaitable[None]] | None = None,
) -> None:
    while True:
        result = await process_pass(
            connection=connection,
            config=config,
            reader=reader,
            publisher=publisher,
            classifier=classifier,
            dry_run=dry_run,
            force_backfill=force_backfill,
        )
        if on_pass is not None:
            await on_pass(result)

        await sleep(config.poll_interval_sec)
