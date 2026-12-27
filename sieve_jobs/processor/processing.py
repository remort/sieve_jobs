from __future__ import annotations

from dataclasses import dataclass

from sieve_jobs.telegram import BotApiError, TelegramBotClient
from sieve_jobs.database import Database, utc_now_iso
from sieve_jobs.publication.storage import fetch_post_fingerprints, get_post_status, upsert_published_post
from sieve_jobs.dedup import (
    DedupFingerprint,
    DuplicateMatch,
    build_fingerprint,
    find_duplicate,
)
from sieve_jobs.filtering import (
    ClassificationError,
    ClassificationResult,
    Classifier,
    TagClassificationResult,
)
from sieve_jobs.publication.message import PreparedMessage, prepare_message
from sieve_jobs.publication.models import ChannelMessage
from sieve_jobs.personal import enqueue_post
from sieve_jobs.processor.cursor import advance_cursor
from sieve_jobs.processor.log_fields import classification_log_fields, logger, tags_log_fields
from sieve_jobs.processor.models import ChannelResult, FilteredPost, PlannedPost
from sieve_jobs.processor.post_utils import make_preview

ALREADY_PROCESSED_STATUSES = frozenset({"sent", "skipped"})


@dataclass(frozen=True, slots=True)
class ClassificationOutcome:
    result: ClassificationResult | None = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class TagOutcome:
    tags: str | None = None
    result: TagClassificationResult | None = None
    error: str | None = None
    matches_target: bool | None = None
    confident_tags: tuple[str, ...] = ()


def _classification_category(
    classification: ClassificationOutcome,
) -> str | None:
    if classification.result is None:
        return None

    return classification.result.category


def _fingerprint_fields(
    category: str | None,
    fingerprint: DedupFingerprint | None,
) -> dict[str, str | int]:
    if category != "vacancy" or fingerprint is None:
        return {}
    return {
        "simhash": fingerprint.simhash,
        "text_length": fingerprint.text_length,
    }


@dataclass(slots=True)
class MessageProcessor:
    connection: Database
    channel_id: str
    dry_run: bool
    publisher: TelegramBotClient | None
    target_channel: str
    classifier: Classifier | None
    target_channel_tags: tuple[str, ...]
    tag_threshold: float
    dedup_max_hamming: int
    dedup_threshold: float
    result: ChannelResult
    current_cursor: int
    personal_deliveries_enabled: bool = False
    available_tags: tuple[str, ...] = ()

    async def process(self, messages: list[ChannelMessage]) -> int:
        for message in messages:
            should_stop = await self._process_message(message)
            if should_stop:
                break

        return self.current_cursor

    async def _process_message(self, message: ChannelMessage) -> bool:
        existing_status = await get_post_status(
            self.connection,
            message.post_key,
        )
        if existing_status in ALREADY_PROCESSED_STATUSES:
            await self._handle_already_processed(message, existing_status)
            return False

        if not message.is_publishable:
            await self._handle_unpublishable(message)
            return False

        fingerprint = build_fingerprint(message.text_html or "")
        duplicate = await self._find_duplicate(message, fingerprint)
        if duplicate is not None:
            await self._handle_duplicate(message, fingerprint, duplicate)
            return False

        return await self._handle_publishable(message, fingerprint)

    async def _find_duplicate(
        self,
        message: ChannelMessage,
        fingerprint: DedupFingerprint | None,
    ) -> DuplicateMatch | None:
        if fingerprint is None:
            return None

        records = [
            record
            for record in await fetch_post_fingerprints(self.connection)
            if record.post_key != message.post_key
        ]
        return find_duplicate(
            fingerprint,
            records,
            max_hamming=self.dedup_max_hamming,
            threshold=self.dedup_threshold,
        )

    async def _handle_duplicate(
        self,
        message: ChannelMessage,
        fingerprint: DedupFingerprint | None,
        duplicate: DuplicateMatch,
    ) -> None:
        self.result.skipped += 1
        duplicate_ref = duplicate.post_key
        error_text = f"duplicate of {duplicate_ref}"

        if self.dry_run:
            logger.info(
                "channel_id=%s channel_message_id=%s result=dry_run_skip "
                "reason=duplicate duplicate_of=%s hamming=%s similarity=%.3f",
                self.channel_id,
                message.channel_message_id,
                duplicate_ref,
                duplicate.hamming,
                duplicate.similarity,
            )
            return

        logger.info(
            "channel_id=%s channel_message_id=%s result=skipped "
            "reason=duplicate duplicate_of=%s hamming=%s similarity=%.3f",
            self.channel_id,
            message.channel_message_id,
            duplicate_ref,
            duplicate.hamming,
            duplicate.similarity,
        )
        async with self.connection.transaction() as tx:
            await upsert_published_post(
                tx,
                post_key=message.post_key,
                status="skipped",
                error=error_text,
                filter_category="vacancy",
                created_at=utc_now_iso(),
                **_fingerprint_fields("vacancy", fingerprint),
            )
            new_cursor = await advance_cursor(
                tx,
                self.channel_id,
                self.current_cursor,
                message.channel_message_id,
            )
        self.current_cursor = new_cursor

    async def _handle_already_processed(
        self,
        message: ChannelMessage,
        existing_status: str,
    ) -> None:
        self.result.skipped += 1
        logger.info(
            "channel_id=%s channel_message_id=%s result=skipped reason=already_%s",
            self.channel_id,
            message.channel_message_id,
            existing_status,
        )

        if self.dry_run or message.channel_message_id <= self.current_cursor:
            return

        async with self.connection.transaction() as tx:
            new_cursor = await advance_cursor(
                tx,
                self.channel_id,
                self.current_cursor,
                message.channel_message_id,
            )
        self.current_cursor = new_cursor

    async def _handle_unpublishable(self, message: ChannelMessage) -> None:
        self.result.skipped += 1
        logger.info(
            "channel_id=%s channel_message_id=%s result=skipped reason=%s_message",
            self.channel_id,
            message.channel_message_id,
            message.kind.value,
        )

        if self.dry_run:
            return

        error_text = f"{message.kind.value} message"
        timestamp = utc_now_iso()

        async with self.connection.transaction() as tx:
            await upsert_published_post(
                tx,
                post_key=message.post_key,
                status="skipped",
                error=error_text,
                created_at=timestamp,
            )
            new_cursor = await advance_cursor(
                tx,
                self.channel_id,
                self.current_cursor,
                message.channel_message_id,
            )
        self.current_cursor = new_cursor

    async def _handle_publishable(
        self,
        message: ChannelMessage,
        fingerprint: DedupFingerprint | None,
    ) -> bool:
        classification = await self._classify(message)
        if classification.error is not None:
            await self._handle_classification_error(
                message,
                classification.error,
            )
            return True

        tag_outcome = await self._resolve_tags(message, classification)
        prepared = await self._prepare_message(message, classification, tag_outcome)
        if prepared is None:
            return True

        return await self._handle_ready_message(
            message,
            classification,
            tag_outcome,
            prepared,
            fingerprint,
        )

    async def _handle_ready_message(
        self,
        message: ChannelMessage,
        classification: ClassificationOutcome,
        tag_outcome: TagOutcome,
        prepared: PreparedMessage,
        fingerprint: DedupFingerprint | None,
    ) -> bool:
        if (
            not self.dry_run
            and self.personal_deliveries_enabled
            and _classification_category(classification) == "vacancy"
        ):
            await enqueue_post(
                self.connection,
                post_key=message.post_key,
                message_text=prepared.text,
                reply_markup=prepared.reply_markup,
                tags=tag_outcome.confident_tags,
                allowed_tags=self.available_tags,
            )

        filter_reason = self._get_filter_reason(classification, tag_outcome)
        if filter_reason is not None:
            await self._handle_filtered(
                message,
                classification,
                tag_outcome,
                prepared,
                filter_reason,
                fingerprint,
            )
            return False

        if self.dry_run:
            self._handle_dry_run(message, classification, tag_outcome, prepared)
            return False

        return await self._handle_send(
            message,
            classification,
            tag_outcome,
            prepared,
            fingerprint,
        )

    async def _classify(self, message: ChannelMessage) -> ClassificationOutcome:
        if self.classifier is None:
            raise RuntimeError("classifier is required")

        try:
            result = await self.classifier.classify(message.text_html or "")
        except ClassificationError as exc:
            return ClassificationOutcome(error=str(exc))

        return ClassificationOutcome(result=result)

    async def _handle_classification_error(
        self,
        message: ChannelMessage,
        error_text: str,
    ) -> None:
        self.result.failed += 1
        self.result.error = error_text
        logger.error(
            "channel_id=%s channel_message_id=%s %s result=failed",
            self.channel_id,
            message.channel_message_id,
            classification_log_fields(None, reason=error_text),
        )

        if self.dry_run:
            return

        async with self.connection.transaction() as tx:
            await upsert_published_post(
                tx,
                post_key=message.post_key,
                status="failed",
                error=error_text,
                created_at=utc_now_iso(),
            )

    async def _resolve_tags(
        self,
        message: ChannelMessage,
        classification: ClassificationOutcome,
    ) -> TagOutcome:
        if not self._should_classify_tags(classification.result):
            return TagOutcome()

        if self.classifier is None:
            raise RuntimeError("classifier is required for tag classification")

        try:
            tag_result = await self.classifier.classify_tags(message.text_html or "")
        except ClassificationError as exc:
            return self._handle_tag_error(
                message,
                classification,
                str(exc),
            )

        return self._build_tag_outcome(tag_result)

    def _handle_tag_error(
        self,
        message: ChannelMessage,
        classification: ClassificationOutcome,
        error_text: str,
    ) -> TagOutcome:
        logger.warning(
            "channel_id=%s channel_message_id=%s %s %s result=tag_classification_failed",
            self.channel_id,
            message.channel_message_id,
            classification_log_fields(classification.result),
            tags_log_fields("unknown", error=error_text),
        )

        return TagOutcome(tags="unknown", error=error_text)

    def _should_classify_tags(
        self,
        classification: ClassificationResult | None,
    ) -> bool:
        return classification is not None and classification.category == "vacancy"

    def _build_tag_outcome(
        self,
        tag_result: TagClassificationResult,
    ) -> TagOutcome:
        confident_tags = tag_result.confident_tags(threshold=self.tag_threshold)
        if not confident_tags:
            return TagOutcome(
                tags="unclear",
                result=tag_result,
                matches_target=False if self.target_channel_tags else None,
                confident_tags=(),
            )

        tags = ",".join(confident_tags)
        target_tag_set = set(self.target_channel_tags)
        matches_target = any(tag in target_tag_set for tag in confident_tags)

        return TagOutcome(
            tags=tags,
            result=tag_result,
            matches_target=matches_target,
            confident_tags=confident_tags,
        )

    async def _prepare_message(
        self,
        message: ChannelMessage,
        classification: ClassificationOutcome,
        tag_outcome: TagOutcome,
    ) -> PreparedMessage | None:
        category = _classification_category(classification)

        try:
            return prepare_message(
                message,
                category=category,
                tags=tag_outcome.tags,
            )
        except ValueError as exc:
            await self._handle_prepare_error(message, str(exc), tag_outcome)
            return None

    async def _handle_prepare_error(
        self,
        message: ChannelMessage,
        error_text: str,
        tag_outcome: TagOutcome,
    ) -> None:
        self.result.failed += 1
        self.result.error = error_text
        logger.error(
            "channel_id=%s channel_message_id=%s %s %s result=failed",
            self.channel_id,
            message.channel_message_id,
            classification_log_fields(None, reason=error_text),
            tags_log_fields(
                tag_outcome.tags,
                tag_outcome.result,
                error=tag_outcome.error,
            ),
        )

        if self.dry_run:
            return

        async with self.connection.transaction() as tx:
            await upsert_published_post(
                tx,
                post_key=message.post_key,
                status="failed",
                error=error_text,
                tags=tag_outcome.tags,
                created_at=utc_now_iso(),
            )

    def _get_filter_reason(
        self,
        classification: ClassificationOutcome,
        tag_outcome: TagOutcome,
    ) -> str | None:
        result = classification.result
        if result is None:
            return None

        if result.should_filter():
            return result.reason or f"filtered as {result.category}"

        tags_rejected = (
            bool(self.target_channel_tags)
            and result.category == "vacancy"
            and tag_outcome.matches_target is False
        )
        if tags_rejected:
            return f"tags not in target_channel_tags: {tag_outcome.tags}"

        return None

    async def _handle_filtered(
        self,
        message: ChannelMessage,
        classification: ClassificationOutcome,
        tag_outcome: TagOutcome,
        prepared: PreparedMessage,
        filter_reason: str,
        fingerprint: DedupFingerprint | None,
    ) -> None:
        classification_result = classification.result
        if classification_result is None:
            return

        self.result.filtered += 1
        self.result.skipped += 1
        self._log_filtered(
            message,
            classification_result,
            tag_outcome,
            filter_reason,
        )

        if self.dry_run:
            self._record_filtered_plan(
                message,
                classification_result,
                tag_outcome,
                filter_reason,
            )
            return

        await self._save_filtered_post(
            message,
            classification_result,
            tag_outcome,
            prepared,
            filter_reason,
            fingerprint,
        )

    def _log_filtered(
        self,
        message: ChannelMessage,
        classification_result: ClassificationResult,
        tag_outcome: TagOutcome,
        filter_reason: str,
    ) -> None:
        logger.info(
            "channel_id=%s channel_message_id=%s %s %s result=filtered",
            self.channel_id,
            message.channel_message_id,
            classification_log_fields(
                classification_result,
                reason=filter_reason,
            ),
            tags_log_fields(
                tag_outcome.tags,
                tag_outcome.result,
                error=tag_outcome.error,
            ),
        )

    def _record_filtered_plan(
        self,
        message: ChannelMessage,
        classification_result: ClassificationResult,
        tag_outcome: TagOutcome,
        filter_reason: str,
    ) -> None:
        self.result.filtered_posts.append(
            FilteredPost(
                channel_id=self.channel_id,
                channel_message_id=message.channel_message_id,
                category=classification_result.category,
                confidence=classification_result.confidence,
                reason=filter_reason,
                tags=tag_outcome.tags,
            )
        )

    async def _save_filtered_post(
        self,
        message: ChannelMessage,
        classification_result: ClassificationResult,
        tag_outcome: TagOutcome,
        prepared: PreparedMessage,
        filter_reason: str,
        fingerprint: DedupFingerprint | None,
    ) -> None:
        async with self.connection.transaction() as tx:
            await upsert_published_post(
                tx,
                post_key=message.post_key,
                status="skipped",
                error=filter_reason,
                filter_category=classification_result.category,
                tags=tag_outcome.tags,
                created_at=utc_now_iso(),
                **_fingerprint_fields(
                    classification_result.category,
                    fingerprint,
                ),
            )
            new_cursor = await advance_cursor(
                tx,
                self.channel_id,
                self.current_cursor,
                message.channel_message_id,
            )
        self.current_cursor = new_cursor

    def _handle_dry_run(
        self,
        message: ChannelMessage,
        classification: ClassificationOutcome,
        tag_outcome: TagOutcome,
        prepared: PreparedMessage,
    ) -> None:
        preview = make_preview(prepared.text)
        self.result.planned += 1
        self.result.planned_posts.append(
            PlannedPost(
                channel_id=self.channel_id,
                channel_message_id=message.channel_message_id,
                preview=preview,
            )
        )
        logger.info(
            "channel_id=%s channel_message_id=%s %s %s result=dry_run_publish preview=%r",
            self.channel_id,
            message.channel_message_id,
            classification_log_fields(classification.result),
            tags_log_fields(
                tag_outcome.tags,
                tag_outcome.result,
                error=tag_outcome.error,
            ),
            preview,
        )

    async def _handle_send(
        self,
        message: ChannelMessage,
        classification: ClassificationOutcome,
        tag_outcome: TagOutcome,
        prepared: PreparedMessage,
        fingerprint: DedupFingerprint | None,
    ) -> bool:
        if self.publisher is None:
            raise RuntimeError("publisher is required when dry_run is disabled")

        filter_category = _classification_category(classification)

        try:
            target_message_id = await self.publisher.send_message(
                self.target_channel,
                prepared.text,
                prepared.reply_markup,
            )
        except BotApiError as exc:
            await self._handle_send_error(
                message,
                classification,
                tag_outcome,
                prepared,
                str(exc),
            )
            return True

        await self._record_sent_message(
            message,
            classification,
            tag_outcome,
            prepared,
            target_message_id,
            filter_category,
            fingerprint,
        )
        return False

    async def _record_sent_message(
        self,
        message: ChannelMessage,
        classification: ClassificationOutcome,
        tag_outcome: TagOutcome,
        prepared: PreparedMessage,
        target_message_id: int,
        filter_category: str | None,
        fingerprint: DedupFingerprint | None,
    ) -> None:
        timestamp = utc_now_iso()

        async with self.connection.transaction() as tx:
            await upsert_published_post(
                tx,
                post_key=message.post_key,
                status="sent",
                target_message_id=target_message_id,
                filter_category=filter_category,
                tags=tag_outcome.tags,
                created_at=timestamp,
                published_at=timestamp,
                **_fingerprint_fields(filter_category, fingerprint),
            )
            new_cursor = await advance_cursor(
                tx,
                self.channel_id,
                self.current_cursor,
                message.channel_message_id,
            )
        self.current_cursor = new_cursor
        self.result.published += 1

        logger.info(
            "channel_id=%s channel_message_id=%s %s %s result=published target_message_id=%s",
            self.channel_id,
            message.channel_message_id,
            classification_log_fields(classification.result),
            tags_log_fields(
                tag_outcome.tags,
                tag_outcome.result,
                error=tag_outcome.error,
            ),
            target_message_id,
        )

    async def _handle_send_error(
        self,
        message: ChannelMessage,
        classification: ClassificationOutcome,
        tag_outcome: TagOutcome,
        prepared: PreparedMessage,
        error_text: str,
    ) -> None:
        self.result.failed += 1
        self.result.error = error_text
        logger.error(
            "channel_id=%s channel_message_id=%s %s %s result=failed",
            self.channel_id,
            message.channel_message_id,
            classification_log_fields(
                classification.result,
                reason=error_text,
            ),
            tags_log_fields(
                tag_outcome.tags,
                tag_outcome.result,
                error=tag_outcome.error,
            ),
        )

        filter_category = _classification_category(classification)

        async with self.connection.transaction() as tx:
            await upsert_published_post(
                tx,
                post_key=message.post_key,
                status="failed",
                error=error_text,
                filter_category=filter_category,
                tags=tag_outcome.tags,
                created_at=utc_now_iso(),
            )


async def process_messages(
    connection: Database,
    *,
    channel_id: str,
    messages: list[ChannelMessage],
    cursor: int,
    dry_run: bool,
    publisher: TelegramBotClient | None,
    target_channel: str,
    classifier: Classifier | None,
    target_channel_tags: tuple[str, ...],
    tag_threshold: float,
    dedup_max_hamming: int,
    dedup_threshold: float,
    result: ChannelResult,
    personal_deliveries_enabled: bool = False,
    available_tags: tuple[str, ...] = (),
) -> int:
    processor = MessageProcessor(
        connection=connection,
        channel_id=channel_id,
        dry_run=dry_run,
        publisher=publisher,
        target_channel=target_channel,
        classifier=classifier,
        target_channel_tags=target_channel_tags,
        tag_threshold=tag_threshold,
        dedup_max_hamming=dedup_max_hamming,
        dedup_threshold=dedup_threshold,
        result=result,
        current_cursor=cursor,
        personal_deliveries_enabled=personal_deliveries_enabled,
        available_tags=available_tags,
    )

    return await processor.process(messages)
