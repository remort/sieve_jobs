from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class DedupFingerprint:
    simhash: str
    text_length: int


@dataclass(frozen=True, slots=True)
class FingerprintRecord:
    post_key: str
    simhash: str
    text_length: int


@dataclass(frozen=True, slots=True)
class DuplicateMatch:
    post_key: str
    text_length: int
    hamming: int
    similarity: float
