from __future__ import annotations

from io import StringIO
from typing import Any

import httpx

from sieve_jobs.startup_ip import detect_public_ip, report_public_ip


class FakeResponse:
    def __init__(self, text: str = "", *, status_code: int = 200) -> None:
        self.text = text
        self.status_code = status_code


class FakeSession:
    def __init__(self, responses: list[Any]) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def get(self, url: str, **kwargs: Any) -> Any:
        self.calls.append((url, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


async def test_detect_public_ip_returns_first_valid_response() -> None:
    session = FakeSession([FakeResponse("203.0.113.10\n")])

    public_ip = await detect_public_ip(
        client=session,  # type: ignore[arg-type]
        urls=("https://first.example/ip", "https://second.example/ip"),
        timeout=4.0,
    )

    assert public_ip == "203.0.113.10"
    assert session.calls == [
        ("https://first.example/ip", {"timeout": 4.0}),
    ]


async def test_detect_public_ip_falls_back_on_network_and_invalid_responses() -> None:
    session = FakeSession(
        [
            httpx.ConnectError("network down"),
            FakeResponse("<html>not an ip</html>"),
            FakeResponse("503", status_code=503),
            FakeResponse("2001:db8::1"),
        ]
    )

    public_ip = await detect_public_ip(
        client=session,  # type: ignore[arg-type]
        urls=(
            "https://1.example/ip",
            "https://2.example/ip",
            "https://3.example/ip",
            "https://4.example/ip",
        ),
        timeout=2.0,
    )

    assert public_ip == "2001:db8::1"
    assert len(session.calls) == 4


async def test_report_public_ip_prints_to_stream_and_handles_failure() -> None:
    output = StringIO()
    session = FakeSession(
        [
            httpx.ConnectError("first down"),
            httpx.ConnectError("second down"),
        ]
    )

    public_ip = await report_public_ip(
        client=session,  # type: ignore[arg-type]
        urls=("https://1.example/ip", "https://2.example/ip"),
        stream=output,
    )

    assert public_ip is None
    assert output.getvalue() == "public_ip=unknown\n"


async def test_report_public_ip_prints_detected_ip() -> None:
    output = StringIO()
    session = FakeSession([FakeResponse("198.51.100.7\n")])

    public_ip = await report_public_ip(
        client=session,  # type: ignore[arg-type]
        urls=("https://1.example/ip",),
        stream=output,
    )

    assert public_ip == "198.51.100.7"
    assert output.getvalue() == "public_ip=198.51.100.7\n"
