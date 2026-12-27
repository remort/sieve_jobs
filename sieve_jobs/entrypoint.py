from __future__ import annotations

from pathlib import Path

from dotenv import load_dotenv

from sieve_jobs.cli import main as cli_main


def main(argv: list[str] | None = None) -> int:
    load_dotenv(dotenv_path=Path.cwd() / ".env")
    return cli_main(argv)
