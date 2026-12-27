from __future__ import annotations

from sieve_jobs.publication.fetcher import (
    DEFAULT_USER_AGENT,
    FetchError,
    TelegramWebFetcher,
)
from sieve_jobs.publication.message import (
    MAX_MESSAGE_LENGTH,
    MessagePreparationError,
    PreparedMessage,
    build_reply_markup,
    prepare_message,
)
from sieve_jobs.publication.models import (
    ButtonRow,
    ChannelMessage,
    InlineButton,
    MessageKind,
    make_post_key,
    parse_post_key,
)
from sieve_jobs.publication.parser import parse_channel_page
from sieve_jobs.publication.reader import ChannelReader
from sieve_jobs.publication.storage import (
    VALID_POST_STATUSES,
    ensure_channels,
    fetch_post_fingerprints,
    fetch_vacancies_missing_fingerprint,
    get_channel_states,
    get_post_status,
    init_db,
    update_channel_cursor,
    update_post_fingerprint,
    upsert_published_post,
)

__all__ = [
    "ButtonRow",
    "ChannelMessage",
    "ChannelReader",
    "DEFAULT_USER_AGENT",
    "FetchError",
    "InlineButton",
    "MAX_MESSAGE_LENGTH",
    "MessageKind",
    "MessagePreparationError",
    "PreparedMessage",
    "TelegramWebFetcher",
    "VALID_POST_STATUSES",
    "build_reply_markup",
    "ensure_channels",
    "fetch_post_fingerprints",
    "fetch_vacancies_missing_fingerprint",
    "get_channel_states",
    "get_post_status",
    "init_db",
    "make_post_key",
    "parse_channel_page",
    "parse_post_key",
    "prepare_message",
    "update_channel_cursor",
    "update_post_fingerprint",
    "upsert_published_post",
]
