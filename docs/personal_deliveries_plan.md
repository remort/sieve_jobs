# План: персональные подписки на теги в ЛС бота

Актуализировано под состояние репозитория на 27.12.2026: проект работает на `asyncio` (`httpx`, `aiosqlite`, один `aiosqlite.Connection` в `Database` с `asyncio.Lock`). Из конфигурации удалены `filter_mode` и `tag_mode`: классификация и фильтрация не-вакансий включены всегда, теги у вакансий извлекаются всегда, `target_channel_tags` необязателен и только сужает публикацию в канал. Каналы задаются в `SOURCE_CHANNELS`, канонические теги и алиасы — в обязательной секции `config.yaml`.

## Цель

Каждый пользователь пишет боту `/start`, выбирает теги кнопками и получает в личные сообщения новые вакансии, у которых есть хотя бы один из его тегов. Публикация в основной канал и её фильтрация остаются как есть.

## Принятые решения

- Персональная рассылка — отдельный пакет `sieve_jobs/personal/` и отдельная функциональность. Она не зависит от `target_channel_tags`, фильтрации не-вакансий и других настроек публикации в канал. У неё свой флаг `personal_deliveries_enabled` в конфиге.
- Для персональной рассылки — отдельные таблицы `personal_posts` и `personal_deliveries`. `published_posts` остаётся таблицей публикации в основной канал.
- Работаем только в личных сообщениях бота. В BotFather отключаем добавление в группы (`/setjoingroups`), а в коде обрабатываем только `message.chat.type == "private"` и `callback_query.message.chat.type == "private"`.
- Теги классифицируются у каждой вакансии всегда (как и сейчас), независимо от `personal_deliveries_enabled`. Глобальные `target_channel_tags` на персональную доставку не влияют.
- Персональная доставка — отдельные таблицы в SQLite, без Redis/Celery и других брокеров. Фоновые задачи — обычные `asyncio.Task` в общем event loop.
- Пользователь получает только новые вакансии после подписки. Историю из БД не рассылаем.
- Теги выбираются инлайн-клавиатурой. Текстовый ввод тегов не принимаем.
- Команды: `/start`, `/set_tags`, `/tags`, `/stop`, `/help`.
- `/stop` ставит `subscribers.active = 0`, теги сохраняет.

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

### Канонический список и конфигурация

Канонические теги и алиасы живут в обязательной секции `config.yaml`: `tags` (непустой список, обязательно включает `other`) и `tag_aliases` (необязательный словарь нормализованный алиас → канонический тег). Встроенного списка-замены в коде нет: `sieve_jobs/tags.py` содержит только нормализацию, проверку имени и `subscribable_tags(tags)` (список без `other`).

В рамках инсталляции `tags` можно дополнять, но нежелательно удалять: удалённый тег игнорируется у существующих подписчиков, не показывается в новых диалогах/клавиатуре и не участвует в новых доставках.

Языки и технологии:

`python`, `javascript`, `typescript`, `java`, `go`, `php`, `c++`, `c#`, `ruby`, `kotlin`, `swift`, `rust`, `scala`, `1c`, `sql`

Направления и роли:

`backend`, `frontend`, `fullstack`, `mobile`, `devops`, `qa`, `data`, `ml`, `analytics`, `security`, `embedded`, `management`, `support`, `design`

Служебный `other` остаётся классификатору, но не показывается в клавиатуре.

По вопросам `ai` и `fullstack`:

- `ai` не делаем отдельным тегом: в существующей БД и промпте уже есть `ml`; разделение `ai`/`ml` будет дробить одинаковые вакансии. Добавляем алиасы `ai`, `artificial intelligence`, `machine learning`, `ии` → `ml`. Если позже понадобится отдельное направление LLM/GenAI, выделим его осознанно.
- `fullstack` добавляем отдельным тегом: пользователь, который хочет только fullstack-вакансии, не сможет выразить это тегами `backend` + `frontend`, потому что совпадение у нас по логике ИЛИ. У fullstack-вакансии классификатор может вернуть и `fullstack`, и `backend`/`frontend` в пределах лимита тегов. В `tag_aliases` нормализованный ключ `full_stack` → `fullstack`.

Алиасы. `normalize_tag()` сначала приводит строку к нижнему регистру и заменяет пробелы/дефисы на `_`, поэтому ключи `tag_aliases` должны быть уже в нормализованном виде: `python3` → `python`, `js` → `javascript`, `ts` → `typescript`, `golang` → `go`, `cpp`/`cplusplus` → `c++`, `csharp` → `c#`, `dev_ops` → `devops`, `techsupport`/`tech_support` → `support`, `machine_learning`/`artificial_intelligence`/`ai`/`ии` → `ml`, `full_stack` → `fullstack`, `back_end` → `backend`, `front_end` → `frontend`. Существующие `dev_ops`, `techsupport`, `tech_support` сохраняем; список можно уточнить после первых недель работы.

## Что меняется в существующем коде

### 1. Каталоги тегов и категорий

В `sieve_jobs/tags.py` выносим общие операции с тегами:

- `normalize_tag_name()` / `normalize_tag(raw_tag, aliases)` — нормализация и разрешение алиасов;
- `is_valid_tag_name()` — проверка символов и лимита 48 байт на имя тега;
- `subscribable_tags(tags)` — список для клавиатуры (без `other`);
- `OTHER_TAG = "other"`.

Канонические теги и алиасы задаются в `config.yaml`; `Config.tags` и `Config.tag_aliases` передаются в классификатор и personal-команды.

Точки использования:

- `config/loader.py` валидирует обязательный `tags` (непустой, без дублей, с `other`) и необязательный `tag_aliases`; `target_channel_tags` нормализуются с учётом алиасов.
- `filtering/constants.py`: `build_tag_system_prompt(tags)` собирается из переданных тегов.
- `filtering/parsing.py`: нормализация `_parse_tag_item` берёт `normalize_tag` из `tags.py`, неизвестный тег сводится к `other`.
- `config/__init__.py` реэкспортирует `normalize_tag`, `normalize_tag_name`, `is_valid_tag_name`.
- `filtering/__init__.py` сохраняет публичные реэкспорты.

Категории сейчас тоже продублированы: `VALID_FILTER_CATEGORIES` объявлен в `db.py`, `FILTERED_CATEGORIES` — в `filtering/constants.py`, названия и описания категорий зашиты в `SYSTEM_PROMPT`. Выносим их в `sieve_jobs/categories.py`:

- `CATEGORY_DESCRIPTIONS` — упорядоченный словарь `каноническая категория -> описание` для всех категорий;
- `VALID_FILTER_CATEGORIES = frozenset(CATEGORY_DESCRIPTIONS)`;
- `FILTERED_CATEGORIES` — подмножество фильтруемых категорий (`resume`, `ad`, `commercial_offer`).

Использование:

- `filtering/constants.py` собирает `CLASSIFY_SYSTEM_PROMPT` из `CATEGORY_DESCRIPTIONS` и `VALID_FILTER_CATEGORIES`.
- `SYSTEM_PROMPT` переименован в `CLASSIFY_SYSTEM_PROMPT` (обновить `filtering/client.py`, `filtering/__init__.py`).
- `db.py` и `filtering/parsing.py` берут `VALID_FILTER_CATEGORIES` из `categories.py`; `filtering/models.py` берёт `FILTERED_CATEGORIES` оттуда же. В `db.py` остаётся реэкспорт для совместимости.
- Тесты и документация обновляются под новые имена/источник.

### 2. Классификация и персональная рассылка

В `processor/processing.py`:

- `MessageProcessor` и `process_messages` получают `personal_deliveries_enabled` и доступные теги (из `config` через `processor/channels.py::_process_messages_for_channel`).
- Классификация категории и тегов уже выполняется всегда: `_classify` вызывается для каждого поста, `_should_classify_tags` — для каждой вакансии. Условия `filter_mode`/`tag_mode` в коде больше нет, добавлять их не нужно.
- `TagOutcome`: сейчас хранит `tags: str | None` (строка для `published_posts`, логов и текста поста), `result`, `error`, `matches_target`. Добавить поле `confident_tags: tuple[str, ...] = ()` и заполнять его в `_build_tag_outcome`; для `unknown`/`unclear` кортеж пустой.
- `_get_filter_reason` и фильтрация по `target_channel_tags` не меняются: персональная рассылка не влияет на канал.
- `personal.enqueue_post(...)` вызывается в `_handle_ready_message` после успешного `_prepare_message` и до проверки `filter_reason`/отправки в канал, если `not dry_run` и `personal_deliveries_enabled`. Это отдельная короткая транзакция; при повторной обработке после ошибки канала дубли отсекает `INSERT OR IGNORE` по уникальному ключу. Поэтому доставка не зависит ни от глобальной фильтрации канала, ни от ошибки отправки в основной канал.
- Для `unknown`/`unclear`, не-вакансий, `dry_run`, постов без подготовленного сообщения и без подходящих активных подписчиков `personal_posts`/`personal_deliveries` не создаются.
- Формат поста канала и смысл его полей не меняются: `personal_posts` получает подготовленный `prepared.text`/`reply_markup`.

Конфиг персональной рассылки отдельный:

```yaml
personal_deliveries_enabled: false
```

- `config/models.py`: добавить `personal_deliveries_enabled: bool = False` в `Config`.
- `config/loader.py`: разобрать булев флаг `personal_deliveries_enabled` (по умолчанию `false`).
- Классификатор обязателен всегда (как и сейчас) — `GROQ_API_KEY_1` или провайдеры в секции `classifier`; `personal_deliveries_enabled` на это не влияет.
- `config.example.yaml` и `README.md` описывают флаг.

### 3. Bot API

`sieve_jobs/telegram/` — общий клиент Bot API для публикации в канал и личных рассылок. Методы асинхронные; добавить:

- `get_updates(offset, timeout)`;
- `answer_callback_query(callback_query_id)`;
- `edit_message_reply_markup(chat_id, message_id, reply_markup)`;
- сохранять `error_code` в `BotApiError`, чтобы отличать `403` (бот заблокирован).

Long polling нужен только для команд и нажатий кнопок. Для `get_updates` таймаут HTTP-клиента должен быть больше таймаута long polling. В БД `chat_id` хранится как `int`, в методы Bot API передаётся строкой.

## Пакет `sieve_jobs/personal/`

```text
sieve_jobs/personal/
    __init__.py    # публичный API: init_storage, enqueue_post, запуск/остановка personal-задач
    storage.py     # таблицы, миграции и SQL-запросы personal-модуля
    commands.py    # /start, /set_tags, /tags, /stop, /help, клавиатура
    updates.py     # getUpdates, разбор message/callback_query
    delivery.py    # pending-доставки, отправка, очистка старых записей
    runner.py      # asyncio-задачи и их отмена
```

### Таблицы

Хранилище личного кабинета принадлежит `sieve_jobs/personal/storage.py`; `sieve_jobs/database.py` и `sieve_jobs/publication/storage/` не импортируют `personal` и не знают о его таблицах. `personal.init_storage(connection)` вызывается в `cli/__init__.py` после `await init_db(connection)` при `personal_deliveries_enabled` (идемпотентно).

```sql
CREATE TABLE IF NOT EXISTS subscribers (
    chat_id INTEGER PRIMARY KEY,
    tags TEXT NOT NULL DEFAULT '',       -- python,devops
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS personal_posts (
    post_key TEXT PRIMARY KEY,           -- channel_id/channel_message_id
    message_text TEXT NOT NULL,
    reply_markup TEXT,
    tags TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS personal_deliveries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    post_key TEXT NOT NULL,
    chat_id INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',  -- pending | sent | failed
    attempts INTEGER NOT NULL DEFAULT 0,
    target_message_id INTEGER,
    error TEXT,
    created_at TEXT NOT NULL,
    sent_at TEXT,
    UNIQUE (post_key, chat_id),
    FOREIGN KEY (post_key)
        REFERENCES personal_posts(post_key)
        ON DELETE CASCADE
);
```

- `personal_posts` — фактический текст и кнопки конкретной вакансии, отправляемой в ЛС; `post_key` общий с `published_posts` (`channel_id/channel_message_id`). Строка создаётся только если есть хотя бы один подходящий активный подписчик.
- `personal_deliveries` — outbox-таблица: одна строка на пару «пост + подписчик». `pending` живёт до успешной отправки или ошибки; при перезапуске pending-строки остаются и будут отправлены.
- `subscribers.tags` — нормализованная строка тегов через запятую. `active = 0` ставится `/stop` или автоматически при `403`; `/start` снова ставит `1`.

### `published_posts` и `personal_posts`

`published_posts` — журнал обработки поста для основного канала (статус, `target_message_id`, причина фильтра, курсор/дедупликация). Отдельные таблицы дают личному модулю собственные данные, безопасную очистку по возрасту и не задевают дедупликацию канала; при переходе на PostgreSQL их проще партиционировать. С одним соединением SQLite выигрыша в конкурентности нет, выигрыш в изоляции модулей.

### Очистка outbox

Раз в сутки (проверяется по времени в цикле доставки, без отдельной задачи):

- удалять `personal_posts`, созданные раньше 7 дней назад, у которых нет `pending`-доставок; `ON DELETE CASCADE` удалит их `sent`/`failed` доставки;
- если пост старый, но у него ещё есть `pending`, не удалять.

### Команды и клавиатура

Инлайн-клавиатура: 3 колонки, кнопка на тег; выбранный тег помечается `✅`. Внизу кнопка «Очистить». Нажатие сразу меняет БД и обновляет разметку сообщения.

`callback_data`:

- `tag:python` / `untag:python` — включить/выключить тег;
- `clear` — очистить все теги.

Действия идемпотентны: `tag:python` всегда включает, `untag:python` всегда выключает. Имя тега проверяем по `subscribable_tags(config.tags)`; удалённые из конфига теги игнорируются в существующих подписках, не показываются в клавиатуре и не участвуют в новых доставках.

Команды:

- `/start` — создать/активировать подписчика, показать справку и клавиатуру.
- `/set_tags` — показать клавиатуру.
- `/tags` — показать выбранные теги и клавиатуру.
- `/stop` — `active = 0` для этого `chat_id`, теги сохранить, ответить подтверждением.
- `/help` — список команд.

Команды и `callback_query` из не-private чатов игнорируем.

### Создание доставок

При обработке новой вакансии (`_handle_ready_message`, до фильтрации и отправки в канал):

1. Получаем уверенные теги (`TagOutcome.confident_tags`). Для `unknown`/`unclear` или пустого кортежа доставки не создаём; теги вне текущего `config.tags` и `other` отбрасываем.
2. В одной короткой транзакции загружаем активных подписчиков, проверяем пересечение тегов — достаточно одного совпадения (ИЛИ).
3. Если совпадения есть, сохраняем `personal_posts` (`INSERT OR IGNORE`) и создаём `pending`-доставки (`INSERT OR IGNORE`).
4. Сетевые вызовы внутри транзакций не выполняются. Запись в `published_posts` идёт позже своей транзакцией. При повторной обработке после ошибки канала `INSERT OR IGNORE` не создаёт дублей.

Outbox даёт гарантию **at-least-once**: при падении между отправкой в Telegram и записью `sent` возможен повтор. Exactly-once с Bot API без ключа идемпотентности невозможен; для малой нагрузки принимаем.

### Задачи доставки и обновлений в asyncio

В одном event loop запускаются задачи:

- основной цикл сбора/публикации (`run_poll`);
- `personal_updates_loop`: long polling `get_updates` с таймаутом ~5 секунд, обработка команд и `callback_query`;
- `personal_delivery_loop`: выборка `pending`, отправка, обновление статусов, периодическая очистка.

Отправка в Telegram и запросы к LLM — асинхронные `await`, долгие операции не блокируют остальные задачи.

Запуск и остановка:

- `cli/__init__.py`: `_run_poll` при `personal_deliveries_enabled`, `poll` и `not dry_run` запускает задачи через `personal/runner.py`; основной `run_poll` остаётся главным циклом. В `once`, `backfill`, `dedup-backfill` и `--dry-run` personal-задачи не запускаются, pending-доставки отправит следующий `poll`.
- При `KeyboardInterrupt` / завершении основного цикла задачи отменяются (`task.cancel()`), затем `asyncio.gather(..., return_exceptions=True)`; соединение закрывается контекстным менеджером `open_db`.

### SQLite в asyncio и транзакции

Уже реализовано в `sieve_jobs/database.py`: один `aiosqlite.Connection` на приложение, обёрнутый в `Database`, и один `asyncio.Lock` вокруг доступа к БД. `personal/storage.py` использует те же правила:

- лок/транзакция на всю логическую операцию, а не на отдельный запрос;
- функции, целиком состоящие из SQL, можно помечать `@with_transaction`: декоратор берёт лок и передаёт `tx`;
- в смешанных функциях (сеть, LLM, сон) транзакция открывается явно `async with db.transaction() as tx:` только вокруг блока SQL;
- внутри транзакции helper-функции получают `tx` и лок не берут; вложенные `@with_transaction`/`db.transaction()` запрещены;
- одиночные чтения/записи идут через методы `Database`, берущие лок;
- `executescript` только на инициализации (`publication.storage.init_db`, `personal.init_storage`);
- отмена задачи посреди транзакции откатывает её (`ROLLBACK` в `except BaseException`).

## Этапы разработки

### Шаг 1. Каталоги тегов и категорий

- `sieve_jobs/tags.py`: `normalize_tag_name()`, `normalize_tag()`, `is_valid_tag_name()`, `subscribable_tags()`, `OTHER_TAG`; канонический список и алиасы — в `config.yaml`.
- `sieve_jobs/categories.py`: `CATEGORY_DESCRIPTIONS`, `VALID_FILTER_CATEGORIES`, `FILTERED_CATEGORIES`; `db.py`, `filtering/parsing.py`, `filtering/models.py` берут категории оттуда.
- `filtering/constants.py`: `CLASSIFY_SYSTEM_PROMPT` из `CATEGORY_DESCRIPTIONS`, `build_tag_system_prompt(tags)` из `config.tags`; обновить `filtering/client.py`, `filtering/__init__.py`, тесты.
- `config/loader.py`: обязательный `tags`, необязательный `tag_aliases`, валидация `target_channel_tags`.

### Шаг 2. Флаг, пакет `personal` и хранилище

- `config/models.py`/`config/loader.py`: `personal_deliveries_enabled`.
- Создать `sieve_jobs/personal/` с `storage.py`: `subscribers`, `personal_posts`, `personal_deliveries`, матчинг, очистка.
- `personal.init_storage(connection)` вызывать в `cli/__init__.py` после `await init_db(connection)` при `personal_deliveries_enabled`.
- `TagOutcome.confident_tags` и хук `enqueue_post` в `processor/processing.py::_handle_ready_message` после `_prepare_message` до проверки `filter_reason`/отправки.

### Шаг 3. Команды, кнопки и asyncio-задачи

- Методы Bot API: `get_updates`, `answer_callback_query`, `edit_message_reply_markup`, `error_code`.
- Клавиатура и команды `/start`, `/set_tags`, `/tags`, `/stop`, `/help`.
- Игнорирование не-private чатов.
- Запуск `personal_updates` и `personal_delivery` задач в общем event loop, корректная отмена.

### Шаг 4. Доставка и очистка

- Отправка `pending`, статусы `sent`/`failed`, `attempts`, обработка `403` с деактивацией подписчика.
- Очистка старых `personal_posts`/`personal_deliveries` без pending.
- Тесты: матчинг, дубли, ошибки, отмена задач, очистка, отсутствие влияния на канал.

### Шаг 5. Проверка и документация

- Ручная проверка на тестовом боте и канале.
- Обновить `README.md`, `config.example.yaml` (`personal_deliveries_enabled`).
- Проверить, что бот не реагирует на группы и в BotFather закрыто добавление в группы.

## Риски и ограничения

- Telegram не даёт писать пользователю, пока он не нажал `/start`; при `403` подписчик деактивируется.
- Возможен дубль в ЛС при падении между отправкой и записью `sent` (at-least-once).
- Один токен бота — один активный polling-процесс; второй запуск получит конфликт `getUpdates`.
- Список тегов и промпт стоит проверить на реальных постах после запуска.
