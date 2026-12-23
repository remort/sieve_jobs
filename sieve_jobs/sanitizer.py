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


@dataclass(slots=True)
class _TruncateState:
    remaining: int
    parts: list[str]
    open_tags: list[str]


def is_allowed_url(raw_url: object) -> bool:
    if not isinstance(raw_url, str):
        return False

    url = raw_url.strip()
    if not url:
        return False

    has_invalid_char = any(
        char.isspace() or ord(char) < 0x20 or ord(char) == 0x7F
        for char in url
    )
    if has_invalid_char:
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
        yield from _iter_child_tokens(child, in_link=in_link)


def _iter_child_tokens(child: object, *, in_link: bool) -> Iterator[_Token]:
    if isinstance(child, Comment):
        return

    if isinstance(child, NavigableString):
        text = str(child)
        if text:
            yield _text_token(text)
        return

    if not isinstance(child, Tag):
        return

    yield from _iter_tag_tokens(child, in_link=in_link)


def _iter_tag_tokens(element: Tag, *, in_link: bool) -> Iterator[_Token]:
    name = element.name.lower()
    if name in DROPPED_TAGS:
        return

    if name == VOID_TEXT_BREAK_TAG:
        yield _Token(html_value="\n", visible_text="\n")
        return

    if name == EMOJI_TAG:
        yield from _iter_tokens(element, in_link=in_link)
        return

    classes = _element_classes(element)
    if "emoji" in classes:
        yield from _iter_plain_text_tokens(element)
        return

    if name in {"code", "pre"}:
        yield from _iter_code_tokens(element, name)
        return

    if name == "a":
        yield from _iter_link_tokens(element, in_link=in_link)
        return

    if name == "span" and "tg-spoiler" in classes:
        name = "tg-spoiler"

    if name in ALLOWED_TAGS:
        yield from _iter_wrapped_tokens(element, name, in_link=in_link)
        return

    yield from _iter_tokens(element, in_link=in_link)


def _iter_plain_text_tokens(element: Tag) -> Iterator[_Token]:
    text = _plain_text(element)
    if text:
        yield _text_token(text)


def _iter_code_tokens(element: Tag, name: str) -> Iterator[_Token]:
    text = _plain_text(element)
    yield _Token(html_value=f"<{name}>", tag=name)

    if text:
        yield _text_token(text)

    yield _Token(html_value=f"</{name}>", tag=name, is_closing=True)


def _iter_link_tokens(element: Tag, *, in_link: bool) -> Iterator[_Token]:
    raw_href = element.get("href")
    href = raw_href.strip() if isinstance(raw_href, str) else ""

    if in_link or not is_allowed_url(href):
        yield from _iter_tokens(element, in_link=in_link)
        return

    escaped_href = html.escape(href, quote=True)
    yield _Token(html_value=f'<a href="{escaped_href}">', tag="a")
    yield from _iter_tokens(element, in_link=True)
    yield _Token(html_value="</a>", tag="a", is_closing=True)


def _iter_wrapped_tokens(
    element: Tag,
    name: str,
    *,
    in_link: bool,
) -> Iterator[_Token]:
    yield _Token(html_value=f"<{name}>", tag=name)
    yield from _iter_tokens(element, in_link=in_link)
    yield _Token(html_value=f"</{name}>", tag=name, is_closing=True)


def _iter_sanitized_tokens(raw_html: str) -> Iterator[_Token]:
    soup = BeautifulSoup(raw_html, "html.parser")
    yield from _iter_tokens(soup)


def sanitize_html(raw_html: str) -> str:
    tokens = _iter_sanitized_tokens(raw_html)
    return "".join(token.html_value for token in tokens)


def _render_truncated(tokens: list[_Token], max_length: int) -> str:
    if max_length <= 0:
        return ""

    state = _TruncateState(remaining=max_length, parts=[], open_tags=[])

    for token in tokens:
        if state.remaining <= 0:
            break

        if token.visible_text is None:
            _render_markup_token(state, token)
            continue

        _render_text_token(state, token)

    _close_open_tags(state)

    return "".join(state.parts)


def _render_markup_token(state: _TruncateState, token: _Token) -> None:
    state.parts.append(token.html_value)
    if token.tag is None:
        return

    if token.is_closing:
        if state.open_tags:
            state.open_tags.pop()
        return

    state.open_tags.append(token.tag)


def _render_text_token(state: _TruncateState, token: _Token) -> None:
    visible_text = token.visible_text
    if visible_text is None:
        return

    units = _utf16_length(visible_text)
    if units <= state.remaining:
        state.parts.append(token.html_value)
        state.remaining -= units
        return

    prefix = _take_prefix(visible_text, state.remaining)
    if prefix:
        state.parts.append(html.escape(prefix, quote=False))
    state.remaining = 0


def _close_open_tags(state: _TruncateState) -> None:
    for tag in reversed(state.open_tags):
        state.parts.append(f"</{tag}>")


def truncate_html(text_html: str, max_length: int) -> str:
    if max_length < 0:
        raise ValueError("max_length must not be negative")

    tokens = list(_iter_sanitized_tokens(text_html))
    return _render_truncated(tokens, max_length)
