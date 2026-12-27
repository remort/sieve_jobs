from __future__ import annotations

import html
from collections.abc import Iterator
from dataclasses import dataclass

from bs4 import BeautifulSoup, Comment, NavigableString, Tag

from sieve_jobs.sanitizer.url import is_allowed_url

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
VOID_TEXT_BREAK_TAG = "br"
EMOJI_TAG = "tg-emoji"


@dataclass(frozen=True, slots=True)
class _Token:
    html_value: str
    visible_text: str | None = None
    tag: str | None = None
    is_closing: bool = False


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
        if isinstance(child, Tag):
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
        text = _plain_text(element)
        if text:
            yield _text_token(text)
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
    return "".join(
        token.html_value for token in _iter_sanitized_tokens(raw_html)
    )
