from __future__ import annotations

from pathlib import Path
from typing import Any
import asyncio
from contextlib import asynccontextmanager

import pytest

import sieve_jobs.cli as cli_module
from sieve_jobs.cli import main
from sieve_jobs.config import BOT_TOKEN_ENV, GROQ_API_KEY_1_ENV, SOURCE_CHANNELS_ENV, load_config
from sieve_jobs.publication.fetcher import FetchError
from sieve_jobs.database import connect_db
from sieve_jobs.publication.storage import init_db, upsert_published_post
from sieve_jobs.filtering import (
    ClassificationResult,
    RouterClassifier,
    TagClassificationResult,
)
from sieve_jobs.publication.models import ChannelMessage, MessageKind


class StubReader:
    def __init__(
        self,
        channels: dict[str, list[ChannelMessage]] | None = None,
        failures: dict[str, Exception] | None = None,
    ) -> None:
        self.channels = channels or {}
        self.failures = failures or {}

    async def fetch_page(
        self,
        username: str,
        *,
        before: int | None = None,
    ) -> list[ChannelMessage]:
        if username in self.failures:
            raise self.failures[username]

        return list(self.channels.get(username, []))

    async def iter_history(
        self,
        username: str,
        *,
        before: int | None = None,
        max_pages: int | None = None,
    ):
        messages = await self.fetch_page(username, before=before)
        if messages:
            yield messages


class StubSender:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def send_message(
        self,
        chat_id: str,
        text: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> int:
        self.calls.append(
            {
                "chat_id": chat_id,
                "text": text,
                "reply_markup": reply_markup,
            }
        )
        return 1000 + len(self.calls)


class StubClassifier:
    async def classify(self, text_html: str) -> ClassificationResult:
        return ClassificationResult(
            category="vacancy",
            confidence=0.95,
            reason="вакансия",
        )

    async def classify_tags(self, text_html: str) -> TagClassificationResult:
        return TagClassificationResult(tags=(), reason="нет тегов")


@pytest.fixture(autouse=True)
def default_channels_env(monkeypatch):
    monkeypatch.setenv(SOURCE_CHANNELS_ENV, "pythonrabota,devs_it")
    monkeypatch.setenv(GROQ_API_KEY_1_ENV, "gsk-default")

    async def skip_startup_ip() -> None:
        return None

    class FakeHealthServer:
        pass

    @asynccontextmanager
    async def fake_open_health_server():
        yield FakeHealthServer()

    monkeypatch.setattr(cli_module, "report_public_ip", skip_startup_ip)
    monkeypatch.setattr(cli_module, "open_health_server", fake_open_health_server)


def write_config(tmp_path: Path) -> Path:
    path = tmp_path / "config.yaml"
    path.write_text(
        """
target_channel: "@my_aggregator"
database_path: "data/test.sqlite3"
poll_interval_sec: 60
request_delay_sec: 1.5
initial_mode: new_only
backfill_posts: 5
tags: ["python", "devops", "other"]
tag_aliases: {}
""",
        encoding="utf-8",
    )
    return path


def test_once_dry_run_prints_plan_and_creates_db(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    monkeypatch.delenv(BOT_TOKEN_ENV, raising=False)
    monkeypatch.setattr(
        cli_module,
        "build_reader",
        lambda config: StubReader(
            {
                "pythonrabota": [
                    ChannelMessage(
                        channel_id="pythonrabota",
                        channel_message_id=101,
                        kind=MessageKind.POST,
                        published_at=None,
                        text_html="<b>hello</b>",
                    )
                ],
                "devs_it": [
                    ChannelMessage(
                        channel_id="devs_it",
                        channel_message_id=201,
                        kind=MessageKind.POST,
                        published_at=None,
                        text_html="<b>world</b>",
                    )
                ],
            }
        ),
    )
    config_path = write_config(tmp_path)

    code = main(["--config", str(config_path), "--dry-run", "once"])

    assert code == 0
    output = capsys.readouterr().out
    assert "Sieve Jobs dry-run plan" in output
    assert "pythonrabota: initial new_only would set last_seen_id=101" in output
    assert "devs_it: initial new_only would set last_seen_id=201" in output
    assert "summary: planned=0 skipped=0 failed=0" in output
    assert (tmp_path / "data" / "test.sqlite3").is_file()


def test_dry_run_does_not_require_bot_token(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    monkeypatch.delenv(BOT_TOKEN_ENV, raising=False)
    monkeypatch.setattr(
        cli_module,
        "build_reader",
        lambda config: StubReader({}),
    )
    config_path = write_config(tmp_path)

    code = main(["once", "--config", str(config_path), "--dry-run"])

    assert code == 0
    assert "Sieve Jobs dry-run plan" in capsys.readouterr().out


def test_options_after_subcommand_are_accepted(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.delenv(BOT_TOKEN_ENV, raising=False)
    monkeypatch.setattr(
        cli_module,
        "build_reader",
        lambda config: StubReader({}),
    )
    captured: dict[str, Any] = {}

    async def fake_run_poll(**kwargs: Any) -> None:
        captured.update(kwargs)

    monkeypatch.setattr(cli_module, "run_poll", fake_run_poll)
    config_path = write_config(tmp_path)

    code = main(["poll", "--config", str(config_path), "--dry-run"])

    assert code == 0
    assert captured["dry_run"] is True
    assert captured["publisher"] is None
    assert captured["config"].poll_interval_sec == 60.0


def test_startup_reports_public_ip_to_stdout(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    monkeypatch.delenv(BOT_TOKEN_ENV, raising=False)
    monkeypatch.setattr(
        cli_module,
        "build_reader",
        lambda config: StubReader({}),
    )
    called: list[bool] = []

    async def fake_report_public_ip() -> None:
        called.append(True)
        print("public_ip=203.0.113.10", flush=True)

    monkeypatch.setattr(cli_module, "report_public_ip", fake_report_public_ip)
    config_path = write_config(tmp_path)

    code = main(["once", "--config", str(config_path), "--dry-run"])

    assert code == 0
    assert called == [True]
    assert "public_ip=203.0.113.10" in capsys.readouterr().out


def test_non_dry_run_requires_bot_token(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    monkeypatch.delenv(BOT_TOKEN_ENV, raising=False)
    config_path = write_config(tmp_path)

    code = main(["--config", str(config_path), "once"])

    assert code == 2
    captured = capsys.readouterr()
    assert BOT_TOKEN_ENV in captured.err


def test_bot_token_is_not_leaked_in_output(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    monkeypatch.setenv(BOT_TOKEN_ENV, "super-secret-token")
    monkeypatch.setattr(
        cli_module,
        "build_reader",
        lambda config: StubReader({}),
    )
    config_path = write_config(tmp_path)

    code = main(["--config", str(config_path), "once"])

    assert code == 0
    captured = capsys.readouterr()
    assert "super-secret-token" not in captured.out
    assert "super-secret-token" not in captured.err
    assert "Sieve Jobs pass summary" in captured.out


def test_backfill_command_requires_backfill_posts(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    monkeypatch.delenv(BOT_TOKEN_ENV, raising=False)
    config_path = write_config(tmp_path)
    config_path.write_text(
        config_path.read_text(encoding="utf-8").replace(
            "backfill_posts: 5", "backfill_posts: 0"
        ),
        encoding="utf-8",
    )

    code = main(["--config", str(config_path), "--dry-run", "backfill"])

    assert code == 2
    assert "backfill_posts" in capsys.readouterr().err


def test_dry_run_returns_error_code_when_channel_fails(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    monkeypatch.delenv(BOT_TOKEN_ENV, raising=False)
    monkeypatch.setattr(
        cli_module,
        "build_reader",
        lambda config: StubReader(
            failures={"pythonrabota": FetchError("network down")}
        ),
    )
    config_path = write_config(tmp_path)

    code = main(["--config", str(config_path), "--dry-run", "once"])

    assert code == 1
    output = capsys.readouterr().out
    assert "pythonrabota: error: network down" in output


def test_once_publishes_planned_posts_with_stub_sender(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    monkeypatch.setenv(BOT_TOKEN_ENV, "token")
    config_path = write_config(tmp_path)
    config_path.write_text(
        config_path.read_text(encoding="utf-8").replace(
            "initial_mode: new_only", "initial_mode: backfill"
        ),
        encoding="utf-8",
    )
    sender = StubSender()
    monkeypatch.setattr(
        cli_module,
        "build_reader",
        lambda config: StubReader(
            {
                "pythonrabota": [
                    ChannelMessage(
                        channel_id="pythonrabota",
                        channel_message_id=1,
                        kind=MessageKind.POST,
                        published_at=None,
                        text_html="<b>vacancy</b>",
                    )
                ],
                "devs_it": [],
            }
        ),
    )
    monkeypatch.setattr(
        cli_module,
        "build_publisher",
        lambda config: sender,
    )
    monkeypatch.setattr(
        cli_module,
        "build_classifier",
        lambda config: StubClassifier(),
    )

    code = main(["--config", str(config_path), "once"])

    assert code == 0
    assert len(sender.calls) == 1
    assert sender.calls[0]["chat_id"] == "@my_aggregator"
    assert "Оригинал" in sender.calls[0]["text"]
    output = capsys.readouterr().out
    assert "pythonrabota: published=1 skipped=0 failed=0" in output


def test_dry_run_shows_posts_that_would_be_filtered(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    monkeypatch.delenv(BOT_TOKEN_ENV, raising=False)
    monkeypatch.setenv(GROQ_API_KEY_1_ENV, "gsk-test")
    config_path = write_config(tmp_path)
    config_path.write_text(
        config_path.read_text(encoding="utf-8")
        .replace("initial_mode: new_only", "initial_mode: backfill"),
        encoding="utf-8",
    )

    class StubClassifier:
        async def classify(self, text_html: str) -> ClassificationResult:
            return ClassificationResult(
                category="resume",
                confidence=0.94,
                reason="соискатель ищет работу",
            )

    monkeypatch.setattr(
        cli_module,
        "build_reader",
        lambda config: StubReader(
            {
                "pythonrabota": [
                    ChannelMessage(
                        channel_id="pythonrabota",
                        channel_message_id=1,
                        kind=MessageKind.POST,
                        published_at=None,
                        text_html="<b>ищу работу</b>",
                    )
                ],
                "devs_it": [],
            }
        ),
    )
    monkeypatch.setattr(
        cli_module,
        "build_classifier",
        lambda config: StubClassifier(),
    )

    code = main(["--config", str(config_path), "--dry-run", "once"])

    assert code == 0
    output = capsys.readouterr().out
    assert "pythonrabota/1: would filter category=resume" in output
    assert "confidence=0.94" in output
    assert "соискатель ищет работу" in output
    assert "summary: planned=0 skipped=1 failed=0 filtered=1" in output


def test_ctrl_c_is_handled_without_traceback(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.delenv(BOT_TOKEN_ENV, raising=False)
    monkeypatch.setattr(
        cli_module,
        "build_reader",
        lambda config: StubReader({}),
    )

    async def interrupt_pass(**kwargs: Any) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli_module, "process_pass", interrupt_pass)
    config_path = write_config(tmp_path)

    code = main(["--config", str(config_path), "--dry-run", "once"])

    assert code == 0


def test_build_classifier_creates_router_from_classifier_config(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.delenv(BOT_TOKEN_ENV, raising=False)
    monkeypatch.delenv(GROQ_API_KEY_1_ENV, raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "gem-secret")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    path = tmp_path / "router.yaml"
    path.write_text(
        """
target_channel: "@my_aggregator"
database_path: "data/test.sqlite3"
tags: ["python", "devops", "other"]
classifier:
  providers:
    gemini:
      base_url: "https://generativelanguage.googleapis.com/v1beta/openai"
      api_key_env: "GEMINI_API_KEY"
    openrouter:
      base_url: "https://openrouter.ai/api/v1"
      api_key_env: "OPENROUTER_API_KEY"
  classify:
    - { provider: gemini, model: "gemini-3.5-flash-lite" }
  tags:
    - { provider: gemini, model: "gemini-2.5-flash-lite" }
""",
        encoding="utf-8",
    )
    config = load_config(path)

    classifier = cli_module.build_classifier(config)

    assert isinstance(classifier, RouterClassifier)


def test_dedup_backfill_command_updates_vacancies(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    monkeypatch.delenv(BOT_TOKEN_ENV, raising=False)
    text = (
        "<b>Python backend developer wanted for remote team. "
        "Stack: Django, PostgreSQL, Docker and Linux.</b>"
    )
    config_path = write_config(tmp_path)
    db_path = tmp_path / "data" / "test.sqlite3"

    async def seed() -> None:
        connection = await connect_db(db_path)
        try:
            await init_db(connection)
            await upsert_published_post(
                connection,
                post_key="pythonrabota/1",
                status="sent",
                filter_category="vacancy",
            )
            await upsert_published_post(
                connection,
                post_key="pythonrabota/2",
                status="sent",
                filter_category="ad",
            )
        finally:
            await connection.close()

    asyncio.run(seed())
    monkeypatch.setattr(
        cli_module,
        "build_reader",
        lambda config: StubReader(
            {
                "pythonrabota": [
                    ChannelMessage(
                        channel_id="pythonrabota",
                        channel_message_id=1,
                        kind=MessageKind.POST,
                        published_at=None,
                        text_html=text,
                    ),
                    ChannelMessage(
                        channel_id="pythonrabota",
                        channel_message_id=2,
                        kind=MessageKind.POST,
                        published_at=None,
                        text_html=text,
                    ),
                ]
            }
        ),
    )

    code = main(["--config", str(config_path), "dedup-backfill"])

    assert code == 0
    assert (
        "dedup backfill: updated=1 skipped=0 missing=0"
        in capsys.readouterr().out
    )

    async def read_rows() -> dict[int, tuple[str | None, int | None]]:
        connection = await connect_db(db_path)
        try:
            rows = await connection.fetchall(
                """
                SELECT post_key, simhash, text_length
                FROM published_posts
                ORDER BY post_key
                """
            )
            return {
                row["post_key"]: (
                    row["simhash"],
                    row["text_length"],
                )
                for row in rows
            }
        finally:
            await connection.close()

    rows = asyncio.run(read_rows())
    assert len(rows["pythonrabota/1"][0]) == 32
    assert rows["pythonrabota/1"][1] > 0
    assert rows["pythonrabota/2"] == (None, None)
