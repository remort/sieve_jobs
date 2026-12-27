# sieve_jobs

Бот-агрегатор текстовых постов из публичных Telegram-каналов в один целевой канал.

Читает публичные каналы через `https://t.me/s/<username>` (без браузера, Telethon и пользовательского аккаунта), переносит текст с разметкой, ссылками и URL-кнопками, добавляет в конец поста ссылку на оригинал. Медиа не переносится. Состояние хранится в SQLite.

Документация:

- `docs/mvp_plan.md` — требования к MVP.
- `docs/coding_plan.md` — план разработки.

## Требования

- Python 3.11+.
- Бот Telegram, добавленный администратором в целевой канал с правом публикации сообщений.
- Доступ к `https://t.me/s/` и `https://api.telegram.org`.
- Ключ хотя бы одного провайдера классификатора из `config.yaml` (Gemini `GEMINI_API_KEY`, OpenRouter `OPENROUTER_API_KEY`, Groq `GROQ_API_KEY_1`), либо одиночный OpenAI-совместимый endpoint через `GROQ_API_KEY_1`/`FILTER_*`.

## Установка

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
```

## Настройка бота и канала

1. Создайте бота у `@BotFather` и получите токен.
2. Добавьте бота администратором в целевой канал с правом публикации сообщений.
3. Скопируйте пример конфигурации и укажите целевой канал и настройки фильтрации:

```bash
cp config.example.yaml config.yaml
```

4. Скопируйте пример окружения и заполните значения:

```bash
cp .env-example .env
```

В `.env` хранятся:

```dotenv
SOURCE_CHANNELS="pythonrabota,devs_it,forpython"
GROQ_API_KEY_1="gsk_replace-me"
GROQ_API_KEY_2="gsk_replace-me"
GEMINI_API_KEY="replace-me"
OPENROUTER_API_KEY="replace-me"
TELEGRAM_BOT_TOKEN="123456:replace-me"
```

- `TELEGRAM_BOT_TOKEN` — токен бота из `@BotFather` (не храните его в репозитории и в `config.yaml`). Обязателен для обычного запуска (`once`, `poll`, `backfill`); для `--dry-run` не требуется.
- `SOURCE_CHANNELS` — список публичных каналов через запятую (можно по одному в строке; `@` в начале имени допускается).
- `GROQ_API_KEY_1` — ключ Groq (или другая непустая строка для локального OpenAI-совместимого endpoint, если секция `classifier` не используется).
- `GROQ_API_KEY_2` — необязательный второй ключ Groq с другого аккаунта; добавляет отдельную квоту и свой cooldown.
- `GEMINI_API_KEY`, `OPENROUTER_API_KEY` — ключи провайдеров для секции `classifier` в `config.yaml`. Провайдер без заданного ключа просто пропускается.

Файл `.env` добавлен в `.gitignore` и в репозиторий не попадает. Переменные окружения, заданные в оболочке, имеют приоритет над значениями из `.env`.

5. При необходимости задайте необязательные переменные окружения:

```bash
export FILTER_BASE_URL="https://api.groq.com/openai/v1"  # по умолчанию
export FILTER_MODEL="openai/gpt-oss-20b"                 # по умолчанию
export FILTER_TAG_MODEL="llama-3.1-8b-instant"           # по умолчанию равен FILTER_MODEL
export PORT="10000"                                      # порт health-check сервера, по умолчанию 10000
```

## Переменные окружения

| Переменная | Обязательна | По умолчанию | Назначение |
|---|---|---|---|
| `TELEGRAM_BOT_TOKEN` | да, кроме `--dry-run` | — | Токен бота Telegram; не логируется и не хранится в `config.yaml`. |
| `SOURCE_CHANNELS` | да | — | Публичные каналы через запятую или по одному в строке; `@` в начале допускается. Дубликаты и недопустимые символы дают ошибку конфигурации. |
| `GROQ_API_KEY_2` | нет | — | Второй ключ Groq (другой аккаунт) для отдельной квоты и failover. |
| `GROQ_API_KEY_1` | да, если не настроены провайдеры в `classifier` | — | Ключ Groq (или заглушка для локального endpoint) для режима без секции `classifier`. В multi-provider режиме это ключ провайдера `groq`, если на него ссылается `api_key_env: GROQ_API_KEY_1`. Не логируется и не хранится в `config.yaml`. |
| `GEMINI_API_KEY` | нет | — | Ключ Google AI Studio для провайдера Gemini в `classifier`. |
| `OPENROUTER_API_KEY` | нет | — | Ключ OpenRouter для провайдера OpenRouter в `classifier`. |
| `FILTER_BASE_URL` | нет | `https://api.groq.com/openai/v1` | Базовый URL классификатора в режиме без секции `classifier`. |
| `FILTER_MODEL` | нет | `openai/gpt-oss-20b` | Модель классификации в режиме без секции `classifier`. |
| `FILTER_TAG_MODEL` | нет | равен `FILTER_MODEL` | Модель тегов в режиме без секции `classifier`. |
| `PORT` | нет | `10000` | Порт health-check сервера на `0.0.0.0`; целое число от 1 до 65535, иначе ошибка конфигурации. |

## Конфигурация

```yaml
# System-wide settings.
database_path: "data/sieve_jobs.sqlite3"
poll_interval_sec: 120
request_delay_sec: 1.5

# Target channel publication.
target_channel: "@my_aggregator"
initial_mode: new_only        # new_only | backfill
backfill_posts: 50            # used when initial_mode is backfill or command is backfill
target_channel_tags: []       # [] or omit to publish all vacancies; e.g. ["python", "devops"]

# Tag extraction.
tags:                         # required canonical tag catalog; must include "other"
  - python
  - javascript
  - typescript
  - java
  - go
  - php
  - "c++"
  - "c#"
  - ruby
  - kotlin
  - swift
  - rust
  - scala
  - "1c"
  - sql
  - backend
  - frontend
  - fullstack
  - mobile
  - devops
  - qa
  - data
  - ml
  - analytics
  - security
  - embedded
  - management
  - support
  - design
  - other
tag_aliases:                  # optional; normalized lowercase keys with "_"
  python3: python
  js: javascript
  ts: typescript
  golang: go
  cpp: "c++"
  cplusplus: "c++"
  csharp: "c#"
  dev_ops: devops
  techsupport: support
  tech_support: support
  machine_learning: ml
  artificial_intelligence: ml
  ai: ml
  "ии": ml
  full_stack: fullstack
  back_end: backend
  front_end: frontend
tag_threshold: 0.8            # minimum tag confidence

# Classifier.
classifier:                   # optional multi-provider routing, see config.example.yaml
  providers:
    gemini:
      base_url: "https://generativelanguage.googleapis.com/v1beta/openai"
      api_key_env: "GEMINI_API_KEY"
    openrouter:
      base_url: "https://openrouter.ai/api/v1"
      api_key_env: "OPENROUTER_API_KEY"
    groq:
      base_url: "https://api.groq.com/openai/v1"
      api_key_env: "GROQ_API_KEY_1"
    groq_2:                    # optional second Groq account
      base_url: "https://api.groq.com/openai/v1"
      api_key_env: "GROQ_API_KEY_2"
  classify:
    - { provider: gemini, model: "gemini-3.5-flash-lite" }
    - { provider: openrouter, model: "z-ai/glm-5.3:free" }
    - { provider: groq, model: "openai/gpt-oss-20b" }
    - { provider: groq_2, model: "openai/gpt-oss-20b" }
  tags:
    - { provider: gemini, model: "gemini-3.5-flash-lite" }
    - { provider: openrouter, model: "google/gemma-4-26b-a4b-it:free" }
    - { provider: groq, model: "openai/gpt-oss-20b" }
    - { provider: groq_2, model: "openai/gpt-oss-20b" }

# Deduplication.
dedup_max_hamming: 14         # duplicates if Hamming <= this and similarity >= threshold
dedup_threshold: 0.89         # similarity = 1 - hamming / 128

# Personal deliveries.
personal_deliveries_enabled: false  # personal tag subscriptions in bot direct messages
```

Классификация и фильтрация не-вакансий включены всегда; скопированный пример требует ключи хотя бы одного провайдера из `classifier` или `GROQ_API_KEY_1` для режима без `classifier`. `target_channel_tags` можно оставить пустым или не указывать, тогда публикуются все вакансии.

Секция `classifier` необязательна. Без неё используется одиночный OpenAI-совместимый endpoint из `GROQ_API_KEY_1` / `FILTER_BASE_URL` / `FILTER_MODEL` / `FILTER_TAG_MODEL` (поведение как раньше). С ней:
- `providers` задаёт `base_url` и имя переменной окружения с ключом (`api_key_env`) для каждого провайдера. Провайдеры с пустой/отсутствующей переменной пропускаются.
- `classify` — упорядоченная цепочка моделей для классификации категории; `tags` — цепочка для тегов вакансий. Если `tags` не указан, используется тот же список, что и `classify`.
- `provider` в элементе цепочки должен быть описан в `providers`, `model` — имя модели у этого провайдера.
- В `config.yaml` хранятся только имена переменных окружения, сами ключи остаются в `.env`.

- `database_path` — путь к файлу SQLite. Относительный путь считается от каталога конфига.
- `poll_interval_sec` — пауза между проходами в режиме `poll`.
- `request_delay_sec` — пауза между HTTP-запросами к `t.me`.
- `target_channel` — username или id целевого канала.
- `initial_mode` — что делать при первом запуске канала, когда `last_seen_id = 0`:
  - `new_only` — запомнить максимальный найденный `id` и ничего не публиковать;
  - `backfill` — опубликовать последние `backfill_posts` постов канала.
- `backfill_posts` — количество последних постов для первичного или ручного backfill.
- `target_channel_tags` — необязательный список тегов. Если ключ отсутствует или задан `[]`, публикуются все вакансии (теги всё равно извлекаются и добавляются в пост). Если список непустой, вакансия публикуется только при совпадении хотя бы одного уверенного тега (логика ИЛИ), например `["python", "devops"]`. Теги нормализуются и разрешаются через `tag_aliases`.
- `tags` — обязательный список канонических тегов для классификатора, `target_channel_tags` и персональных подписок. Каждое имя — до 48 байт, чтобы `tag:<имя>`/`untag:<имя>` помещались в `callback_data` Telegram (64 байта); допустимы буквы, цифры, `_`, `+`, `#`. Тег `other` обязателен и используется, когда классификатор не нашёл подходящего тега; в клавиатуре подписок он не показывается. В рамках инсталляции список можно дополнять, но удалять теги нежелательно: удалённые теги игнорируются у существующих подписчиков и не показываются в новых диалогах и клавиатуре.
- `tag_aliases` — необязательный словарь нормализованных алиасов (`python3`, `js`, `golang`, `tech_support` → канонический тег). Встроенного набора алиасов нет: всё задаётся в `config.yaml`. Ключи и значения нормализуются так же, как теги: нижний регистр, пробелы и дефисы заменяются на `_`, повторы `_` схлопываются. Алиас не может совпадать с каноническим тегом или ссылаться на несуществующий тег.
- `tag_threshold` — минимальная уверенность тега, по умолчанию `0.8`.
- `dedup_max_hamming` — максимальное расстояние Хэмминга для совпадения (по умолчанию `14`, диапазон `0..128`).
- `dedup_threshold` — минимальное сходство `1 - hamming/128` (по умолчанию `0.89`, диапазон `0..1`). Совпадением считается выполнение обоих условий.
- `personal_deliveries_enabled` — включить персональные подписки на теги в личных сообщениях бота (по умолчанию `false`). Не влияет на фильтрацию и публикацию в основной канал.

Значения `SOURCE_CHANNELS`, `GROQ_API_KEY_1` и `TELEGRAM_BOT_TOKEN` читаются из `.env` в текущем каталоге (или из переменных окружения, которые имеют приоритет). Переменные также можно экспортировать вручную:

```bash
export SOURCE_CHANNELS="pythonrabota,devs_it,forpython"
```

В режиме без секции `classifier` настройки классификатора передаются через переменные окружения:

```bash
export GROQ_API_KEY_1="replace-me"                                   # обязателен без секции classifier
export FILTER_BASE_URL="https://api.groq.com/openai/v1"              # необязательно
export FILTER_MODEL="openai/gpt-oss-20b"                             # необязательно
export FILTER_TAG_MODEL="llama-3.1-8b-instant"                       # необязательно, по умолчанию равен FILTER_MODEL
```

Ключи не логируются и не хранятся в `config.yaml`. Для локального Ollama укажите `FILTER_BASE_URL` и `FILTER_MODEL`, а в `GROQ_API_KEY_1` — любую непустую строку-заглушку.

В multi-provider режиме (`classifier`) запросы идут по цепочке сверху вниз; переключение на следующую модель происходит автоматически при ошибке:
- `429` — бэкенд ставится на паузу (`Retry-After` или `retryDelay` из тела ответа, иначе 60 секунд) и запрос сразу уходит на следующий;
- `401`, `402`, `403`, `404` — бэкенд отключается до перезапуска процесса;
- таймаут, сеть, `5xx`, невалидный JSON или не прошедший проверку ответ модели — запрос уходит на следующий бэкенд;
- если недоступны все бэкенды, возвращается `ClassificationError`, как при ошибке одиночного классификатора.

У Gemini квоты считаются **на проект и на модель**: один API-ключ из проекта не даёт отдельной квоты, но разные модели (например, 3.5 Flash-Lite и 2.5 Flash-Lite) расходуют разные дневные лимиты. Поэтому в цепочку можно добавлять разные модели провайдера, если у них есть полезная квота. По наблюдениям на декабрь 2026: `gemini-3.5-flash-lite` — около 500 запросов в сутки, а `gemini-2.5-flash-lite`, `gemini-helium`, `gemini-3.8-flash`, `gemini-4-hydrogen` — около 20 в сутки; к тому же `gemini-2.5-flash-lite` недоступна новым проектам (404). Поэтому в примере оставлена только `gemini-3.5-flash-lite`. Дневные лимиты и названия моделей у провайдеров меняются — проверяйте актуальные значения в личном кабинете и AI Studio.


В режиме без `classifier` все запросы к одному endpoint проходят через общий на процесс скользящий лимитер: по умолчанию не более 10 запросов за 60 секунд. В multi-provider режиме общий лимитер не применяется: за частотой следят блокировки по `429`. Лимитер не отменяет дневные квоты провайдеров.

## Запуск

```bash
# Постоянный опрос через Make (config.yaml и .venv по умолчанию)
make run

# Один проход через Make
make once

# Один проход по всем каналам
python -m sieve_jobs --config config.yaml once

# Постоянный опрос с паузой poll_interval_sec
python -m sieve_jobs --config config.yaml poll

# Опубликовать последние backfill_posts постов по каждому каналу
python -m sieve_jobs --config config.yaml backfill

# Посчитать simhash для существующих вакансий в БД (нужна сеть к t.me)
python -m sieve_jobs --config config.yaml dedup-backfill

# Разбор и план публикаций без отправки в Telegram и без изменения БД
python -m sieve_jobs --config config.yaml --dry-run once
```

Можно использовать и установленную команду `sieve-jobs` с теми же аргументами.

При старте бот определяет внешний IP через `api.ipify.org` / `ifconfig.me` / `icanhazip.com` и печатает в stdout строку вида `public_ip=203.0.113.10`. Если определить IP не удалось, печатается `public_ip=unknown` и запуск продолжается. Проверить отдельно:

```bash
python -m sieve_jobs.startup_ip
```

При старте бот также поднимает минимальный HTTP health-check сервер на `0.0.0.0` и порту из переменной окружения `PORT` (по умолчанию `10000`). На любой запрос сервер отвечает `HTTP/1.1 200 OK` и закрывает соединение; каждый запрос логируется в `stderr` с адресом клиента и первой строкой запроса (`health check request from ...: ...`, для пустого запроса вместо строки пишется `-`). Проверка:

```bash
curl http://127.0.0.1:10000/health
```

Коды возврата:

- `0` — проход завершён без ошибок (включая остановку `poll` через `Ctrl+C`);
- `1` — ошибка канала, публикации или запуска (падение одного канала не останавливает остальные);
- `2` — ошибка конфигурации.

Логи пишутся в `stderr`. В них есть `channel_id`, `channel_message_id`, категория, уверенность, результат (`published` / `filtered` / `failed` / `skipped`) и причина. Токены бота и фильтра в логи не попадают.

## Как это работает

- Посты читаются со страницы `t.me/s/<username>`; при необходимости старые посты догружаются через `?before=<min_id>`.
- Пост переносится только текстом: разрешённые теги Telegram, ссылки, URL-кнопки. Медиа, служебные сообщения и посты без текста пропускаются; курсор по ним сдвигается.
- В конец каждого поста добавляется ссылка вида `Оригинал · @<channel>` на `https://t.me/<channel>/<message_id>`.
- Перед ссылкой на оригинал добавляется строка `Категория: <category>`.
- Для вакансий добавляется строка `Теги: <tags>` (`unclear` — модель не определила уверенных тегов, `unknown` — ошибка второго классификатора).
- Посты публикуются через Bot API `sendMessage` с `parse_mode=HTML`, отключённым превью ссылок и `reply_markup` для кнопок.
- При `429` учитывается `retry_after`, при `5xx` и сетевых ошибках выполняются повторы с паузой; отправка ограничена одним сообщением в секунду.
- Длинные посты обрезаются до 4096 символов с сохранением корректной разметки и ссылки на оригинал.
- `post_key` (`channel_id/channel_message_id`, например `pythonrabota/2497`) — текстовый первичный ключ в `published_posts`, поэтому перезапуск не создаёт дублей.

### Фильтрация рекламы, CV и коммерческих предложений

Классификатор определяет намерение автора поста, а не ищет ключевые слова. Категории:

- `vacancy` — работодатель предлагает вакансию;
- `resume` — соискатель ищет работу;
- `ad` — реклама, промо, продвижение каналов;
- `commercial_offer` — коммерческое предложение, продажа услуг, курсов, менторства;
- `other` — непонятно или не относится к перечисленным категориям.

Классификация всегда включена. Порог фильтрации — `0.8`: пропускаются только `resume`, `ad` и `commercial_offer` с уверенностью не ниже порога; неуверенные посты и `other` публикуются, чтобы не терять вакансии.

- Отфильтрованные посты записываются со статусом `skipped`, категорией в `filter_category`, причиной в `error`, и курсор сдвигается.
- Ошибка классификатора даёт статус `failed`, курсор не двигается, и пост повторяется на следующем проходе.
- В `--dry-run` показываются посты, которые были бы отфильтрованы, с категорией, уверенностью и причиной; в БД ничего не пишется.

Миграция SQLite выполняется автоматически и идемпотентно в `init_db()`: старая таблица `source_state` переименовывается в `channel_state`, а `published_posts` переводится на текстовый `post_key` (`channel_id/channel_message_id`) с удалением устаревших колонок `source`/`source_message_id` и `content_hash`; существующие данные и курсоры сохраняются.

Как посмотреть накопленную статистику категорий:

```bash
sqlite3 -header -column data/sieve_jobs.sqlite3 "
SELECT filter_category, status, COUNT(*) AS count
FROM published_posts
GROUP BY filter_category, status
ORDER BY status, filter_category;
"
```

### Теги вакансий

Для каждой вакансии (`category == vacancy`) выполняется отдельный запрос к классификатору, чтобы определить теги: языки программирования, технологии, роли и направления. Для не-вакансий второй запрос не делается.

- В `published_posts.tags` сохраняются уверенно определённые теги через запятую (например, `python,devops`), только для вакансий. Для остальных категорий поле остаётся `NULL`.
- Если второй классификатор вернул ошибку, сохраняется `tags = 'unknown'`, ошибка пишется в лог, а вакансия всё равно публикуется.
- Если второй классификатор отработал успешно, но не нашёл ни одного уверенного тега, сохраняется `tags = 'unclear'`.
- Если `target_channel_tags` непустой, вакансия пропускается, если уверенно определённые теги не пересекаются с `target_channel_tags` (включая случай `unclear`). Условие — ИЛИ: достаточно одного совпадающего тега. Пропуск записывается как `status='skipped'`, `filter_category='vacancy'`, причина в `error`, курсор сдвигается. При ошибке тегового классификатора вакансия публикуется с `Теги: unknown`.
- Если `target_channel_tags` пуст или отсутствует, публикуются все вакансии; теги всё равно извлекаются, сохраняются и добавляются в пост.
- Теги можно ограничить отдельной цепочкой моделей (`classifier.tags` в multi-provider режиме) или отдельной моделью через `FILTER_TAG_MODEL` в режиме без `classifier`.

### Персональные подписки на теги

При `personal_deliveries_enabled: true` бот принимает команды и нажатия кнопок только в личных сообщениях (не в группах) и рассылает подписчикам новые вакансии, у которых есть хотя бы один выбранный тег. В `@BotFather` отключите добавление бота в группы (`/setjoingroups`).

Команды:

- `/start` — включить подписку и показать клавиатуру тегов;
- `/set_tags` — изменить теги;
- `/tags` — показать выбранные теги;
- `/stop` — остановить рассылку, теги сохраняются;
- `/help` — список команд.

Теги выбираются инлайн-кнопками из обязательного списка `tags` в `config.yaml` (по 3 в ряд, выбранные помечаются `✅`, внизу «Очистить»); `other` не показывается. Если тег удалили из конфига, он перестаёт показываться у подписчиков и не участвует в новых доставках, а остальные выбранные теги продолжают работать. Рассылка идёт только по новым вакансиям после подписки и не зависит от `target_channel_tags` и фильтрации канала. В `poll` вместе с основным циклом запускаются задачи long polling обновлений и доставки pending-сообщений; в `once`, `backfill` и `--dry-run` они не запускаются, а pending-доставки отправит следующий `poll`.

Личный кабинет хранится в отдельных таблицах `subscribers`, `personal_posts` и `personal_deliveries` (создаются идемпотентно при старте с `personal_deliveries_enabled: true`). При `403` (бот заблокирован) подписчик деактивируется. Записи старше 7 дней без pending-доставок автоматически очищаются раз в сутки.

### Дедупликация вакансий

Перед вызовом классификатора текст вакансии нормализуется: убираются HTML, ссылки, контакты, эмодзи и футер канала; короткие неинформативные сообщения (<40 символов или <5 токенов) не дедуплицируются. По оставшемуся `core` считается 128-битный SimHash по char-6 шинглам (`lomboksimhash`), в `published_posts` сохраняются `simhash` (32 hex) и `text_length` только для вакансий.

- Дедупликация включена всегда. Дубликат записывается как `status='skipped'`, `filter_category='vacancy'`, `error='duplicate of <channel_id>/<channel_message_id>'`, курсор сдвигается; классификатор, теги и отправка не вызываются. `simhash`/`text_length` дубликата тоже сохраняются, чтобы представителем группы была самая длинная версия.
- Пороги по умолчанию откалиброваны на выборке: дубли имели 0–6 бит, ближайшие чужие пары — от 18 бит. Консервативный вариант — `dedup_max_hamming: 12`, `dedup_threshold: 0.90`.
- `dedup-backfill` заполняет `simhash`/`text_length` для существующих вакансий по истории `t.me/s/<channel>`; недоступные посты логируются и пропускаются, повторный запуск безопасен.
- `--dry-run` пишет только план/лог, включая `would_skip duplicate`, и не меняет БД.
- Неуспешные (`failed`) и не-вакансии хеш не получают и в поиске дублей не участвуют.

Пример статистики по тегам:

```bash
sqlite3 -header -column data/sieve_jobs.sqlite3 "
SELECT tags, status, COUNT(*) AS count
FROM published_posts
WHERE filter_category = 'vacancy'
GROUP BY tags, status
ORDER BY status, count DESC;
"
```

### Ошибки, курсоры и транзакции

- Статус поста в `published_posts` и сдвиг `last_seen_id` записываются одной транзакцией через контекстный менеджер соединения SQLite: при ошибке выполняется `ROLLBACK`, поэтому они не могут разойтись.
- При ошибке отправки (`BotApiError`) сохраняется статус `failed`, курсор остаётся на предыдущем успешном посте, и пост повторяется на следующем проходе.
- При сетевой ошибке загрузки страницы курсор канала не меняется.
- Если Bot API успешно принял сообщение, а запись в SQLite не удалась, пост может повториться при следующем проходе. Для MVP этот риск принят.

## Проверка на тестовом канале

Перед рабочим запуском используйте отдельный тестовый канал и проверьте:

- публикацию текста, разметки и ссылки на оригинал;
- кнопки «Подробнее» и «Откликнуться» у постов `runello_rus_python`: «Откликнуться» должна открывать Miniapp Runello;
- перезапуск процесса без дублей;
- `--dry-run` (ничего не отправляет и показывает план);
- длинные посты, посты без текста и посты с медиа;
- ошибку отправки (курсор не уходит вперёд, пост повторяется);
- фильтрацию: реклама/резюме/коммерческие предложения пропускаются, а `--dry-run` показывает причину без записи в БД;
- теги вакансий: видны `Теги: ...`; при непустом `target_channel_tags` вакансии без единого целевого тега пропускаются; при ошибке второго классификатора публикуется `Теги: unknown`, а при отсутствии уверенных тегов — `Теги: unclear` (и пропуск, если задан `target_channel_tags`);
- дедупликацию: `dedup-backfill` и автоматический пропуск дубликатов;
- персональные подписки: `/start`, выбор тегов кнопками, `/tags`, `/stop`, доставка новой вакансии в ЛС и деактивация при `/stop`; бот не отвечает в группах.

## Бэкап SQLite

База и файлы `data/` исключены из git; бэкап нужно делать регулярно.

Безопасный онлайн-бэкап через SQLite backup API (можно выполнять при работающем `poll`):

```bash
mkdir -p backups
sqlite3 data/sieve_jobs.sqlite3 ".backup 'backups/sieve_jobs-$(date +%F-%H%M%S).sqlite3'"
```

Безопасная копия при остановленном процессе:

```bash
cp data/sieve_jobs.sqlite3 "backups/sieve_jobs-$(date +%F-%H%M%S).sqlite3"
```

Восстановление: остановить процесс, заменить `data/sieve_jobs.sqlite3` выбранным бэкапом и запустить снова. Не копируйте файл базы обычным `cp` во время записи — используйте `.backup` или остановку процесса.

Пример cron-задачи для бэкапа раз в сутки в 03:00:

```cron
0 3 * * * cd /path/to/sieve_jobs && mkdir -p backups && sqlite3 data/sieve_jobs.sqlite3 ".backup 'backups/sieve_jobs-$(date +\%F).sqlite3'"
```

## Ограничения MVP

- Только публичные каналы с работающим `t.me/s`.
- Медиа не переносится.
- Правки и удаления постов не синхронизируются.
- Один целевой канал.

## Тесты

```bash
python -m pytest
```

Тесты фильтрации используют замоканный HTTP-клиент и не обращаются к реальным API провайдеров.
