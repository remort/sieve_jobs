from contextlib import closing
import sqlite3

import pytest

from sieve_jobs.db import (
    connect_db,
    ensure_sources,
    get_post_status,
    get_source_states,
    init_db,
    update_source_cursor,
    upsert_published_post,
)


def test_init_db_creates_tables_and_is_idempotent(tmp_path):
    with closing(connect_db(tmp_path / "data" / "test.sqlite3")) as connection:
        init_db(connection)
        init_db(connection)
        tables = {
            row["name"]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        assert {"source_state", "published_posts"} <= tables


def test_ensure_sources_preserves_existing_cursor(tmp_path):
    with closing(connect_db(tmp_path / "test.sqlite3")) as connection:
        init_db(connection)
        assert ensure_sources(connection, ["pythonrabota", "devs_it"]) == {
            "pythonrabota": 0,
            "devs_it": 0,
        }

        connection.execute(
            "UPDATE source_state SET last_seen_id = ? WHERE source = ?",
            (2476, "pythonrabota"),
        )
        connection.commit()

        assert ensure_sources(connection, ["pythonrabota"]) == {"pythonrabota": 2476}
        assert get_source_states(connection) == {"devs_it": 0, "pythonrabota": 2476}


def test_published_posts_primary_key_prevents_duplicates(tmp_path):
    with closing(connect_db(tmp_path / "test.sqlite3")) as connection:
        init_db(connection)
        query = """
            INSERT INTO published_posts
                (source, source_message_id, content_hash, status, created_at)
            VALUES (?, ?, ?, ?, ?)
        """
        connection.execute(
            query, ("pythonrabota", 2476, "hash", "sent", "2026-12-22T00:00:00+00:00")
        )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                query,
                ("pythonrabota", 2476, "hash", "sent", "2026-12-22T00:00:00+00:00"),
            )


def test_upsert_published_post_updates_failed_to_sent(tmp_path):
    with closing(connect_db(tmp_path / "test.sqlite3")) as connection:
        init_db(connection)

        upsert_published_post(
            connection,
            source="pythonrabota",
            source_message_id=10,
            content_hash="hash-1",
            status="failed",
            error="temporary error",
            created_at="2026-12-22T00:00:00+00:00",
        )
        connection.commit()
        assert get_post_status(connection, "pythonrabota", 10) == "failed"

        upsert_published_post(
            connection,
            source="pythonrabota",
            source_message_id=10,
            content_hash="hash-2",
            status="sent",
            target_message_id=555,
            created_at="2026-12-22T00:01:00+00:00",
            published_at="2026-12-22T00:01:00+00:00",
        )
        connection.commit()

        assert get_post_status(connection, "pythonrabota", 10) == "sent"
        row = connection.execute(
            """
            SELECT content_hash, target_message_id, error, created_at, published_at
            FROM published_posts
            WHERE source = 'pythonrabota' AND source_message_id = 10
            """
        ).fetchone()
        assert row["content_hash"] == "hash-2"
        assert row["target_message_id"] == 555
        assert row["error"] is None
        assert row["created_at"] == "2026-12-22T00:00:00+00:00"
        assert row["published_at"] == "2026-12-22T00:01:00+00:00"
        count = connection.execute(
            "SELECT COUNT(*) AS count FROM published_posts"
        ).fetchone()
        assert count["count"] == 1


def test_update_source_cursor_preserves_other_sources(tmp_path):
    with closing(connect_db(tmp_path / "test.sqlite3")) as connection:
        init_db(connection)
        ensure_sources(connection, ["pythonrabota", "devs_it"])

        update_source_cursor(connection, "pythonrabota", 2476)
        connection.commit()

        assert get_source_states(connection) == {
            "devs_it": 0,
            "pythonrabota": 2476,
        }


def test_upsert_published_post_rejects_unknown_status(tmp_path):
    with closing(connect_db(tmp_path / "test.sqlite3")) as connection:
        init_db(connection)

        with pytest.raises(ValueError, match="invalid post status"):
            upsert_published_post(
                connection,
                source="pythonrabota",
                source_message_id=1,
                content_hash="hash",
                status="unknown",
            )


def test_init_db_migrates_old_published_posts_schema_idempotently(tmp_path):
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
    with closing(connect_db(tmp_path / "old.sqlite3")) as connection:
        connection.executescript(old_schema)
        connection.execute(
            """
            INSERT INTO source_state (source, last_seen_id, updated_at)
            VALUES (?, ?, ?)
            """,
            ("pythonrabota", 2476, "2026-12-22T00:00:00+00:00"),
        )
        connection.execute(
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
        connection.commit()

        init_db(connection)
        init_db(connection)

        columns = [
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(published_posts)"
            ).fetchall()
        ]
        assert columns.count("filter_category") == 1
        assert columns.count("tags") == 1
        assert get_source_states(connection) == {"pythonrabota": 2476}
        row = connection.execute(
            """
            SELECT status, target_message_id, filter_category, tags
            FROM published_posts
            WHERE source = 'pythonrabota' AND source_message_id = 2476
            """
        ).fetchone()
        assert row["status"] == "sent"
        assert row["target_message_id"] == 900
        assert row["filter_category"] is None
        assert row["tags"] is None


def test_upsert_published_post_saves_filter_category_for_all_statuses(tmp_path):
    with closing(connect_db(tmp_path / "test.sqlite3")) as connection:
        init_db(connection)

        for message_id, status, category in (
            (1, "sent", "vacancy"),
            (2, "skipped", "resume"),
            (3, "failed", "ad"),
        ):
            upsert_published_post(
                connection,
                source="pythonrabota",
                source_message_id=message_id,
                content_hash=f"hash-{message_id}",
                status=status,
                error="reason" if status != "sent" else None,
                filter_category=category,
            )
        connection.commit()

        rows = {
            row["source_message_id"]: row["filter_category"]
            for row in connection.execute(
                "SELECT source_message_id, filter_category FROM published_posts"
            ).fetchall()
        }
        assert rows == {1: "vacancy", 2: "resume", 3: "ad"}

        upsert_published_post(
            connection,
            source="pythonrabota",
            source_message_id=3,
            content_hash="hash-3",
            status="sent",
            filter_category="vacancy",
        )
        connection.commit()
        row = connection.execute(
            """
            SELECT filter_category
            FROM published_posts
            WHERE source = 'pythonrabota' AND source_message_id = 3
            """
        ).fetchone()
        assert row["filter_category"] == "vacancy"

        with pytest.raises(ValueError, match="invalid filter category"):
            upsert_published_post(
                connection,
                source="pythonrabota",
                source_message_id=4,
                content_hash="hash-4",
                status="sent",
                filter_category="unknown",
            )


def test_upsert_published_post_saves_tags_for_all_statuses(tmp_path):
    with closing(connect_db(tmp_path / "test.sqlite3")) as connection:
        init_db(connection)

        for message_id, status, tags in (
            (1, "sent", "python,devops"),
            (2, "skipped", "php"),
            (3, "failed", "unknown"),
        ):
            upsert_published_post(
                connection,
                source="pythonrabota",
                source_message_id=message_id,
                content_hash=f"hash-{message_id}",
                status=status,
                tags=tags,
            )
        connection.commit()

        rows = {
            row["source_message_id"]: row["tags"]
            for row in connection.execute(
                "SELECT source_message_id, tags FROM published_posts"
            ).fetchall()
        }
        assert rows == {1: "python,devops", 2: "php", 3: "unknown"}

        upsert_published_post(
            connection,
            source="pythonrabota",
            source_message_id=3,
            content_hash="hash-3",
            status="sent",
            tags="",
        )
        connection.commit()
        row = connection.execute(
            """
            SELECT tags
            FROM published_posts
            WHERE source = 'pythonrabota' AND source_message_id = 3
            """
        ).fetchone()
        assert row["tags"] is None
