from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from ..bot_api import BotApiError, TelegramBotClient
from ..config import Config
from ..db import Database, ensure_sources
from ..fetcher import FetchError
from ..filtering import GroqClassifier
from ..reader import ChannelReader
from .log_fields import logger
from .models import PassResult, SourceResult
from .sources import process_source


async def process_pass(
    *,
    connection: Database,
    config: Config,
    reader: ChannelReader,
    publisher: TelegramBotClient | None,
    classifier: GroqClassifier | None = None,
    dry_run: bool = False,
    force_backfill: bool = False,
) -> PassResult:
    _validate_processing_config(config, classifier)

    states = await ensure_sources(
        connection,
        (source.username for source in config.sources),
    )
    results: list[SourceResult] = []

    for source_config in config.sources:
        source = source_config.username
        result = SourceResult(source=source)
        cursor = states.get(source, 0)

        await _run_source_pass(
            connection=connection,
            config=config,
            reader=reader,
            publisher=publisher,
            classifier=classifier,
            source=source,
            cursor=cursor,
            dry_run=dry_run,
            force_backfill=force_backfill,
            result=result,
        )
        results.append(result)

    return PassResult(
        source_results=tuple(results),
        dry_run=dry_run,
    )


def _validate_processing_config(
    config: Config,
    classifier: GroqClassifier | None,
) -> None:
    if config.filter_mode not in ("off", "shadow", "enforce"):
        raise ValueError(f"invalid filter_mode: {config.filter_mode!r}")

    if config.tag_mode not in ("off", "shadow", "enforce"):
        raise ValueError(f"invalid tag_mode: {config.tag_mode!r}")

    if config.filter_mode != "off" and classifier is None:
        raise ValueError("classifier is required when filter_mode is not off")

    if config.tag_mode != "off" and classifier is None:
        raise ValueError("classifier is required when tag_mode is not off")

    if config.tag_mode != "off" and config.filter_mode == "off":
        raise ValueError("tag_mode requires filter_mode shadow or enforce")

    if config.tag_mode != "off" and not config.target_tags:
        raise ValueError("target_tags must not be empty when tag_mode is not off")


async def _run_source_pass(
    *,
    connection: Database,
    config: Config,
    reader: ChannelReader,
    publisher: TelegramBotClient | None,
    classifier: GroqClassifier | None,
    source: str,
    cursor: int,
    dry_run: bool,
    force_backfill: bool,
    result: SourceResult,
) -> None:
    try:
        await process_source(
            connection,
            config,
            reader,
            publisher,
            classifier,
            source,
            cursor,
            dry_run=dry_run,
            force_backfill=force_backfill,
            result=result,
        )
    except FetchError as exc:
        _record_source_error(result, source, str(exc))
    except BotApiError as exc:
        _record_source_error(result, source, str(exc))
    except Exception as exc:
        result.error = str(exc)
        logger.exception(
            "source=%s result=failed error=%s",
            source,
            exc,
        )


def _record_source_error(
    result: SourceResult,
    source: str,
    error_text: str,
) -> None:
    result.error = error_text
    logger.error(
        "source=%s result=failed error=%s",
        source,
        error_text,
    )


async def run_poll(
    *,
    connection: Database,
    config: Config,
    reader: ChannelReader,
    publisher: TelegramBotClient | None,
    classifier: GroqClassifier | None = None,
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
