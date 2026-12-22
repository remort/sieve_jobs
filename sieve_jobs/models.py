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


@dataclass(frozen=True, slots=True)
class ChannelMessage:
    source: str
    message_id: int
    kind: MessageKind
    published_at: datetime | None
    text_html: str | None
    buttons: tuple[ButtonRow, ...] = ()

    @property
    def is_publishable(self) -> bool:
        return self.kind is MessageKind.POST and bool(self.text_html)

    @property
    def original_url(self) -> str:
        return f"https://t.me/{self.source}/{self.message_id}"
