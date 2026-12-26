from __future__ import annotations

from ..bot_api import TelegramBotClient
from ..config import Config
from ..db import Database, update_source_cursor
from ..filtering import Classifier
from ..models import ChannelMessage
from ..reader import ChannelReader
from .history import fetch_backfill_messages, fetch_new_messages
from .log_fields import logger
from .models import SourceResult
from .processing import process_messages


async def run_initial_new_only(
    connection: Database,
    reader: ChannelReader,
    source: str,
    *,
    dry_run: bool,
    result: SourceResult,
) -> None:
    page = await reader.fetch_page(source)
    if not page:
        logger.info("source=%s result=no_messages", source)
        return

    max_id = max(message.message_id for message in page)
    result.initialized_id = max_id

    if dry_run:
        logger.info(
            "source=%s result=dry_run_initial_new_only last_seen_id=%s",
            source,
            max_id,
        )
        return

    async with connection.transaction() as tx:
        await update_source_cursor(tx, source, max_id)

    logger.info(
        "source=%s result=initialized_new_only last_seen_id=%s",
        source,
        max_id,
    )


async def process_source(
    connection: Database,
    config: Config,
    reader: ChannelReader,
    publisher: TelegramBotClient | None,
    classifier: Classifier | None,
    source: str,
    cursor: int,
    *,
    dry_run: bool,
    force_backfill: bool,
    result: SourceResult,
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
            source,
            cursor,
            dry_run=dry_run,
            result=result,
        )
        return

    if cursor == 0:
        await run_initial_new_only(
            connection,
            reader,
            source,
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
        source,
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
    source: str,
    cursor: int,
    *,
    dry_run: bool,
    result: SourceResult,
) -> None:
    messages = await fetch_new_messages(reader, source, cursor)
    if not messages:
        logger.info(
            "source=%s result=no_new_posts last_seen_id=%s",
            source,
            cursor,
        )
        return

    await _process_messages_for_source(
        connection,
        config,
        publisher,
        classifier,
        source,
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
    source: str,
    cursor: int,
    *,
    dry_run: bool,
    result: SourceResult,
) -> None:
    if config.backfill_posts <= 0:
        raise ValueError("backfill_posts must be greater than zero for backfill")

    messages = await fetch_backfill_messages(reader, source, config.backfill_posts)
    if not messages:
        logger.info("source=%s result=no_messages", source)
        return

    await _process_messages_for_source(
        connection,
        config,
        publisher,
        classifier,
        source,
        messages,
        cursor,
        dry_run=dry_run,
        result=result,
    )


async def _process_messages_for_source(
    connection: Database,
    config: Config,
    publisher: TelegramBotClient | None,
    classifier: Classifier | None,
    source: str,
    messages: list[ChannelMessage],
    cursor: int,
    *,
    dry_run: bool,
    result: SourceResult,
) -> None:
    await process_messages(
        connection,
        source=source,
        messages=messages,
        cursor=cursor,
        dry_run=dry_run,
        publisher=publisher,
        target_channel=config.target_channel,
        classifier=classifier,
        target_tags=config.target_tags,
        tag_threshold=config.tag_threshold,
        dedup_mode=config.dedup_mode,
        dedup_max_hamming=config.dedup_max_hamming,
        dedup_threshold=config.dedup_threshold,
        result=result,
    )
