# План: персональные подписки на теги в ЛС бота

Предварительный план. Сначала отдельным этапом переводим проект на `asyncio`, затем добавляем личный кабинет.

## Цель

Каждый пользователь пишет боту `/start`, выбирает теги кнопками и получает в личные сообщения новые вакансии, у которых есть хотя бы один из его тегов. Публикация в основной канал и её фильтрация остаются как есть.

## Принятые решения

- Персональная рассылка — отдельный модуль/пакет `sieve_jobs/personal/` и отдельная функциональность. Она не зависит от `target_tags`, `tag_mode: enforce` и других настроек публикации в канал. У неё свой флаг включения в конфиге.
- Для персональной рассылки — отдельные таблицы `personal_posts` и `personal_deliveries`. `published_posts` остаётся таблицей публикации в основной канал.
- Работаем только в личных сообщениях бота. В BotFather отключаем добавление в группы (`/setjoingroups`), а в коде обрабатываем только `message.chat.type == "private"`.
- Теги классифицируются у каждой вакансии, если включена персональная рассылка или тегирование канала. Глобальные `target_tags` на персональную доставку не влияют.
- Персональная доставка — отдельные таблицы в SQLite, без Redis/Celery и других брокеров.
- Сначала переводим существующий проект на `asyncio` (`httpx`, `aiosqlite`; `BeautifulSoup` остаётся синхронным). Потом личный кабинет пишется сразу асинхронно, без собственных фоновых потоков.
- Пользователь получает только новые вакансии после подписки. Историю из БД не рассылаем.
- Теги выбираются инлайн-клавиатурой. Текстовый ввод тегов не принимаем.
- Команды: `/start`, `/set_tags`, `/tags`, `/stop`, `/help`.
- `/stop` оставляем: она ставит `subscribers.active = 0`, теги сохраняет.

## Шаг 0. Предварительный переход на asyncio

Отдельная задача до фичи. Поведение существующего бота не меняется, все текущие тесты должны проходить. Структура после рефакторинга: пакеты `sieve_jobs/config/`, `filtering/`, `cli/`, `sanitizer/`, `processor/`; модули `bot_api.py`, `db.py`, `fetcher.py`, `reader.py`, `message.py`, `models.py`, `parser.py`. Базовый прогон до изменений: `138 passed`.

- Зависимости: добавить `httpx`, `aiosqlite`, для тестов — `pytest-asyncio` (или `anyio`).
- `fetcher.py`: `requests.Session` заменить на `httpx.AsyncClient`, методы сделать `async def`. Ошибки `httpx.HTTPError`, таймауты, ретраи и обработка `429`/`Retry-After` сохраняются. `sleep` в ретраях/задержке между запросами — асинхронный (`await asyncio.sleep`).
- `filtering/` (пакет): асинхронный только `filtering/client.py` — `GroqClassifier.classify`, `classify_tags`, `_complete`; `requests.Session` → `httpx.AsyncClient`, повторы и `Retry-After` сохраняются. `filtering/constants.py`, `filtering/parsing.py`, `filtering/models.py` остаются синхронными (`clean_post_text` использует `BeautifulSoup`).
- `bot_api.py`: `TelegramBotClient` и его методы (`send_message` и новые методы из шага 3) сделать `async def`; `requests.Session` → `httpx.AsyncClient`; ошибки `httpx.HTTPError`, ретраи, `Retry-After` и троттлинг сохраняются, ожидания — через `await asyncio.sleep`. Так как `send_message` будет вызываться и основным циклом, и personal-доставкой, троттлинг (`_last_send_at`) защитить `asyncio.Lock` либо не переиспользовать один экземпляр между задачами.
- `db.py`: `sqlite3.Connection` заменить на `aiosqlite.Connection`; `connect_db()` возвращает обёртку `Database` над одним соединением (см. раздел про SQLite ниже), функции сделать асинхронными. `row_factory`, миграции и SQL остаются прежними.
- `reader.py`: `ChannelReader.fetch_page` сделать `async def`; `iter_history` — асинхронным генератором. `processor/history.py` перевести на `async for`.
- `processor/*`: `processing.py`, `sources.py`, `runner.py`, `history.py`, `cursor.py` сделать асинхронными, добавить `await` к вызовам БД, классификатора, публикации и чтения. `log_fields.py`, `models.py`, `post_utils.py` остаются синхронными. `runner.run_poll` использует `await asyncio.sleep(...)`; параметр `sleep` и `on_pass` в тестах/вызовах согласовать с async.
- `cli/` (пакет): `cli/__init__.py` (`main`, `_run`, `_run_poll`, `_run_once`, `build_*`) — точка входа через `asyncio.run(...)`; `connect_db`, `init_db`, `personal.init_storage` и проходы вызываются через `await`; соединение закрывается в `finally`. `cli/parser.py` и `cli/render.py` остаются синхронными.
- `sieve_jobs/sanitizer/` и `BeautifulSoup` не трогаем — они работают с локальным текстом и остаются синхронными.
- В текущем коде транзакции открываются через `with self.connection:` в `processor/processing.py` и `with connection:` в `processor/sources.py`/`db.py`; все такие места заменить на `async with db.transaction() as tx` или `@with_transaction`, не оставляя открытую транзакцию на время сетевых `await` (`send_message`, `classify`, `fetch_page`, `sleep`).
- Тесты (12 файлов, ~4,3 тыс. строк) перевести на async-фикстуры и `await`; HTTP-фейки (`FakeSession`) и `sleep` сделать асинхронными. Существующие импорты из `sieve_jobs.config`, `sieve_jobs.filtering`, `sieve_jobs.processor`, `sieve_jobs.cli` сохранить через реэкспорты пакетов.
- Проверка: полный `pytest`, `--dry-run once`, ручной прогон на тестовом канале; поведение и формат логов не меняются.

После этого фоновые задачи личного кабинета — это обычные `asyncio.Task` в том же event loop, без `threading`.

## Анализ накопленных вакансий в БД

В `data/sieve_filter_test.sqlite3` 57 записей с `filter_category = 'vacancy'`: 56 `sent`, 1 `skipped`. У 18 старых записей теги пустые, у 1 — `unknown`. Реально размечено 38 вакансий. Частота тегов:

| Тег | Вакансий | Доля |
|---|---:|---:|
| python | 29 | 76% |
| backend | 20 | 53% |
| devops | 18 | 47% |
| data | 10 | 26% |
| ml | 9 | 24% |
| typescript | 5 | 13% |
| security | 4 | 11% |
| qa | 3 | 8% |
| go | 3 | 8% |
| management | 3 | 8% |
| analytics | 3 | 8% |
| mobile | 2 | 5% |
| frontend | 2 | 5% |
| javascript | 2 | 5% |
| embedded | 1 | 3% |
| c++ | 1 | 3% |
| rust | 1 | 3% |

Выборка маленькая и смещена в Python-каналы, поэтому в итоговый список добавляем ожидаемые языки и роли.

### Канонический список

Языки и технологии:

`python`, `javascript`, `typescript`, `java`, `go`, `php`, `c++`, `c#`, `ruby`, `kotlin`, `swift`, `rust`, `scala`, `1c`, `sql`

Направления и роли:

`backend`, `frontend`, `fullstack`, `mobile`, `devops`, `qa`, `data`, `ml`, `analytics`, `security`, `embedded`, `management`, `support`, `design`

Служебный `other` остаётся классификатору, но не показывается в клавиатуре.

По вопросам `ai` и `fullstack`:

- `ai` не делаем отдельным тегом: в существующей БД и промпте уже есть `ml`; разделение `ai`/`ml` будет дробить одинаковые вакансии. Добавляем алиасы `ai`, `artificial intelligence`, `machine learning`, `ии` → `ml`. Если позже понадобится отдельное направление LLM/GenAI, выделим его осознанно.
- `fullstack` добавляем отдельным тегом: пользователь, который хочет только fullstack-вакансии, не сможет выразить это тегами `backend` + `frontend`, потому что совпадение у нас по логике ИЛИ. У fullstack-вакансии классификатор может вернуть и `fullstack`, и `backend`/`frontend` в пределах лимита тегов. В `TAG_ALIASES` нормализованный ключ `full_stack` → `fullstack`.

Алиасы. `normalize_tag()` сначала приводит строку к нижнему регистру и заменяет пробелы/дефисы на `_`, поэтому ключи `TAG_ALIASES` должны быть уже в нормализованном виде: `python3` → `python`, `js` → `javascript`, `ts` → `typescript`, `golang` → `go`, `cpp`/`cplusplus` → `c++`, `csharp` → `c#`, `dev_ops` → `devops`, `techsupport`/`tech_support` → `support`, `machine_learning`/`artificial_intelligence`/`ai`/`ии` → `ml`, `full_stack` → `fullstack`, `back_end` → `backend`, `front_end` → `frontend`. Существующие `dev_ops`, `techsupport`, `tech_support` сохраняем; список можно уточнить после первых недель работы.

## Что меняется в существующем коде после asyncio

### 1. Каталоги тегов и категорий

Выносим теги в `sieve_jobs/tags.py`:

- `CANONICAL_TAGS` — список для классификатора;
- `SUBSCRIBABLE_TAGS` — список для клавиатуры (без `other`);
- `TAG_ALIASES` и `normalize_tag()`;
- проверка тега по каноническому списку.

Точки использования в текущем коде:

- `filtering/constants.py` — сейчас `TAG_SYSTEM_PROMPT` содержит зашитый список тегов (единственное место, где они перечислены; отдельного `CANONICAL_TAGS` пока нет). Собирать `TAG_SYSTEM_PROMPT` из `CANONICAL_TAGS`, например `f"... {', '.join(CANONICAL_TAGS)} ..."`, чтобы список не дублировался в тексте промпта.
- `filtering/parsing.py` — нормализацию `_parse_tag_item` брать из `tags.py`.
- `config/values.py` — `TAG_ALIASES`/`normalize_tag()` переносятся в `tags.py`, а `config/values.py` и `config/__init__.py` реэкспортируют их, чтобы существующие импорты `from sieve_jobs.config import normalize_tag` не сломались.
- `config/loader.py` — продолжает нормализовать `target_tags` через общий `normalize_tag()`.
- `filtering/__init__.py` — сохраняет публичные реэкспорты (`TAG_SYSTEM_PROMPT` и др.) для текущих импортов.

Категории сейчас тоже продублированы и уже могут разойтись: `VALID_FILTER_CATEGORIES` объявлен в `db.py`, `FILTERED_CATEGORIES` — в `filtering/constants.py`, а названия и описания категорий зашиты в `SYSTEM_PROMPT`. Выносим их в `sieve_jobs/categories.py`:

- `CATEGORY_DESCRIPTIONS` — упорядоченный словарь `каноническая категория -> описание` для всех категорий;
- `VALID_FILTER_CATEGORIES = frozenset(CATEGORY_DESCRIPTIONS)`;
- `FILTERED_CATEGORIES` — подмножество фильтруемых категорий, полученное из того же списка.

Использование:

- `filtering/constants.py` собирает `SYSTEM_PROMPT` из `CATEGORY_DESCRIPTIONS` и `VALID_FILTER_CATEGORIES`, чтобы описания и список значений не дублировались.
- `SYSTEM_PROMPT` переименовать в `CLASSIFY_SYSTEM_PROMPT` (выбранный вариант; обновить `filtering/client.py`, `filtering/__init__.py` и импорты).
- `db.py` и `filtering/parsing.py` берут `VALID_FILTER_CATEGORIES` из `categories.py`; `filtering/models.py` берёт `FILTERED_CATEGORIES` оттуда же. В `db.py` можно оставить реэкспорт для совместимости, если он нужен существующим импортам.
- Тесты и документация обновляются под новые имена/источник.

### 2. Классификация для персональной рассылки

В `processor/processing.py`:

- `MessageProcessor` и `process_messages` получают `personal_enabled` (из `config` через `processor/sources.py::_process_messages_for_source`).
- `_classify`: если `filter_mode == "off"`, но `personal_enabled`, категория всё равно классифицируется, чтобы отличить вакансию от не-вакансии; фильтрация канала при этом остаётся выключенной. Если `filter_mode != "off"`, используется существующий результат.
- `_should_classify_tags`: убрать требование `bool(self.target_tags)`; условие — `classification.result is not None`, `category == "vacancy"` и (`personal_enabled` или `tag_mode != "off"`).
- `TagOutcome`: сейчас хранит только `tags: str | None` (строка для `published_posts`, логов и текста поста), `result`, `error`, `matches_target`; кортеж `confident_tags` вычисляется в `_build_tag_outcome` и теряется. Добавить поле `confident_tags: tuple[str, ...] = ()` и заполнять его в `_build_tag_outcome`; для `unknown`/`unclear` кортеж пустой.
- `_get_filter_reason` и канальный `tag_mode: enforce` не менять: персональная рассылка не влияет на фильтрацию канала.
- `personal.enqueue_post(...)` вызывается в `_handle_ready_message` после успешного `_prepare_message` и до проверки `filter_reason`/отправки в канал, если `not dry_run` и `personal_enabled`. Это отдельная короткая транзакция; при повторной обработке после ошибки канала дубли отсекает `INSERT OR IGNORE` по уникальному ключу. Поэтому доставка не зависит ни от глобального фильтра канала, ни от ошибки отправки в основной канал.
- Для `unknown`/`unclear`, не-вакансий, `dry_run`, постов без подготовленного сообщения и без подходящих активных подписчиков `personal_posts`/`personal_deliveries` не создаются.
- Формат поста и смысл полей канала не меняются. Если `filter_mode == "off"`, категория из `_classify` используется только для проверки `vacancy`: в `prepare_message` она не передаётся, `published_posts.filter_category` остаётся `NULL`. Если `tag_mode == "off"`, теги, полученные для персональной рассылки, не добавляются в текст канала и не пишутся в `published_posts.tags`; они сохраняются только в `personal_posts.tags`. В `processor/processing.py` (`_prepare_message`, `_record_sent_message`, `_save_filtered_post`) передавать category/tags в канальные поля только по режимам канала. `personal_posts` получает подготовленный `prepared.text`/`reply_markup`.

Конфиг персональной рассылки отдельный, например:

```yaml
personal_enabled: true
```

- `config/models.py`: добавить `personal_enabled: bool = False` в `Config`.
- `config/loader.py`: разобрать флаг и требовать `FILTER_API_KEY`, если `filter_mode != "off"` или `personal_enabled`.
- `cli/__init__.py::build_classifier`: сейчас возвращает `None` при `filter_mode == "off"`; создавать классификатор также при `personal_enabled` (и при `tag_mode != "off"` для полноты).
- `processor/runner.py::_validate_processing_config`: разрешать `classifier is None` только когда `filter_mode == "off"`, `tag_mode == "off"` и `personal_enabled` выключен.
- Правила `config/loader.py::_validate_tag_config` для канала (`tag_mode != "off"` требует `filter_mode != "off"` и непустых `target_tags`) не ослабляем; `personal_enabled` на них не влияет.
- При `personal_enabled: true` классификатор создаётся и используется, даже если `filter_mode`/`tag_mode` канала выключены. Настройки `target_tags`, `tag_mode`, `filter_mode` для канала остаются прежними.

### 3. Bot API

`sieve_jobs/bot_api.py` остаётся модулем. После шага 0 методы асинхронные; добавить:

- `get_updates(offset, timeout)`;
- `answer_callback_query(callback_query_id)`;
- `edit_message_reply_markup(chat_id, message_id, reply_markup)`;
- сохранять `error_code` в `BotApiError`, чтобы отличать `403` (бот заблокирован).

Long polling нужен только для команд и нажатий кнопок. Для `get_updates` таймаут HTTP-клиента должен быть больше таймаута long polling. В БД `chat_id` хранится как `int`, в методы Bot API передаётся строкой.

## Пакет `sieve_jobs/personal/`

```text
sieve_jobs/personal/
    __init__.py    # публичный API: enqueue_post, запуск personal-задач
    storage.py     # таблицы, миграции и SQL-запросы personal-модуля
    commands.py    # /start, /set_tags, /tags, /stop, /help, клавиатура
    updates.py     # getUpdates, разбор message/callback_query
    delivery.py    # pending-доставки, отправка, очистка старых записей
    runner.py      # asyncio-задачи и их отмена
```

### Таблицы

Хранилище личного кабинета принадлежит `sieve_jobs/personal/storage.py`; `db.py` не импортирует `personal` и не знает о его таблицах. `personal.init_storage(connection)` вызывается в `cli/__init__.py` после `await init_db(connection)` (идемпотентно; достаточно при `personal_enabled`).

```sql
CREATE TABLE IF NOT EXISTS subscribers (
    chat_id INTEGER PRIMARY KEY,
    tags TEXT NOT NULL DEFAULT '',       -- python,devops
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS personal_posts (
    source TEXT NOT NULL,
    source_message_id INTEGER NOT NULL,
    message_text TEXT NOT NULL,
    reply_markup TEXT,
    tags TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    PRIMARY KEY (source, source_message_id)
);

CREATE TABLE IF NOT EXISTS personal_deliveries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    source_message_id INTEGER NOT NULL,
    chat_id INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',  -- pending | sent | failed
    attempts INTEGER NOT NULL DEFAULT 0,
    target_message_id INTEGER,
    error TEXT,
    created_at TEXT NOT NULL,
    sent_at TEXT,
    UNIQUE (source, source_message_id, chat_id),
    FOREIGN KEY (source, source_message_id)
        REFERENCES personal_posts(source, source_message_id)
        ON DELETE CASCADE
);
```

- `personal_posts` — фактический текст и кнопки конкретной вакансии, отправляемой в ЛС. Это не шаблоны; шаблоны ответов бота лежат в коде. Строка создаётся только если есть хотя бы один подходящий активный подписчик.
- `personal_deliveries` — outbox-таблица: одна строка на пару «пост + подписчик». `pending` живёт до успешной отправки или терминальной ошибки; при перезапуске pending-строки остаются и будут отправлены.
- `subscribers.tags` — нормализованная строка тегов через запятую. `active = 0` ставится `/stop` или автоматически при `403`; `/start` снова ставит `1`.

### `published_posts` и `personal_posts`: почему разделяем

`published_posts` — это журнал обработки поста для основного канала: статус публикации (`sent`/`skipped`/`failed`), `target_message_id`, причина фильтра, курсор/дедупликация. Он хранит служебное состояние канала, а не контент для личного кабинета.

За отдельные таблицы:

- личный модуль владеет своими данными и не меняет схему основного пайплайна;
- `personal_posts` и `personal_deliveries` можно безопасно чистить по возрасту, не трогая `published_posts` и его дедупликацию;
- меньше риск, что миграция/очистка личного кабинета заденет публикацию в канал;
- чище переносится на PostgreSQL: отдельные таблицы, свои индексы, при необходимости партиционирование по `created_at`;
- `published_posts` не раздувается текстами постов, которые никому не доставляются.

Против:

- на одну таблицу больше и нужен join `personal_deliveries` → `personal_posts`;
- одна и та же вакансия может храниться дважды: метаданные в `published_posts` и текст в `personal_posts`;
- в SQLite раздельные таблицы не дают потабличных блокировок: блокируется база целиком (один писатель на БД), так что с точки зрения конкурентности выигрыша нет. Выигрыш в изоляции модулей, очистке и будущем Postgres.

Вывод: раздельные таблицы лучше подходят под независимый модуль и очистку.

### Очистка outbox

Раз в сутки (можно проверять по времени в цикле доставки, без отдельной задачи):

- удалять `personal_posts`, созданные раньше 7 дней назад, у которых нет `pending`-доставок; `ON DELETE CASCADE` удалит их `sent`/`failed` доставки;
- если пост старый, но у него ещё есть `pending` (например, долгий сбой), не удалять;
- можно дополнительно чистить `failed`-доставки старше 7 дней.

Так outbox не растёт бесконечно, а гарантия доставки pending-строк сохраняется.

### Команды и клавиатура

Инлайн-клавиатура: 3 колонки, кнопка на тег; выбранный тег помечается `✅`. Внизу кнопка «Очистить». Нажатие сразу меняет БД и обновляет разметку сообщения.

`callback_data`:

- `tag:python` / `untag:python` — включить/выключить тег;
- `clear` — очистить все теги.

Действия идемпотентны: `tag:python` всегда включает, `untag:python` всегда выключает. Повторная доставка update после перезапуска не переключит тег обратно. Имя тега проверяем по `SUBSCRIBABLE_TAGS`.

Команды:

- `/start` — создать/активировать подписчика, показать справку и клавиатуру.
- `/set_tags` — показать клавиатуру.
- `/tags` — показать выбранные теги и клавиатуру.
- `/stop` — `active = 0` для этого `chat_id`, теги сохранить, ответить подтверждением. Одна SQL-операция и один ответ, в пределах 15–20 строк.
- `/help` — список команд.

Команды и `callback_query` из не-private чатов игнорируем.

### Создание доставок

При обработке новой вакансии:

1. Получаем уверенные теги (`TagOutcome.confident_tags`). Для `unknown`/`unclear` или пустого кортежа уверенных тегов доставки не создаём.
2. Загружаем активных подписчиков, проверяем пересечение тегов — достаточно одного совпадения (ИЛИ).
3. Если совпадения есть, сохраняем `personal_posts` (`INSERT OR IGNORE`) и создаём `pending`-доставки (`INSERT OR IGNORE`).
4. Это отдельная короткая транзакция после `_prepare_message` (до проверки `filter_reason` и до отправки в канал). Запись результата в `published_posts` идёт позже своей транзакцией в `_save_filtered_post`/`_record_sent_message`/`_handle_send_error`; сетевые вызовы внутри транзакций не выполняются. Если пост позже повторно обрабатывается из-за ошибки канала, `INSERT OR IGNORE` не создаёт дублей.

Outbox даёт гарантию **at-least-once**: при падении между отправкой в Telegram и записью `sent` возможен повтор. Exactly-once с Bot API без ключа идемпотентности невозможен; для малой нагрузки принимаем.

### Задачи доставки и обновлений в asyncio

В одном event loop запускаются задачи:

- основной цикл сбора/публикации (`run_poll`);
- `personal_updates_loop`: long polling `get_updates` с таймаутом ~5 секунд, обработка команд и `callback_query`;
- `personal_delivery_loop`: выборка `pending`, отправка, обновление статусов, периодическая очистка.

Отправка в Telegram и запросы к LLM — асинхронные `await`, поэтому долгие операции не блокируют остальные задачи. Между `personal_updates_loop` и `personal_delivery_loop` можно не делить: для простоты допустимо оставить один `personal_loop`, который делает `getUpdates`, затем отправляет pending. Но с asyncio разделение на две задачи естественно и не требует ручного менеджмента потоков.

Запуск и остановка:

- `cli/__init__.py`: `main()` вызывает `asyncio.run(_run(args))`; `_run`, `_run_once`, `_run_poll` и работа с БД/`personal.init_storage` асинхронные.
- В режиме `poll` после инициализации БД создаются задачи `asyncio.create_task` (через `personal/runner.py`): `personal_updates_loop` и `personal_delivery_loop`; основной `run_poll` остаётся главным циклом. В `once`, `backfill` и `--dry-run` personal-задачи не запускаются, pending-доставки отправит следующий `poll`.
- При `KeyboardInterrupt` / завершении основного цикла задачи отменяются (`task.cancel()`), затем `asyncio.gather(..., return_exceptions=True)`, соединение закрывается в `finally`.
- `getUpdates` и `httpx` поддерживают отмену, поэтому остановка быстрая.

### SQLite в asyncio и транзакции

Выбираем один `aiosqlite.Connection` на приложение, обёрнутый в `Database` в `sieve_jobs/db.py`, и один `asyncio.Lock` вокруг доступа к БД. Для маленькой нагрузки это проще, чем несколько соединений и WAL: все запросы идут последовательно, зато нет конкурентных писателей и блокировок базы. `connect_db()` возвращает `Database`; функции `db.py` и `personal/storage.py` работают через него/транзакцию `tx`.

- Лок должен покрывать всю логическую транзакцию. Логическая операция часто состоит из нескольких запросов (например, `upsert_published_post` + `advance_cursor` + создание доставок). Если брать лок на каждый вызов отдельно, между ними вклинится другая корутина и транзакции перемешаются.
- Два допустимых способа оформить транзакцию:
  - если функция целиком состоит из работы с БД (пусть даже из нескольких SQL-вызовов), её можно пометить декоратором `@with_transaction`: декоратор берёт `asyncio.Lock`, открывает транзакцию и передаёт в функцию соединение/транзакцию `tx`; тело функции содержит только запросы к БД;
  - если функция кроме БД делает что-то ещё (сетевой вызов Telegram, LLM, t.me, сон), транзакцию открываем явно: `async with db.transaction() as tx:` только вокруг блока SQL, а не вокруг всей функции.
- Внутри транзакции helper-функции получают `tx` и лок не берут. `asyncio.Lock` не реентерабельный, поэтому вложенные декорированные функции и вложенные `db.transaction()` запрещены — будет дедлок.
- Одиночные чтения без явной транзакции тоже идут через методы обёртки, которые берут лок на время запроса, чтобы не читать во время чужой незакоммиченной транзакции.
- В текущем коде транзакции открываются через `with self.connection:` в `processor/processing.py` (`_handle_already_processed`, `_handle_unpublishable`, `_handle_classification_error`, `_handle_prepare_error`, `_save_filtered_post`, `_record_sent_message`, `_handle_send_error`) и `with connection:` в `processor/sources.py::run_initial_new_only` и `db.py::ensure_sources`; после шага 0 все эти места переходят на обёртку `Database`.
- С одним соединением WAL не нужен: конкурентных подключений нет. Оставляем `PRAGMA foreign_keys=ON` (уже включён в `connect_db`) и `busy_timeout=5000` (на случай внешнего `sqlite3`/бэкапа); `journal_mode` не меняем.
- `aiosqlite` использует один служебный поток на соединение, но он один и управляется библиотекой; собственных фоновых потоков нет.
- `PRAGMA` и миграции выполняются через `await connection.execute(...)`; `executescript` вызывается только на инициализации до запуска конкурентных задач (`db.init_db`, `personal.init_storage`).
- Нельзя держать транзакцию открытой во время сетевого `await` (Telegram, LLM, t.me): сначала короткая транзакция, commit/rollback, затем сеть. Правило фиксируем в codestyle после рефакторинга.
- При отмене задачи посреди транзакции обёртка делает `rollback` в `except BaseException` и пробрасывает исключение.
- `commit()`, `rollback()`, `execute()`, `fetchone()` у `aiosqlite` асинхронные.
- Привычный `async with connection:` для нескольких корутин на одном соединении не используем: явная обёртка с локом и `BEGIN`/`COMMIT`/`ROLLBACK` понятнее и не перемешивает транзакции.

## Этапы разработки

### Шаг 0. Переход существующего проекта на asyncio

- Заменить `requests` на `httpx.AsyncClient`, `sqlite3` на `aiosqlite` в `fetcher.py`, `filtering/client.py`, `bot_api.py`, `db.py`, `reader.py`, `processor/*`, `cli/__init__.py`.
- Сделать асинхронными `fetcher.py`, `filtering/client.py`, `bot_api.py`, `db.py`, `reader.py`, `processor/*` (`processing`, `sources`, `runner`, `history`, `cursor`), `cli/__init__.py`; `cli/parser.py`, `cli/render.py`, `sanitizer/`, `filtering/constants.py`, `filtering/parsing.py`, `filtering/models.py` оставить синхронными.
- Ввести обёртку `Database` в `db.py`: одно соединение `aiosqlite` и один `asyncio.Lock` на логические транзакции и запросы; `connect_db()` возвращает `Database`.
- Транзакции: декоратор `@with_transaction` на функциях, целиком состоящих из SQL; явный `async with db.transaction() as tx:` на блок SQL внутри смешанных функций с сетью; заменить все текущие `with connection`/`with self.connection`.
- Обновить `.claude/skills/codestyle/SKILL.md`: короткие транзакции без сетевых `await`, лок на всю логическую транзакцию, запрет вложенного взятия лока, `executescript` только на инициализации.
- Обновить тесты (138 текущих тестов) и зависимости (`httpx`, `aiosqlite`, `pytest-asyncio`/`anyio`); полный набор тестов зелёный.
- Ручная проверка на тестовом канале: поведение не изменилось.

### Шаг 1. Каталоги тегов и категорий, классификация

- `sieve_jobs/tags.py`: канонический список с `fullstack`, алиасы (`ai` → `ml` и др.), нормализация.
- `sieve_jobs/categories.py`: `CATEGORY_DESCRIPTIONS`, `VALID_FILTER_CATEGORIES`, `FILTERED_CATEGORIES`; `db.py` и `filtering/parsing.py`/`models.py` берут категории оттуда.
- `filtering/constants.py`: `SYSTEM_PROMPT` переименовать в `CLASSIFY_SYSTEM_PROMPT` и собирать из `CATEGORY_DESCRIPTIONS`; `TAG_SYSTEM_PROMPT` собирать из `CANONICAL_TAGS`. Обновить `filtering/client.py`, `filtering/__init__.py`, тесты.
- `filtering/parsing.py` и `config/loader.py` используют общий `normalize_tag`; `config/values.py`/`config/__init__.py` сохраняют реэкспорты.
- `processor/processing.py`: теги у каждой вакансии при `personal_enabled` или `tag_mode != off`, независимо от `target_tags`; `TagOutcome.confident_tags`; `_classify` работает при `personal_enabled` даже с `filter_mode: off` только для определения категории.
- `config/models.py`/`config/loader.py`/`cli/__init__.py::build_classifier`/`processor/runner.py`: флаг `personal_enabled`, требования к `FILTER_API_KEY` и классификатору.
- Сохранить существующую фильтрацию канала (`_get_filter_reason`, `target_tags`, `tag_mode: enforce`).

### Шаг 2. Пакет `personal` и хранилище

- Создать `sieve_jobs/personal/`.
- Добавить `subscribers`, `personal_posts`, `personal_deliveries`, функции работы и очистку в `personal/storage.py`; `personal.init_storage(connection)` вызывать из `cli/__init__.py` после `await init_db(connection)`.
- Настроить `Database` (одно соединение + `asyncio.Lock`), pragmas и идемпотентную инициализацию.
- Обновить `.claude/skills/codestyle/SKILL.md` правилами про транзакции и лок.
- Хук из `processor/processing.py::_handle_ready_message` после `_prepare_message`: создание `personal_posts` и `pending`-доставок для подходящих подписчиков отдельной короткой транзакцией.

### Шаг 3. Команды, кнопки и asyncio-задачи

- Методы Bot API: `get_updates`, `answer_callback_query`, `edit_message_reply_markup`, `error_code`.
- Клавиатура и команды `/start`, `/set_tags`, `/tags`, `/stop`, `/help`.
- Игнорирование не-private чатов.
- Запуск `personal_updates` и `personal_delivery` задач в общем event loop, корректная отмена.

### Шаг 4. Доставка и очистка

- Отправка `pending`, статусы `sent`/`failed`, обработка `403`.
- Очистка старых `personal_posts`/`personal_deliveries` без pending.
- Тесты: матчинг, дубли, ошибки, отмена задач, очистка, отсутствие влияния на канал.

### Шаг 5. Проверка и документация

- Ручная проверка на тестовом боте и канале.
- Обновить `README.md`, `config.example.yaml` (`personal_enabled`, `tag_mode` канала).
- Проверить, что бот не реагирует на группы и в BotFather закрыто добавление в группы.

## Риски и ограничения

- Telegram не даёт писать пользователю, пока он не нажал `/start`; при `403` подписчик деактивируется.
- Возможен дубль в ЛС при падении между отправкой и записью `sent` (at-least-once).
- Один токен бота — один активный polling-процесс; второй запуск получит конфликт `getUpdates`.
- Переход на asyncio затрагивает много существующего кода и тестов — делаем отдельным шагом до фичи.
- Список тегов и промпт стоит проверить на реальных постах после запуска.
