from __future__ import annotations

import hashlib
import logging
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from bs4 import BeautifulSoup

from .bot_api import BotApiError, TelegramBotClient
from .config import Config
from .db import (
    ensure_sources,
    get_post_status,
    update_source_cursor,
    upsert_published_post,
    utc_now_iso,
)
from .fetcher import FetchError
from .filtering import (
    ClassificationError,
    ClassificationResult,
    GroqClassifier,
)
from .message import prepare_message
from .models import ChannelMessage
from .reader import ChannelReader

logger = logging.getLogger(__name__)

PREVIEW_LENGTH = 100
ALREADY_PROCESSED_STATUSES = frozenset({"sent", "skipped"})


@dataclass(frozen=True, slots=True)
class PlannedPost:
    source: str
    message_id: int
    preview: str


@dataclass(frozen=True, slots=True)
class FilteredPost:
    source: str
    message_id: int
    category: str
    confidence: float
    reason: str


@dataclass(slots=True)
class SourceResult:
    source: str
    published: int = 0
    planned: int = 0
    skipped: int = 0
    failed: int = 0
    filtered: int = 0
    initialized_id: int | None = None
    error: str | None = None
    planned_posts: list[PlannedPost] = field(default_factory=list)
    filtered_posts: list[FilteredPost] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.error is None and self.failed == 0


@dataclass(frozen=True, slots=True)
class PassResult:
    source_results: tuple[SourceResult, ...]
    dry_run: bool = False

    @property
    def ok(self) -> bool:
        return all(result.ok for result in self.source_results)

    @property
    def published(self) -> int:
        return sum(result.published for result in self.source_results)

    @property
    def planned(self) -> int:
        return sum(result.planned for result in self.source_results)

    @property
    def skipped(self) -> int:
        return sum(result.skipped for result in self.source_results)

    @property
    def failed(self) -> int:
        return sum(result.failed for result in self.source_results)

    @property
    def filtered(self) -> int:
        return sum(result.filtered for result in self.source_results)


def _make_preview(text_html: str, limit: int = PREVIEW_LENGTH) -> str:
    soup = BeautifulSoup(text_html, "html.parser")
    plain_text = soup.get_text(" ", strip=True)
    if len(plain_text) <= limit:
        return plain_text

    return plain_text[: limit - 1].rstrip() + "…"


def _fallback_content_hash(message: ChannelMessage) -> str:
    raw_value = f"{message.kind.value}:{message.text_html or ''}"
    return hashlib.sha256(raw_value.encode("utf-8")).hexdigest()


def _classification_log_fields(
    classification: ClassificationResult | None,
    *,
    reason: str | None = None,
) -> str:
    if classification is None:
        log_reason = reason if reason is not None else "none"
        return f"category=none confidence=none reason={log_reason!r}"

    log_reason = reason if reason is not None else classification.reason
    return (
        f"category={classification.category} "
        f"confidence={classification.confidence:.2f} "
        f"reason={log_reason!r}"
    )


def _advance_cursor(
    connection: sqlite3.Connection,
    source: str,
    current_cursor: int,
    message_id: int,
) -> int:
    new_cursor = max(current_cursor, message_id)
    if new_cursor <= current_cursor:
        return current_cursor

    update_source_cursor(connection, source, new_cursor)
    return new_cursor


def _fetch_new_messages(
    reader: ChannelReader,
    username: str,
    cursor: int,
) -> list[ChannelMessage]:
    by_id: dict[int, ChannelMessage] = {}

    for page in reader.iter_history(username):
        if not page:
            break

        reached_cursor = False
        for message in page:
            if message.message_id <= cursor:
                reached_cursor = True
                continue

            by_id.setdefault(message.message_id, message)

        if reached_cursor:
            break

    return [by_id[message_id] for message_id in sorted(by_id)]


def _fetch_backfill_messages(
    reader: ChannelReader,
    username: str,
    count: int,
) -> list[ChannelMessage]:
    all_messages: dict[int, ChannelMessage] = {}
    publishable_ids: set[int] = set()

    for page in reader.iter_history(username):
        if not page:
            break

        for message in page:
            all_messages[message.message_id] = message
            if message.is_publishable:
                publishable_ids.add(message.message_id)

        if len(publishable_ids) >= count:
            break

    if not all_messages:
        return []

    if publishable_ids:
        selected_ids = set(sorted(publishable_ids, reverse=True)[:count])
        min_selected_id = min(selected_ids)
        window = [
            message
            for message in all_messages.values()
            if message.message_id >= min_selected_id
        ]
    else:
        window = list(all_messages.values())

    return sorted(window, key=lambda message: message.message_id)


def _process_messages(
    connection: sqlite3.Connection,
    *,
    source: str,
    messages: list[ChannelMessage],
    cursor: int,
    dry_run: bool,
    publisher: TelegramBotClient | None,
    target_channel: str,
    filter_mode: str,
    classifier: GroqClassifier | None,
    result: SourceResult,
) -> int:
    current_cursor = cursor

    for message in messages:
        existing_status = get_post_status(connection, source, message.message_id)
        if existing_status in ALREADY_PROCESSED_STATUSES:
            result.skipped += 1
            logger.info(
                "source=%s id=%s result=skipped reason=already_%s",
                source,
                message.message_id,
                existing_status,
            )

            if not dry_run and message.message_id > current_cursor:
                with connection:
                    new_cursor = _advance_cursor(
                        connection,
                        source,
                        current_cursor,
                        message.message_id,
                    )
                current_cursor = new_cursor
            continue

        if not message.is_publishable:
            result.skipped += 1
            logger.info(
                "source=%s id=%s result=skipped reason=%s_message",
                source,
                message.message_id,
                message.kind.value,
            )

            if not dry_run:
                timestamp = utc_now_iso()
                with connection:
                    upsert_published_post(
                        connection,
                        source=source,
                        source_message_id=message.message_id,
                        content_hash=_fallback_content_hash(message),
                        status="skipped",
                        error=f"{message.kind.value} message",
                        created_at=timestamp,
                    )
                    new_cursor = _advance_cursor(
                        connection,
                        source,
                        current_cursor,
                        message.message_id,
                    )
                current_cursor = new_cursor
            continue

        classification: ClassificationResult | None = None
        classification_error: str | None = None

        if filter_mode != "off":
            if classifier is None:
                raise RuntimeError(
                    "classifier is required when filter_mode is not off"
                )

            try:
                classification = classifier.classify(message.text_html or "")
            except ClassificationError as exc:
                classification_error = str(exc)

        if classification_error is not None and filter_mode == "enforce":
            result.failed += 1
            result.error = classification_error
            logger.error(
                "source=%s id=%s %s result=failed",
                source,
                message.message_id,
                _classification_log_fields(None, reason=classification_error),
            )

            if not dry_run:
                with connection:
                    upsert_published_post(
                        connection,
                        source=source,
                        source_message_id=message.message_id,
                        content_hash=_fallback_content_hash(message),
                        status="failed",
                        error=classification_error,
                        created_at=utc_now_iso(),
                    )
            break

        if classification_error is not None:
            logger.warning(
                "source=%s id=%s %s result=published",
                source,
                message.message_id,
                _classification_log_fields(None, reason=classification_error),
            )

        category = classification.category if classification is not None else None

        try:
            prepared = prepare_message(message, category=category)
        except ValueError as exc:
            error_text = str(exc)
            result.failed += 1
            result.error = error_text
            logger.error(
                "source=%s id=%s %s result=failed",
                source,
                message.message_id,
                _classification_log_fields(None, reason=error_text),
            )

            if not dry_run:
                with connection:
                    upsert_published_post(
                        connection,
                        source=source,
                        source_message_id=message.message_id,
                        content_hash=_fallback_content_hash(message),
                        status="failed",
                        error=error_text,
                        created_at=utc_now_iso(),
                    )
            break

        if (
            filter_mode == "enforce"
            and classification is not None
            and classification.should_filter()
        ):
            filter_reason = classification.reason or (
                f"filtered as {classification.category}"
            )
            result.filtered += 1
            result.skipped += 1
            logger.info(
                "source=%s id=%s %s result=filtered",
                source,
                message.message_id,
                _classification_log_fields(classification, reason=filter_reason),
            )

            if dry_run:
                result.filtered_posts.append(
                    FilteredPost(
                        source=source,
                        message_id=message.message_id,
                        category=classification.category,
                        confidence=classification.confidence,
                        reason=filter_reason,
                    )
                )
                continue

            with connection:
                upsert_published_post(
                    connection,
                    source=source,
                    source_message_id=message.message_id,
                    content_hash=prepared.content_hash,
                    status="skipped",
                    error=filter_reason,
                    filter_category=classification.category,
                    created_at=utc_now_iso(),
                )
                new_cursor = _advance_cursor(
                    connection,
                    source,
                    current_cursor,
                    message.message_id,
                )
            current_cursor = new_cursor
            continue

        if dry_run:
            preview = _make_preview(prepared.text)
            result.planned += 1
            result.planned_posts.append(
                PlannedPost(
                    source=source,
                    message_id=message.message_id,
                    preview=preview,
                )
            )
            logger.info(
                "source=%s id=%s %s result=dry_run_publish preview=%r",
                source,
                message.message_id,
                _classification_log_fields(classification),
                preview,
            )
            continue

        if publisher is None:
            raise RuntimeError("publisher is required when dry_run is disabled")

        filter_category = (
            classification.category if classification is not None else None
        )

        try:
            target_message_id = publisher.send_message(
                target_channel,
                prepared.text,
                prepared.reply_markup,
            )
        except BotApiError as exc:
            error_text = str(exc)
            result.failed += 1
            result.error = error_text
            logger.error(
                "source=%s id=%s %s result=failed",
                source,
                message.message_id,
                _classification_log_fields(classification, reason=error_text),
            )
            with connection:
                upsert_published_post(
                    connection,
                    source=source,
                    source_message_id=message.message_id,
                    content_hash=prepared.content_hash,
                    status="failed",
                    error=error_text,
                    filter_category=filter_category,
                    created_at=utc_now_iso(),
                )
            break

        timestamp = utc_now_iso()
        with connection:
            upsert_published_post(
                connection,
                source=source,
                source_message_id=message.message_id,
                content_hash=prepared.content_hash,
                status="sent",
                target_message_id=target_message_id,
                filter_category=filter_category,
                created_at=timestamp,
                published_at=timestamp,
            )
            new_cursor = _advance_cursor(
                connection,
                source,
                current_cursor,
                message.message_id,
            )
        current_cursor = new_cursor
        result.published += 1
        logger.info(
            "source=%s id=%s %s result=published target_message_id=%s",
            source,
            message.message_id,
            _classification_log_fields(classification),
            target_message_id,
        )

    return current_cursor


def _run_initial_new_only(
    connection: sqlite3.Connection,
    reader: ChannelReader,
    source: str,
    *,
    dry_run: bool,
    result: SourceResult,
) -> None:
    page = reader.fetch_page(source)
    if not page:
        logger.info("source=%s result=no_messages", source)
        return

    max_id = max(message.message_id for message in page)
    result.initialized_id = max_id

    if dry_run:
        logger.info(
            "source=%s result=dry_run_initial_new_only last_seen_id=%s",
            source,
            max_id,
        )
        return

    with connection:
        update_source_cursor(connection, source, max_id)
    logger.info(
        "source=%s result=initialized_new_only last_seen_id=%s",
        source,
        max_id,
    )


def _process_source(
    connection: sqlite3.Connection,
    config: Config,
    reader: ChannelReader,
    publisher: TelegramBotClient | None,
    classifier: GroqClassifier | None,
    source: str,
    cursor: int,
    *,
    dry_run: bool,
    force_backfill: bool,
    result: SourceResult,
) -> None:
    use_backfill = force_backfill or (
        cursor == 0 and config.initial_mode == "backfill"
    )
    if use_backfill:
        if config.backfill_posts <= 0:
            raise ValueError("backfill_posts must be greater than zero for backfill")

        messages = _fetch_backfill_messages(reader, source, config.backfill_posts)
        if not messages:
            logger.info("source=%s result=no_messages", source)
            return

        _process_messages(
            connection,
            source=source,
            messages=messages,
            cursor=cursor,
            dry_run=dry_run,
            publisher=publisher,
            target_channel=config.target_channel,
            filter_mode=config.filter_mode,
            classifier=classifier,
            result=result,
        )
        return

    if cursor == 0:
        _run_initial_new_only(
            connection,
            reader,
            source,
            dry_run=dry_run,
            result=result,
        )
        return

    messages = _fetch_new_messages(reader, source, cursor)
    if not messages:
        logger.info(
            "source=%s result=no_new_posts last_seen_id=%s",
            source,
            cursor,
        )
        return

    _process_messages(
        connection,
        source=source,
        messages=messages,
        cursor=cursor,
        dry_run=dry_run,
        publisher=publisher,
        target_channel=config.target_channel,
        filter_mode=config.filter_mode,
        classifier=classifier,
        result=result,
    )


def process_pass(
    *,
    connection: sqlite3.Connection,
    config: Config,
    reader: ChannelReader,
    publisher: TelegramBotClient | None,
    classifier: GroqClassifier | None = None,
    dry_run: bool = False,
    force_backfill: bool = False,
) -> PassResult:
    if config.filter_mode not in ("off", "shadow", "enforce"):
        raise ValueError(f"invalid filter_mode: {config.filter_mode!r}")
    if config.filter_mode != "off" and classifier is None:
        raise ValueError("classifier is required when filter_mode is not off")

    states = ensure_sources(
        connection,
        (source.username for source in config.sources),
    )
    results: list[SourceResult] = []

    for source_config in config.sources:
        source = source_config.username
        result = SourceResult(source=source)
        cursor = states.get(source, 0)

        try:
            _process_source(
                connection,
                config,
                reader,
                publisher,
                classifier,
                source,
                cursor,
                dry_run=dry_run,
                force_backfill=force_backfill,
                result=result,
            )
        except FetchError as exc:
            error_text = str(exc)
            result.error = error_text
            logger.error(
                "source=%s result=failed error=%s",
                source,
                error_text,
            )
        except BotApiError as exc:
            error_text = str(exc)
            result.error = error_text
            logger.error(
                "source=%s result=failed error=%s",
                source,
                error_text,
            )
        except Exception as exc:
            result.error = str(exc)
            logger.exception(
                "source=%s result=failed error=%s",
                source,
                exc,
            )

        results.append(result)

    return PassResult(
        source_results=tuple(results),
        dry_run=dry_run,
    )


def run_poll(
    *,
    connection: sqlite3.Connection,
    config: Config,
    reader: ChannelReader,
    publisher: TelegramBotClient | None,
    classifier: GroqClassifier | None = None,
    dry_run: bool = False,
    force_backfill: bool = False,
    sleep: Callable[[float], None] = time.sleep,
    on_pass: Callable[[PassResult], None] | None = None,
) -> None:
    while True:
        result = process_pass(
            connection=connection,
            config=config,
            reader=reader,
            publisher=publisher,
            classifier=classifier,
            dry_run=dry_run,
            force_backfill=force_backfill,
        )
        if on_pass is not None:
            on_pass(result)

        sleep(config.poll_interval_sec)
