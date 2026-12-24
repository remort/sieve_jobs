from __future__ import annotations

import asyncio
import ipaddress
import logging
import sys
from collections.abc import Sequence
from typing import TextIO

import httpx

logger = logging.getLogger(__name__)

DEFAULT_IP_URLS = (
    "https://api.ipify.org",
    "https://ifconfig.me/ip",
    "https://icanhazip.com",
)
DEFAULT_IP_TIMEOUT_SEC = 3.0


async def detect_public_ip(
    *,
    client: httpx.AsyncClient | None = None,
    urls: Sequence[str] = DEFAULT_IP_URLS,
    timeout: float = DEFAULT_IP_TIMEOUT_SEC,
) -> str | None:
    if client is not None:
        return await _detect_with_client(client, urls=urls, timeout=timeout)

    async with httpx.AsyncClient(
        timeout=timeout,
        follow_redirects=True,
    ) as created_client:
        return await _detect_with_client(
            created_client,
            urls=urls,
            timeout=timeout,
        )


async def _detect_with_client(
    client: httpx.AsyncClient,
    *,
    urls: Sequence[str],
    timeout: float,
) -> str | None:
    last_error: Exception | None = None

    for url in urls:
        try:
            response = await client.get(url, timeout=timeout)
        except httpx.HTTPError as exc:
            last_error = exc
            continue

        if response.status_code != 200:
            last_error = RuntimeError(f"HTTP {response.status_code} from {url}")
            continue

        raw_ip = response.text.strip()
        try:
            ip = ipaddress.ip_address(raw_ip)
        except ValueError as exc:
            last_error = exc
            continue

        return str(ip)

    if last_error is not None:
        logger.warning("public IP detection failed: %s", last_error)
    else:
        logger.warning("public IP detection failed: no URLs configured")

    return None


async def report_public_ip(
    *,
    client: httpx.AsyncClient | None = None,
    urls: Sequence[str] = DEFAULT_IP_URLS,
    timeout: float = DEFAULT_IP_TIMEOUT_SEC,
    stream: TextIO | None = None,
) -> str | None:
    public_ip = await detect_public_ip(
        client=client,
        urls=urls,
        timeout=timeout,
    )
    output = stream if stream is not None else sys.stdout
    print(f"public_ip={public_ip or 'unknown'}", file=output, flush=True)
    return public_ip


async def _main() -> None:
    await report_public_ip()


if __name__ == "__main__":
    asyncio.run(_main())
