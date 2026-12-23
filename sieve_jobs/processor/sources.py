from __future__ import annotations

import sqlite3

from ..bot_api import TelegramBotClient
from ..config import Config
from ..db import update_source_cursor
from ..filtering import GroqClassifier
from ..models import ChannelMessage
from ..reader import ChannelReader
from .history import fetch_backfill_messages, fetch_new_messages
from .log_fields import logger
from .models import SourceResult
from .processing import process_messages


def run_initial_new_only(
    connection: sqlite3.Connection,
    reader: ChannelReader,
    source: str,
    *,
    dry_run: bool,
    result: SourceResult,
) -> None:
    page = reader.fetch_page(source)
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

    with connection:
        update_source_cursor(connection, source, max_id)

    logger.info(
        "source=%s result=initialized_new_only last_seen_id=%s",
        source,
        max_id,
    )


def process_source(
    connection: sqlite3.Connection,
    config: Config,
    reader: ChannelReader,
    publisher: TelegramBotClient | None,
    classifier: GroqClassifier | None,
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
        _process_backfill(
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
        run_initial_new_only(
            connection,
            reader,
            source,
            dry_run=dry_run,
            result=result,
        )
        return

    _process_new_messages(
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


def _process_new_messages(
    connection: sqlite3.Connection,
    config: Config,
    reader: ChannelReader,
    publisher: TelegramBotClient | None,
    classifier: GroqClassifier | None,
    source: str,
    cursor: int,
    *,
    dry_run: bool,
    result: SourceResult,
) -> None:
    messages = fetch_new_messages(reader, source, cursor)
    if not messages:
        logger.info(
            "source=%s result=no_new_posts last_seen_id=%s",
            source,
            cursor,
        )
        return

    _process_messages_for_source(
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


def _process_backfill(
    connection: sqlite3.Connection,
    config: Config,
    reader: ChannelReader,
    publisher: TelegramBotClient | None,
    classifier: GroqClassifier | None,
    source: str,
    cursor: int,
    *,
    dry_run: bool,
    result: SourceResult,
) -> None:
    if config.backfill_posts <= 0:
        raise ValueError("backfill_posts must be greater than zero for backfill")

    messages = fetch_backfill_messages(reader, source, config.backfill_posts)
    if not messages:
        logger.info("source=%s result=no_messages", source)
        return

    _process_messages_for_source(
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


def _process_messages_for_source(
    connection: sqlite3.Connection,
    config: Config,
    publisher: TelegramBotClient | None,
    classifier: GroqClassifier | None,
    source: str,
    messages: list[ChannelMessage],
    cursor: int,
    *,
    dry_run: bool,
    result: SourceResult,
) -> None:
    process_messages(
        connection,
        source=source,
        messages=messages,
        cursor=cursor,
        dry_run=dry_run,
        publisher=publisher,
        target_channel=config.target_channel,
        filter_mode=config.filter_mode,
        classifier=classifier,
        tag_mode=config.tag_mode,
        target_tags=config.target_tags,
        tag_threshold=config.tag_threshold,
        result=result,
    )
