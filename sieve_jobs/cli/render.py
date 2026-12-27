from __future__ import annotations

from sieve_jobs.processor import ChannelResult, FilteredPost, PassResult


def render_result(result: PassResult) -> str:
    if result.dry_run:
        return _render_dry_run_result(result)

    return _render_pass_result(result)


def _render_dry_run_result(result: PassResult) -> str:
    lines = ["Sieve Jobs dry-run plan"]
    for channel_result in result.channel_results:
        lines.extend(_render_dry_run_channel(channel_result))

    lines.append(
        f"summary: planned={result.planned} skipped={result.skipped} "
        f"failed={result.failed} filtered={result.filtered}"
    )
    return "\n".join(lines)


def _render_dry_run_channel(channel_result: ChannelResult) -> list[str]:
    lines = [
        f"  {planned.channel_id}/{planned.channel_message_id}: {planned.preview}"
        for planned in channel_result.planned_posts
    ]
    lines.extend(
        _render_filtered_post(filtered)
        for filtered in channel_result.filtered_posts
    )

    if channel_result.initialized_id is not None:
        lines.append(
            f"  {channel_result.channel_id}: initial new_only would set "
            f"last_seen_id={channel_result.initialized_id}"
        )

    if channel_result.skipped:
        lines.append(
            f"  {channel_result.channel_id}: skipped={channel_result.skipped}"
        )

    if channel_result.error is not None:
        lines.append(f"  {channel_result.channel_id}: error: {channel_result.error}")

    return lines


def _render_filtered_post(filtered: FilteredPost) -> str:
    line = (
        f"  {filtered.channel_id}/{filtered.channel_message_id}: would filter "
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
        _render_pass_channel(channel_result)
        for channel_result in result.channel_results
    )
    lines.append(
        f"summary: published={result.published} skipped={result.skipped} "
        f"failed={result.failed} filtered={result.filtered}"
    )
    return "\n".join(lines)


def _render_pass_channel(channel_result: ChannelResult) -> str:
    parts = [
        f"  {channel_result.channel_id}: published={channel_result.published}",
        f"skipped={channel_result.skipped}",
        f"failed={channel_result.failed}",
        f"filtered={channel_result.filtered}",
    ]
    if channel_result.initialized_id is not None:
        parts.append(f"initialized={channel_result.initialized_id}")

    if channel_result.error is not None:
        parts.append(f"error={channel_result.error}")

    return " ".join(parts)
