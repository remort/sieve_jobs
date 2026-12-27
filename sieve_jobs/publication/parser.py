from __future__ import annotations

import logging
from datetime import datetime

from bs4 import BeautifulSoup, Tag

from sieve_jobs.publication.models import ButtonRow, ChannelMessage, InlineButton, MessageKind

logger = logging.getLogger(__name__)


def _parse_data_post(raw_value: object) -> tuple[str, int] | None:
    if not isinstance(raw_value, str) or "/" not in raw_value:
        return None

    raw_channel, raw_id = raw_value.rsplit("/", 1)
    channel_id = raw_channel.strip()
    raw_id = raw_id.strip()

    if not channel_id or not raw_id:
        return None

    try:
        channel_message_id = int(raw_id)
    except ValueError:
        logger.warning("skipping message with invalid data-post: %r", raw_value)
        return None

    if channel_message_id <= 0:
        logger.warning("skipping message with non-positive id: %r", raw_value)
        return None

    return channel_id, channel_message_id


def _parse_published_at(element: Tag) -> datetime | None:
    time_element = element.select_one(".tgme_widget_message_date time[datetime]")
    if time_element is None:
        time_element = element.select_one("time[datetime]")

    if time_element is None:
        return None

    raw_value = time_element.get("datetime")
    if not isinstance(raw_value, str) or not raw_value.strip():
        return None

    try:
        return datetime.fromisoformat(raw_value)
    except ValueError:
        return None


def _parse_buttons(element: Tag) -> tuple[ButtonRow, ...]:
    keyboard = element.select_one(".tgme_widget_message_inline_keyboard")
    if keyboard is None:
        return ()

    rows: list[ButtonRow] = []

    for row_element in keyboard.select(".tgme_widget_message_inline_row"):
        buttons: list[InlineButton] = []

        for link in row_element.select("a.tgme_widget_message_inline_button"):
            raw_url = link.get("href")
            label_element = link.select_one(
                ".tgme_widget_message_inline_button_text"
            )

            if label_element is not None:
                label = label_element.get_text(" ", strip=True)
            else:
                label = link.get_text(" ", strip=True)

            if not label or not isinstance(raw_url, str) or not raw_url.strip():
                continue

            buttons.append(InlineButton(text=label, url=raw_url.strip()))

        if buttons:
            rows.append(tuple(buttons))

    return tuple(rows)


def _parse_message(element: Tag) -> ChannelMessage | None:
    parsed_post = _parse_data_post(element.get("data-post"))
    if parsed_post is None:
        return None

    channel_id, channel_message_id = parsed_post
    published_at = _parse_published_at(element)
    buttons = _parse_buttons(element)
    classes = element.get("class") or []

    if "service_message" in classes:
        return ChannelMessage(
            channel_id=channel_id,
            channel_message_id=channel_message_id,
            kind=MessageKind.SERVICE,
            published_at=published_at,
            text_html=None,
            buttons=buttons,
        )

    text_element = element.select_one(".tgme_widget_message_text")
    if text_element is None or not text_element.get_text(strip=True):
        return ChannelMessage(
            channel_id=channel_id,
            channel_message_id=channel_message_id,
            kind=MessageKind.EMPTY,
            published_at=published_at,
            text_html=None,
            buttons=buttons,
        )

    return ChannelMessage(
        channel_id=channel_id,
        channel_message_id=channel_message_id,
        kind=MessageKind.POST,
        published_at=published_at,
        text_html=text_element.decode_contents().strip(),
        buttons=buttons,
    )


def parse_channel_page(html: str) -> list[ChannelMessage]:
    soup = BeautifulSoup(html, "html.parser")
    messages: list[ChannelMessage] = []

    for element in soup.select("div.tgme_widget_message[data-post]"):
        message = _parse_message(element)
        if message is not None:
            messages.append(message)

    return messages
