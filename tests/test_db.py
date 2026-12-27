import sqlite3

import pytest
import pytest_asyncio

from sieve_jobs.database import connect_db
from sieve_jobs.publication.storage import (
    ensure_channels,
    fetch_post_fingerprints,
    fetch_vacancies_missing_fingerprint,
    get_channel_states,
    get_post_status,
    init_db,
    update_channel_cursor,
    update_post_fingerprint,
    upsert_published_post,
)


@pytest_asyncio.fixture
async def connection(tmp_path):
    db_connection = await connect_db(tmp_path / "test.sqlite3")
    await init_db(db_connection)
    try:
        yield db_connection
    finally:
        await db_connection.close()


async def test_init_db_creates_tables_and_is_idempotent(connection):
    await init_db(connection)
    await init_db(connection)
    rows = await connection.fetchall(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
    )
    tables = {row["name"] for row in rows}
    assert {"channel_state", "published_posts"} <= tables


async def test_ensure_channels_preserves_existing_cursor(connection):
    assert await ensure_channels(connection, ["pythonrabota", "devs_it"]) == {
        "pythonrabota": 0,
        "devs_it": 0,
    }

    await connection.execute(
        "UPDATE channel_state SET last_seen_id = ? WHERE channel_id = ?",
        (2476, "pythonrabota"),
    )

    assert await ensure_channels(connection, ["pythonrabota"]) == {
        "pythonrabota": 2476
    }
    assert await get_channel_states(connection) == {
        "devs_it": 0,
        "pythonrabota": 2476,
    }


async def test_published_posts_primary_key_prevents_duplicates(connection):
    query = """
        INSERT INTO published_posts
            (post_key, status, created_at)
        VALUES (?, ?, ?)
    """
    await connection.execute(
        query, ("pythonrabota/2476", "sent", "2026-12-22T00:00:00+00:00")
    )
    with pytest.raises(sqlite3.IntegrityError):
        await connection.execute(
            query,
            ("pythonrabota/2476", "sent", "2026-12-22T00:00:00+00:00"),
        )


async def test_upsert_published_post_updates_failed_to_sent(connection):
    await upsert_published_post(
        connection,
        post_key="pythonrabota/10",
        status="failed",
        error="temporary error",
        created_at="2026-12-22T00:00:00+00:00",
    )
    assert await get_post_status(connection, "pythonrabota/10") == "failed"

    await upsert_published_post(
        connection,
        post_key="pythonrabota/10",
        status="sent",
        target_message_id=555,
        created_at="2026-12-22T00:01:00+00:00",
        published_at="2026-12-22T00:01:00+00:00",
        simhash="a" * 32,
        text_length=123,
    )

    assert await get_post_status(connection, "pythonrabota/10") == "sent"
    row = await connection.fetchone(
        """
        SELECT target_message_id, error, created_at, published_at,
               simhash, text_length
        FROM published_posts
        WHERE post_key = 'pythonrabota/10'
        """
    )
    assert row["target_message_id"] == 555
    assert row["error"] is None
    assert row["created_at"] == "2026-12-22T00:00:00+00:00"
    assert row["published_at"] == "2026-12-22T00:01:00+00:00"
    assert row["simhash"] == "a" * 32
    assert row["text_length"] == 123
    count = await connection.fetchone(
        "SELECT COUNT(*) AS count FROM published_posts"
    )
    assert count["count"] == 1


async def test_update_channel_cursor_preserves_other_channels(connection):
    await ensure_channels(connection, ["pythonrabota", "devs_it"])

    await update_channel_cursor(connection, "pythonrabota", 2476)

    assert await get_channel_states(connection) == {
        "devs_it": 0,
        "pythonrabota": 2476,
    }


async def test_upsert_published_post_rejects_unknown_status(connection):
    with pytest.raises(ValueError, match="invalid post status"):
        await upsert_published_post(
            connection,
            post_key="pythonrabota/1",
            status="unknown",
        )


async def test_init_db_migrates_old_published_posts_schema_idempotently(tmp_path):
    old_schema = """
    CREATE TABLE source_state (
        source TEXT PRIMARY KEY,
        last_seen_id INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL
    );

    CREATE TABLE published_posts (
        source TEXT NOT NULL,
        source_message_id INTEGER NOT NULL,
        content_hash TEXT NOT NULL,
        status TEXT NOT NULL,
        target_message_id INTEGER,
        error TEXT,
        created_at TEXT NOT NULL,
        published_at TEXT,
        PRIMARY KEY (source, source_message_id)
    );
    """
    connection = await connect_db(tmp_path / "old.sqlite3")
    try:
        await connection.executescript(old_schema)
        await connection.execute(
            """
            INSERT INTO source_state (source, last_seen_id, updated_at)
            VALUES (?, ?, ?)
            """,
            ("pythonrabota", 2476, "2026-12-22T00:00:00+00:00"),
        )
        await connection.execute(
            """
            INSERT INTO published_posts (
                source,
                source_message_id,
                content_hash,
                status,
                target_message_id,
                error,
                created_at,
                published_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "pythonrabota",
                2476,
                "hash",
                "sent",
                900,
                None,
                "2026-12-22T00:00:00+00:00",
                "2026-12-22T00:00:00+00:00",
            ),
        )

        await init_db(connection)
        await init_db(connection)

        column_rows = await connection.fetchall(
            "PRAGMA table_info(published_posts)"
        )
        columns = [row["name"] for row in column_rows]
        assert "content_hash" not in columns
        assert columns.count("filter_category") == 1
        assert columns.count("tags") == 1
        assert columns.count("simhash") == 1
        assert columns.count("text_length") == 1
        assert await get_channel_states(connection) == {"pythonrabota": 2476}
        row = await connection.fetchone(
            """
            SELECT status, target_message_id, filter_category, tags,
                   simhash, text_length
            FROM published_posts
            WHERE post_key = 'pythonrabota/2476'
            """
        )
        assert row["status"] == "sent"
        assert row["target_message_id"] == 900
        assert row["filter_category"] is None
        assert row["tags"] is None
        assert row["simhash"] is None
        assert row["text_length"] is None
        table_names = {
            str(table["name"])
            for table in await connection.fetchall(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        assert "source_state" not in table_names
        assert "channel_state" in table_names
    finally:
        await connection.close()


async def test_upsert_published_post_saves_filter_category_for_all_statuses(
    connection,
):
    for message_id, status, category in (
        (1, "sent", "vacancy"),
        (2, "skipped", "resume"),
        (3, "failed", "ad"),
    ):
        await upsert_published_post(
            connection,
            post_key=f"pythonrabota/{message_id}",
            status=status,
            error="reason" if status != "sent" else None,
            filter_category=category,
        )

    rows = {
        row["post_key"]: row["filter_category"]
        for row in await connection.fetchall(
            "SELECT post_key, filter_category FROM published_posts"
        )
    }
    assert rows == {
        "pythonrabota/1": "vacancy",
        "pythonrabota/2": "resume",
        "pythonrabota/3": "ad",
    }

    await upsert_published_post(
        connection,
        post_key="pythonrabota/3",
        status="sent",
        filter_category="vacancy",
    )
    row = await connection.fetchone(
        """
        SELECT filter_category
        FROM published_posts
        WHERE post_key = 'pythonrabota/3'
        """
    )
    assert row["filter_category"] == "vacancy"

    with pytest.raises(ValueError, match="invalid filter category"):
        await upsert_published_post(
            connection,
            post_key="pythonrabota/4",
            status="sent",
            filter_category="unknown",
        )


async def test_upsert_published_post_saves_tags_for_all_statuses(connection):
    for message_id, status, tags in (
        (1, "sent", "python,devops"),
        (2, "skipped", "php"),
        (3, "failed", "unknown"),
    ):
        await upsert_published_post(
            connection,
            post_key=f"pythonrabota/{message_id}",
            status=status,
            tags=tags,
        )

    rows = {
        row["post_key"]: row["tags"]
        for row in await connection.fetchall(
            "SELECT post_key, tags FROM published_posts"
        )
    }
    assert rows == {
        "pythonrabota/1": "python,devops",
        "pythonrabota/2": "php",
        "pythonrabota/3": "unknown",
    }

    await upsert_published_post(
        connection,
        post_key="pythonrabota/3",
        status="sent",
        tags="",
    )
    row = await connection.fetchone(
        """
        SELECT tags
        FROM published_posts
        WHERE post_key = 'pythonrabota/3'
        """
    )
    assert row["tags"] is None


async def test_fingerprint_helpers(connection):
    await upsert_published_post(
        connection,
        post_key="pythonrabota/1",
        status="sent",
        filter_category="vacancy",
        simhash="1" * 32,
        text_length=100,
    )
    await upsert_published_post(
        connection,
        post_key="pythonrabota/2",
        status="skipped",
        filter_category="vacancy",
        simhash=None,
        text_length=None,
    )
    await upsert_published_post(
        connection,
        post_key="pythonrabota/3",
        status="failed",
        filter_category="vacancy",
        simhash=None,
        text_length=None,
    )
    await upsert_published_post(
        connection,
        post_key="pythonrabota/4",
        status="sent",
        filter_category="resume",
        simhash=None,
        text_length=None,
    )

    records = await fetch_post_fingerprints(connection)
    assert [(item.post_key, item.simhash, item.text_length) for item in records] == [
        ("pythonrabota/1", "1" * 32, 100)
    ]
    assert await fetch_vacancies_missing_fingerprint(connection) == [
        "pythonrabota/2"
    ]

    await update_post_fingerprint(
        connection,
        post_key="pythonrabota/2",
        simhash="2" * 32,
        text_length=200,
    )
    assert await fetch_vacancies_missing_fingerprint(connection) == []
    records = await fetch_post_fingerprints(connection)
    assert sorted((item.post_key, item.simhash) for item in records) == [
        ("pythonrabota/1", "1" * 32),
        ("pythonrabota/2", "2" * 32),
    ]
