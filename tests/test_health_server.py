from __future__ import annotations

import asyncio
import logging

import pytest

from sieve_jobs.config import ConfigError
from sieve_jobs.health_server import (
    DEFAULT_PORT,
    HOST,
    PORT_ENV,
    load_port,
    start_health_server,
    stop_health_server,
)


def test_load_port_defaults_to_10000(monkeypatch) -> None:
    monkeypatch.delenv(PORT_ENV, raising=False)
    assert load_port() == DEFAULT_PORT == 10000

    monkeypatch.setenv(PORT_ENV, "  ")
    assert load_port() == 10000


def test_load_port_reads_env_and_validates_range(monkeypatch) -> None:
    monkeypatch.setenv(PORT_ENV, " 18080 ")
    assert load_port() == 18080

    monkeypatch.setenv(PORT_ENV, "abc")
    with pytest.raises(ConfigError, match=PORT_ENV):
        load_port()

    for invalid in ("0", "-1", "65536"):
        monkeypatch.setenv(PORT_ENV, invalid)
        with pytest.raises(ConfigError, match=PORT_ENV):
            load_port()


async def test_health_server_returns_http_200_ok(caplog) -> None:
    caplog.set_level(logging.INFO)
    server = await start_health_server(port=0)
    try:
        socket = server.sockets[0]
        host, port = socket.getsockname()[:2]
        assert host == HOST

        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        try:
            writer.write(
                b"GET /health HTTP/1.1\r\n"
                b"Host: localhost\r\n"
                b"Connection: close\r\n\r\n"
            )
            await writer.drain()
            response = await asyncio.wait_for(reader.read(), timeout=2.0)
        finally:
            writer.close()
            await writer.wait_closed()

        assert response.startswith(b"HTTP/1.1 200 OK\r\n")
        assert response.endswith(b"\r\n\r\nOK")
        assert "health check request from" in caplog.text
        assert "GET /health HTTP/1.1" in caplog.text
    finally:
        await stop_health_server(server)
