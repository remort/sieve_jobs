from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

import sieve_jobs.processor as processor_module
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

    def fetch_page(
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

    def iter_history(
        self,
        username: str,
        *,
        before: int | None = None,
        max_pages: int | None = None,
    ) -> Iterator[list[ChannelMessage]]:
        cursor = before
        pages_read = 0

        while max_pages is None or pages_read < max_pages:
            messages = self.fetch_page(username, before=cursor)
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

    def send_message(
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
    )


def sent_message_ids(sender: FakeSender) -> list[int]:
    message_ids: list[int] = []
    for call in sender.calls:
        match = re.search(r"post (\d+)", call["text"])
        assert match is not None
        message_ids.append(int(match.group(1)))

    return message_ids


@pytest.fixture
def connection():
    with closing(connect_db(":memory:")) as db_connection:
        init_db(db_connection)
        yield db_connection


def test_new_only_initial_pass_sets_cursor_without_publishing(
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

    result = process_pass(
        connection=connection,
        config=make_config(tmp_path, initial_mode="new_only"),
        reader=reader,
        publisher=sender,
    )

    assert result.ok
    assert sender.calls == []
    assert result.source_results[0].initialized_id == 15
    assert get_source_states(connection) == {"pythonrabota": 15}
    row = connection.execute(
        "SELECT COUNT(*) AS count FROM published_posts"
    ).fetchone()
    assert row["count"] == 0


def test_new_only_second_pass_publishes_new_posts_and_skips_service(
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

    first_result = process_pass(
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
    second_result = process_pass(
        connection=connection,
        config=config,
        reader=reader,
        publisher=sender,
    )

    assert second_result.ok
    assert sent_message_ids(sender) == [16]
    assert second_result.published == 1
    assert get_source_states(connection) == {"pythonrabota": 18}
    assert get_post_status(connection, "pythonrabota", 16) == "sent"
    assert get_post_status(connection, "pythonrabota", 18) == "skipped"


def test_normal_poll_fetches_multiple_pages_with_gaps_and_more_than_20_posts(
    tmp_path: Path,
    connection,
) -> None:
    source = "pythonrabota"
    ensure_sources(connection, [source])
    update_source_cursor(connection, source, 5)
    connection.commit()

    ids = [message_id for message_id in range(1, 46) if message_id != 25]
    messages = [
        make_message(source, message_id)
        if message_id != 30
        else make_message(source, message_id, kind=MessageKind.SERVICE)
        for message_id in ids
    ]
    reader = FakeReader({source: messages}, page_size=10)
    sender = FakeSender()

    result = process_pass(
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
    assert get_source_states(connection) == {source: 45}
    assert get_post_status(connection, source, 30) == "skipped"
    row = connection.execute(
        "SELECT COUNT(*) AS count FROM published_posts WHERE status = 'sent'"
    ).fetchone()
    assert row["count"] == len(expected_ids)


def test_failed_publish_keeps_cursor_and_retries_without_duplicates(
    tmp_path: Path,
    connection,
) -> None:
    source = "pythonrabota"
    ensure_sources(connection, [source])
    update_source_cursor(connection, source, 9)
    connection.commit()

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

    first_result = process_pass(
        connection=connection,
        config=config,
        reader=reader,
        publisher=sender,
    )

    assert not first_result.ok
    assert first_result.failed == 1
    assert sent_message_ids(sender) == [10]
    assert get_source_states(connection) == {source: 9}
    assert get_post_status(connection, source, 10) == "failed"
    assert get_post_status(connection, source, 11) is None
    row = connection.execute(
        """
        SELECT error FROM published_posts
        WHERE source = ? AND source_message_id = 10
        """,
        (source,),
    ).fetchone()
    assert row["error"] == "boom"

    second_result = process_pass(
        connection=connection,
        config=config,
        reader=reader,
        publisher=sender,
    )

    assert second_result.ok
    assert sent_message_ids(sender) == [10, 10, 11, 12]
    assert get_source_states(connection) == {source: 12}
    assert get_post_status(connection, source, 10) == "sent"
    assert get_post_status(connection, source, 11) == "sent"
    assert get_post_status(connection, source, 12) == "sent"
    row = connection.execute(
        "SELECT COUNT(*) AS count FROM published_posts"
    ).fetchone()
    assert row["count"] == 3


def test_database_failure_rolls_back_post_status_and_cursor_atomically(
    tmp_path: Path,
    connection,
    monkeypatch,
) -> None:
    source = "pythonrabota"
    ensure_sources(connection, [source])
    update_source_cursor(connection, source, 9)
    connection.commit()

    reader = FakeReader({source: [make_message(source, 10)]})
    sender = FakeSender()

    def fail_cursor_update(*args: Any, **kwargs: Any) -> None:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(processor_module, "update_source_cursor", fail_cursor_update)

    result = process_pass(
        connection=connection,
        config=make_config(tmp_path),
        reader=reader,
        publisher=sender,
    )

    assert not result.ok
    assert "disk I/O error" in result.source_results[0].error
    assert sent_message_ids(sender) == [10]
    assert get_post_status(connection, source, 10) is None
    assert get_source_states(connection) == {source: 9}
    assert not connection.in_transaction


def test_already_sent_post_is_not_sent_twice_and_cursor_recovers(
    tmp_path: Path,
    connection,
) -> None:
    source = "pythonrabota"
    ensure_sources(connection, [source])
    update_source_cursor(connection, source, 5)
    connection.execute(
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
    connection.commit()

    reader = FakeReader(
        {
            source: [
                make_message(source, 5),
                make_message(source, 6),
            ]
        }
    )
    sender = FakeSender()

    result = process_pass(
        connection=connection,
        config=make_config(tmp_path),
        reader=reader,
        publisher=sender,
    )

    assert result.ok
    assert sender.calls == []
    assert result.skipped == 1
    assert get_source_states(connection) == {source: 6}


def test_source_failure_is_isolated(tmp_path: Path, connection) -> None:
    ensure_sources(connection, ["src_a", "src_b"])
    update_source_cursor(connection, "src_b", 1)
    connection.commit()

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

    result = process_pass(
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
    assert get_source_states(connection) == {"src_a": 0, "src_b": 2}


def test_backfill_initial_publishes_last_publishable_posts_and_skips_latest_service(
    tmp_path: Path,
    connection,
) -> None:
    source = "pythonrabota"
    messages = [make_message(source, message_id) for message_id in range(1, 6)]
    messages.append(make_message(source, 6, kind=MessageKind.SERVICE))
    reader = FakeReader({source: messages})
    sender = FakeSender()

    result = process_pass(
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
    assert get_source_states(connection) == {source: 6}
    assert get_post_status(connection, source, 3) is None
    assert get_post_status(connection, source, 4) == "sent"
    assert get_post_status(connection, source, 5) == "sent"
    assert get_post_status(connection, source, 6) == "skipped"


def test_forced_backfill_after_new_only_publishes_history_without_cursor_regression(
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

    first_result = process_pass(
        connection=connection,
        config=config,
        reader=reader,
        publisher=sender,
    )
    assert first_result.ok
    assert get_source_states(connection) == {source: 5}

    second_result = process_pass(
        connection=connection,
        config=config,
        reader=reader,
        publisher=sender,
        force_backfill=True,
    )

    assert second_result.ok
    assert sent_message_ids(sender) == [4, 5]
    assert get_source_states(connection) == {source: 5}
    assert get_post_status(connection, source, 4) == "sent"
    assert get_post_status(connection, source, 5) == "sent"


def test_dry_run_plans_posts_without_writing_or_sending(
    tmp_path: Path,
    connection,
) -> None:
    source = "pythonrabota"
    ensure_sources(connection, [source])
    update_source_cursor(connection, source, 1)
    connection.commit()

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

    result = process_pass(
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
    assert get_source_states(connection) == {source: 1}
    row = connection.execute(
        "SELECT COUNT(*) AS count FROM published_posts"
    ).fetchone()
    assert row["count"] == 0


def test_dry_run_initial_new_only_shows_cursor_without_writing(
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

    result = process_pass(
        connection=connection,
        config=make_config(tmp_path, initial_mode="new_only"),
        reader=reader,
        publisher=None,
        dry_run=True,
    )

    assert result.ok
    assert result.source_results[0].initialized_id == 105
    assert get_source_states(connection) == {source: 0}


def test_run_poll_runs_pass_and_sleeps_for_interval(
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

    def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run_poll(
            connection=connection,
            config=make_config(tmp_path, poll_interval_sec=30.0),
            reader=reader,
            publisher=sender,
            on_pass=passes.append,
            sleep=fake_sleep,
        )

    assert len(passes) == 1
    assert passes[0].ok
    assert passes[0].source_results[0].initialized_id == 11
    assert sleeps == [30.0]
    assert sender.calls == []
