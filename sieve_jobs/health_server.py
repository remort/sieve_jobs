from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sieve_jobs.config import ConfigError

logger = logging.getLogger(__name__)

PORT_ENV = "PORT"
DEFAULT_PORT = 10000
HOST = "0.0.0.0"
REQUEST_READ_TIMEOUT_SEC = 1.0

HTTP_200_RESPONSE = (
    b"HTTP/1.1 200 OK\r\n"
    b"Content-Type: text/plain; charset=utf-8\r\n"
    b"Content-Length: 2\r\n"
    b"Connection: close\r\n"
    b"\r\n"
    b"OK"
)


def load_port() -> int:
    raw_port = os.environ.get(PORT_ENV)
    if raw_port is None or not raw_port.strip():
        return DEFAULT_PORT

    try:
        port = int(raw_port.strip())
    except ValueError as exc:
        raise ConfigError(
            f"environment variable {PORT_ENV} must be an integer"
        ) from exc

    if not 1 <= port <= 65535:
        raise ConfigError(
            f"environment variable {PORT_ENV} must be between 1 and 65535"
        )
    return port


def _format_request_line(request_data: bytes) -> str:
    if not request_data:
        return "-"

    line = request_data.split(b"\r\n", 1)[0]
    text = line.decode("utf-8", errors="replace").strip()
    return text or "-"


async def _handle_client(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
) -> None:
    request_data = b""
    try:
        request_data = await asyncio.wait_for(
            reader.read(4096),
            timeout=REQUEST_READ_TIMEOUT_SEC,
        )
    except (asyncio.TimeoutError, ConnectionError, OSError):
        pass

    logger.info(
        "health check request from %s: %s",
        writer.get_extra_info("peername"),
        _format_request_line(request_data),
    )

    try:
        writer.write(HTTP_200_RESPONSE)
    except (ConnectionError, OSError):
        pass

    try:
        await writer.drain()
    except (ConnectionError, OSError):
        pass

    writer.close()
    try:
        await writer.wait_closed()
    except (ConnectionError, OSError):
        pass


async def start_health_server(port: int | None = None) -> asyncio.Server:
    resolved_port = load_port() if port is None else port
    server = await asyncio.start_server(
        _handle_client,
        host=HOST,
        port=resolved_port,
    )
    logger.info("health check server listening on %s:%s", HOST, resolved_port)
    return server


async def stop_health_server(server: asyncio.Server) -> None:
    server.close()
    await server.wait_closed()


@asynccontextmanager
async def open_health_server(port: int | None = None) -> AsyncIterator[asyncio.Server]:
    server = await start_health_server(port)
    try:
        yield server
    finally:
        await stop_health_server(server)
