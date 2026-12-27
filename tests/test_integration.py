from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sieve_jobs.telegram import TelegramBotClient
from sieve_jobs.config import ChannelConfig, Config
from sieve_jobs.database import connect_db
from sieve_jobs.publication.storage import (
    ensure_channels,
    get_post_status,
    get_channel_states,
    init_db,
    update_channel_cursor,
)
from sieve_jobs.publication.fetcher import TelegramWebFetcher
from sieve_jobs.filtering import ClassificationResult, TagClassificationResult
from sieve_jobs.processor import process_pass
from sieve_jobs.publication.reader import ChannelReader

FIXTURES = Path(__file__).resolve().parent / "fixtures"
BOT_TOKEN = "123456:integration-token"


class FakeWebResponse:
    def __init__(self, text: str, *, status_code: int = 200) -> None:
        self.content = text.encode("utf-8")
        self.status_code = status_code
        self.headers: dict[str, str] = {}


class FakeWebSession:
    def __init__(self, pages: dict[tuple[str, int | None], str]) -> None:
        self.pages = pages
        self.calls: list[dict[str, Any]] = []

    async def get(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        timeout: float,
        headers: dict[str, str],
    ) -> FakeWebResponse:
        before = int(params["before"]) if params and "before" in params else None
        self.calls.append(
            {
                "url": url,
                "before": before,
                "timeout": timeout,
                "headers": headers,
            }
        )

        return FakeWebResponse(self.pages[(url, before)])


class FakeBotResponse:
    def __init__(
        self,
        payload: dict[str, Any],
        *,
        status_code: int = 200,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.payload = payload
        self.status_code = status_code
        self.headers = headers or {}

    def json(self) -> dict[str, Any]:
        return self.payload


class FakeBotSession:
    def __init__(
        self,
        responses: list[FakeBotResponse] | None = None,
    ) -> None:
        self.responses = list(responses or [])
        self.calls: list[dict[str, Any]] = []
        self._next_message_id = 7000

    async def post(
        self,
        url: str,
        *,
        data: dict[str, str],
        timeout: float,
    ) -> FakeBotResponse:
        self.calls.append(
            {
                "url": url,
                "data": dict(data),
                "timeout": timeout,
            }
        )
        if self.responses:
            return self.responses.pop(0)

        self._next_message_id += 1
        return FakeBotResponse(
            {
                "ok": True,
                "result": {"message_id": self._next_message_id},
            }
        )


def make_config(
    tmp_path: Path,
    *,
    channel_id: str,
    initial_mode: str,
    backfill_posts: int,
    groq_api_key_1: str | None = None,
) -> Config:
    return Config(
        target_channel="@target_channel",
        channels=(ChannelConfig(username=channel_id),),
        database_path=tmp_path / "sieve_jobs.sqlite3",
        poll_interval_sec=30.0,
        request_delay_sec=0.0,
        initial_mode=initial_mode,
        backfill_posts=backfill_posts,
        tags=("python", "devops", "other"),
        bot_token=BOT_TOKEN,
        groq_api_key_1=groq_api_key_1,
    )


class FakeClassifier:
    def __init__(self, result: ClassificationResult) -> None:
        self.result = result
        self.calls: list[str] = []
        self.tag_calls: list[str] = []

    async def classify(self, text_html: str) -> ClassificationResult:
        self.calls.append(text_html)
        return self.result

    async def classify_tags(self, text_html: str) -> TagClassificationResult:
        self.tag_calls.append(text_html)
        return TagClassificationResult(tags=(), reason="нет тегов")


def load_fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def extract_original_ids(calls: list[dict[str, Any]]) -> list[int]:
    message_ids: list[int] = []
    prefix = '<a href="https://t.me/pythonrabota/'
    suffix = '">Оригинал · @pythonrabota</a>'

    for call in calls:
        text = call["data"]["text"]
        start = text.index(prefix) + len(prefix)
        end = text.index(suffix, start)
        raw_id = text[start:end]
        assert raw_id.isdigit()
        message_ids.append(int(raw_id))

    return message_ids


async def test_integration_publishes_runello_post_with_buttons_and_no_duplicate(
    tmp_path: Path,
) -> None:
    channel_id = "runello_rus_python"
    channel_url = f"https://t.me/s/{channel_id}"
    web_session = FakeWebSession(
        {(channel_url, None): load_fixture("runello_rus_python_page1.html")}
    )
    bot_session = FakeBotSession()
    reader = ChannelReader(
        TelegramWebFetcher(
            request_delay_sec=0.0,
            session=web_session,  # type: ignore[arg-type]
        )
    )
    bot_client = TelegramBotClient(
        BOT_TOKEN,
        retry_delay_sec=0.0,
        rate_limit_sec=0.0,
        session=bot_session,  # type: ignore[arg-type]
    )
    config = make_config(
        tmp_path,
        channel_id=channel_id,
        initial_mode="backfill",
        backfill_posts=1,
    )

    classifier = FakeClassifier(
        ClassificationResult("vacancy", 0.95, "вакансия")
    )

    connection = await connect_db(config.database_path)
    try:
        await init_db(connection)
        result = await process_pass(
            connection=connection,
            config=config,
            reader=reader,
            publisher=bot_client,
            classifier=classifier,  # type: ignore[arg-type]
        )
        second_result = await process_pass(
            connection=connection,
            config=config,
            reader=reader,
            publisher=bot_client,
            classifier=classifier,  # type: ignore[arg-type]
        )

        assert result.ok
        assert result.published == 1

        assert len(web_session.calls) == 2
        web_call = web_session.calls[0]
        assert web_call["url"] == channel_url
        assert web_call["before"] is None
        assert web_call["headers"]["User-Agent"].startswith("sieve-jobs/")

        assert len(bot_session.calls) == 1
        bot_call = bot_session.calls[0]
        assert bot_call["url"] == (
            f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
        )
        payload = bot_call["data"]
        assert payload["chat_id"] == "@target_channel"
        assert payload["parse_mode"] == "HTML"
        assert payload["disable_web_page_preview"] == "true"
        assert payload["text"].endswith(
            '\n\n<a href="https://t.me/runello_rus_python/1971">Оригинал · @runello_rus_python</a>'
        )
        assert "?q=" not in payload["text"]
        assert "class=" not in payload["text"]
        assert "style=" not in payload["text"]

        markup = json.loads(payload["reply_markup"])
        rows = markup["inline_keyboard"]
        assert len(rows) == 1
        assert [button["text"] for button in rows[0]] == [
            "Подробнее",
            "Откликнуться",
        ]
        assert all(
            button["url"].startswith(
                "https://t.me/RunelloBot/runello?startapp="
            )
            for button in rows[0]
        )

        assert await get_post_status(connection, f"{channel_id}/1971") == "sent"
        assert await get_channel_states(connection) == {channel_id: 1971}
        row = await connection.fetchone(
            """
            SELECT target_message_id, filter_category, simhash, text_length
            FROM published_posts
            WHERE post_key = ?
            """,
            (f"{channel_id}/1971",),
        )
        assert row["target_message_id"] == 7001
        assert row["filter_category"] == "vacancy"
        assert len(row["simhash"]) == 32
        assert row["text_length"] > 0

        assert second_result.ok
        assert second_result.published == 0
        assert len(bot_session.calls) == 1
        assert await get_channel_states(connection) == {channel_id: 1971}
    finally:
        await connection.close()


async def test_integration_paginates_posts_retries_429_and_skips_service(
    tmp_path: Path,
) -> None:
    channel_id = "pythonrabota"
    channel_url = f"https://t.me/s/{channel_id}"
    web_session = FakeWebSession(
        {
            (channel_url, None): load_fixture("pythonrabota_page1.html"),
            (channel_url, 2476): load_fixture("pythonrabota_page2.html"),
            (channel_url, 2456): "",
        }
    )
    bot_session = FakeBotSession(
        [
            FakeBotResponse(
                {
                    "ok": False,
                    "error_code": 429,
                    "description": "Too Many Requests",
                    "parameters": {"retry_after": 2},
                },
                status_code=429,
            )
        ]
    )
    sleeps: list[float] = []

    async def record_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    reader = ChannelReader(
        TelegramWebFetcher(
            request_delay_sec=0.0,
            session=web_session,  # type: ignore[arg-type]
        )
    )
    bot_client = TelegramBotClient(
        BOT_TOKEN,
        max_retries=1,
        retry_delay_sec=0.0,
        rate_limit_sec=0.0,
        session=bot_session,  # type: ignore[arg-type]
        sleep=record_sleep,
    )
    config = make_config(
        tmp_path,
        channel_id=channel_id,
        initial_mode="new_only",
        backfill_posts=5,
    )

    connection = await connect_db(config.database_path)
    try:
        await init_db(connection)
        await ensure_channels(connection, [channel_id])
        await update_channel_cursor(connection, channel_id, 2455)

        result = await process_pass(
            connection=connection,
            config=config,
            reader=reader,
            publisher=bot_client,
            classifier=FakeClassifier(  # type: ignore[arg-type]
                ClassificationResult("vacancy", 0.95, "вакансия")
            ),
        )

        assert result.ok
        assert result.published == 34
        assert result.skipped == 6
        assert result.failed == 0
        assert sleeps == [2.0]
        assert [call["before"] for call in web_session.calls] == [
            None,
            2476,
            2456,
        ]

        assert len(bot_session.calls) == 35
        assert (
            bot_session.calls[0]["data"]["text"]
            == bot_session.calls[1]["data"]["text"]
        )
        duplicate_ids = {2469, 2482, 2485, 2493, 2495}
        expected_ids = [
            message_id
            for message_id in range(2456, 2497)
            if message_id not in {2463, 2489} | duplicate_ids
        ]
        assert extract_original_ids(bot_session.calls[1:]) == expected_ids

        assert await get_channel_states(connection) == {channel_id: 2496}
        assert await get_post_status(connection, f"{channel_id}/2463") == "skipped"
        assert await get_post_status(connection, f"{channel_id}/2496") == "sent"
        for duplicate_id in duplicate_ids:
            assert (
                await get_post_status(connection, f"{channel_id}/{duplicate_id}")
                == "skipped"
            )
        counts = {
            row["status"]: row["count"]
            for row in await connection.fetchall(
                """
                SELECT status, COUNT(*) AS count
                FROM published_posts
                GROUP BY status
                """
            )
        }
        assert counts == {"sent": 34, "skipped": 6}
    finally:
        await connection.close()


async def test_integration_enforce_publishes_vacancy_with_filter_category(
    tmp_path: Path,
) -> None:
    channel_id = "runello_rus_python"
    channel_url = f"https://t.me/s/{channel_id}"
    web_session = FakeWebSession(
        {(channel_url, None): load_fixture("runello_rus_python_page1.html")}
    )
    bot_session = FakeBotSession()
    reader = ChannelReader(
        TelegramWebFetcher(
            request_delay_sec=0.0,
            session=web_session,  # type: ignore[arg-type]
        )
    )
    bot_client = TelegramBotClient(
        BOT_TOKEN,
        retry_delay_sec=0.0,
        rate_limit_sec=0.0,
        session=bot_session,  # type: ignore[arg-type]
    )
    classifier = FakeClassifier(
        ClassificationResult(
            category="vacancy",
            confidence=0.97,
            reason="работодатель ищет сотрудника",
        )
    )
    config = make_config(
        tmp_path,
        channel_id=channel_id,
        initial_mode="backfill",
        backfill_posts=1,
        groq_api_key_1="gsk-test",
    )

    connection = await connect_db(config.database_path)
    try:
        await init_db(connection)
        result = await process_pass(
            connection=connection,
            config=config,
            reader=reader,
            publisher=bot_client,
            classifier=classifier,  # type: ignore[arg-type]
        )

        assert result.ok
        assert result.published == 1
        assert result.filtered == 0
        assert len(classifier.calls) == 1
        assert len(bot_session.calls) == 1
        assert "Категория: vacancy" in bot_session.calls[0]["data"]["text"]
        row = await connection.fetchone(
            """
            SELECT status, filter_category
            FROM published_posts
            WHERE post_key = ?
            """,
            (f"{channel_id}/1971",),
        )
        assert row["status"] == "sent"
        assert row["filter_category"] == "vacancy"
        assert await get_channel_states(connection) == {channel_id: 1971}
    finally:
        await connection.close()


async def test_integration_enforce_skips_resume_without_calling_bot_api(
    tmp_path: Path,
) -> None:
    channel_id = "runello_rus_python"
    channel_url = f"https://t.me/s/{channel_id}"
    web_session = FakeWebSession(
        {(channel_url, None): load_fixture("runello_rus_python_page1.html")}
    )
    bot_session = FakeBotSession()
    reader = ChannelReader(
        TelegramWebFetcher(
            request_delay_sec=0.0,
            session=web_session,  # type: ignore[arg-type]
        )
    )
    bot_client = TelegramBotClient(
        BOT_TOKEN,
        retry_delay_sec=0.0,
        rate_limit_sec=0.0,
        session=bot_session,  # type: ignore[arg-type]
    )
    classifier = FakeClassifier(
        ClassificationResult(
            category="resume",
            confidence=0.93,
            reason="соискатель ищет работу",
        )
    )
    config = make_config(
        tmp_path,
        channel_id=channel_id,
        initial_mode="backfill",
        backfill_posts=1,
        groq_api_key_1="gsk-test",
    )

    connection = await connect_db(config.database_path)
    try:
        await init_db(connection)
        result = await process_pass(
            connection=connection,
            config=config,
            reader=reader,
            publisher=bot_client,
            classifier=classifier,  # type: ignore[arg-type]
        )

        assert result.ok
        assert result.published == 0
        assert result.filtered == 1
        assert bot_session.calls == []
        row = await connection.fetchone(
            """
            SELECT status, filter_category, error
            FROM published_posts
            WHERE post_key = ?
            """,
            (f"{channel_id}/1971",),
        )
        assert row["status"] == "skipped"
        assert row["filter_category"] == "resume"
        assert row["error"] == "соискатель ищет работу"
        assert await get_channel_states(connection) == {channel_id: 1971}
    finally:
        await connection.close()
