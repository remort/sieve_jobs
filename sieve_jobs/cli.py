from __future__ import annotations

import argparse
from contextlib import closing
import logging
import sqlite3
import sys

from . import __version__
from .bot_api import TelegramBotClient
from .config import (
    BOT_TOKEN_ENV,
    FILTER_API_KEY_ENV,
    Config,
    ConfigError,
    load_config,
)
from .db import connect_db, init_db
from .fetcher import TelegramWebFetcher
from .filtering import GroqClassifier
from .logging_config import configure_logging
from .processor import (
    FilteredPost,
    PassResult,
    SourceResult,
    process_pass,
    run_poll,
)
from .reader import ChannelReader

logger = logging.getLogger(__name__)


def _add_runtime_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "-c",
        "--config",
        default="config.yaml",
        help="path to YAML configuration file (default: config.yaml)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="parse and show the plan without sending messages to Telegram",
    )
    parser.add_argument(
        "--log-level",
        type=str.upper,
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        default="INFO",
        help="logging level (default: INFO)",
    )


def _add_subcommand_runtime_arguments(parser: argparse.ArgumentParser) -> None:
    # SUPPRESS keeps top-level values when the same option is given before the command.
    parser.add_argument(
        "-c",
        "--config",
        default=argparse.SUPPRESS,
        help="path to YAML configuration file",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=argparse.SUPPRESS,
        help="parse and show the plan without sending messages to Telegram",
    )
    parser.add_argument(
        "--log-level",
        type=str.upper,
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        default=argparse.SUPPRESS,
        help="logging level",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sieve-jobs",
        description="Aggregates text posts from public Telegram channels into one channel",
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    _add_runtime_arguments(parser)

    subparsers = parser.add_subparsers(dest="command", required=True)

    once = subparsers.add_parser("once", help="run one processing pass")
    _add_subcommand_runtime_arguments(once)

    poll = subparsers.add_parser("poll", help="poll sources continuously")
    _add_subcommand_runtime_arguments(poll)

    backfill = subparsers.add_parser("backfill", help="publish recent source history")
    _add_subcommand_runtime_arguments(backfill)

    return parser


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


def render_result(result: PassResult) -> str:
    if result.dry_run:
        return _render_dry_run_result(result)

    return _render_pass_result(result)


def _render_dry_run_result(result: PassResult) -> str:
    lines = ["Sieve Jobs dry-run plan"]

    for source_result in result.source_results:
        lines.extend(_render_dry_run_source(source_result))

    lines.append(
        f"summary: planned={result.planned} skipped={result.skipped} "
        f"failed={result.failed} filtered={result.filtered}"
    )

    return "\n".join(lines)


def _render_dry_run_source(source_result: SourceResult) -> list[str]:
    lines: list[str] = []

    for planned in source_result.planned_posts:
        lines.append(
            f"  {planned.source}/{planned.message_id}: {planned.preview}"
        )

    for filtered in source_result.filtered_posts:
        lines.append(_render_filtered_post(filtered))

    if source_result.initialized_id is not None:
        lines.append(
            f"  {source_result.source}: initial new_only would set "
            f"last_seen_id={source_result.initialized_id}"
        )

    if source_result.skipped:
        lines.append(
            f"  {source_result.source}: skipped={source_result.skipped}"
        )

    if source_result.error is not None:
        lines.append(f"  {source_result.source}: error: {source_result.error}")

    return lines


def _render_filtered_post(filtered: FilteredPost) -> str:
    line = (
        f"  {filtered.source}/{filtered.message_id}: would filter "
        f"category={filtered.category} "
        f"confidence={filtered.confidence:.2f} "
        f"reason={filtered.reason}"
    )
    if filtered.tags is not None:
        line += f" tags={filtered.tags}"

    return line


def _render_pass_result(result: PassResult) -> str:
    lines = ["Sieve Jobs pass summary"]

    for source_result in result.source_results:
        lines.append(_render_pass_source(source_result))

    lines.append(
        f"summary: published={result.published} skipped={result.skipped} "
        f"failed={result.failed} filtered={result.filtered}"
    )

    return "\n".join(lines)


def _render_pass_source(source_result: SourceResult) -> str:
    line = (
        f"  {source_result.source}: published={source_result.published} "
        f"skipped={source_result.skipped} failed={source_result.failed} "
        f"filtered={source_result.filtered}"
    )
    if source_result.initialized_id is not None:
        line += f" initialized={source_result.initialized_id}"

    if source_result.error is not None:
        line += f" error={source_result.error}"

    return line


def _run_poll(
    connection: sqlite3.Connection,
    config: Config,
    reader: ChannelReader,
    publisher: TelegramBotClient | None,
    classifier: GroqClassifier | None,
    *,
    dry_run: bool,
) -> int:
    try:
        run_poll(
            connection=connection,
            config=config,
            reader=reader,
            publisher=publisher,
            classifier=classifier,
            dry_run=dry_run,
            on_pass=lambda result: print(render_result(result), flush=True),
        )
    except KeyboardInterrupt:
        logger.info("polling stopped")
        return 0

    return 0


def _run(args: argparse.Namespace) -> int:
    config = load_config(args.config, require_bot_token=not args.dry_run)

    uses_backfill = args.command == "backfill" or config.initial_mode == "backfill"
    if uses_backfill and config.backfill_posts <= 0:
        raise ConfigError(
            "backfill_posts must be greater than zero for backfill"
        )

    with closing(connect_db(config.database_path)) as connection:
        init_db(connection)
        reader = build_reader(config)
        publisher = None if args.dry_run else build_publisher(config)
        classifier = build_classifier(config)

        if args.command == "poll":
            return _run_poll(
                connection,
                config,
                reader,
                publisher,
                classifier,
                dry_run=args.dry_run,
            )

        return _run_once(
            args,
            connection=connection,
            config=config,
            reader=reader,
            publisher=publisher,
            classifier=classifier,
        )


def _run_once(
    args: argparse.Namespace,
    *,
    connection: sqlite3.Connection,
    config: Config,
    reader: ChannelReader,
    publisher: TelegramBotClient | None,
    classifier: GroqClassifier | None,
) -> int:
    result = process_pass(
        connection=connection,
        config=config,
        reader=reader,
        publisher=publisher,
        classifier=classifier,
        dry_run=args.dry_run,
        force_backfill=args.command == "backfill",
    )

    print(render_result(result))

    return 0 if result.ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    configure_logging(args.log_level)

    try:
        return _run(args)
    except KeyboardInterrupt:
        logger.info("interrupted")
        return 0
    except ConfigError as exc:
        logger.error("configuration error: %s", exc)
        return 2
    except (OSError, sqlite3.Error) as exc:
        logger.error("startup error: %s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
