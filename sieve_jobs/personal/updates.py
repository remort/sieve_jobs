from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from sieve_jobs.telegram import BotApiError, TelegramBotClient
from sieve_jobs.database import Database
from sieve_jobs.personal.commands import handle_callback, handle_command

DEFAULT_LONG_POLL_TIMEOUT_SEC = 5
UPDATES_ERROR_DELAY_SEC = 1.0

logger = logging.getLogger(__name__)


def _private_chat_id(chat: Any) -> int | None:
    if not isinstance(chat, dict) or chat.get("type") != "private":
        return None

    chat_id = chat.get("id")
    if type(chat_id) is not int:
        return None
    return chat_id


async def _handle_message_update(
    connection: Database,
    bot: TelegramBotClient,
    message: dict[str, Any],
    *,
    tags: tuple[str, ...],
) -> None:
    chat_id = _private_chat_id(message.get("chat"))
    if chat_id is None:
        return

    text = message.get("text")
    if not isinstance(text, str):
        return

    await handle_command(connection, bot, chat_id, text, tags=tags)


async def _handle_callback_update(
    connection: Database,
    bot: TelegramBotClient,
    callback_query: dict[str, Any],
    *,
    tags: tuple[str, ...],
) -> None:
    callback_query_id = callback_query.get("id")
    data = callback_query.get("data")
    message = callback_query.get("message")
    if (
        not isinstance(callback_query_id, str)
        or not callback_query_id
        or not isinstance(data, str)
        or not isinstance(message, dict)
    ):
        return

    chat_id = _private_chat_id(message.get("chat"))
    message_id = message.get("message_id")
    if chat_id is None or type(message_id) is not int:
        return

    await handle_callback(
        connection,
        bot,
        callback_query_id=callback_query_id,
        chat_id=chat_id,
        message_id=message_id,
        data=data,
        tags=tags,
    )


async def handle_update(
    connection: Database,
    bot: TelegramBotClient,
    update: dict[str, Any],
    *,
    tags: tuple[str, ...],
) -> None:
    message = update.get("message")
    if isinstance(message, dict):
        await _handle_message_update(connection, bot, message, tags=tags)
        return

    callback_query = update.get("callback_query")
    if isinstance(callback_query, dict):
        await _handle_callback_update(
            connection,
            bot,
            callback_query,
            tags=tags,
        )


async def run_updates_loop(
    connection: Database,
    publisher: TelegramBotClient,
    *,
    tags: tuple[str, ...],
    timeout: int = DEFAULT_LONG_POLL_TIMEOUT_SEC,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    offset: int | None = None

    while True:
        try:
            updates = await publisher.get_updates(offset=offset, timeout=timeout)
        except BotApiError as exc:
            logger.warning("personal updates failed: %s", exc)
            await sleep(UPDATES_ERROR_DELAY_SEC)
            continue

        for update in updates:
            update_id = update.get("update_id")
            if type(update_id) is int:
                offset = update_id + 1

            try:
                await handle_update(
                    connection,
                    publisher,
                    update,
                    tags=tags,
                )
            except Exception as exc:
                logger.exception("personal update handling failed: %s", exc)
