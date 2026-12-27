from __future__ import annotations

from collections.abc import Iterable

from sieve_jobs.telegram import TelegramBotClient
from sieve_jobs.database import Database
from sieve_jobs.telegram.models import ReplyMarkup
from sieve_jobs.tags import subscribable_tags
from sieve_jobs.personal.storage import (
    activate_subscriber,
    clear_subscriber_tags,
    deactivate_subscriber,
    get_subscriber_tags,
    update_subscriber_tags,
)

KEYBOARD_COLUMNS = 3
HELP_TEXT = (
    "Доступные команды:\n"
    "/start — включить подписку и выбрать теги\n"
    "/set_tags — изменить теги\n"
    "/tags — показать выбранные теги\n"
    "/stop — остановить рассылку\n"
    "/help — эта справка"
)
START_TEXT = (
    "Выберите теги для персональных вакансий в личных сообщениях.\n\n"
    + HELP_TEXT
)
SET_TAGS_TEXT = "Выберите теги:"
STOP_TEXT = "Рассылка остановлена. Теги сохранены, включить снова — /start."
NO_TAGS_TEXT = "Выбранные теги: нет"


def build_tags_keyboard(
    selected: Iterable[str],
    *,
    tags: tuple[str, ...],
) -> ReplyMarkup:
    available_tags = subscribable_tags(tags)
    selected_tags = set(selected)
    rows: list[list[dict[str, str]]] = []

    for start in range(0, len(available_tags), KEYBOARD_COLUMNS):
        row: list[dict[str, str]] = []
        for tag in available_tags[start : start + KEYBOARD_COLUMNS]:
            if tag in selected_tags:
                row.append(
                    {
                        "text": f"✅ {tag}",
                        "callback_data": f"untag:{tag}",
                    }
                )
            else:
                row.append(
                    {
                        "text": tag,
                        "callback_data": f"tag:{tag}",
                    }
                )
        rows.append(row)

    rows.append([{"text": "Очистить", "callback_data": "clear"}])
    return {"inline_keyboard": rows}


def _parse_command(text: str) -> str | None:
    stripped = text.strip()
    if not stripped.startswith("/"):
        return None

    token = stripped.split(maxsplit=1)[0]
    return token[1:].split("@", 1)[0].lower()


async def _handle_start(
    connection: Database,
    bot: TelegramBotClient,
    chat_id: int,
    *,
    tags: tuple[str, ...],
) -> None:
    await activate_subscriber(connection, chat_id)
    available = subscribable_tags(tags)
    selected = (
        await get_subscriber_tags(
            connection,
            chat_id,
            available_tags=available,
        )
        or ()
    )
    await bot.send_message(
        str(chat_id),
        START_TEXT,
        build_tags_keyboard(selected, tags=tags),
    )


async def _handle_set_tags(
    connection: Database,
    bot: TelegramBotClient,
    chat_id: int,
    *,
    tags: tuple[str, ...],
) -> None:
    available = subscribable_tags(tags)
    selected = (
        await get_subscriber_tags(
            connection,
            chat_id,
            available_tags=available,
        )
        or ()
    )
    await bot.send_message(
        str(chat_id),
        SET_TAGS_TEXT,
        build_tags_keyboard(selected, tags=tags),
    )


async def _handle_tags(
    connection: Database,
    bot: TelegramBotClient,
    chat_id: int,
    *,
    tags: tuple[str, ...],
) -> None:
    available = subscribable_tags(tags)
    selected = (
        await get_subscriber_tags(
            connection,
            chat_id,
            available_tags=available,
        )
        or ()
    )
    text = (
        f"Выбранные теги: {', '.join(selected)}"
        if selected
        else NO_TAGS_TEXT
    )
    await bot.send_message(
        str(chat_id),
        text,
        build_tags_keyboard(selected, tags=tags),
    )


async def _handle_stop(
    connection: Database,
    bot: TelegramBotClient,
    chat_id: int,
) -> None:
    await deactivate_subscriber(connection, chat_id)
    await bot.send_message(str(chat_id), STOP_TEXT)


async def _handle_help(bot: TelegramBotClient, chat_id: int) -> None:
    await bot.send_message(str(chat_id), HELP_TEXT)


async def handle_command(
    connection: Database,
    bot: TelegramBotClient,
    chat_id: int,
    text: str,
    *,
    tags: tuple[str, ...],
) -> None:
    command = _parse_command(text)
    if command == "start":
        await _handle_start(connection, bot, chat_id, tags=tags)
    elif command == "set_tags":
        await _handle_set_tags(connection, bot, chat_id, tags=tags)
    elif command == "tags":
        await _handle_tags(connection, bot, chat_id, tags=tags)
    elif command == "stop":
        await _handle_stop(connection, bot, chat_id)
    elif command == "help":
        await _handle_help(bot, chat_id)


async def handle_callback(
    connection: Database,
    bot: TelegramBotClient,
    *,
    callback_query_id: str,
    chat_id: int,
    message_id: int,
    data: str,
    tags: tuple[str, ...],
) -> None:
    await bot.answer_callback_query(callback_query_id)
    available = subscribable_tags(tags)

    selected: tuple[str, ...] | None = None
    if data == "clear":
        selected = await clear_subscriber_tags(connection, chat_id)
    elif data.startswith("tag:"):
        tag = data.removeprefix("tag:")
        if tag in available:
            selected = await update_subscriber_tags(
                connection,
                chat_id,
                add=tag,
                available_tags=available,
            )
    elif data.startswith("untag:"):
        tag = data.removeprefix("untag:")
        if tag in available:
            selected = await update_subscriber_tags(
                connection,
                chat_id,
                remove=tag,
                available_tags=available,
            )

    if selected is None:
        return

    await bot.edit_message_reply_markup(
        str(chat_id),
        message_id,
        build_tags_keyboard(selected, tags=tags),
    )
