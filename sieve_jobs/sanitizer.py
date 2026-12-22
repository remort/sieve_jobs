from __future__ import annotations

import html
from collections.abc import Iterator
from dataclasses import dataclass
from urllib.parse import urlsplit

from bs4 import BeautifulSoup, Comment, NavigableString, Tag

ALLOWED_TAGS = frozenset(
    {
        "b",
        "strong",
        "i",
        "em",
        "u",
        "s",
        "code",
        "pre",
        "a",
        "blockquote",
        "tg-spoiler",
    }
)
DROPPED_TAGS = frozenset({"script", "style", "iframe", "object", "embed"})
ALLOWED_URL_SCHEMES = frozenset({"http", "https", "tg"})
VOID_TEXT_BREAK_TAG = "br"
EMOJI_TAG = "tg-emoji"


@dataclass(frozen=True, slots=True)
class _Token:
    html_value: str
    visible_text: str | None = None
    tag: str | None = None
    is_closing: bool = False


def is_allowed_url(raw_url: object) -> bool:
    if not isinstance(raw_url, str):
        return False

    url = raw_url.strip()
    if not url:
        return False

    if any(char.isspace() or ord(char) < 0x20 or ord(char) == 0x7F for char in url):
        return False

    try:
        parsed = urlsplit(url)
    except ValueError:
        return False

    scheme = parsed.scheme.lower()
    if scheme not in ALLOWED_URL_SCHEMES:
        return False
    if scheme == "tg":
        return bool(parsed.netloc or parsed.path)

    return bool(parsed.netloc)


def _utf16_length(text: str) -> int:
    return len(text.encode("utf-16-le", errors="surrogatepass")) // 2


def _take_prefix(text: str, max_units: int) -> str:
    parts: list[str] = []
    used = 0

    for char in text:
        char_units = _utf16_length(char)
        if used + char_units > max_units:
            break

        parts.append(char)
        used += char_units

    return "".join(parts)


def _plain_text(element: Tag) -> str:
    parts: list[str] = []

    for child in element.children:
        if isinstance(child, Comment):
            continue
        if isinstance(child, NavigableString):
            parts.append(str(child))
            continue
        if not isinstance(child, Tag):
            continue
        if child.name.lower() == VOID_TEXT_BREAK_TAG:
            parts.append("\n")
        else:
            parts.append(_plain_text(child))

    return "".join(parts)


def _element_classes(element: Tag) -> list[str]:
    classes = element.get("class")
    if isinstance(classes, str):
        return classes.split()
    if isinstance(classes, list):
        return [str(item) for item in classes]

    return []


def _text_token(text: str) -> _Token:
    return _Token(
        html_value=html.escape(text, quote=False),
        visible_text=text,
    )


def _iter_tokens(element: Tag, *, in_link: bool = False) -> Iterator[_Token]:
    for child in element.children:
        if isinstance(child, Comment):
            continue
        if isinstance(child, NavigableString):
            text = str(child)
            if text:
                yield _text_token(text)
            continue
        if not isinstance(child, Tag):
            continue

        name = child.name.lower()
        if name in DROPPED_TAGS:
            continue
        if name == VOID_TEXT_BREAK_TAG:
            yield _Token(html_value="\n", visible_text="\n")
            continue
        if name == EMOJI_TAG:
            yield from _iter_tokens(child, in_link=in_link)
            continue

        classes = _element_classes(child)
        if "emoji" in classes:
            text = _plain_text(child)
            if text:
                yield _text_token(text)
            continue

        if name in {"code", "pre"}:
            text = _plain_text(child)
            yield _Token(html_value=f"<{name}>", tag=name)
            if text:
                yield _text_token(text)
            yield _Token(html_value=f"</{name}>", tag=name, is_closing=True)
            continue

        if name == "a":
            raw_href = child.get("href")
            href = raw_href.strip() if isinstance(raw_href, str) else ""
            if not in_link and is_allowed_url(href):
                escaped_href = html.escape(href, quote=True)
                yield _Token(html_value=f'<a href="{escaped_href}">', tag="a")
                yield from _iter_tokens(child, in_link=True)
                yield _Token(html_value="</a>", tag="a", is_closing=True)
            else:
                yield from _iter_tokens(child, in_link=in_link)
            continue

        if name == "span" and "tg-spoiler" in classes:
            name = "tg-spoiler"

        if name in ALLOWED_TAGS:
            yield _Token(html_value=f"<{name}>", tag=name)
            yield from _iter_tokens(child, in_link=in_link)
            yield _Token(html_value=f"</{name}>", tag=name, is_closing=True)
            continue

        yield from _iter_tokens(child, in_link=in_link)


def _iter_sanitized_tokens(raw_html: str) -> Iterator[_Token]:
    soup = BeautifulSoup(raw_html, "html.parser")
    yield from _iter_tokens(soup)


def sanitize_html(raw_html: str) -> str:
    tokens = _iter_sanitized_tokens(raw_html)
    return "".join(token.html_value for token in tokens)


def _render_truncated(tokens: list[_Token], max_length: int) -> str:
    if max_length <= 0:
        return ""

    remaining = max_length
    parts: list[str] = []
    open_tags: list[str] = []

    for token in tokens:
        if remaining <= 0:
            break

        if token.visible_text is None:
            parts.append(token.html_value)
            if token.tag is None:
                continue

            if token.is_closing:
                if open_tags:
                    open_tags.pop()
            else:
                open_tags.append(token.tag)
            continue

        units = _utf16_length(token.visible_text)
        if units <= remaining:
            parts.append(token.html_value)
            remaining -= units
            continue

        prefix = _take_prefix(token.visible_text, remaining)
        if prefix:
            parts.append(html.escape(prefix, quote=False))
        remaining = 0
        break

    for tag in reversed(open_tags):
        parts.append(f"</{tag}>")

    return "".join(parts)


def truncate_html(text_html: str, max_length: int) -> str:
    if max_length < 0:
        raise ValueError("max_length must not be negative")

    tokens = list(_iter_sanitized_tokens(text_html))
    return _render_truncated(tokens, max_length)
