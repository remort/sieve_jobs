from __future__ import annotations

import hashlib
import html
import json
from collections.abc import Iterable
from dataclasses import dataclass

from .models import ChannelMessage, InlineButton
from .sanitizer import is_allowed_url, sanitize_html, truncate_html

MAX_MESSAGE_LENGTH = 4096
ORIGINAL_LINK_TEXT = "Оригинал"
ORIGINAL_LINK_SEPARATOR = "\n\n"
CATEGORY_LINE_PREFIX = "Категория: "
TAGS_LINE_PREFIX = "Теги: "

ReplyMarkup = dict[str, list[list[dict[str, str]]]]


class MessagePreparationError(ValueError):
    """Raised when a channel message cannot be prepared for publishing."""


@dataclass(frozen=True, slots=True)
class PreparedMessage:
    source: str
    source_message_id: int
    text: str
    reply_markup: ReplyMarkup | None

    @property
    def content_hash(self) -> str:
        payload = self.text
        if self.reply_markup is not None:
            markup_json = json.dumps(
                self.reply_markup,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            payload = f"{payload}\n{markup_json}"

        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class _SuffixParts:
    html: str
    visible: str
    meta_html: str
    original_link_html: str


def _utf16_length(text: str) -> int:
    return len(text.encode("utf-16-le", errors="surrogatepass")) // 2


def _format_original_link(url: str, label: str) -> str:
    escaped_url = html.escape(url, quote=True)
    escaped_label = html.escape(label, quote=False)
    return f'<a href="{escaped_url}">{escaped_label}</a>'


def build_reply_markup(
    buttons: Iterable[Iterable[InlineButton]],
) -> ReplyMarkup | None:
    keyboard: list[list[dict[str, str]]] = []

    for row in buttons:
        keyboard_row: list[dict[str, str]] = []

        for button in row:
            label = button.text.strip()
            url = button.url.strip()
            if not label or not is_allowed_url(url):
                continue

            keyboard_row.append({"text": label, "url": url})

        if keyboard_row:
            keyboard.append(keyboard_row)

    if not keyboard:
        return None

    return {"inline_keyboard": keyboard}


def _build_meta_lines(category: str | None, tags: str | None) -> list[str]:
    normalized_category = category.strip() if category else None
    normalized_tags = tags.strip() if tags else None

    meta_lines: list[str] = []
    if normalized_category:
        meta_lines.append(f"{CATEGORY_LINE_PREFIX}{normalized_category}")

    if normalized_tags:
        meta_lines.append(f"{TAGS_LINE_PREFIX}{normalized_tags}")

    return meta_lines


def _build_suffix(message: ChannelMessage, meta_lines: list[str]) -> _SuffixParts:
    original_link_label = f"{ORIGINAL_LINK_TEXT} · @{message.source}"
    original_link_html = _format_original_link(
        message.original_url,
        original_link_label,
    )

    if not meta_lines:
        return _SuffixParts(
            html=f"{ORIGINAL_LINK_SEPARATOR}{original_link_html}",
            visible=f"{ORIGINAL_LINK_SEPARATOR}{original_link_label}",
            meta_html="",
            original_link_html=original_link_html,
        )

    meta_visible = "\n".join(meta_lines)
    meta_html = html.escape(meta_visible, quote=False)
    suffix_html = (
        f"{ORIGINAL_LINK_SEPARATOR}{meta_html}"
        f"{ORIGINAL_LINK_SEPARATOR}{original_link_html}"
    )
    suffix_visible = (
        f"{ORIGINAL_LINK_SEPARATOR}{meta_visible}"
        f"{ORIGINAL_LINK_SEPARATOR}{original_link_label}"
    )

    return _SuffixParts(
        html=suffix_html,
        visible=suffix_visible,
        meta_html=meta_html,
        original_link_html=original_link_html,
    )


def _compose_text(body: str, suffix: _SuffixParts) -> str:
    if body:
        return f"{body}{suffix.html}"

    if suffix.meta_html:
        return f"{suffix.meta_html}{ORIGINAL_LINK_SEPARATOR}{suffix.original_link_html}"

    return suffix.original_link_html


def prepare_message(
    message: ChannelMessage,
    *,
    max_length: int = MAX_MESSAGE_LENGTH,
    category: str | None = None,
    tags: str | None = None,
) -> PreparedMessage:
    if not message.is_publishable or message.text_html is None:
        raise MessagePreparationError(
            f"message {message.source}/{message.message_id} has no text to publish"
        )

    meta_lines = _build_meta_lines(category, tags)
    suffix = _build_suffix(message, meta_lines)
    suffix_units = _utf16_length(suffix.visible)

    if max_length <= suffix_units:
        raise ValueError("max_length is too small for the original link")

    body_budget = max_length - suffix_units
    sanitized = sanitize_html(message.text_html).strip()
    body = truncate_html(sanitized, body_budget).rstrip()
    text = _compose_text(body, suffix)
    reply_markup = build_reply_markup(message.buttons)

    return PreparedMessage(
        source=message.source,
        source_message_id=message.message_id,
        text=text,
        reply_markup=reply_markup,
    )
