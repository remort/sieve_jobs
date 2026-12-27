from __future__ import annotations

import logging
from dataclasses import dataclass

from sieve_jobs.database import Database
from sieve_jobs.publication.storage import fetch_vacancies_missing_fingerprint, update_post_fingerprint
from sieve_jobs.publication.models import make_post_key, parse_post_key
from sieve_jobs.publication.reader import ChannelReader
from sieve_jobs.dedup.models import DedupFingerprint
from sieve_jobs.dedup.simhash import build_fingerprint

logger = logging.getLogger("sieve_jobs.dedup")


@dataclass(frozen=True, slots=True)
class DedupBackfillResult:
    updated: int = 0
    skipped: int = 0
    missing: int = 0


async def run_dedup_backfill(
    connection: Database,
    reader: ChannelReader,
    *,
    channels: tuple[str, ...],
) -> DedupBackfillResult:
    rows = await fetch_vacancies_missing_fingerprint(connection)
    targets_by_channel: dict[str, set[int]] = {}
    for post_key in rows:
        channel_id, channel_message_id = parse_post_key(post_key)
        targets_by_channel.setdefault(channel_id, set()).add(channel_message_id)

    ordered_channels = [
        channel_id
        for channel_id in channels
        if channel_id in targets_by_channel
    ]
    for channel_id in sorted(targets_by_channel):
        if channel_id not in ordered_channels:
            ordered_channels.append(channel_id)

    updated = 0
    skipped = 0
    missing = 0

    for channel_id in ordered_channels:
        channel_result = await _backfill_channel(
            connection,
            reader,
            channel_id,
            targets_by_channel[channel_id],
        )
        updated += channel_result.updated
        skipped += channel_result.skipped
        missing += channel_result.missing

    return DedupBackfillResult(
        updated=updated,
        skipped=skipped,
        missing=missing,
    )


async def _backfill_channel(
    connection: Database,
    reader: ChannelReader,
    channel_id: str,
    targets: set[int],
) -> DedupBackfillResult:
    min_target = min(targets)
    found: set[int] = set()
    fingerprints: dict[int, DedupFingerprint] = {}
    skipped = 0

    async for page in reader.iter_history(channel_id):
        if not page:
            break

        for message in page:
            if message.channel_message_id not in targets:
                continue

            found.add(message.channel_message_id)
            fingerprint = build_fingerprint(message.text_html or "")
            if fingerprint is None:
                skipped += 1
                logger.info(
                    "channel_id=%s channel_message_id=%s "
                    "result=dedup_backfill_skipped reason=not_eligible",
                    channel_id,
                    message.channel_message_id,
                )
                continue
            fingerprints[message.channel_message_id] = fingerprint

        if found == targets:
            break
        if min(message.channel_message_id for message in page) < min_target:
            break

    missing_ids = sorted(targets - found)
    for channel_message_id in missing_ids:
        logger.warning(
            "channel_id=%s channel_message_id=%s "
            "result=dedup_backfill_missing",
            channel_id,
            channel_message_id,
        )

    async with connection.transaction() as tx:
        for channel_message_id, fingerprint in fingerprints.items():
            await update_post_fingerprint(
                tx,
                post_key=make_post_key(channel_id, channel_message_id),
                simhash=fingerprint.simhash,
                text_length=fingerprint.text_length,
            )

    return DedupBackfillResult(
        updated=len(fingerprints),
        skipped=skipped,
        missing=len(missing_ids),
    )
