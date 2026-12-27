from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from typing import TypeVar

from sieve_jobs.filtering.client import OpenAICompatibleClassifier
from sieve_jobs.filtering.constants import DEFAULT_RATE_LIMIT_COOLDOWN_SEC
from sieve_jobs.filtering.models import ClassificationError, ClassificationResult, TagClassificationResult

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

_DISABLE_STATUSES = frozenset({401, 402, 403, 404})


class RouterClassifier:
    """Tries classifier backends in order and fails over on errors or quotas."""

    def __init__(
        self,
        classify_backends: tuple[OpenAICompatibleClassifier, ...],
        tag_backends: tuple[OpenAICompatibleClassifier, ...],
        *,
        now: Callable[[], float] = time.monotonic,
    ) -> None:
        if not classify_backends:
            raise ValueError("classify_backends must not be empty")
        if not tag_backends:
            raise ValueError("tag_backends must not be empty")

        self._classify_backends = classify_backends
        self._tag_backends = tag_backends
        self._now = now
        self._blocked_until: dict[OpenAICompatibleClassifier, float] = {}
        self._disabled: set[OpenAICompatibleClassifier] = set()

    async def classify(self, text_html: str) -> ClassificationResult:
        return await self._call(
            self._classify_backends,
            "classify",
            lambda backend: backend.classify(text_html),
        )

    async def classify_tags(self, text_html: str) -> TagClassificationResult:
        return await self._call(
            self._tag_backends,
            "tags",
            lambda backend: backend.classify_tags(text_html),
        )

    async def _call(
        self,
        backends: tuple[OpenAICompatibleClassifier, ...],
        label: str,
        call: Callable[[OpenAICompatibleClassifier], Awaitable[_T]],
    ) -> _T:
        last_error: ClassificationError | None = None

        for backend in backends:
            if not self._is_available(backend):
                continue

            try:
                result = await call(backend)
            except ClassificationError as exc:
                self._handle_backend_error(backend, label, exc)
                last_error = exc
                continue

            if last_error is not None:
                logger.info(
                    "classification backend fallback succeeded task=%s backend=%s",
                    label,
                    backend.label,
                )
            return result

        if last_error is not None:
            raise last_error

        raise ClassificationError(
            f"no available classifier backends for {label}"
        )

    def _is_available(self, backend: OpenAICompatibleClassifier) -> bool:
        if backend in self._disabled:
            return False
        return self._now() >= self._blocked_until.get(backend, 0.0)

    def _handle_backend_error(
        self,
        backend: OpenAICompatibleClassifier,
        label: str,
        error: ClassificationError,
    ) -> None:
        status = error.status_code
        if status in _DISABLE_STATUSES:
            self._disabled.add(backend)
            logger.error(
                "classification backend disabled task=%s backend=%s "
                "status=%s reason=%s",
                label,
                backend.label,
                status,
                error,
            )
            return

        if status == 429:
            cooldown = error.retry_after
            if cooldown is None or cooldown <= 0:
                cooldown = DEFAULT_RATE_LIMIT_COOLDOWN_SEC
            blocked_until = self._now() + cooldown
            self._blocked_until[backend] = max(
                self._blocked_until.get(backend, 0.0),
                blocked_until,
            )
            logger.warning(
                "classification backend rate limited task=%s backend=%s "
                "cooldown=%.0fs",
                label,
                backend.label,
                cooldown,
            )
            return

        logger.warning(
            "classification backend failed task=%s backend=%s status=%s "
            "reason=%s; trying next",
            label,
            backend.label,
            status,
            error,
        )
