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
