from __future__ import annotations

import argparse
import asyncio
import logging
import sqlite3

from sieve_jobs.telegram import TelegramBotClient
from sieve_jobs.config import (
    BOT_TOKEN_ENV,
    GROQ_API_KEY_1_ENV,
    ClassifierBackendConfig,
    Config,
    ConfigError,
    load_config,
)
from sieve_jobs.database import Database, open_db
from sieve_jobs.dedup.backfill import run_dedup_backfill
from sieve_jobs.filtering import (
    Classifier,
    GroqClassifier,
    NoopRateLimiter,
    OpenAICompatibleClassifier,
    RouterClassifier,
)
from sieve_jobs.health_server import open_health_server
from sieve_jobs.logging_config import configure_logging
from sieve_jobs import personal
from sieve_jobs.processor import PassResult, process_pass, run_poll
from sieve_jobs.publication.fetcher import FetchError, TelegramWebFetcher
from sieve_jobs.publication.reader import ChannelReader
from sieve_jobs.publication.storage import init_db
from sieve_jobs.startup_ip import report_public_ip
from sieve_jobs.cli.parser import build_parser
from sieve_jobs.cli.render import render_result

logger = logging.getLogger(__name__)


def build_reader(config: Config) -> ChannelReader:
    fetcher = TelegramWebFetcher(request_delay_sec=config.request_delay_sec)
    return ChannelReader(fetcher)


def build_publisher(config: Config) -> TelegramBotClient:
    if config.bot_token is None:
        raise ConfigError(f"environment variable {BOT_TOKEN_ENV} is not set")

    return TelegramBotClient(config.bot_token)


def _build_router_classifier(config: Config) -> RouterClassifier:
    cache: dict[tuple[str, str, str], OpenAICompatibleClassifier] = {}

    def resolve(
        backends: tuple[ClassifierBackendConfig, ...],
    ) -> tuple[OpenAICompatibleClassifier, ...]:
        resolved: list[OpenAICompatibleClassifier] = []
        for backend_config in backends:
            key = (
                backend_config.provider,
                backend_config.base_url,
                backend_config.model,
            )
            backend = cache.get(key)
            if backend is None:
                backend = OpenAICompatibleClassifier(
                    backend_config.api_key,
                    tags=config.tags,
                    tag_aliases=config.tag_aliases,
                    base_url=backend_config.base_url,
                    model=backend_config.model,
                    provider=backend_config.provider,
                    timeout=30.0,
                    max_retries=1,
                    retry_delay_sec=0.5,
                    retry_on_rate_limit=False,
                    rate_limiter=NoopRateLimiter(),
                )
                cache[key] = backend
            resolved.append(backend)
        return tuple(resolved)

    return RouterClassifier(
        resolve(config.classifier_classify),
        resolve(config.classifier_tags),
    )


def build_classifier(config: Config) -> Classifier:
    if config.classifier_classify:
        return _build_router_classifier(config)

    if config.groq_api_key_1 is None:
        raise ConfigError(f"environment variable {GROQ_API_KEY_1_ENV} is not set")

    return GroqClassifier(
        config.groq_api_key_1,
        tags=config.tags,
        tag_aliases=config.tag_aliases,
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
    classifier: Classifier,
    *,
    dry_run: bool,
) -> int:
    personal_tasks: list[asyncio.Task[None]] = []
    if config.personal_deliveries_enabled and not dry_run and publisher is not None:
        personal_tasks = personal.start_personal_tasks(
            connection,
            publisher,
            tags=config.tags,
        )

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
    finally:
        await personal.stop_personal_tasks(personal_tasks)

    return 0


async def _run(args: argparse.Namespace) -> int:
    config = load_config(
        args.config,
        require_bot_token=not args.dry_run and args.command != "dedup-backfill",
    )

    uses_backfill = args.command != "dedup-backfill" and (
        args.command == "backfill" or config.initial_mode == "backfill"
    )
    if uses_backfill and config.backfill_posts <= 0:
        raise ConfigError("backfill_posts must be greater than zero for backfill")

    async with open_db(config.database_path) as connection:
        await init_db(connection)
        if config.personal_deliveries_enabled:
            await personal.init_storage(connection)
        reader = build_reader(config)
        if args.command == "dedup-backfill":
            return await _run_dedup_backfill(connection, config, reader)

        async with open_health_server():
            return await _run_command(
                args,
                connection=connection,
                config=config,
                reader=reader,
            )


async def _run_command(
    args: argparse.Namespace,
    *,
    connection: Database,
    config: Config,
    reader: ChannelReader,
) -> int:
    await report_public_ip()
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


async def _run_dedup_backfill(
    connection: Database,
    config: Config,
    reader: ChannelReader,
) -> int:
    try:
        result = await run_dedup_backfill(
            connection,
            reader,
            channels=tuple(
                channel.username for channel in config.channels
            ),
        )
    except FetchError as exc:
        logger.error("dedup backfill failed: %s", exc)
        return 1

    print(
        "dedup backfill: "
        f"updated={result.updated} skipped={result.skipped} missing={result.missing}",
        flush=True,
    )
    return 0


async def _run_once(
    *,
    connection: Database,
    config: Config,
    reader: ChannelReader,
    publisher: TelegramBotClient | None,
    classifier: Classifier,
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
