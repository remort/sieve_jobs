from pathlib import Path

import pytest

from sieve_jobs.config import BOT_TOKEN_ENV, ConfigError, load_config


def write_config(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "config.yaml"
    path.write_text(body, encoding="utf-8")
    return path


BASE_CONFIG = """
target_channel: "@target"
database_path: "data/test.sqlite3"
poll_interval_sec: 30
request_delay_sec: 0.5
initial_mode: new_only
backfill_posts: 10
sources:
  - username: pythonrabota
  - username: "@devs_it"
"""


def test_loads_valid_config_and_resolves_database_path(tmp_path, monkeypatch):
    monkeypatch.delenv(BOT_TOKEN_ENV, raising=False)
    config = load_config(write_config(tmp_path, BASE_CONFIG))

    assert config.target_channel == "@target"
    assert [source.username for source in config.sources] == ["pythonrabota", "devs_it"]
    assert config.database_path == (tmp_path / "data" / "test.sqlite3").resolve()
    assert config.poll_interval_sec == 30.0
    assert config.request_delay_sec == 0.5
    assert config.initial_mode == "new_only"
    assert config.backfill_posts == 10
    assert config.bot_token is None


def test_reads_bot_token_from_env_and_requires_it(tmp_path, monkeypatch):
    config_path = write_config(tmp_path, BASE_CONFIG)
    monkeypatch.delenv(BOT_TOKEN_ENV, raising=False)

    with pytest.raises(ConfigError, match=BOT_TOKEN_ENV):
        load_config(config_path, require_bot_token=True)

    monkeypatch.setenv(BOT_TOKEN_ENV, " 123:token ")
    config = load_config(config_path, require_bot_token=True)
    assert config.bot_token == "123:token"
    assert "123:token" not in repr(config)


def test_rejects_duplicate_sources_case_insensitively(tmp_path, monkeypatch):
    monkeypatch.delenv(BOT_TOKEN_ENV, raising=False)
    body = BASE_CONFIG.replace(
        "  - username: \"@devs_it\"", "  - username: \"@devs_it\"\n  - username: DEVS_IT"
    )
    with pytest.raises(ConfigError, match="duplicate source"):
        load_config(write_config(tmp_path, body))


def test_rejects_invalid_initial_mode(tmp_path, monkeypatch):
    monkeypatch.delenv(BOT_TOKEN_ENV, raising=False)
    body = BASE_CONFIG.replace("initial_mode: new_only", "initial_mode: everything")
    with pytest.raises(ConfigError, match="initial_mode"):
        load_config(write_config(tmp_path, body))


def test_rejects_missing_sources(tmp_path, monkeypatch):
    monkeypatch.delenv(BOT_TOKEN_ENV, raising=False)
    with pytest.raises(ConfigError, match="sources"):
        load_config(write_config(tmp_path, "target_channel: '@target'\nsources: []\n"))


def test_example_config_contains_all_sources(monkeypatch):
    monkeypatch.delenv(BOT_TOKEN_ENV, raising=False)
    example = Path(__file__).resolve().parent.parent / "config.example.yaml"
    config = load_config(example)
    assert len(config.sources) == 16
    assert {source.username for source in config.sources} == {
        "pythonrabota",
        "devs_it",
        "forpython",
        "pypijob",
        "opento_dev",
        "Remoteit",
        "jobs404",
        "python_vakansii_jobs",
        "pydevjob",
        "back_rabota",
        "runello_rus_python",
        "django_jobs_board",
        "python_djangojobs",
        "jobGeeks",
        "remote_python_jobs",
        "dexjobs",
    }
