from __future__ import annotations

import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from sieve_jobs.bot_api import BotApiError
from sieve_jobs.config import Config, SourceConfig
from sieve_jobs.db import (
    connect_db,
    ensure_sources,
    get_post_status,
    get_source_states,
    init_db,
    update_source_cursor,
)
from sieve_jobs.fetcher import FetchError
from sieve_jobs.filtering import (
    ClassificationError,
    ClassificationResult,
    Tag,
    TagClassificationResult,
)
from sieve_jobs.models import ChannelMessage, MessageKind
from sieve_jobs.processor import PassResult, process_pass, run_poll


class FakeReader:
    def __init__(
        self,
        channels: dict[str, list[ChannelMessage]],
        *,
        page_size: int = 20,
        failures: dict[str, Exception] | None = None,
    ) -> None:
        self.channels = channels
        self.page_size = page_size
        self.failures = failures or {}
        self.calls: list[tuple[str, int | None]] = []

    async def fetch_page(
        self,
        username: str,
        *,
        before: int | None = None,
    ) -> list[ChannelMessage]:
        self.calls.append((username, before))
        if username in self.failures:
            raise self.failures[username]

        messages = sorted(
            self.channels.get(username, []),
            key=lambda message: message.message_id,
        )
        if before is None:
            return messages[-self.page_size :]

        older = [
            message for message in messages if message.message_id < before
        ]
        return older[-self.page_size :]

    async def iter_history(
        self,
        username: str,
        *,
        before: int | None = None,
        max_pages: int | None = None,
    ) -> AsyncIterator[list[ChannelMessage]]:
        cursor = before
        pages_read = 0

        while max_pages is None or pages_read < max_pages:
            messages = await self.fetch_page(username, before=cursor)
            if not messages:
                break

            min_id = min(message.message_id for message in messages)
            if cursor is not None and min_id >= cursor:
                break

            yield messages
            pages_read += 1
            cursor = min_id


class FakeSender:
    def __init__(self, responses: list[Any] | None = None) -> None:
        self.responses = list(responses or [])
        self.calls: list[dict[str, Any]] = []
        self._next_message_id = 1000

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
        if self.responses:
            response = self.responses.pop(0)
            if isinstance(response, Exception):
                raise response
            return int(response)

        self._next_message_id += 1
        return self._next_message_id


def make_message(
    source: str,
    message_id: int,
    *,
    text: str | None = None,
    kind: MessageKind = MessageKind.POST,
) -> ChannelMessage:
    if kind is MessageKind.POST:
        text_html = text if text is not None else f"<b>post {message_id}</b>"
    else:
        text_html = None

    return ChannelMessage(
        source=source,
        message_id=message_id,
        kind=kind,
        published_at=None,
        text_html=text_html,
    )


def make_config(
    tmp_path: Path,
    *,
    sources: tuple[str, ...] = ("pythonrabota",),
    initial_mode: str = "new_only",
    backfill_posts: int = 2,
    poll_interval_sec: float = 30.0,
    filter_mode: str = "off",
    filter_api_key: str | None = None,
    tag_mode: str = "off",
    target_tags: tuple[str, ...] = (),
    tag_threshold: float = 0.8,
) -> Config:
    return Config(
        target_channel="@target",
        sources=tuple(SourceConfig(username=source) for source in sources),
        database_path=tmp_path / "test.sqlite3",
        poll_interval_sec=poll_interval_sec,
        request_delay_sec=0.0,
        initial_mode=initial_mode,
        backfill_posts=backfill_posts,
        bot_token="secret-token",
        filter_mode=filter_mode,
        filter_api_key=filter_api_key,
        tag_mode=tag_mode,
        target_tags=target_tags,
        tag_threshold=tag_threshold,
    )


class FakeClassifier:
    def __init__(
        self,
        outcomes: list[ClassificationResult | Exception] | None = None,
        *,
        default: ClassificationResult | Exception | None = None,
        tag_outcomes: list[TagClassificationResult | Exception] | None = None,
        tag_default: TagClassificationResult | Exception | None = None,
    ) -> None:
        self.outcomes = list(outcomes or [])
        self.default = default
        self.calls: list[str] = []
        self.tag_outcomes = list(tag_outcomes or [])
        self.tag_default = tag_default
        self.tag_calls: list[str] = []

    async def classify(self, text_html: str) -> ClassificationResult:
        self.calls.append(text_html)
        outcome = self.outcomes.pop(0) if self.outcomes else self.default
        if outcome is None:
            return ClassificationResult(
                category="vacancy",
                confidence=0.95,
                reason="работодатель",
            )
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async def classify_tags(self, text_html: str) -> TagClassificationResult:
        self.tag_calls.append(text_html)
        outcome = (
            self.tag_outcomes.pop(0)
            if self.tag_outcomes
            else self.tag_default
        )
        if outcome is None:
            return TagClassificationResult(
                tags=(Tag("python", 0.95),),
                reason="вакансия Python-разработчика",
            )
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def sent_message_ids(sender: FakeSender) -> list[int]:
    message_ids: list[int] = []

    for call in sender.calls:
        text = call["text"]
        start = text.index("post ") + len("post ")
        raw_id = text[start:].split("<", 1)[0].strip()
        assert raw_id.isdigit()
        message_ids.append(int(raw_id))

    return message_ids


@pytest_asyncio.fixture
async def connection():
    db_connection = await connect_db(":memory:")
    await init_db(db_connection)
    try:
        yield db_connection
    finally:
        await db_connection.close()


async def test_new_only_initial_pass_sets_cursor_without_publishing(
    tmp_path: Path,
    connection,
) -> None:
    reader = FakeReader(
        {
            "pythonrabota": [
                make_message("pythonrabota", 10),
                make_message("pythonrabota", 12),
                make_message(
                    "pythonrabota",
                    15,
                    kind=MessageKind.SERVICE,
                ),
            ]
        }
    )
    sender = FakeSender()

    result = await process_pass(
        connection=connection,
        config=make_config(tmp_path, initial_mode="new_only"),
        reader=reader,
        publisher=sender,
    )

    assert result.ok
    assert sender.calls == []
    assert result.source_results[0].initialized_id == 15
    assert await get_source_states(connection) == {"pythonrabota": 15}
    row = await connection.fetchone(
        "SELECT COUNT(*) AS count FROM published_posts"
    )
    assert row["count"] == 0


async def test_new_only_second_pass_publishes_new_posts_and_skips_service(
    tmp_path: Path,
    connection,
) -> None:
    channel_messages = [
        make_message("pythonrabota", 10),
        make_message("pythonrabota", 12),
        make_message("pythonrabota", 15),
    ]
    reader = FakeReader({"pythonrabota": channel_messages})
    sender = FakeSender()
    config = make_config(tmp_path, initial_mode="new_only")

    first_result = await process_pass(
        connection=connection,
        config=config,
        reader=reader,
        publisher=sender,
    )
    assert first_result.ok
    assert sender.calls == []

    channel_messages.extend(
        [
            make_message("pythonrabota", 16),
            make_message("pythonrabota", 18, kind=MessageKind.EMPTY),
        ]
    )
    second_result = await process_pass(
        connection=connection,
        config=config,
        reader=reader,
        publisher=sender,
    )

    assert second_result.ok
    assert sent_message_ids(sender) == [16]
    assert second_result.published == 1
    assert await get_source_states(connection) == {"pythonrabota": 18}
    assert await get_post_status(connection, "pythonrabota", 16) == "sent"
    assert await get_post_status(connection, "pythonrabota", 18) == "skipped"


async def test_normal_poll_fetches_multiple_pages_with_gaps_and_more_than_20_posts(
    tmp_path: Path,
    connection,
) -> None:
    source = "pythonrabota"
    await ensure_sources(connection, [source])
    await update_source_cursor(connection, source, 5)

    ids = [message_id for message_id in range(1, 46) if message_id != 25]
    messages = [
        make_message(source, message_id)
        if message_id != 30
        else make_message(source, message_id, kind=MessageKind.SERVICE)
        for message_id in ids
    ]
    reader = FakeReader({source: messages}, page_size=10)
    sender = FakeSender()

    result = await process_pass(
        connection=connection,
        config=make_config(tmp_path),
        reader=reader,
        publisher=sender,
    )

    expected_ids = [
        message_id
        for message_id in ids
        if message_id > 5 and message_id != 30
    ]
    assert result.ok
    assert sent_message_ids(sender) == expected_ids
    assert len(sender.calls) == len(expected_ids)
    assert await get_source_states(connection) == {source: 45}
    assert await get_post_status(connection, source, 30) == "skipped"
    row = await connection.fetchone(
        "SELECT COUNT(*) AS count FROM published_posts WHERE status = 'sent'"
    )
    assert row["count"] == len(expected_ids)


async def test_failed_publish_keeps_cursor_and_retries_without_duplicates(
    tmp_path: Path,
    connection,
) -> None:
    source = "pythonrabota"
    await ensure_sources(connection, [source])
    await update_source_cursor(connection, source, 9)

    reader = FakeReader(
        {
            source: [
                make_message(source, 10),
                make_message(source, 11),
                make_message(source, 12),
            ]
        }
    )
    sender = FakeSender([BotApiError("boom"), 501, 502, 503])
    config = make_config(tmp_path)

    first_result = await process_pass(
        connection=connection,
        config=config,
        reader=reader,
        publisher=sender,
    )

    assert not first_result.ok
    assert first_result.failed == 1
    assert sent_message_ids(sender) == [10]
    assert await get_source_states(connection) == {source: 9}
    assert await get_post_status(connection, source, 10) == "failed"
    assert await get_post_status(connection, source, 11) is None
    row = await connection.fetchone(
        """
        SELECT error FROM published_posts
        WHERE source = ? AND source_message_id = 10
        """,
        (source,),
    )
    assert row["error"] == "boom"

    second_result = await process_pass(
        connection=connection,
        config=config,
        reader=reader,
        publisher=sender,
    )

    assert second_result.ok
    assert sent_message_ids(sender) == [10, 10, 11, 12]
    assert await get_source_states(connection) == {source: 12}
    assert await get_post_status(connection, source, 10) == "sent"
    assert await get_post_status(connection, source, 11) == "sent"
    assert await get_post_status(connection, source, 12) == "sent"
    row = await connection.fetchone(
        "SELECT COUNT(*) AS count FROM published_posts"
    )
    assert row["count"] == 3


async def test_database_failure_rolls_back_post_status_and_cursor_atomically(
    tmp_path: Path,
    connection,
    monkeypatch,
) -> None:
    source = "pythonrabota"
    await ensure_sources(connection, [source])
    await update_source_cursor(connection, source, 9)

    reader = FakeReader({source: [make_message(source, 10)]})
    sender = FakeSender()

    async def fail_cursor_update(*args: Any, **kwargs: Any) -> None:
        raise sqlite3.OperationalError("disk I/O error")

    import sieve_jobs.processor.cursor as cursor_module

    monkeypatch.setattr(
        cursor_module,
        "update_source_cursor",
        fail_cursor_update,
    )

    result = await process_pass(
        connection=connection,
        config=make_config(tmp_path),
        reader=reader,
        publisher=sender,
    )

    assert not result.ok
    assert "disk I/O error" in result.source_results[0].error
    assert sent_message_ids(sender) == [10]
    assert await get_post_status(connection, source, 10) is None
    assert await get_source_states(connection) == {source: 9}
    assert not connection.in_transaction


async def test_already_sent_post_is_not_sent_twice_and_cursor_recovers(
    tmp_path: Path,
    connection,
) -> None:
    source = "pythonrabota"
    await ensure_sources(connection, [source])
    await update_source_cursor(connection, source, 5)
    await connection.execute(
        """
        INSERT INTO published_posts (
            source,
            source_message_id,
            content_hash,
            status,
            target_message_id,
            created_at,
            published_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            source,
            6,
            "hash",
            "sent",
            900,
            "2026-12-22T00:00:00+00:00",
            "2026-12-22T00:00:00+00:00",
        ),
    )

    reader = FakeReader(
        {
            source: [
                make_message(source, 5),
                make_message(source, 6),
            ]
        }
    )
    sender = FakeSender()

    result = await process_pass(
        connection=connection,
        config=make_config(tmp_path),
        reader=reader,
        publisher=sender,
    )

    assert result.ok
    assert sender.calls == []
    assert result.skipped == 1
    assert await get_source_states(connection) == {source: 6}


async def test_source_failure_is_isolated(tmp_path: Path, connection) -> None:
    await ensure_sources(connection, ["src_a", "src_b"])
    await update_source_cursor(connection, "src_b", 1)

    reader = FakeReader(
        {
            "src_b": [
                make_message("src_b", 1),
                make_message("src_b", 2),
            ]
        },
        failures={"src_a": FetchError("network down")},
    )
    sender = FakeSender()

    result = await process_pass(
        connection=connection,
        config=make_config(tmp_path, sources=("src_a", "src_b")),
        reader=reader,
        publisher=sender,
    )

    assert not result.ok
    results_by_source = {item.source: item for item in result.source_results}
    assert results_by_source["src_a"].error == "network down"
    assert results_by_source["src_b"].published == 1
    assert sent_message_ids(sender) == [2]
    assert await get_source_states(connection) == {"src_a": 0, "src_b": 2}


async def test_backfill_initial_publishes_last_publishable_posts_and_skips_latest_service(
    tmp_path: Path,
    connection,
) -> None:
    source = "pythonrabota"
    messages = [make_message(source, message_id) for message_id in range(1, 6)]
    messages.append(make_message(source, 6, kind=MessageKind.SERVICE))
    reader = FakeReader({source: messages})
    sender = FakeSender()

    result = await process_pass(
        connection=connection,
        config=make_config(
            tmp_path,
            initial_mode="backfill",
            backfill_posts=2,
        ),
        reader=reader,
        publisher=sender,
    )

    assert result.ok
    assert sent_message_ids(sender) == [4, 5]
    assert await get_source_states(connection) == {source: 6}
    assert await get_post_status(connection, source, 3) is None
    assert await get_post_status(connection, source, 4) == "sent"
    assert await get_post_status(connection, source, 5) == "sent"
    assert await get_post_status(connection, source, 6) == "skipped"


async def test_forced_backfill_after_new_only_publishes_history_without_cursor_regression(
    tmp_path: Path,
    connection,
) -> None:
    source = "pythonrabota"
    reader = FakeReader(
        {
            source: [
                make_message(source, message_id) for message_id in range(1, 6)
            ]
        }
    )
    sender = FakeSender()
    config = make_config(
        tmp_path,
        initial_mode="new_only",
        backfill_posts=2,
    )

    first_result = await process_pass(
        connection=connection,
        config=config,
        reader=reader,
        publisher=sender,
    )
    assert first_result.ok
    assert await get_source_states(connection) == {source: 5}

    second_result = await process_pass(
        connection=connection,
        config=config,
        reader=reader,
        publisher=sender,
        force_backfill=True,
    )

    assert second_result.ok
    assert sent_message_ids(sender) == [4, 5]
    assert await get_source_states(connection) == {source: 5}
    assert await get_post_status(connection, source, 4) == "sent"
    assert await get_post_status(connection, source, 5) == "sent"


async def test_dry_run_plans_posts_without_writing_or_sending(
    tmp_path: Path,
    connection,
) -> None:
    source = "pythonrabota"
    await ensure_sources(connection, [source])
    await update_source_cursor(connection, source, 1)

    reader = FakeReader(
        {
            source: [
                make_message(source, 1),
                make_message(source, 2),
                make_message(source, 3, kind=MessageKind.EMPTY),
                make_message(source, 4),
            ]
        }
    )

    result = await process_pass(
        connection=connection,
        config=make_config(tmp_path),
        reader=reader,
        publisher=None,
        dry_run=True,
    )

    assert result.ok
    assert result.dry_run
    assert result.planned == 2
    assert result.skipped == 1
    assert [item.message_id for item in result.source_results[0].planned_posts] == [
        2,
        4,
    ]
    assert await get_source_states(connection) == {source: 1}
    row = await connection.fetchone(
        "SELECT COUNT(*) AS count FROM published_posts"
    )
    assert row["count"] == 0


async def test_dry_run_initial_new_only_shows_cursor_without_writing(
    tmp_path: Path,
    connection,
) -> None:
    source = "pythonrabota"
    reader = FakeReader(
        {
            source: [
                make_message(source, 100),
                make_message(source, 105),
            ]
        }
    )

    result = await process_pass(
        connection=connection,
        config=make_config(tmp_path, initial_mode="new_only"),
        reader=reader,
        publisher=None,
        dry_run=True,
    )

    assert result.ok
    assert result.source_results[0].initialized_id == 105
    assert await get_source_states(connection) == {source: 0}


async def test_run_poll_runs_pass_and_sleeps_for_interval(
    tmp_path: Path,
    connection,
) -> None:
    source = "pythonrabota"
    reader = FakeReader(
        {source: [make_message(source, 10), make_message(source, 11)]}
    )
    sender = FakeSender()
    passes: list[PassResult] = []
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) >= 2:
            raise KeyboardInterrupt

    async def record_pass(result: PassResult) -> None:
        passes.append(result)

    with pytest.raises(KeyboardInterrupt):
        await run_poll(
            connection=connection,
            config=make_config(tmp_path, poll_interval_sec=30.0),
            reader=reader,
            publisher=sender,
            on_pass=record_pass,
            sleep=fake_sleep,
        )

    assert len(passes) == 2
    assert all(result.ok for result in passes)
    assert passes[0].source_results[0].initialized_id == 11
    assert passes[1].source_results[0].published == 0
    assert sleeps == [30.0, 30.0]
    assert sender.calls == []


async def test_filter_mode_off_does_not_call_classifier(
    tmp_path: Path,
    connection,
) -> None:
    source = "pythonrabota"
    await ensure_sources(connection, [source])
    await update_source_cursor(connection, source, 1)
    classifier = FakeClassifier(
        [ClassificationResult("resume", 0.95, "резюме")]
    )
    reader = FakeReader({source: [make_message(source, 2)]})
    sender = FakeSender()

    result = await process_pass(
        connection=connection,
        config=make_config(tmp_path, filter_mode="off"),
        reader=reader,
        publisher=sender,
        classifier=classifier,  # type: ignore[arg-type]
    )

    assert result.ok
    assert classifier.calls == []
    assert sent_message_ids(sender) == [2]
    assert "Категория:" not in sender.calls[0]["text"]
    row = await connection.fetchone(
        """
        SELECT status, filter_category
        FROM published_posts
        WHERE source = ? AND source_message_id = 2
        """,
        (source,),
    )
    assert row["status"] == "sent"
    assert row["filter_category"] is None


async def test_filter_mode_shadow_saves_category_and_publishes_resume(
    tmp_path: Path,
    connection,
) -> None:
    source = "pythonrabota"
    await ensure_sources(connection, [source])
    await update_source_cursor(connection, source, 1)
    classifier = FakeClassifier(
        [ClassificationResult("resume", 0.93, "соискатель")]
    )
    reader = FakeReader({source: [make_message(source, 2)]})
    sender = FakeSender()

    result = await process_pass(
        connection=connection,
        config=make_config(
            tmp_path,
            filter_mode="shadow",
            filter_api_key="gsk-test",
        ),
        reader=reader,
        publisher=sender,
        classifier=classifier,  # type: ignore[arg-type]
    )

    assert result.ok
    assert len(classifier.calls) == 1
    assert sent_message_ids(sender) == [2]
    assert "Категория: resume" in sender.calls[0]["text"]
    assert result.published == 1
    assert result.filtered == 0
    row = await connection.fetchone(
        """
        SELECT status, filter_category
        FROM published_posts
        WHERE source = ? AND source_message_id = 2
        """,
        (source,),
    )
    assert row["status"] == "sent"
    assert row["filter_category"] == "resume"
    assert await get_source_states(connection) == {source: 2}


async def test_filter_mode_shadow_classifier_error_does_not_block_publish(
    tmp_path: Path,
    connection,
) -> None:
    source = "pythonrabota"
    await ensure_sources(connection, [source])
    await update_source_cursor(connection, source, 1)
    classifier = FakeClassifier([ClassificationError("groq down")])
    reader = FakeReader({source: [make_message(source, 2)]})
    sender = FakeSender()

    result = await process_pass(
        connection=connection,
        config=make_config(
            tmp_path,
            filter_mode="shadow",
            filter_api_key="gsk-test",
        ),
        reader=reader,
        publisher=sender,
        classifier=classifier,  # type: ignore[arg-type]
    )

    assert result.ok
    assert sent_message_ids(sender) == [2]
    assert await get_source_states(connection) == {source: 2}
    row = await connection.fetchone(
        """
        SELECT status, filter_category
        FROM published_posts
        WHERE source = ? AND source_message_id = 2
        """,
        (source,),
    )
    assert row["status"] == "sent"
    assert row["filter_category"] is None


async def test_filter_mode_enforce_filters_confident_non_vacancies_and_publishes_rest(
    tmp_path: Path,
    connection,
    caplog,
) -> None:
    source = "pythonrabota"
    await ensure_sources(connection, [source])
    await update_source_cursor(connection, source, 1)
    classifier = FakeClassifier(
        [
            ClassificationResult("resume", 0.92, "автор ищет работу"),
            ClassificationResult("vacancy", 0.96, "автор ищет сотрудника"),
            ClassificationResult("ad", 0.5, "неуверенная реклама"),
        ]
    )
    reader = FakeReader(
        {
            source: [
                make_message(source, 2),
                make_message(source, 3),
                make_message(source, 4),
            ]
        }
    )
    sender = FakeSender()

    with caplog.at_level("INFO", logger="sieve_jobs.processor"):
        result = await process_pass(
            connection=connection,
            config=make_config(
                tmp_path,
                filter_mode="enforce",
                filter_api_key="gsk-test",
            ),
            reader=reader,
            publisher=sender,
            classifier=classifier,  # type: ignore[arg-type]
        )

    assert result.ok
    assert sent_message_ids(sender) == [3, 4]
    assert "Категория: vacancy" in sender.calls[0]["text"]
    assert "Категория: ad" in sender.calls[1]["text"]
    assert result.published == 2
    assert result.filtered == 1
    assert result.skipped == 1
    assert await get_source_states(connection) == {source: 4}

    rows = {
        row["source_message_id"]: (row["status"], row["filter_category"], row["error"])
        for row in await connection.fetchall(
            """
            SELECT source_message_id, status, filter_category, error
            FROM published_posts
            """
        )
    }
    assert rows[2] == ("skipped", "resume", "автор ищет работу")
    assert rows[3] == ("sent", "vacancy", None)
    assert rows[4] == ("sent", "ad", None)

    assert any(
        "source=pythonrabota id=2" in record.message
        and "category=resume" in record.message
        and "confidence=0.92" in record.message
        and "result=filtered" in record.message
        and "автор ищет работу" in record.message
        for record in caplog.records
    )
    assert any(
        "source=pythonrabota id=3" in record.message
        and "category=vacancy" in record.message
        and "confidence=0.96" in record.message
        and "result=published" in record.message
        for record in caplog.records
    )


async def test_filter_mode_enforce_classifier_error_fails_without_advancing_cursor(
    tmp_path: Path,
    connection,
) -> None:
    source = "pythonrabota"
    await ensure_sources(connection, [source])
    await update_source_cursor(connection, source, 1)
    classifier = FakeClassifier(
        [
            ClassificationError("groq unavailable"),
            ClassificationResult("vacancy", 0.95, "вакансия"),
            ClassificationResult("vacancy", 0.95, "вакансия"),
        ]
    )
    reader = FakeReader(
        {
            source: [
                make_message(source, 2, text="<b>post 2</b>"),
                make_message(source, 3, text="<b>post 3</b>"),
            ]
        }
    )
    sender = FakeSender()
    config = make_config(
        tmp_path,
        filter_mode="enforce",
        filter_api_key="gsk-test",
    )

    first_result = await process_pass(
        connection=connection,
        config=config,
        reader=reader,
        publisher=sender,
        classifier=classifier,  # type: ignore[arg-type]
    )

    assert not first_result.ok
    assert first_result.failed == 1
    assert first_result.published == 0
    assert sender.calls == []
    assert await get_source_states(connection) == {source: 1}
    assert await get_post_status(connection, source, 2) == "failed"
    assert await get_post_status(connection, source, 3) is None
    row = await connection.fetchone(
        """
        SELECT status, error, filter_category
        FROM published_posts
        WHERE source = ? AND source_message_id = 2
        """,
        (source,),
    )
    assert row["status"] == "failed"
    assert row["error"] == "groq unavailable"
    assert row["filter_category"] is None

    second_result = await process_pass(
        connection=connection,
        config=config,
        reader=reader,
        publisher=sender,
        classifier=classifier,  # type: ignore[arg-type]
    )

    assert second_result.ok
    assert sent_message_ids(sender) == [2, 3]
    assert await get_source_states(connection) == {source: 3}
    assert await get_post_status(connection, source, 2) == "sent"
    assert await get_post_status(connection, source, 3) == "sent"


async def test_dry_run_enforce_shows_filtered_posts_without_writing_db(
    tmp_path: Path,
    connection,
) -> None:
    source = "pythonrabota"
    await ensure_sources(connection, [source])
    await update_source_cursor(connection, source, 1)
    classifier = FakeClassifier(
        [
            ClassificationResult("resume", 0.91, "резюме соискателя"),
            ClassificationResult("vacancy", 0.95, "вакансия"),
        ]
    )
    reader = FakeReader(
        {
            source: [
                make_message(source, 2, text="<b>резюме</b>"),
                make_message(source, 3, text="<b>вакансия</b>"),
            ]
        }
    )

    result = await process_pass(
        connection=connection,
        config=make_config(
            tmp_path,
            filter_mode="enforce",
            filter_api_key="gsk-test",
        ),
        reader=reader,
        publisher=None,
        classifier=classifier,  # type: ignore[arg-type]
        dry_run=True,
    )

    assert result.ok
    assert result.dry_run
    assert result.planned == 1
    assert result.filtered == 1
    assert result.skipped == 1
    assert [item.message_id for item in result.source_results[0].planned_posts] == [3]
    filtered_posts = result.source_results[0].filtered_posts
    assert len(filtered_posts) == 1
    assert filtered_posts[0].message_id == 2
    assert filtered_posts[0].category == "resume"
    assert filtered_posts[0].confidence == 0.91
    assert filtered_posts[0].reason == "резюме соискателя"
    assert await get_source_states(connection) == {source: 1}
    row = await connection.fetchone(
        "SELECT COUNT(*) AS count FROM published_posts"
    )
    assert row["count"] == 0


async def test_tag_mode_shadow_classifies_only_vacancies_and_stores_tags(
    tmp_path: Path,
    connection,
) -> None:
    source = "pythonrabota"
    await ensure_sources(connection, [source])
    await update_source_cursor(connection, source, 1)
    classifier = FakeClassifier(
        [
            ClassificationResult("vacancy", 0.95, "вакансия"),
            ClassificationResult("resume", 0.93, "резюме"),
        ],
        tag_outcomes=[
            TagClassificationResult(
                tags=(Tag("python", 0.96),),
                reason="нужен Python-разработчик",
            )
        ],
    )
    reader = FakeReader(
        {
            source: [
                make_message(source, 2),
                make_message(source, 3),
            ]
        }
    )
    sender = FakeSender()

    result = await process_pass(
        connection=connection,
        config=make_config(
            tmp_path,
            filter_mode="shadow",
            filter_api_key="gsk-test",
            tag_mode="shadow",
            target_tags=("python", "devops"),
        ),
        reader=reader,
        publisher=sender,
        classifier=classifier,  # type: ignore[arg-type]
    )

    assert result.ok
    assert len(classifier.calls) == 2
    assert len(classifier.tag_calls) == 1
    assert sent_message_ids(sender) == [2, 3]
    assert "Категория: vacancy\nТеги: python" in sender.calls[0]["text"]
    assert "Категория: resume" in sender.calls[1]["text"]
    assert "Теги:" not in sender.calls[1]["text"]
    assert result.published == 2
    assert result.filtered == 0

    rows = {
        row["source_message_id"]: (row["status"], row["filter_category"], row["tags"])
        for row in await connection.fetchall(
            """
            SELECT source_message_id, status, filter_category, tags
            FROM published_posts
            """
        )
    }
    assert rows[2] == ("sent", "vacancy", "python")
    assert rows[3] == ("sent", "resume", None)


async def test_tag_mode_enforce_matches_any_target_tag_and_skips_other_vacancies(
    tmp_path: Path,
    connection,
) -> None:
    source = "pythonrabota"
    await ensure_sources(connection, [source])
    await update_source_cursor(connection, source, 1)
    classifier = FakeClassifier(
        [
            ClassificationResult("vacancy", 0.95, "вакансия"),
            ClassificationResult("vacancy", 0.95, "вакансия"),
            ClassificationResult("vacancy", 0.95, "вакансия"),
        ],
        tag_outcomes=[
            TagClassificationResult(
                tags=(Tag("php", 0.94), Tag("backend", 0.9)),
                reason="PHP-разработчик",
            ),
            TagClassificationResult(
                tags=(Tag("devops", 0.92),),
                reason="DevOps-инженер",
            ),
            TagClassificationResult(
                tags=(Tag("python", 0.95), Tag("php", 0.88)),
                reason="Python и PHP",
            ),
        ],
    )
    reader = FakeReader(
        {
            source: [
                make_message(source, 2),
                make_message(source, 3),
                make_message(source, 4),
            ]
        }
    )
    sender = FakeSender()

    result = await process_pass(
        connection=connection,
        config=make_config(
            tmp_path,
            filter_mode="enforce",
            filter_api_key="gsk-test",
            tag_mode="enforce",
            target_tags=("python", "devops"),
        ),
        reader=reader,
        publisher=sender,
        classifier=classifier,  # type: ignore[arg-type]
    )

    assert result.ok
    assert sent_message_ids(sender) == [3, 4]
    assert result.published == 2
    assert result.filtered == 1
    assert result.skipped == 1
    assert await get_source_states(connection) == {source: 4}
    assert "Теги: devops" in sender.calls[0]["text"]
    assert "Теги: python,php" in sender.calls[1]["text"]

    rows = {
        row["source_message_id"]: (
            row["status"],
            row["filter_category"],
            row["tags"],
            row["error"],
        )
        for row in await connection.fetchall(
            """
            SELECT source_message_id, status, filter_category, tags, error
            FROM published_posts
            """
        )
    }
    assert rows[2] == (
        "skipped",
        "vacancy",
        "php,backend",
        "tags not in target_tags: php,backend",
    )
    assert rows[3] == ("sent", "vacancy", "devops", None)
    assert rows[4] == ("sent", "vacancy", "python,php", None)


async def test_tag_classifier_error_publishes_vacancy_with_unknown_tags(
    tmp_path: Path,
    connection,
    caplog,
) -> None:
    source = "pythonrabota"
    await ensure_sources(connection, [source])
    await update_source_cursor(connection, source, 1)
    classifier = FakeClassifier(
        [ClassificationResult("vacancy", 0.95, "вакансия")],
        tag_outcomes=[ClassificationError("tag provider down")],
    )
    reader = FakeReader({source: [make_message(source, 2)]})
    sender = FakeSender()

    with caplog.at_level("INFO", logger="sieve_jobs.processor"):
        result = await process_pass(
            connection=connection,
            config=make_config(
                tmp_path,
                filter_mode="enforce",
                filter_api_key="gsk-test",
                tag_mode="enforce",
                target_tags=("python",),
            ),
            reader=reader,
            publisher=sender,
            classifier=classifier,  # type: ignore[arg-type]
        )

    assert result.ok
    assert result.published == 1
    assert result.filtered == 0
    assert result.failed == 0
    assert sent_message_ids(sender) == [2]
    assert "Теги: unknown" in sender.calls[0]["text"]
    assert await get_source_states(connection) == {source: 2}
    row = await connection.fetchone(
        """
        SELECT status, filter_category, tags
        FROM published_posts
        WHERE source = ? AND source_message_id = 2
        """,
        (source,),
    )
    assert row["status"] == "sent"
    assert row["filter_category"] == "vacancy"
    assert row["tags"] == "unknown"
    assert any(
        "source=pythonrabota id=2" in record.message
        and "result=tag_classification_failed" in record.message
        and "tag provider down" in record.message
        for record in caplog.records
    )


async def test_low_confidence_tags_publish_vacancy_with_unclear_tags(
    tmp_path: Path,
    connection,
) -> None:
    source = "pythonrabota"
    await ensure_sources(connection, [source])
    await update_source_cursor(connection, source, 1)
    classifier = FakeClassifier(
        [ClassificationResult("vacancy", 0.95, "вакансия")],
        tag_outcomes=[
            TagClassificationResult(
                tags=(Tag("php", 0.5),),
                reason="возможно PHP",
            )
        ],
    )
    reader = FakeReader({source: [make_message(source, 2)]})
    sender = FakeSender()

    result = await process_pass(
        connection=connection,
        config=make_config(
            tmp_path,
            filter_mode="enforce",
            filter_api_key="gsk-test",
            tag_mode="enforce",
            target_tags=("python",),
            tag_threshold=0.8,
        ),
        reader=reader,
        publisher=sender,
        classifier=classifier,  # type: ignore[arg-type]
    )

    assert result.ok
    assert result.published == 1
    assert sent_message_ids(sender) == [2]
    row = await connection.fetchone(
        """
        SELECT tags
        FROM published_posts
        WHERE source = ? AND source_message_id = 2
        """,
        (source,),
    )
    assert row["tags"] == "unclear"


async def test_dry_run_enforce_tag_filter_shows_tags_without_writing_db(
    tmp_path: Path,
    connection,
) -> None:
    source = "pythonrabota"
    await ensure_sources(connection, [source])
    await update_source_cursor(connection, source, 1)
    classifier = FakeClassifier(
        [ClassificationResult("vacancy", 0.95, "вакансия")],
        tag_outcomes=[
            TagClassificationResult(
                tags=(Tag("php", 0.94),),
                reason="PHP-разработчик",
            )
        ],
    )
    reader = FakeReader({source: [make_message(source, 2)]})

    result = await process_pass(
        connection=connection,
        config=make_config(
            tmp_path,
            filter_mode="enforce",
            filter_api_key="gsk-test",
            tag_mode="enforce",
            target_tags=("python",),
        ),
        reader=reader,
        publisher=None,
        classifier=classifier,  # type: ignore[arg-type]
        dry_run=True,
    )

    assert result.ok
    assert result.dry_run
    assert result.filtered == 1
    assert result.skipped == 1
    filtered_posts = result.source_results[0].filtered_posts
    assert len(filtered_posts) == 1
    assert filtered_posts[0].message_id == 2
    assert filtered_posts[0].category == "vacancy"
    assert filtered_posts[0].reason == "tags not in target_tags: php"
    assert filtered_posts[0].tags == "php"
    assert await get_source_states(connection) == {source: 1}
    row = await connection.fetchone(
        "SELECT COUNT(*) AS count FROM published_posts"
    )
    assert row["count"] == 0
