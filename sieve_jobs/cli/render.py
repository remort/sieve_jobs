from __future__ import annotations

from ..processor import FilteredPost, PassResult, SourceResult


def render_result(result: PassResult) -> str:
    if result.dry_run:
        return _render_dry_run_result(result)

    return _render_pass_result(result)


def _render_dry_run_result(result: PassResult) -> str:
    lines = ["Sieve Jobs dry-run plan"]
    for source_result in result.source_results:
        lines.extend(_render_dry_run_source(source_result))

    lines.append(
        f"summary: planned={result.planned} skipped={result.skipped} "
        f"failed={result.failed} filtered={result.filtered}"
    )
    return "\n".join(lines)


def _render_dry_run_source(source_result: SourceResult) -> list[str]:
    lines = [
        f"  {planned.source}/{planned.message_id}: {planned.preview}"
        for planned in source_result.planned_posts
    ]
    lines.extend(
        _render_filtered_post(filtered)
        for filtered in source_result.filtered_posts
    )

    if source_result.initialized_id is not None:
        lines.append(
            f"  {source_result.source}: initial new_only would set "
            f"last_seen_id={source_result.initialized_id}"
        )

    if source_result.skipped:
        lines.append(
            f"  {source_result.source}: skipped={source_result.skipped}"
        )

    if source_result.error is not None:
        lines.append(f"  {source_result.source}: error: {source_result.error}")

    return lines


def _render_filtered_post(filtered: FilteredPost) -> str:
    line = (
        f"  {filtered.source}/{filtered.message_id}: would filter "
        f"category={filtered.category} "
        f"confidence={filtered.confidence:.2f} "
        f"reason={filtered.reason}"
    )
    if filtered.tags is None:
        return line

    return f"{line} tags={filtered.tags}"


def _render_pass_result(result: PassResult) -> str:
    lines = ["Sieve Jobs pass summary"]
    lines.extend(
        _render_pass_source(source_result)
        for source_result in result.source_results
    )
    lines.append(
        f"summary: published={result.published} skipped={result.skipped} "
        f"failed={result.failed} filtered={result.filtered}"
    )
    return "\n".join(lines)


def _render_pass_source(source_result: SourceResult) -> str:
    parts = [
        f"  {source_result.source}: published={source_result.published}",
        f"skipped={source_result.skipped}",
        f"failed={source_result.failed}",
        f"filtered={source_result.filtered}",
    ]
    if source_result.initialized_id is not None:
        parts.append(f"initialized={source_result.initialized_id}")

    if source_result.error is not None:
        parts.append(f"error={source_result.error}")

    return " ".join(parts)
