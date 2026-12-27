from __future__ import annotations

from sieve_jobs.telegram import TelegramBotClient
from sieve_jobs.config import Config
from sieve_jobs.database import Database
from sieve_jobs.publication.storage import update_channel_cursor
from sieve_jobs.filtering import Classifier
from sieve_jobs.publication.models import ChannelMessage
from sieve_jobs.publication.reader import ChannelReader
from sieve_jobs.tags import subscribable_tags
from sieve_jobs.processor.history import fetch_backfill_messages, fetch_new_messages
from sieve_jobs.processor.log_fields import logger
from sieve_jobs.processor.models import ChannelResult
from sieve_jobs.processor.processing import process_messages


async def run_initial_new_only(
    connection: Database,
    reader: ChannelReader,
    channel_id: str,
    *,
    dry_run: bool,
    result: ChannelResult,
) -> None:
    page = await reader.fetch_page(channel_id)
    if not page:
        logger.info("channel_id=%s result=no_messages", channel_id)
        return

    max_id = max(message.channel_message_id for message in page)
    result.initialized_id = max_id

    if dry_run:
        logger.info(
            "channel_id=%s result=dry_run_initial_new_only last_seen_id=%s",
            channel_id,
            max_id,
        )
        return

    async with connection.transaction() as tx:
        await update_channel_cursor(tx, channel_id, max_id)

    logger.info(
        "channel_id=%s result=initialized_new_only last_seen_id=%s",
        channel_id,
        max_id,
    )


async def process_channel(
    connection: Database,
    config: Config,
    reader: ChannelReader,
    publisher: TelegramBotClient | None,
    classifier: Classifier | None,
    channel_id: str,
    cursor: int,
    *,
    dry_run: bool,
    force_backfill: bool,
    result: ChannelResult,
) -> None:
    use_backfill = force_backfill or (
        cursor == 0 and config.initial_mode == "backfill"
    )

    if use_backfill:
        await _process_backfill(
            connection,
            config,
            reader,
            publisher,
            classifier,
            channel_id,
            cursor,
            dry_run=dry_run,
            result=result,
        )
        return

    if cursor == 0:
        await run_initial_new_only(
            connection,
            reader,
            channel_id,
            dry_run=dry_run,
            result=result,
        )
        return

    await _process_new_messages(
        connection,
        config,
        reader,
        publisher,
        classifier,
        channel_id,
        cursor,
        dry_run=dry_run,
        result=result,
    )


async def _process_new_messages(
    connection: Database,
    config: Config,
    reader: ChannelReader,
    publisher: TelegramBotClient | None,
    classifier: Classifier | None,
    channel_id: str,
    cursor: int,
    *,
    dry_run: bool,
    result: ChannelResult,
) -> None:
    messages = await fetch_new_messages(reader, channel_id, cursor)
    if not messages:
        logger.info(
            "channel_id=%s result=no_new_posts last_seen_id=%s",
            channel_id,
            cursor,
        )
        return

    await _process_messages_for_channel(
        connection,
        config,
        publisher,
        classifier,
        channel_id,
        messages,
        cursor,
        dry_run=dry_run,
        result=result,
    )


async def _process_backfill(
    connection: Database,
    config: Config,
    reader: ChannelReader,
    publisher: TelegramBotClient | None,
    classifier: Classifier | None,
    channel_id: str,
    cursor: int,
    *,
    dry_run: bool,
    result: ChannelResult,
) -> None:
    if config.backfill_posts <= 0:
        raise ValueError("backfill_posts must be greater than zero for backfill")

    messages = await fetch_backfill_messages(
        reader,
        channel_id,
        config.backfill_posts,
    )
    if not messages:
        logger.info("channel_id=%s result=no_messages", channel_id)
        return

    await _process_messages_for_channel(
        connection,
        config,
        publisher,
        classifier,
        channel_id,
        messages,
        cursor,
        dry_run=dry_run,
        result=result,
    )


async def _process_messages_for_channel(
    connection: Database,
    config: Config,
    publisher: TelegramBotClient | None,
    classifier: Classifier | None,
    channel_id: str,
    messages: list[ChannelMessage],
    cursor: int,
    *,
    dry_run: bool,
    result: ChannelResult,
) -> None:
    await process_messages(
        connection,
        channel_id=channel_id,
        messages=messages,
        cursor=cursor,
        dry_run=dry_run,
        publisher=publisher,
        target_channel=config.target_channel,
        classifier=classifier,
        target_channel_tags=config.target_channel_tags,
        tag_threshold=config.tag_threshold,
        dedup_max_hamming=config.dedup_max_hamming,
        dedup_threshold=config.dedup_threshold,
        result=result,
        personal_deliveries_enabled=config.personal_deliveries_enabled,
        available_tags=subscribable_tags(config.tags),
    )
