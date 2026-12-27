from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum


class MessageKind(str, Enum):
    POST = "post"
    SERVICE = "service"
    EMPTY = "empty"


@dataclass(frozen=True, slots=True)
class InlineButton:
    text: str
    url: str


ButtonRow = tuple[InlineButton, ...]


def make_post_key(channel_id: str, channel_message_id: int) -> str:
    return f"{channel_id}/{channel_message_id}"


def parse_post_key(post_key: str) -> tuple[str, int]:
    channel_id, raw_message_id = post_key.rsplit("/", 1)
    return channel_id, int(raw_message_id)


@dataclass(frozen=True, slots=True)
class ChannelMessage:
    channel_id: str
    channel_message_id: int
    kind: MessageKind
    published_at: datetime | None
    text_html: str | None
    buttons: tuple[ButtonRow, ...] = ()

    @property
    def is_publishable(self) -> bool:
        return self.kind is MessageKind.POST and bool(self.text_html)

    @property
    def post_key(self) -> str:
        return make_post_key(self.channel_id, self.channel_message_id)

    @property
    def original_url(self) -> str:
        return f"https://t.me/{self.channel_id}/{self.channel_message_id}"
