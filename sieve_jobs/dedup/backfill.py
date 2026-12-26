from __future__ import annotations

import logging
from dataclasses import dataclass

from ..db import (
    Database,
    fetch_vacancies_missing_fingerprint,
    update_post_fingerprint,
)
from ..reader import ChannelReader
from .models import DedupFingerprint
from .simhash import build_fingerprint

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
    sources: tuple[str, ...],
) -> DedupBackfillResult:
    rows = await fetch_vacancies_missing_fingerprint(connection)
    targets_by_source: dict[str, set[int]] = {}
    for source, message_id in rows:
        targets_by_source.setdefault(source, set()).add(message_id)

    ordered_sources = [
        source
        for source in sources
        if source in targets_by_source
    ]
    for source in sorted(targets_by_source):
        if source not in ordered_sources:
            ordered_sources.append(source)

    updated = 0
    skipped = 0
    missing = 0

    for source in ordered_sources:
        source_result = await _backfill_source(
            connection,
            reader,
            source,
            targets_by_source[source],
        )
        updated += source_result.updated
        skipped += source_result.skipped
        missing += source_result.missing

    return DedupBackfillResult(
        updated=updated,
        skipped=skipped,
        missing=missing,
    )


async def _backfill_source(
    connection: Database,
    reader: ChannelReader,
    source: str,
    targets: set[int],
) -> DedupBackfillResult:
    min_target = min(targets)
    found: set[int] = set()
    fingerprints: dict[int, DedupFingerprint] = {}
    skipped = 0

    async for page in reader.iter_history(source):
        if not page:
            break

        for message in page:
            if message.message_id not in targets:
                continue

            found.add(message.message_id)
            fingerprint = build_fingerprint(message.text_html or "")
            if fingerprint is None:
                skipped += 1
                logger.info(
                    "source=%s id=%s result=dedup_backfill_skipped "
                    "reason=not_eligible",
                    source,
                    message.message_id,
                )
                continue
            fingerprints[message.message_id] = fingerprint

        if found == targets:
            break
        if min(message.message_id for message in page) < min_target:
            break

    missing_ids = sorted(targets - found)
    for message_id in missing_ids:
        logger.warning(
            "source=%s id=%s result=dedup_backfill_missing",
            source,
            message_id,
        )

    async with connection.transaction() as tx:
        for message_id, fingerprint in fingerprints.items():
            await update_post_fingerprint(
                tx,
                source=source,
                source_message_id=message_id,
                simhash=fingerprint.simhash,
                text_length=fingerprint.text_length,
            )

    return DedupBackfillResult(
        updated=len(fingerprints),
        skipped=skipped,
        missing=len(missing_ids),
    )
