---
name: Codestyle
description: Правила стиля кода проекта sieve_jobs. Используй при написании и изменении Python-кода в этом проекте, особенно при работе с try/except и обработкой ошибок, разбиением больших функций на диспетчеры и выделением пакетов вместо больших модулей.
---

# Codestyle

## Минимализм под низкую нагрузку

Проект обслуживает небольшой объём постов и подписчиков. Выбирай самое простое решение, которое решает задачу, и не усложняй архитектуру заранее.

- Проект работает в одном `asyncio` event loop: сеть через `httpx.AsyncClient`, SQLite через `aiosqlite`. Не вводи ORM, брокеры очередей, отдельные сервисы и процессы без измеренной необходимости.
- Фоновые задачи в одном процессе — обычные `asyncio.Task` в общем event loop, без собственных потоков.
- Не плоди интерфейсы, `Protocol`, абстрактные репозитории и лишние параметры конфигурации «на будущее».
- Новую функциональность личного кабинета бота держи в отдельном пакете `sieve_jobs/personal/`, а не размазывай обработчики команд по основному пайплайну.
- Предпочитай простые таблицы и прямые SQL-запросы вместо нормализации и обёрток, пока нет реальной проблемы с производительностью.
- Сначала делай рабочий минимальный вариант; оптимизацию и обобщение добавляй только после появления конкретной нагрузки или требования.

## Абсолютные импорты

Все импорты внутри проекта пишем полными именами от `sieve_jobs`, в том числе между модулями одного пакета и в `__init__.py`. Относительные импорты `from .` и `from ..` запрещены: из другого пакета — всегда, внутри пакета — по умолчанию тоже. Относительный импорт в `__init__.py` допустим только как редкое осознанное исключение, например если полный импорт создаёт циклическую зависимость; причину лучше указать комментарием.

Плохо:

```python
from .models import ChannelMessage
from ..db import Database
```

Хорошо:

```python
from sieve_jobs.publication.models import ChannelMessage
from sieve_jobs.database import Database
```

## SQLite, `Database` и транзакции

Доступ к SQLite идёт через один `aiosqlite.Connection`, обёрнутый в `Database` из `sieve_jobs/database.py`. У обёртки один `asyncio.Lock` на все запросы и логические транзакции. Таблицы и запросы публикации в целевой канал живут в пакете `sieve_jobs/publication/storage/`, таблицы личных рассылок — в `sieve_jobs/personal/storage.py`.

- Лок держится на всю логическую транзакцию, а не на отдельный SQL-запрос: иначе другая корутина вклинится между запросами и транзакции перемешаются.
- Функцию, которая целиком состоит из SQL, можно пометить `@with_transaction`. Декоратор берёт лок, открывает транзакцию и передаёт в функцию `tx`; внутри `tx` запросы идут без лока.
- Если функция кроме БД делает сетевые вызовы (`Telegram`, LLM, `t.me`, `send_message`, `fetch_page`, `sleep`), транзакцию открываем явно и только вокруг блока SQL: `async with db.transaction() as tx:`. Нельзя держать транзакцию открытой во время сетевого `await`.
- Внутри транзакции helper-функции получают `tx` и лок не берут. `asyncio.Lock` не реентерабельный: вложенные `@with_transaction` и вложенные `db.transaction()` запрещены — будет дедлок.
- Одиночные чтения и записи без явной транзакции идут через методы `Database`, которые берут лок на время запроса.
- `PRAGMA`, миграции и `executescript` выполняются только на инициализации до запуска конкурентных задач.
- Отмена задачи посреди транзакции должна откатывать транзакцию: обёртка ловит `BaseException`, делает `ROLLBACK` и пробрасывает исключение.

## Одна инструкция в `try`

Блок `try` должен содержать ровно одну инструкцию. Нельзя оборачивать в один `try` несколько последовательных действий, даже если они относятся к одной операции. Исключения и очистка привязаны к конкретному вызову, поэтому каждый вызов оборачивается отдельно.

Плохо:

```python
try:
    raw_text = config_path.read_text(encoding="utf-8")
    data = yaml.safe_load(raw_text)
except OSError as exc:
    raise ConfigError(f"cannot read config: {exc}") from exc
except yaml.YAMLError as exc:
    raise ConfigError(f"invalid YAML: {exc}") from exc
```

Хорошо:

```python
try:
    raw_text = config_path.read_text(encoding="utf-8")
except OSError as exc:
    raise ConfigError(f"cannot read config: {exc}") from exc

try:
    data = yaml.safe_load(raw_text)
except yaml.YAMLError as exc:
    raise ConfigError(f"invalid YAML: {exc}") from exc
```

Правило действует и для `try ... finally`: для закрытия ресурсов используется контекстный менеджер, например `with closing(connection):`, а не `try` с несколькими инструкциями.

## Пустые строки между логическими блоками

Внутри функции разделяй пустой строкой смысловые шаги: проверку входных данных, разбор, обработку ошибок, проверку результата и возврат значения. Это не про обязательную пустую строку после каждого `if`, а про то, чтобы взгляд сразу видел границы этапов.

Плохо:

```python
def parse_id(raw_value: object) -> int | None:
    if not isinstance(raw_value, str):
        return None
    raw_channel_id, raw_message_id = raw_value.rsplit("/", 1)
    channel_id = raw_channel_id.strip()
    channel_message_id = raw_message_id.strip()
    if not channel_id or not channel_message_id:
        return None
    try:
        channel_message_id = int(channel_message_id)
    except ValueError:
        return None
    if channel_message_id <= 0:
        return None
    return channel_message_id
```

Хорошо:

```python
def parse_id(raw_value: object) -> int | None:
    if not isinstance(raw_value, str):
        return None

    raw_channel_id, raw_message_id = raw_value.rsplit("/", 1)
    channel_id = raw_channel_id.strip()
    channel_message_id = raw_message_id.strip()

    if not channel_id or not channel_message_id:
        return None

    try:
        channel_message_id = int(channel_message_id)
    except ValueError:
        return None

    if channel_message_id <= 0:
        return None

    return channel_message_id
```

## Без `re`, если хватает строковых операций

Не используй регулярные выражения там, где задачу можно решить простыми операциями со строками: `strip()`, `lower()`, `replace()`, `split()`, проверкой символов по множеству. `re` уместен только для действительно сложного шаблона, который заметно проще и надёжнее описать регуляркой.

Плохо:

```python
import re

TAG_SEPARATOR_RE = re.compile(r"[\s\-]+")


def normalize_tag(raw_tag: str) -> str:
    normalized = TAG_SEPARATOR_RE.sub("_", raw_tag.strip().lower())
    return re.sub(r"_+", "_", normalized).strip("_")
```

Хорошо:

```python
def normalize_tag(raw_tag: str) -> str:
    lowered = raw_tag.strip().lower()
    chars = [
        "_" if character == "-" or character.isspace() else character
        for character in lowered
    ]
    normalized = "".join(chars)

    while "__" in normalized:
        normalized = normalized.replace("__", "_")

    return normalized.strip("_")
```

## Короткие функции и диспетчеры вместо простыней

Не пиши длинные функции с большим количеством вложенных `if`/`for`/`try`. Функция должна выполнять один логический шаг. Если внутри появляется несколько этапов или веток, выноси их в отдельные функции с понятными именами, а саму функцию оставляй диспетчером, который выбирает нужный обработчик.

Плохо:

```python
def process_messages(messages):
    for message in messages:
        if already_processed(message):
            ...
            if not dry_run:
                ...
        elif not message.is_publishable:
            ...
        else:
            classification = ...
            if classification is None:
                ...
            tags = ...
            if tags is None:
                ...
            ...
```

Хорошо:

```python
def process_message(message):
    if already_processed(message):
        return handle_already_processed(message)

    if not message.is_publishable:
        return handle_unpublishable(message)

    return handle_publishable(message)
```

Обработчики `handle_*` и вспомогательные функции решают каждый свою задачу. Вложенность внутри них должна оставаться небольшой.

## Пакеты вместо больших модулей

Когда модуль разрастается или в нём появляется несколько логических групп кода, выделяй пакет с несколькими небольшими модулями. Не складывай всё в один файл-простыню.

Например, вместо одного `processor.py`:

```text
processor/
    __init__.py       # публичный API пакета
    models.py         # датаклассы результатов
    processing.py     # обработка одного поста
    channels.py       # обход каналов и backfill
    history.py        # загрузка истории сообщений
    runner.py         # process_pass и run_poll
    cursor.py         # работа с курсором
    log_fields.py     # форматирование полей логов
```

Пакет должен экспортировать наружу только нужный публичный API через `__init__.py`, а внутренние модули отвечать каждый за свою логическую часть.

Публикация в целевой канал живёт в `sieve_jobs/publication/`: `models.py`, `parser.py`, `fetcher.py`, `reader.py`, `message.py` отвечают за исходные сообщения и подготовку поста, `storage/` — за таблицы `channel_state`, `published_posts` и миграции. Общий клиент Telegram Bot API вынесен в `sieve_jobs/telegram/`, потому что его используют и публикация в канал, и личные рассылки. Не складывай новые модули публикации обратно в корень `sieve_jobs/`.

## Единая терминология

Не придумывай новый термин для сущности, у которой в проекте уже есть уникальное имя. Если термин выбран, переименование идёт по всему коду, конфигу, логам, документации и тестам, а не только в одном модуле.

- Публичный канал — `channel_id` / `ChannelConfig` / `channels`; сообщение канала — `channel_message_id`; ключ поста — `post_key` в формате `channel_id/channel_message_id`. Не используй `source`, `source_message_id`, `SourceConfig`, `sources` для этих сущностей.
- Переменная окружения со списком каналов — `SOURCE_CHANNELS` (`SOURCE_CHANNELS_ENV`), таблица курсоров — `channel_state`, функция — `ensure_channels` / `update_channel_cursor`.
- `message_id` допустим для сообщения в Bot API (например, `target_message_id` — id поста в целевом канале или в ЛС бота). Для id поста исходного канала используй `channel_message_id`.
- Если у сущности уже есть имя в коде, не заводи синонимы вроде `source`, `item`, `record` для той же роли только потому, что так короче в конкретной функции.

Плохо:

```python
channel = SourceConfig(username=username)
await ensure_sources(connection, [channel.username])
message_id = message.message_id
await update_source_cursor(connection, source, message_id)
```

Хорошо:

```python
channel = ChannelConfig(username=username)
await ensure_channels(connection, [channel.username])
channel_message_id = message.channel_message_id
await update_channel_cursor(connection, channel_id, channel_message_id)
```

## `Protocol` только при реальной необходимости

По умолчанию аннотируй конкретные классы проекта, даже если в тестах вместо них передаются заглушки. В Python duck typing работает без `Protocol`, поэтому тестовые фейки сами по себе не повод вводить протокол.

Плохо:

```python
class MessageReader(Protocol):
    def fetch_page(self, username: str) -> list[ChannelMessage]: ...


def process(reader: MessageReader) -> None:
    ...
```

Хорошо:

```python
def process(reader: ChannelReader) -> None:
    ...
```

`Protocol` оправдан только в одном из случаев:

- у границы действительно несколько независимых реализаций, которые не должны зависеть от конкретного модуля;
- импорт конкретного класса создаёт циклическую зависимость или ломает направление зависимостей между слоями;
- нужно описать контракт внешнего типа, который нельзя импортировать или изменить.

Если ни одного из этих условий нет, используй конкретный тип. Не добавляй `Protocol` только ради абстракции или тестовых заглушек.
