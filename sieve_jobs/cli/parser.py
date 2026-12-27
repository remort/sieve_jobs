from __future__ import annotations

import argparse

from sieve_jobs import __version__

LOG_LEVELS = ["DEBUG", "INFO", "WARNING", "ERROR"]


def _add_runtime_options(
    parser: argparse.ArgumentParser,
    *,
    subcommand: bool,
) -> None:
    # SUPPRESS keeps top-level values when the same option is given before the command.
    default = argparse.SUPPRESS if subcommand else None
    parser.add_argument(
        "-c",
        "--config",
        default=default or "config.yaml",
        help="path to YAML configuration file",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=default or False,
        help="parse and show the plan without sending messages to Telegram",
    )
    parser.add_argument(
        "--log-level",
        type=str.upper,
        choices=LOG_LEVELS,
        default=default or "INFO",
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
    _add_runtime_options(parser, subcommand=False)

    subparsers = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("once", "run one processing pass"),
        ("poll", "poll channels continuously"),
        ("backfill", "publish recent channel history"),
        ("dedup-backfill", "backfill simhash fingerprints for existing vacancies"),
    ):
        subparser = subparsers.add_parser(name, help=help_text)
        _add_runtime_options(subparser, subcommand=True)

    return parser
