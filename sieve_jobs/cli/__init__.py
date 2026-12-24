from __future__ import annotations

import argparse
import asyncio
import logging
import sqlite3

from ..bot_api import TelegramBotClient
from ..config import (
    BOT_TOKEN_ENV,
    FILTER_API_KEY_ENV,
    Config,
    ConfigError,
    load_config,
)
from ..db import Database, connect_db, init_db
from ..fetcher import TelegramWebFetcher
from ..filtering import GroqClassifier
from ..health_server import start_health_server, stop_health_server
from ..logging_config import configure_logging
from ..processor import PassResult, process_pass, run_poll
from ..reader import ChannelReader
from ..startup_ip import report_public_ip
from .parser import build_parser
from .render import render_result

logger = logging.getLogger(__name__)


def build_reader(config: Config) -> ChannelReader:
    fetcher = TelegramWebFetcher(request_delay_sec=config.request_delay_sec)
    return ChannelReader(fetcher)


def build_publisher(config: Config) -> TelegramBotClient:
    if config.bot_token is None:
        raise ConfigError(f"environment variable {BOT_TOKEN_ENV} is not set")

    return TelegramBotClient(config.bot_token)


def build_classifier(config: Config) -> GroqClassifier | None:
    if config.filter_mode == "off":
        return None

    if config.filter_api_key is None:
        raise ConfigError(f"environment variable {FILTER_API_KEY_ENV} is not set")

    return GroqClassifier(
        config.filter_api_key,
        base_url=config.filter_base_url,
        model=config.filter_model,
        tag_model=config.filter_tag_model,
    )


async def _print_pass_result(result: PassResult) -> None:
    print(render_result(result), flush=True)


async def _run_poll(
    connection: Database,
    config: Config,
    reader: ChannelReader,
    publisher: TelegramBotClient | None,
    classifier: GroqClassifier | None,
    *,
    dry_run: bool,
) -> int:
    try:
        await run_poll(
            connection=connection,
            config=config,
            reader=reader,
            publisher=publisher,
            classifier=classifier,
            dry_run=dry_run,
            on_pass=_print_pass_result,
        )
    except KeyboardInterrupt:
        logger.info("polling stopped")

    return 0


async def _run(args: argparse.Namespace) -> int:
    config = load_config(args.config, require_bot_token=not args.dry_run)

    uses_backfill = args.command == "backfill" or config.initial_mode == "backfill"
    if uses_backfill and config.backfill_posts <= 0:
        raise ConfigError("backfill_posts must be greater than zero for backfill")

    connection = await connect_db(config.database_path)
    health_server: asyncio.Server | None = None
    try:
        await init_db(connection)
        health_server = await start_health_server()
        await report_public_ip()
        reader = build_reader(config)
        publisher = None if args.dry_run else build_publisher(config)
        classifier = build_classifier(config)

        if args.command == "poll":
            return await _run_poll(
                connection,
                config,
                reader,
                publisher,
                classifier,
                dry_run=args.dry_run,
            )

        return await _run_once(
            connection=connection,
            config=config,
            reader=reader,
            publisher=publisher,
            classifier=classifier,
            dry_run=args.dry_run,
            force_backfill=args.command == "backfill",
        )
    finally:
        if health_server is not None:
            await stop_health_server(health_server)
        await connection.close()


async def _run_once(
    *,
    connection: Database,
    config: Config,
    reader: ChannelReader,
    publisher: TelegramBotClient | None,
    classifier: GroqClassifier | None,
    dry_run: bool,
    force_backfill: bool,
) -> int:
    result = await process_pass(
        connection=connection,
        config=config,
        reader=reader,
        publisher=publisher,
        classifier=classifier,
        dry_run=dry_run,
        force_backfill=force_backfill,
    )
    print(render_result(result))

    return 0 if result.ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    configure_logging(args.log_level)

    try:
        return asyncio.run(_run(args))
    except KeyboardInterrupt:
        logger.info("interrupted")
        return 0
    except ConfigError as exc:
        logger.error("configuration error: %s", exc)
        return 2
    except (OSError, sqlite3.Error) as exc:
        logger.error("startup error: %s", exc)
        return 1
