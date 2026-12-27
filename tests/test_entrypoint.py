from __future__ import annotations

import os
from pathlib import Path

import sieve_jobs.entrypoint as entrypoint
from sieve_jobs.config import BOT_TOKEN_ENV, GROQ_API_KEY_1_ENV, SOURCE_CHANNELS_ENV


def test_main_loads_dotenv_from_cwd(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    for name in (SOURCE_CHANNELS_ENV, GROQ_API_KEY_1_ENV, BOT_TOKEN_ENV):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / ".env").write_text(
        f'{SOURCE_CHANNELS_ENV}="pythonrabota,devs_it"\n'
        f'{GROQ_API_KEY_1_ENV}="gsk-test"\n'
        f'{BOT_TOKEN_ENV}="123456:token"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(entrypoint, "cli_main", lambda argv: 0)

    assert entrypoint.main(["once"]) == 0
    assert os.environ[SOURCE_CHANNELS_ENV] == "pythonrabota,devs_it"
    assert os.environ[GROQ_API_KEY_1_ENV] == "gsk-test"
    assert os.environ[BOT_TOKEN_ENV] == "123456:token"


def test_main_keeps_existing_environment(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(SOURCE_CHANNELS_ENV, "from-shell")
    (tmp_path / ".env").write_text(
        f'{SOURCE_CHANNELS_ENV}="from-file"\n', encoding="utf-8"
    )
    monkeypatch.setattr(entrypoint, "cli_main", lambda argv: 0)

    assert entrypoint.main(["once"]) == 0
    assert os.environ[SOURCE_CHANNELS_ENV] == "from-shell"
