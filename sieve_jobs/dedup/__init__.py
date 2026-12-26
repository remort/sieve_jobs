from __future__ import annotations

from .models import DedupFingerprint, DuplicateMatch, FingerprintRecord
from .normalize import extract_core, normalize_line
from .simhash import (
    build_fingerprint,
    find_duplicate,
    hamming_distance,
    similarity,
)

__all__ = [
    "DedupFingerprint",
    "DuplicateMatch",
    "FingerprintRecord",
    "build_fingerprint",
    "extract_core",
    "find_duplicate",
    "hamming_distance",
    "normalize_line",
    "similarity",
]
