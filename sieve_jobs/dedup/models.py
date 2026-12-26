from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class DedupFingerprint:
    simhash: str
    text_length: int


@dataclass(frozen=True, slots=True)
class FingerprintRecord:
    source: str
    source_message_id: int
    simhash: str
    text_length: int


@dataclass(frozen=True, slots=True)
class DuplicateMatch:
    source: str
    source_message_id: int
    text_length: int
    hamming: int
    similarity: float
