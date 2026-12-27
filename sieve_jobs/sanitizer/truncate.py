from __future__ import annotations

import html
from dataclasses import dataclass

from sieve_jobs.sanitizer.markup import _Token, _iter_sanitized_tokens


@dataclass(slots=True)
class _TruncateState:
    remaining: int
    parts: list[str]
    open_tags: list[str]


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


def _render_truncated(tokens: list[_Token], max_length: int) -> str:
    if max_length <= 0:
        return ""

    state = _TruncateState(remaining=max_length, parts=[], open_tags=[])
    for token in tokens:
        if state.remaining <= 0:
            break
        if token.visible_text is None:
            _render_markup_token(state, token)
        else:
            _render_text_token(state, token)
    _close_open_tags(state)
    return "".join(state.parts)


def truncate_html(text_html: str, max_length: int) -> str:
    if max_length < 0:
        raise ValueError("max_length must not be negative")

    tokens = list(_iter_sanitized_tokens(text_html))
    return _render_truncated(tokens, max_length)
