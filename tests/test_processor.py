from __future__ import annotations

import re
import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from sieve_jobs.telegram import BotApiError
from sieve_jobs.config import (
    DEFAULT_DEDUP_MAX_HAMMING,
    DEFAULT_DEDUP_THRESHOLD,
    Config,
    ChannelConfig,
)
from sieve_jobs.database import connect_db
from sieve_jobs.publication.storage import (
    ensure_channels,
    get_post_status,
    get_channel_states,
    init_db,
    update_channel_cursor,
    upsert_published_post,
)
from sieve_jobs.dedup import build_fingerprint
from sieve_jobs.publication.fetcher import FetchError
from sieve_jobs.filtering import (
    ClassificationError,
    ClassificationResult,
    Tag,
    TagClassificationResult,
)
from sieve_jobs.publication.models import ChannelMessage, MessageKind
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
            key=lambda message: message.channel_message_id,
        )
        if before is None:
            return messages[-self.page_size :]

        older = [
            message for message in messages if message.channel_message_id < before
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

            min_id = min(message.channel_message_id for message in messages)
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
    channel_id: str,
    channel_message_id: int,
    *,
    text: str | None = None,
    kind: MessageKind = MessageKind.POST,
) -> ChannelMessage:
    if kind is MessageKind.POST:
        text_html = text if text is not None else f"<b>post {channel_message_id}</b>"
    else:
        text_html = None

    return ChannelMessage(
        channel_id=channel_id,
        channel_message_id=channel_message_id,
        kind=kind,
        published_at=None,
        text_html=text_html,
    )


def make_config(
    tmp_path: Path,
    *,
    channels: tuple[str, ...] = ("pythonrabota",),
    initial_mode: str = "new_only",
    backfill_posts: int = 2,
    poll_interval_sec: float = 30.0,
    groq_api_key_1: str | None = "gsk-test",
    target_channel_tags: tuple[str, ...] = (),
    tag_threshold: float = 0.8,
    dedup_max_hamming: int = DEFAULT_DEDUP_MAX_HAMMING,
    dedup_threshold: float = DEFAULT_DEDUP_THRESHOLD,
) -> Config:
    return Config(
        target_channel="@target",
        channels=tuple(ChannelConfig(username=channel_id) for channel_id in channels),
        database_path=tmp_path / "test.sqlite3",
        poll_interval_sec=poll_interval_sec,
        request_delay_sec=0.0,
        initial_mode=initial_mode,
        backfill_posts=backfill_posts,
        tags=("python", "devops", "php", "backend", "other"),
        tag_aliases={},
        bot_token="secret-token",
        groq_api_key_1=groq_api_key_1,
        target_channel_tags=target_channel_tags,
        tag_threshold=tag_threshold,
        dedup_max_hamming=dedup_max_hamming,
        dedup_threshold=dedup_threshold,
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


_real_process_pass = process_pass


async def process_pass(**kwargs: Any):
    if kwargs.get("classifier") is None:
        kwargs["classifier"] = FakeClassifier()
    return await _real_process_pass(**kwargs)


def sent_message_ids(sender: FakeSender) -> list[int]:
    message_ids: list[int] = []

    for call in sender.calls:
        text = call["text"]
        original_match = re.search(
            r'<a href="https://t\.me/[^/]+/(\d+)">Оригинал',
            text,
        )
        if original_match is not None:
            message_ids.append(int(original_match.group(1)))
            continue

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
    assert result.channel_results[0].initialized_id == 15
    assert await get_channel_states(connection) == {"pythonrabota": 15}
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
    assert await get_channel_states(connection) == {"pythonrabota": 18}
    assert await get_post_status(connection, "pythonrabota/16") == "sent"
    assert await get_post_status(connection, "pythonrabota/18") == "skipped"


async def test_normal_poll_fetches_multiple_pages_with_gaps_and_more_than_20_posts(
    tmp_path: Path,
    connection,
) -> None:
    channel_id = "pythonrabota"
    await ensure_channels(connection, [channel_id])
    await update_channel_cursor(connection, channel_id, 5)

    ids = [message_id for message_id in range(1, 46) if message_id != 25]
    messages = [
        make_message(channel_id, message_id)
        if message_id != 30
        else make_message(channel_id, message_id, kind=MessageKind.SERVICE)
        for message_id in ids
    ]
    reader = FakeReader({channel_id: messages}, page_size=10)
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
    assert await get_channel_states(connection) == {channel_id: 45}
    assert await get_post_status(connection, f"{channel_id}/30") == "skipped"
    row = await connection.fetchone(
        "SELECT COUNT(*) AS count FROM published_posts WHERE status = 'sent'"
    )
    assert row["count"] == len(expected_ids)


async def test_failed_publish_keeps_cursor_and_retries_without_duplicates(
    tmp_path: Path,
    connection,
) -> None:
    channel_id = "pythonrabota"
    await ensure_channels(connection, [channel_id])
    await update_channel_cursor(connection, channel_id, 9)

    reader = FakeReader(
        {
            channel_id: [
                make_message(channel_id, 10),
                make_message(channel_id, 11),
                make_message(channel_id, 12),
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
    assert await get_channel_states(connection) == {channel_id: 9}
    assert await get_post_status(connection, f"{channel_id}/10") == "failed"
    assert await get_post_status(connection, f"{channel_id}/11") is None
    row = await connection.fetchone(
        """
        SELECT error FROM published_posts
        WHERE post_key = ?
        """,
        (f"{channel_id}/10",),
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
    assert await get_channel_states(connection) == {channel_id: 12}
    assert await get_post_status(connection, f"{channel_id}/10") == "sent"
    assert await get_post_status(connection, f"{channel_id}/11") == "sent"
    assert await get_post_status(connection, f"{channel_id}/12") == "sent"
    row = await connection.fetchone(
        "SELECT COUNT(*) AS count FROM published_posts"
    )
    assert row["count"] == 3


async def test_database_failure_rolls_back_post_status_and_cursor_atomically(
    tmp_path: Path,
    connection,
    monkeypatch,
) -> None:
    channel_id = "pythonrabota"
    await ensure_channels(connection, [channel_id])
    await update_channel_cursor(connection, channel_id, 9)

    reader = FakeReader({channel_id: [make_message(channel_id, 10)]})
    sender = FakeSender()

    async def fail_cursor_update(*args: Any, **kwargs: Any) -> None:
        raise sqlite3.OperationalError("disk I/O error")

    import sieve_jobs.processor.cursor as cursor_module

    monkeypatch.setattr(
        cursor_module,
        "update_channel_cursor",
        fail_cursor_update,
    )

    result = await process_pass(
        connection=connection,
        config=make_config(tmp_path),
        reader=reader,
        publisher=sender,
    )

    assert not result.ok
    assert "disk I/O error" in result.channel_results[0].error
    assert sent_message_ids(sender) == [10]
    assert await get_post_status(connection, f"{channel_id}/10") is None
    assert await get_channel_states(connection) == {channel_id: 9}
    assert not connection.in_transaction


async def test_already_sent_post_is_not_sent_twice_and_cursor_recovers(
    tmp_path: Path,
    connection,
) -> None:
    channel_id = "pythonrabota"
    await ensure_channels(connection, [channel_id])
    await update_channel_cursor(connection, channel_id, 5)
    await connection.execute(
        """
        INSERT INTO published_posts (
            post_key,
            status,
            target_message_id,
            created_at,
            published_at
        )
        VALUES (?, ?, ?, ?, ?)
        """,
        (
            f"{channel_id}/6",
            "sent",
            900,
            "2026-12-22T00:00:00+00:00",
            "2026-12-22T00:00:00+00:00",
        ),
    )

    reader = FakeReader(
        {
            channel_id: [
                make_message(channel_id, 5),
                make_message(channel_id, 6),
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
    assert await get_channel_states(connection) == {channel_id: 6}


async def test_channel_id_failure_is_isolated(tmp_path: Path, connection) -> None:
    await ensure_channels(connection, ["src_a", "src_b"])
    await update_channel_cursor(connection, "src_b", 1)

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
        config=make_config(tmp_path, channels=("src_a", "src_b")),
        reader=reader,
        publisher=sender,
    )

    assert not result.ok
    results_by_channel = {item.channel_id: item for item in result.channel_results}
    assert results_by_channel["src_a"].error == "network down"
    assert results_by_channel["src_b"].published == 1
    assert sent_message_ids(sender) == [2]
    assert await get_channel_states(connection) == {"src_a": 0, "src_b": 2}


async def test_backfill_initial_publishes_last_publishable_posts_and_skips_latest_service(
    tmp_path: Path,
    connection,
) -> None:
    channel_id = "pythonrabota"
    messages = [make_message(channel_id, message_id) for message_id in range(1, 6)]
    messages.append(make_message(channel_id, 6, kind=MessageKind.SERVICE))
    reader = FakeReader({channel_id: messages})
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
    assert await get_channel_states(connection) == {channel_id: 6}
    assert await get_post_status(connection, f"{channel_id}/3") is None
    assert await get_post_status(connection, f"{channel_id}/4") == "sent"
    assert await get_post_status(connection, f"{channel_id}/5") == "sent"
    assert await get_post_status(connection, f"{channel_id}/6") == "skipped"


async def test_forced_backfill_after_new_only_publishes_history_without_cursor_regression(
    tmp_path: Path,
    connection,
) -> None:
    channel_id = "pythonrabota"
    reader = FakeReader(
        {
            channel_id: [
                make_message(channel_id, message_id) for message_id in range(1, 6)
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
    assert await get_channel_states(connection) == {channel_id: 5}

    second_result = await process_pass(
        connection=connection,
        config=config,
        reader=reader,
        publisher=sender,
        force_backfill=True,
    )

    assert second_result.ok
    assert sent_message_ids(sender) == [4, 5]
    assert await get_channel_states(connection) == {channel_id: 5}
    assert await get_post_status(connection, f"{channel_id}/4") == "sent"
    assert await get_post_status(connection, f"{channel_id}/5") == "sent"


async def test_dry_run_plans_posts_without_writing_or_sending(
    tmp_path: Path,
    connection,
) -> None:
    channel_id = "pythonrabota"
    await ensure_channels(connection, [channel_id])
    await update_channel_cursor(connection, channel_id, 1)

    reader = FakeReader(
        {
            channel_id: [
                make_message(channel_id, 1),
                make_message(channel_id, 2),
                make_message(channel_id, 3, kind=MessageKind.EMPTY),
                make_message(channel_id, 4),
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
    assert [item.channel_message_id for item in result.channel_results[0].planned_posts] == [
        2,
        4,
    ]
    assert await get_channel_states(connection) == {channel_id: 1}
    row = await connection.fetchone(
        "SELECT COUNT(*) AS count FROM published_posts"
    )
    assert row["count"] == 0


async def test_dry_run_initial_new_only_shows_cursor_without_writing(
    tmp_path: Path,
    connection,
) -> None:
    channel_id = "pythonrabota"
    reader = FakeReader(
        {
            channel_id: [
                make_message(channel_id, 100),
                make_message(channel_id, 105),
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
    assert result.channel_results[0].initialized_id == 105
    assert await get_channel_states(connection) == {channel_id: 0}


async def test_run_poll_runs_pass_and_sleeps_for_interval(
    tmp_path: Path,
    connection,
) -> None:
    channel_id = "pythonrabota"
    reader = FakeReader(
        {channel_id: [make_message(channel_id, 10), make_message(channel_id, 11)]}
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
            classifier=FakeClassifier(),
            on_pass=record_pass,
            sleep=fake_sleep,
        )

    assert len(passes) == 2
    assert all(result.ok for result in passes)
    assert passes[0].channel_results[0].initialized_id == 11
    assert passes[1].channel_results[0].published == 0
    assert sleeps == [30.0, 30.0]
    assert sender.calls == []


VACANCY_TEXT = (
    "<b>Python backend developer wanted for remote team. "
    "Stack: Django, PostgreSQL, Docker and Linux.</b>"
)


async def test_classification_and_tags_always_run_and_publish_vacancy(
    tmp_path: Path,
    connection,
) -> None:
    channel_id = "pythonrabota"
    await ensure_channels(connection, [channel_id])
    await update_channel_cursor(connection, channel_id, 1)
    classifier = FakeClassifier(
        [ClassificationResult("vacancy", 0.95, "вакансия")],
        tag_outcomes=[
            TagClassificationResult(
                tags=(Tag("python", 0.96),),
                reason="нужен Python-разработчик",
            )
        ],
    )
    reader = FakeReader(
        {channel_id: [make_message(channel_id, 2, text=VACANCY_TEXT)]}
    )
    sender = FakeSender()

    result = await process_pass(
        connection=connection,
        config=make_config(tmp_path),
        reader=reader,
        publisher=sender,
        classifier=classifier,  # type: ignore[arg-type]
    )

    assert result.ok
    assert result.published == 1
    assert len(classifier.calls) == 1
    assert len(classifier.tag_calls) == 1
    assert sent_message_ids(sender) == [2]
    assert "Категория: vacancy" in sender.calls[0]["text"]
    assert "Теги: python" in sender.calls[0]["text"]
    row = await connection.fetchone(
        """
        SELECT status, filter_category, tags, simhash, text_length
        FROM published_posts
        WHERE post_key = ?
        """,
        (f"{channel_id}/2",),
    )
    assert row["status"] == "sent"
    assert row["filter_category"] == "vacancy"
    assert row["tags"] == "python"
    assert len(row["simhash"]) == 32
    assert row["text_length"] > 0


async def test_empty_target_channel_tags_publishes_vacancy_with_unclear_tags(
    tmp_path: Path,
    connection,
) -> None:
    channel_id = "pythonrabota"
    await ensure_channels(connection, [channel_id])
    await update_channel_cursor(connection, channel_id, 1)
    classifier = FakeClassifier(
        [ClassificationResult("vacancy", 0.95, "вакансия")],
        tag_outcomes=[
            TagClassificationResult(
                tags=(Tag("php", 0.5),),
                reason="возможно PHP",
            )
        ],
    )
    reader = FakeReader(
        {channel_id: [make_message(channel_id, 2, text=VACANCY_TEXT)]}
    )
    sender = FakeSender()

    result = await process_pass(
        connection=connection,
        config=make_config(tmp_path, tag_threshold=0.8),
        reader=reader,
        publisher=sender,
        classifier=classifier,  # type: ignore[arg-type]
    )

    assert result.ok
    assert result.published == 1
    assert sent_message_ids(sender) == [2]
    assert "Теги: unclear" in sender.calls[0]["text"]
    row = await connection.fetchone(
        """
        SELECT tags, simhash
        FROM published_posts
        WHERE post_key = ?
        """,
        (f"{channel_id}/2",),
    )
    assert row["tags"] == "unclear"
    assert len(row["simhash"]) == 32


async def test_nonempty_target_channel_tags_filters_vacancy_without_confident_tags(
    tmp_path: Path,
    connection,
) -> None:
    channel_id = "pythonrabota"
    await ensure_channels(connection, [channel_id])
    await update_channel_cursor(connection, channel_id, 1)
    classifier = FakeClassifier(
        [ClassificationResult("vacancy", 0.95, "вакансия")],
        tag_outcomes=[
            TagClassificationResult(
                tags=(Tag("php", 0.5),),
                reason="возможно PHP",
            )
        ],
    )
    reader = FakeReader(
        {channel_id: [make_message(channel_id, 2, text=VACANCY_TEXT)]}
    )
    sender = FakeSender()

    result = await process_pass(
        connection=connection,
        config=make_config(
            tmp_path,
            target_channel_tags=("python",),
            tag_threshold=0.8,
        ),
        reader=reader,
        publisher=sender,
        classifier=classifier,  # type: ignore[arg-type]
    )

    assert result.ok
    assert result.published == 0
    assert result.filtered == 1
    assert sender.calls == []
    row = await connection.fetchone(
        """
        SELECT status, filter_category, tags, error, simhash, text_length
        FROM published_posts
        WHERE post_key = ?
        """,
        (f"{channel_id}/2",),
    )
    assert row["status"] == "skipped"
    assert row["filter_category"] == "vacancy"
    assert row["tags"] == "unclear"
    assert row["error"] == "tags not in target_channel_tags: unclear"
    assert len(row["simhash"]) == 32
    assert row["text_length"] > 0


async def test_filters_confident_non_vacancies_and_publishes_rest(
    tmp_path: Path,
    connection,
    caplog,
) -> None:
    channel_id = "pythonrabota"
    await ensure_channels(connection, [channel_id])
    await update_channel_cursor(connection, channel_id, 1)
    classifier = FakeClassifier(
        [
            ClassificationResult("resume", 0.92, "автор ищет работу"),
            ClassificationResult("vacancy", 0.96, "автор ищет сотрудника"),
            ClassificationResult("ad", 0.5, "неуверенная реклама"),
        ]
    )
    reader = FakeReader(
        {
            channel_id: [
                make_message(channel_id, 2),
                make_message(channel_id, 3, text=VACANCY_TEXT),
                make_message(channel_id, 4),
            ]
        }
    )
    sender = FakeSender()

    with caplog.at_level("INFO", logger="sieve_jobs.processor"):
        result = await process_pass(
            connection=connection,
            config=make_config(tmp_path),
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
    assert await get_channel_states(connection) == {channel_id: 4}

    rows = {
        row["post_key"]: (
            row["status"],
            row["filter_category"],
            row["error"],
            row["simhash"],
        )
        for row in await connection.fetchall(
            """
            SELECT post_key, status, filter_category, error, simhash
            FROM published_posts
            """
        )
    }
    assert rows[f"{channel_id}/2"] == ("skipped", "resume", "автор ищет работу", None)
    assert rows[f"{channel_id}/3"][:3] == ("sent", "vacancy", None)
    assert len(rows[f"{channel_id}/3"][3]) == 32
    assert rows[f"{channel_id}/4"] == ("sent", "ad", None, None)

    assert any(
        "channel_id=pythonrabota channel_message_id=2" in record.message
        and "category=resume" in record.message
        and "confidence=0.92" in record.message
        and "result=filtered" in record.message
        and "автор ищет работу" in record.message
        for record in caplog.records
    )
    assert any(
        "channel_id=pythonrabota channel_message_id=3" in record.message
        and "category=vacancy" in record.message
        and "confidence=0.96" in record.message
        and "result=published" in record.message
        for record in caplog.records
    )


async def test_classifier_error_fails_without_advancing_cursor(
    tmp_path: Path,
    connection,
) -> None:
    channel_id = "pythonrabota"
    await ensure_channels(connection, [channel_id])
    await update_channel_cursor(connection, channel_id, 1)
    classifier = FakeClassifier(
        [
            ClassificationError("groq unavailable"),
            ClassificationResult("vacancy", 0.95, "вакансия"),
            ClassificationResult("vacancy", 0.95, "вакансия"),
        ]
    )
    reader = FakeReader(
        {
            channel_id: [
                make_message(channel_id, 2, text=VACANCY_TEXT),
                make_message(channel_id, 3),
            ]
        }
    )
    sender = FakeSender()
    config = make_config(tmp_path)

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
    assert await get_channel_states(connection) == {channel_id: 1}
    assert await get_post_status(connection, f"{channel_id}/2") == "failed"
    assert await get_post_status(connection, f"{channel_id}/3") is None
    row = await connection.fetchone(
        """
        SELECT status, error, filter_category, simhash, text_length
        FROM published_posts
        WHERE post_key = ?
        """,
        (f"{channel_id}/2",),
    )
    assert row["status"] == "failed"
    assert row["error"] == "groq unavailable"
    assert row["filter_category"] is None
    assert row["simhash"] is None
    assert row["text_length"] is None

    second_result = await process_pass(
        connection=connection,
        config=config,
        reader=reader,
        publisher=sender,
        classifier=classifier,  # type: ignore[arg-type]
    )

    assert second_result.ok
    assert sent_message_ids(sender) == [2, 3]
    assert await get_channel_states(connection) == {channel_id: 3}
    assert await get_post_status(connection, f"{channel_id}/2") == "sent"
    assert await get_post_status(connection, f"{channel_id}/3") == "sent"


async def test_dry_run_shows_filtered_posts_without_writing_db(
    tmp_path: Path,
    connection,
) -> None:
    channel_id = "pythonrabota"
    await ensure_channels(connection, [channel_id])
    await update_channel_cursor(connection, channel_id, 1)
    classifier = FakeClassifier(
        [
            ClassificationResult("resume", 0.91, "резюме соискателя"),
            ClassificationResult("vacancy", 0.95, "вакансия"),
        ]
    )
    reader = FakeReader(
        {
            channel_id: [
                make_message(channel_id, 2, text="<b>резюме</b>"),
                make_message(channel_id, 3, text="<b>вакансия</b>"),
            ]
        }
    )

    result = await process_pass(
        connection=connection,
        config=make_config(tmp_path),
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
    assert [item.channel_message_id for item in result.channel_results[0].planned_posts] == [3]
    filtered_posts = result.channel_results[0].filtered_posts
    assert len(filtered_posts) == 1
    assert filtered_posts[0].channel_message_id == 2
    assert filtered_posts[0].category == "resume"
    assert filtered_posts[0].confidence == 0.91
    assert filtered_posts[0].reason == "резюме соискателя"
    assert await get_channel_states(connection) == {channel_id: 1}
    row = await connection.fetchone(
        "SELECT COUNT(*) AS count FROM published_posts"
    )
    assert row["count"] == 0


async def test_tags_classify_only_vacancies_and_are_stored(
    tmp_path: Path,
    connection,
) -> None:
    channel_id = "pythonrabota"
    await ensure_channels(connection, [channel_id])
    await update_channel_cursor(connection, channel_id, 1)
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
            channel_id: [
                make_message(channel_id, 2, text=VACANCY_TEXT),
                make_message(channel_id, 3),
            ]
        }
    )
    sender = FakeSender()

    result = await process_pass(
        connection=connection,
        config=make_config(
            tmp_path,
            target_channel_tags=("python", "devops"),
        ),
        reader=reader,
        publisher=sender,
        classifier=classifier,  # type: ignore[arg-type]
    )

    assert result.ok
    assert len(classifier.calls) == 2
    assert len(classifier.tag_calls) == 1
    assert sent_message_ids(sender) == [2]
    assert "Категория: vacancy\nТеги: python" in sender.calls[0]["text"]
    assert result.published == 1
    assert result.filtered == 1

    rows = {
        row["post_key"]: (row["status"], row["filter_category"], row["tags"])
        for row in await connection.fetchall(
            """
            SELECT post_key, status, filter_category, tags
            FROM published_posts
            """
        )
    }
    assert rows[f"{channel_id}/2"] == ("sent", "vacancy", "python")
    assert rows[f"{channel_id}/3"] == ("skipped", "resume", None)


async def test_target_channel_tags_match_any_and_skip_other_vacancies(
    tmp_path: Path,
    connection,
) -> None:
    channel_id = "pythonrabota"
    await ensure_channels(connection, [channel_id])
    await update_channel_cursor(connection, channel_id, 1)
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
            channel_id: [
                make_message(
                    channel_id,
                    2,
                    text=(
                        "<b>PHP backend developer wanted for remote team. "
                        "Stack: Laravel, MySQL, Docker and Linux.</b>"
                    ),
                ),
                make_message(
                    channel_id,
                    3,
                    text=(
                        "<b>DevOps engineer wanted for remote team. "
                        "Stack: Kubernetes, Terraform, AWS and CI/CD.</b>"
                    ),
                ),
                make_message(
                    channel_id,
                    4,
                    text=(
                        "<b>Python developer wanted for remote team. "
                        "Stack: FastAPI, PostgreSQL, Docker and Linux.</b>"
                    ),
                ),
            ]
        }
    )
    sender = FakeSender()

    result = await process_pass(
        connection=connection,
        config=make_config(
            tmp_path,
            target_channel_tags=("python", "devops"),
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
    assert await get_channel_states(connection) == {channel_id: 4}
    assert "Теги: devops" in sender.calls[0]["text"]
    assert "Теги: python,php" in sender.calls[1]["text"]

    rows = {
        row["post_key"]: (
            row["status"],
            row["filter_category"],
            row["tags"],
            row["error"],
            row["simhash"],
        )
        for row in await connection.fetchall(
            """
            SELECT post_key, status, filter_category, tags, error, simhash
            FROM published_posts
            """
        )
    }
    assert rows[f"{channel_id}/2"][:4] == (
        "skipped",
        "vacancy",
        "php,backend",
        "tags not in target_channel_tags: php,backend",
    )
    assert all(len(row[4]) == 32 for row in rows.values())
    assert rows[f"{channel_id}/3"][:4] == ("sent", "vacancy", "devops", None)
    assert rows[f"{channel_id}/4"][:4] == ("sent", "vacancy", "python,php", None)


async def test_tag_classifier_error_publishes_vacancy_with_unknown_tags(
    tmp_path: Path,
    connection,
    caplog,
) -> None:
    channel_id = "pythonrabota"
    await ensure_channels(connection, [channel_id])
    await update_channel_cursor(connection, channel_id, 1)
    classifier = FakeClassifier(
        [ClassificationResult("vacancy", 0.95, "вакансия")],
        tag_outcomes=[ClassificationError("tag provider down")],
    )
    reader = FakeReader(
        {channel_id: [make_message(channel_id, 2, text=VACANCY_TEXT)]}
    )
    sender = FakeSender()

    with caplog.at_level("INFO", logger="sieve_jobs.processor"):
        result = await process_pass(
            connection=connection,
            config=make_config(tmp_path, target_channel_tags=("python",)),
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
    assert await get_channel_states(connection) == {channel_id: 2}
    row = await connection.fetchone(
        """
        SELECT status, filter_category, tags, simhash
        FROM published_posts
        WHERE post_key = ?
        """,
        (f"{channel_id}/2",),
    )
    assert row["status"] == "sent"
    assert row["filter_category"] == "vacancy"
    assert row["tags"] == "unknown"
    assert len(row["simhash"]) == 32
    assert any(
        "channel_id=pythonrabota channel_message_id=2" in record.message
        and "result=tag_classification_failed" in record.message
        and "tag provider down" in record.message
        for record in caplog.records
    )


async def test_dry_run_tag_filter_shows_tags_without_writing_db(
    tmp_path: Path,
    connection,
) -> None:
    channel_id = "pythonrabota"
    await ensure_channels(connection, [channel_id])
    await update_channel_cursor(connection, channel_id, 1)
    classifier = FakeClassifier(
        [ClassificationResult("vacancy", 0.95, "вакансия")],
        tag_outcomes=[
            TagClassificationResult(
                tags=(Tag("php", 0.94),),
                reason="PHP-разработчик",
            )
        ],
    )
    reader = FakeReader({channel_id: [make_message(channel_id, 2)]})

    result = await process_pass(
        connection=connection,
        config=make_config(tmp_path, target_channel_tags=("python",)),
        reader=reader,
        publisher=None,
        classifier=classifier,  # type: ignore[arg-type]
        dry_run=True,
    )

    assert result.ok
    assert result.dry_run
    assert result.filtered == 1
    assert result.skipped == 1
    filtered_posts = result.channel_results[0].filtered_posts
    assert len(filtered_posts) == 1
    assert filtered_posts[0].channel_message_id == 2
    assert filtered_posts[0].category == "vacancy"
    assert filtered_posts[0].reason == "tags not in target_channel_tags: php"
    assert filtered_posts[0].tags == "php"
    assert await get_channel_states(connection) == {channel_id: 1}
    row = await connection.fetchone(
        "SELECT COUNT(*) AS count FROM published_posts"
    )
    assert row["count"] == 0


async def _seed_vacancy_fingerprint(
    connection,
    *,
    channel_id: str,
    message_id: int,
    text: str,
    status: str = "sent",
) -> None:
    fingerprint = build_fingerprint(text)
    assert fingerprint is not None
    await upsert_published_post(
        connection,
        post_key=f"{channel_id}/{message_id}",
        status=status,
        filter_category="vacancy",
        simhash=fingerprint.simhash,
        text_length=fingerprint.text_length,
    )


async def test_dedup_enforce_skips_duplicate_before_classifier(
    tmp_path: Path,
    connection,
) -> None:
    channel_id = "pythonrabota"
    await ensure_channels(connection, [channel_id])
    await update_channel_cursor(connection, channel_id, 1)
    await _seed_vacancy_fingerprint(
        connection,
        channel_id="old_channel_id",
        message_id=1,
        text=VACANCY_TEXT,
    )
    classifier = FakeClassifier()
    reader = FakeReader(
        {channel_id: [make_message(channel_id, 2, text=VACANCY_TEXT)]}
    )
    sender = FakeSender()

    result = await process_pass(
        connection=connection,
        config=make_config(tmp_path),
        reader=reader,
        publisher=sender,
        classifier=classifier,  # type: ignore[arg-type]
    )

    assert result.ok
    assert classifier.calls == []
    assert classifier.tag_calls == []
    assert sender.calls == []
    assert result.published == 0
    assert result.skipped == 1
    assert await get_channel_states(connection) == {channel_id: 2}
    row = await connection.fetchone(
        """
        SELECT status, filter_category, error, simhash, text_length
        FROM published_posts
        WHERE post_key = ?
        """,
        (f"{channel_id}/2",),
    )
    fingerprint = build_fingerprint(VACANCY_TEXT)
    assert fingerprint is not None
    assert row["status"] == "skipped"
    assert row["filter_category"] == "vacancy"
    assert row["error"] == "duplicate of old_channel_id/1"
    assert row["simhash"] == fingerprint.simhash
    assert row["text_length"] == fingerprint.text_length


async def test_dedup_skips_duplicate_within_same_batch(
    tmp_path: Path,
    connection,
) -> None:
    channel_id = "pythonrabota"
    await ensure_channels(connection, [channel_id])
    await update_channel_cursor(connection, channel_id, 1)
    classifier = FakeClassifier()
    reader = FakeReader(
        {
            channel_id: [
                make_message(channel_id, 2, text=VACANCY_TEXT),
                make_message(channel_id, 3, text=VACANCY_TEXT),
            ]
        }
    )
    sender = FakeSender()

    result = await process_pass(
        connection=connection,
        config=make_config(tmp_path),
        reader=reader,
        publisher=sender,
        classifier=classifier,  # type: ignore[arg-type]
    )

    assert result.ok
    assert result.published == 1
    assert result.skipped == 1
    assert len(classifier.calls) == 1
    assert len(classifier.tag_calls) == 1
    assert sent_message_ids(sender) == [2]
    assert await get_post_status(connection, f"{channel_id}/2") == "sent"
    assert await get_post_status(connection, f"{channel_id}/3") == "skipped"
    row = await connection.fetchone(
        """
        SELECT error FROM published_posts
        WHERE post_key = ?
        """,
        (f"{channel_id}/3",),
    )
    assert row["error"] == f"duplicate of {channel_id}/2"


async def test_longer_duplicate_becomes_representative(
    tmp_path: Path,
    connection,
) -> None:
    channel_id = "pythonrabota"
    await ensure_channels(connection, [channel_id])
    await update_channel_cursor(connection, channel_id, 1)
    fingerprint = build_fingerprint(VACANCY_TEXT)
    assert fingerprint is not None
    await upsert_published_post(
        connection,
        post_key="old_channel_id/1",
        status="sent",
        filter_category="vacancy",
        simhash=fingerprint.simhash,
        text_length=fingerprint.text_length - 10,
    )
    classifier = FakeClassifier()
    reader = FakeReader(
        {
            channel_id: [
                make_message(channel_id, 2, text=VACANCY_TEXT),
                make_message(channel_id, 3, text=VACANCY_TEXT),
            ]
        }
    )
    sender = FakeSender()

    result = await process_pass(
        connection=connection,
        config=make_config(tmp_path),
        reader=reader,
        publisher=sender,
        classifier=classifier,  # type: ignore[arg-type]
    )

    assert result.ok
    assert result.published == 0
    assert result.skipped == 2
    assert classifier.calls == []
    assert sender.calls == []
    rows = {
        row["post_key"]: row
        for row in await connection.fetchall(
            """
            SELECT post_key, text_length, error
            FROM published_posts
            WHERE post_key LIKE ?
            """,
            (f"{channel_id}/%",),
        )
    }
    assert rows[f"{channel_id}/2"]["text_length"] == fingerprint.text_length
    assert rows[f"{channel_id}/2"]["error"] == "duplicate of old_channel_id/1"
    assert rows[f"{channel_id}/3"]["error"] == "duplicate of pythonrabota/2"


async def test_send_error_does_not_save_simhash(
    tmp_path: Path,
    connection,
) -> None:
    channel_id = "pythonrabota"
    await ensure_channels(connection, [channel_id])
    await update_channel_cursor(connection, channel_id, 1)
    classifier = FakeClassifier(
        [ClassificationResult("vacancy", 0.95, "вакансия")]
    )
    reader = FakeReader(
        {channel_id: [make_message(channel_id, 2, text=VACANCY_TEXT)]}
    )
    sender = FakeSender([BotApiError("send failed")])

    result = await process_pass(
        connection=connection,
        config=make_config(tmp_path),
        reader=reader,
        publisher=sender,
        classifier=classifier,  # type: ignore[arg-type]
    )

    assert not result.ok
    assert result.failed == 1
    assert await get_channel_states(connection) == {channel_id: 1}
    row = await connection.fetchone(
        """
        SELECT status, filter_category, simhash, text_length
        FROM published_posts
        WHERE post_key = ?
        """,
        (f"{channel_id}/2",),
    )
    assert row["status"] == "failed"
    assert row["filter_category"] == "vacancy"
    assert row["simhash"] is None
    assert row["text_length"] is None


async def test_dry_run_duplicate_does_not_change_db(
    tmp_path: Path,
    connection,
    caplog,
) -> None:
    channel_id = "pythonrabota"
    await ensure_channels(connection, [channel_id])
    await update_channel_cursor(connection, channel_id, 1)
    await _seed_vacancy_fingerprint(
        connection,
        channel_id="old_channel_id",
        message_id=1,
        text=VACANCY_TEXT,
    )
    classifier = FakeClassifier()
    reader = FakeReader(
        {channel_id: [make_message(channel_id, 2, text=VACANCY_TEXT)]}
    )

    with caplog.at_level("INFO", logger="sieve_jobs.processor"):
        result = await process_pass(
            connection=connection,
            config=make_config(tmp_path),
            reader=reader,
            publisher=None,
            classifier=classifier,  # type: ignore[arg-type]
            dry_run=True,
        )

    assert result.ok
    assert result.dry_run
    assert result.skipped == 1
    assert classifier.calls == []
    assert await get_channel_states(connection) == {channel_id: 1}
    row = await connection.fetchone(
        "SELECT COUNT(*) AS count FROM published_posts"
    )
    assert row["count"] == 1
    assert any(
        "result=dry_run_skip reason=duplicate" in record.message
        for record in caplog.records
    )
