from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from sieve_jobs.telegram import BotApiError
from sieve_jobs.config import ChannelConfig, Config
from sieve_jobs.database import connect_db
from sieve_jobs.publication.storage import ensure_channels, init_db, update_channel_cursor
from sieve_jobs.filtering import (
    ClassificationResult,
    Tag,
    TagClassificationResult,
)
from sieve_jobs.publication.models import ChannelMessage, MessageKind
from sieve_jobs.personal import (
    activate_subscriber,
    cleanup_outbox,
    deactivate_subscriber,
    enqueue_post,
    fetch_pending_deliveries,
    get_subscriber,
    init_storage,
    start_personal_tasks,
    stop_personal_tasks,
)
from sieve_jobs.personal.commands import build_tags_keyboard, handle_callback
from sieve_jobs.personal.delivery import deliver_pending
from sieve_jobs.personal.updates import handle_update
from sieve_jobs.tags import subscribable_tags
from sieve_jobs.processor import process_pass


TEST_TAGS = ("python", "devops", "other")


class StubBot:
    def __init__(self, failures: list[Exception] | None = None) -> None:
        self.failures = list(failures or [])
        self.sent: list[dict[str, Any]] = []
        self.answers: list[str] = []
        self.edits: list[dict[str, Any]] = []
        self.updates: list[list[dict[str, Any]]] = []

    async def send_message(
        self,
        chat_id: str,
        text: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> int:
        self.sent.append(
            {"chat_id": chat_id, "text": text, "reply_markup": reply_markup}
        )
        if self.failures:
            failure = self.failures.pop(0)
            if isinstance(failure, Exception):
                raise failure
        return 5000 + len(self.sent)

    async def answer_callback_query(
        self,
        callback_query_id: str,
        text: str | None = None,
    ) -> None:
        self.answers.append(callback_query_id)

    async def edit_message_reply_markup(
        self,
        chat_id: str,
        message_id: int,
        reply_markup: dict[str, Any],
    ) -> None:
        self.edits.append(
            {
                "chat_id": chat_id,
                "message_id": message_id,
                "reply_markup": reply_markup,
            }
        )

    async def get_updates(
        self,
        offset: int | None = None,
        timeout: int = 5,
    ) -> list[dict[str, Any]]:
        return self.updates.pop(0) if self.updates else []


@pytest.fixture
async def connection():
    db_connection = await connect_db(":memory:")
    await init_db(db_connection)
    await init_storage(db_connection)
    try:
        yield db_connection
    finally:
        await db_connection.close()


async def test_enqueue_matches_active_subscribers_by_any_tag_idempotently(
    connection,
) -> None:
    await activate_subscriber(connection, 100)
    await connection.execute(
        "UPDATE subscribers SET tags = ? WHERE chat_id = ?",
        ("python,devops", 100),
    )
    await activate_subscriber(connection, 101)
    await connection.execute(
        "UPDATE subscribers SET tags = ? WHERE chat_id = ?",
        ("python", 101),
    )
    await deactivate_subscriber(connection, 101)

    created = await enqueue_post(
        connection,
        post_key="src/1",
        message_text="<b>post</b>",
        reply_markup={"inline_keyboard": []},
        tags=("python", "backend"),
    )
    duplicate = await enqueue_post(
        connection,
        post_key="src/1",
        message_text="<b>post</b>",
        reply_markup={"inline_keyboard": []},
        tags=("python", "backend"),
    )
    empty = await enqueue_post(
        connection,
        post_key="src/2",
        message_text="<b>no tags</b>",
        reply_markup=None,
        tags=(),
    )

    assert created == 1
    assert duplicate == 0
    assert empty == 0
    deliveries = await fetch_pending_deliveries(connection)
    assert [(item.chat_id, item.post_key) for item in deliveries] == [
        (100, "src/1")
    ]
    assert deliveries[0].reply_markup == '{"inline_keyboard": []}'


async def test_delivery_sends_pending_and_handles_403_deactivation(
    connection,
) -> None:
    await activate_subscriber(connection, 100)
    await connection.execute(
        "UPDATE subscribers SET tags = ? WHERE chat_id = ?",
        ("python", 100),
    )
    await activate_subscriber(connection, 101)
    await connection.execute(
        "UPDATE subscribers SET tags = ? WHERE chat_id = ?",
        ("python", 101),
    )
    await enqueue_post(
        connection,
        post_key="src/1",
        message_text="<b>vacancy</b>",
        reply_markup=None,
        tags=("python",),
    )
    bot = StubBot([BotApiError("forbidden", error_code=403)])

    sent = await deliver_pending(connection, bot)

    assert sent == 1
    assert [call["chat_id"] for call in bot.sent] == ["100", "101"]
    rows = await connection.fetchall(
        """
        SELECT chat_id, status, attempts, target_message_id, error
        FROM personal_deliveries
        ORDER BY chat_id
        """
    )
    assert (
        rows[0]["chat_id"],
        rows[0]["status"],
        rows[0]["attempts"],
        rows[0]["target_message_id"],
    ) == (100, "failed", 1, None)
    assert rows[0]["error"] == "forbidden"
    assert (
        rows[1]["chat_id"],
        rows[1]["status"],
        rows[1]["attempts"],
        rows[1]["target_message_id"],
    ) == (101, "sent", 1, 5002)
    assert (await get_subscriber(connection, 100)).active is False
    assert (await get_subscriber(connection, 101)).active is True
    assert await fetch_pending_deliveries(connection) == []


async def test_cleanup_keeps_old_posts_with_pending_deliveries(
    connection,
) -> None:
    old = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat(
        timespec="seconds"
    )
    await activate_subscriber(connection, 100)
    await connection.execute(
        "UPDATE subscribers SET tags = ? WHERE chat_id = ?",
        ("python", 100),
    )
    await enqueue_post(
        connection,
        post_key="src/1",
        message_text="old pending",
        reply_markup=None,
        tags=("python",),
    )
    await enqueue_post(
        connection,
        post_key="src/2",
        message_text="old sent",
        reply_markup=None,
        tags=("python",),
    )
    await connection.execute(
        "UPDATE personal_posts SET created_at = ? WHERE post_key = 'src/1'",
        (old,),
    )
    await connection.execute(
        "UPDATE personal_posts SET created_at = ? WHERE post_key = 'src/2'",
        (old,),
    )
    await connection.execute(
        "UPDATE personal_deliveries SET status = 'sent' WHERE post_key = 'src/2'"
    )

    deleted = await cleanup_outbox(connection)

    assert deleted == 1
    remaining = await connection.fetchall(
        "SELECT post_key FROM personal_posts"
    )
    assert [row["post_key"] for row in remaining] == ["src/1"]
    deliveries = await connection.fetchall(
        "SELECT post_key FROM personal_deliveries"
    )
    assert [row["post_key"] for row in deliveries] == ["src/1"]


async def test_keyboard_and_private_commands(connection) -> None:
    keyboard = build_tags_keyboard(("python",), tags=TEST_TAGS)
    buttons = [button for row in keyboard["inline_keyboard"] for button in row]
    assert len(buttons) == len(subscribable_tags(TEST_TAGS)) + 1
    assert buttons[0]["text"] == "✅ python"
    assert buttons[0]["callback_data"] == "untag:python"
    assert buttons[-1]["callback_data"] == "clear"

    bot = StubBot()
    await handle_update(
        connection,
        bot,
        {
            "message": {
                "chat": {"id": 42, "type": "private"},
                "text": "/start",
            }
        },
        tags=TEST_TAGS,
    )
    await handle_update(
        connection,
        bot,
        {
            "message": {
                "chat": {"id": 43, "type": "group"},
                "text": "/start",
            }
        },
        tags=TEST_TAGS,
    )
    await handle_update(
        connection,
        bot,
        {
            "callback_query": {
                "id": "cb-1",
                "data": "tag:python",
                "message": {
                    "message_id": 10,
                    "chat": {"id": 42, "type": "private"},
                },
            }
        },
        tags=TEST_TAGS,
    )
    await handle_update(
        connection,
        bot,
        {
            "callback_query": {
                "id": "cb-2",
                "data": "untag:python",
                "message": {
                    "message_id": 10,
                    "chat": {"id": 42, "type": "private"},
                },
            }
        },
        tags=TEST_TAGS,
    )
    await handle_update(
        connection,
        bot,
        {
            "message": {
                "chat": {"id": 42, "type": "private"},
                "text": "/stop",
            }
        },
        tags=TEST_TAGS,
    )

    assert [call["chat_id"] for call in bot.sent] == ["42", "42"]
    assert "Выберите теги" in bot.sent[0]["text"]
    assert (await get_subscriber(connection, 42)).tags == ()
    assert (await get_subscriber(connection, 42)).active is False
    assert await get_subscriber(connection, 43) is None
    assert bot.answers == ["cb-1", "cb-2"]
    assert len(bot.edits) == 2


async def test_handle_callback_clear_is_idempotent(connection) -> None:
    await activate_subscriber(connection, 42)
    await connection.execute(
        "UPDATE subscribers SET tags = ? WHERE chat_id = ?",
        ("python,devops", 42),
    )
    bot = StubBot()

    await handle_callback(
        connection,
        bot,
        callback_query_id="cb",
        chat_id=42,
        message_id=7,
        data="clear",
        tags=TEST_TAGS,
    )
    await handle_callback(
        connection,
        bot,
        callback_query_id="cb2",
        chat_id=42,
        message_id=7,
        data="tag:not-a-tag",
        tags=TEST_TAGS,
    )

    assert (await get_subscriber(connection, 42)).tags == ()
    assert len(bot.edits) == 1


async def test_personal_tasks_cancel_cleanly(connection) -> None:
    bot = StubBot()

    async def fake_sleep(seconds: float) -> None:
        return None

    tasks = start_personal_tasks(
        connection,
        bot,
        tags=TEST_TAGS,
        updates_timeout=1,
        delivery_poll_delay=1,
        sleep=fake_sleep,
    )
    await stop_personal_tasks(tasks)

    assert all(task.done() for task in tasks)


class _FakeReader:
    def __init__(self, channel_id: str, message: ChannelMessage) -> None:
        self.channel_id = channel_id
        self.message = message

    async def fetch_page(self, username: str, *, before: int | None = None):
        return [self.message] if username == self.channel_id else []

    async def iter_history(
        self, username: str, *, before: int | None = None, max_pages: int | None = None
    ):
        yield await self.fetch_page(username, before=before)


class _FakeClassifier:
    async def classify(self, text_html: str) -> ClassificationResult:
        return ClassificationResult("vacancy", 0.95, "вакансия")

    async def classify_tags(self, text_html: str) -> TagClassificationResult:
        return TagClassificationResult(
            tags=(Tag("python", 0.95),),
            reason="python",
        )


async def test_processor_enqueues_personal_delivery_independently_of_channel_filter(
    tmp_path: Path,
    connection,
) -> None:
    channel_id = "pythonrabota"
    await activate_subscriber(connection, 100)
    await connection.execute(
        "UPDATE subscribers SET tags = ? WHERE chat_id = ?",
        ("python", 100),
    )
    await ensure_channels(connection, [channel_id])
    await update_channel_cursor(connection, channel_id, 1)
    config = Config(
        target_channel="@target",
        channels=(ChannelConfig(username=channel_id),),
        database_path=tmp_path / "test.sqlite3",
        poll_interval_sec=30.0,
        request_delay_sec=0.0,
        initial_mode="new_only",
        backfill_posts=2,
        tags=TEST_TAGS,
        target_channel_tags=("devops",),
        personal_deliveries_enabled=True,
    )
    message = ChannelMessage(
        channel_id=channel_id,
        channel_message_id=2,
        kind=MessageKind.POST,
        published_at=None,
        text_html="<b>Python vacancy</b>",
    )
    bot = StubBot()

    result = await process_pass(
        connection=connection,
        config=config,
        reader=_FakeReader(channel_id, message),
        publisher=bot,
        classifier=_FakeClassifier(),
    )

    assert result.ok
    assert result.filtered == 1
    assert bot.sent == []
    deliveries = await fetch_pending_deliveries(connection)
    assert len(deliveries) == 1
    assert deliveries[0].chat_id == 100
    assert "Теги: python" in deliveries[0].message_text


async def test_removed_tags_are_ignored_and_hidden(connection) -> None:
    available = subscribable_tags(TEST_TAGS)
    await activate_subscriber(connection, 100)
    await connection.execute(
        "UPDATE subscribers SET tags = ? WHERE chat_id = ?",
        ("python,removed,other", 100),
    )

    subscriber = await get_subscriber(
        connection,
        100,
        available_tags=available,
    )
    assert subscriber is not None
    assert subscriber.tags == ("python",)

    keyboard = build_tags_keyboard(
        ("python", "removed"),
        tags=TEST_TAGS,
    )
    buttons = [button for row in keyboard["inline_keyboard"] for button in row]
    assert [button["text"] for button in buttons] == ["✅ python", "devops", "Очистить"]

    bot = StubBot()
    await handle_update(
        connection,
        bot,
        {
            "message": {
                "chat": {"id": 100, "type": "private"},
                "text": "/tags",
            }
        },
        tags=TEST_TAGS,
    )
    assert bot.sent[0]["text"] == "Выбранные теги: python"

    created = await enqueue_post(
        connection,
        post_key="src/9",
        message_text="<b>removed only</b>",
        reply_markup=None,
        tags=("removed",),
        allowed_tags=available,
    )
    assert created == 0
    assert await fetch_pending_deliveries(connection) == []
