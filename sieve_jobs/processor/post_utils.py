from __future__ import annotations

from bs4 import BeautifulSoup

PREVIEW_LENGTH = 100


def make_preview(text_html: str, limit: int = PREVIEW_LENGTH) -> str:
    soup = BeautifulSoup(text_html, "html.parser")
    plain_text = soup.get_text(" ", strip=True)
    if len(plain_text) <= limit:
        return plain_text

    return plain_text[: limit - 1].rstrip() + "…"
