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


def prepare_message(
    message: ChannelMessage,
    *,
    max_length: int = MAX_MESSAGE_LENGTH,
    category: str | None = None,
) -> PreparedMessage:
    if not message.is_publishable or message.text_html is None:
        raise MessagePreparationError(
            f"message {message.source}/{message.message_id} has no text to publish"
        )

    original_link_label = f"{ORIGINAL_LINK_TEXT} · @{message.source}"
    original_link_html = _format_original_link(
        message.original_url,
        original_link_label,
    )
    normalized_category = category.strip() if category else None

    if normalized_category:
        category_line = f"{CATEGORY_LINE_PREFIX}{normalized_category}"
        category_html = html.escape(category_line, quote=False)
        suffix_html = (
            f"{ORIGINAL_LINK_SEPARATOR}{category_html}"
            f"{ORIGINAL_LINK_SEPARATOR}{original_link_html}"
        )
        suffix_visible = (
            f"{ORIGINAL_LINK_SEPARATOR}{category_line}"
            f"{ORIGINAL_LINK_SEPARATOR}{original_link_label}"
        )
    else:
        category_html = ""
        suffix_html = f"{ORIGINAL_LINK_SEPARATOR}{original_link_html}"
        suffix_visible = f"{ORIGINAL_LINK_SEPARATOR}{original_link_label}"

    suffix_units = _utf16_length(suffix_visible)

    if max_length <= suffix_units:
        raise ValueError("max_length is too small for the original link")

    body_budget = max_length - suffix_units
    sanitized = sanitize_html(message.text_html).strip()
    body = truncate_html(sanitized, body_budget).rstrip()

    if body:
        text = f"{body}{suffix_html}"
    elif normalized_category:
        text = f"{category_html}{ORIGINAL_LINK_SEPARATOR}{original_link_html}"
    else:
        text = original_link_html

    reply_markup = build_reply_markup(message.buttons)

    return PreparedMessage(
        source=message.source,
        source_message_id=message.message_id,
        text=text,
        reply_markup=reply_markup,
    )
