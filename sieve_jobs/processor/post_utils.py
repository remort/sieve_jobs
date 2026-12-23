from __future__ import annotations

import hashlib

from bs4 import BeautifulSoup

from ..models import ChannelMessage

PREVIEW_LENGTH = 100


def make_preview(text_html: str, limit: int = PREVIEW_LENGTH) -> str:
    soup = BeautifulSoup(text_html, "html.parser")
    plain_text = soup.get_text(" ", strip=True)
    if len(plain_text) <= limit:
        return plain_text

    return plain_text[: limit - 1].rstrip() + "…"


def fallback_content_hash(message: ChannelMessage) -> str:
    raw_value = f"{message.kind.value}:{message.text_html or ''}"
    return hashlib.sha256(raw_value.encode("utf-8")).hexdigest()
