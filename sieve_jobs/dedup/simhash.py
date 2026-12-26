from __future__ import annotations

from collections.abc import Iterable

import lomboksimhash

from .models import DedupFingerprint, DuplicateMatch, FingerprintRecord
from .normalize import extract_core, is_eligible

SHINGLE_SIZE = 6
SIMHASH_BITS = 128


def _char_shingles(text: str) -> list[str]:
    if len(text) < SHINGLE_SIZE:
        return []
    return [
        text[index : index + SHINGLE_SIZE]
        for index in range(len(text) - SHINGLE_SIZE + 1)
    ]


def _simhash_hex(text: str) -> str:
    hi, lo = lomboksimhash.simhash128(_char_shingles(text))
    return f"{hi:016x}{lo:016x}"


def build_fingerprint(html: str) -> DedupFingerprint | None:
    core = extract_core(html)
    if not is_eligible(core):
        return None
    return DedupFingerprint(
        simhash=_simhash_hex(core),
        text_length=len(core),
    )


def hamming_distance(left: str, right: str) -> int:
    return (int(left, 16) ^ int(right, 16)).bit_count()


def similarity(distance: int) -> float:
    return 1.0 - distance / SIMHASH_BITS


def find_duplicate(
    candidate: DedupFingerprint,
    records: Iterable[FingerprintRecord],
    *,
    max_hamming: int,
    threshold: float,
) -> DuplicateMatch | None:
    best: DuplicateMatch | None = None
    for record in records:
        distance = hamming_distance(candidate.simhash, record.simhash)
        score = similarity(distance)
        if distance > max_hamming or score < threshold:
            continue

        match = DuplicateMatch(
            source=record.source,
            source_message_id=record.source_message_id,
            text_length=record.text_length,
            hamming=distance,
            similarity=score,
        )
        if best is None or _is_better_match(match, best):
            best = match
    return best


def _is_better_match(candidate: DuplicateMatch, current: DuplicateMatch) -> bool:
    if candidate.text_length != current.text_length:
        return candidate.text_length > current.text_length
    if candidate.hamming != current.hamming:
        return candidate.hamming < current.hamming
    return (candidate.source, candidate.source_message_id) < (
        current.source,
        current.source_message_id,
    )
