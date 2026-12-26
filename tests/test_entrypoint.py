from __future__ import annotations

import os
from pathlib import Path

import sieve_jobs.entrypoint as entrypoint
from sieve_jobs.config import BOT_TOKEN_ENV, FILTER_API_KEY_ENV, SOURCES_ENV


def test_main_loads_dotenv_from_cwd(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    for name in (SOURCES_ENV, FILTER_API_KEY_ENV, BOT_TOKEN_ENV):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / ".env").write_text(
        f'{SOURCES_ENV}="pythonrabota,devs_it"\n'
        f'{FILTER_API_KEY_ENV}="gsk-test"\n'
        f'{BOT_TOKEN_ENV}="123456:token"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(entrypoint, "cli_main", lambda argv: 0)

    assert entrypoint.main(["once"]) == 0
    assert os.environ[SOURCES_ENV] == "pythonrabota,devs_it"
    assert os.environ[FILTER_API_KEY_ENV] == "gsk-test"
    assert os.environ[BOT_TOKEN_ENV] == "123456:token"


def test_main_keeps_existing_environment(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(SOURCES_ENV, "from-shell")
    (tmp_path / ".env").write_text(
        f'{SOURCES_ENV}="from-file"\n', encoding="utf-8"
    )
    monkeypatch.setattr(entrypoint, "cli_main", lambda argv: 0)

    assert entrypoint.main(["once"]) == 0
    assert os.environ[SOURCES_ENV] == "from-shell"
