from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class PlannedPost:
    channel_id: str
    channel_message_id: int
    preview: str


@dataclass(frozen=True, slots=True)
class FilteredPost:
    channel_id: str
    channel_message_id: int
    category: str
    confidence: float
    reason: str
    tags: str | None = None


@dataclass(slots=True)
class ChannelResult:
    channel_id: str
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
    channel_results: tuple[ChannelResult, ...]
    dry_run: bool = False

    @property
    def ok(self) -> bool:
        return all(result.ok for result in self.channel_results)

    @property
    def published(self) -> int:
        return sum(result.published for result in self.channel_results)

    @property
    def planned(self) -> int:
        return sum(result.planned for result in self.channel_results)

    @property
    def skipped(self) -> int:
        return sum(result.skipped for result in self.channel_results)

    @property
    def failed(self) -> int:
        return sum(result.failed for result in self.channel_results)

    @property
    def filtered(self) -> int:
        return sum(result.filtered for result in self.channel_results)
