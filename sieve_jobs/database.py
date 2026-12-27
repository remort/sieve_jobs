from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from typing import Any, TypeVar

import aiosqlite

_F = TypeVar("_F", bound=Callable[..., Any])


class Transaction:
    """Unlocked connection wrapper used inside `Database.transaction()`."""

    def __init__(self, connection: aiosqlite.Connection) -> None:
        self._connection = connection

    async def execute(
        self,
        sql: str,
        parameters: tuple[Any, ...] = (),
    ) -> aiosqlite.Cursor:
        return await self._connection.execute(sql, parameters)

    async def fetchone(
        self,
        sql: str,
        parameters: tuple[Any, ...] = (),
    ) -> sqlite3.Row | None:
        cursor = await self.execute(sql, parameters)
        return await cursor.fetchone()

    async def fetchall(
        self,
        sql: str,
        parameters: tuple[Any, ...] = (),
    ) -> list[sqlite3.Row]:
        cursor = await self.execute(sql, parameters)
        return await cursor.fetchall()


class Database:
    """Single aiosqlite connection serialized by one asyncio lock."""

    def __init__(self, connection: aiosqlite.Connection) -> None:
        self._connection = connection
        self._lock = asyncio.Lock()

    @property
    def in_transaction(self) -> bool:
        return bool(self._connection.in_transaction)

    async def execute(
        self,
        sql: str,
        parameters: tuple[Any, ...] = (),
    ) -> aiosqlite.Cursor:
        async with self._lock:
            return await self._connection.execute(sql, parameters)

    async def executescript(self, script: str) -> None:
        async with self._lock:
            await self._connection.executescript(script)

    async def fetchone(
        self,
        sql: str,
        parameters: tuple[Any, ...] = (),
    ) -> sqlite3.Row | None:
        async with self._lock:
            cursor = await self._connection.execute(sql, parameters)
            return await cursor.fetchone()

    async def fetchall(
        self,
        sql: str,
        parameters: tuple[Any, ...] = (),
    ) -> list[sqlite3.Row]:
        async with self._lock:
            cursor = await self._connection.execute(sql, parameters)
            return await cursor.fetchall()

    async def commit(self) -> None:
        async with self._lock:
            await self._connection.commit()

    async def close(self) -> None:
        async with self._lock:
            await self._connection.close()

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[Transaction]:
        async with self._lock:
            await self._connection.execute("BEGIN")
            tx = Transaction(self._connection)
            try:
                yield tx
            except BaseException:
                await self._connection.execute("ROLLBACK")
                raise
            else:
                await self._connection.execute("COMMIT")


def with_transaction(func: _F) -> _F:
    @wraps(func)
    async def wrapper(connection: Database, *args: Any, **kwargs: Any) -> Any:
        async with connection.transaction() as tx:
            return await func(tx, *args, **kwargs)

    return wrapper  # type: ignore[return-value]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


async def connect_db(path: str | Path) -> Database:
    db_path = Path(path).expanduser()

    if str(db_path) != ":memory:":
        db_path.parent.mkdir(parents=True, exist_ok=True)
        target = str(db_path)
    else:
        target = ":memory:"

    connection = await aiosqlite.connect(target, isolation_level=None)
    connection.row_factory = sqlite3.Row
    await connection.execute("PRAGMA foreign_keys = ON")
    await connection.execute("PRAGMA busy_timeout = 5000")

    return Database(connection)


@asynccontextmanager
async def open_db(path: str | Path) -> AsyncIterator[Database]:
    connection = await connect_db(path)
    try:
        yield connection
    finally:
        await connection.close()
