---
name: Codestyle
description: Правила стиля кода проекта sieve_jobs. Используй при написании и изменении Python-кода в этом проекте, особенно при работе с try/except и обработкой ошибок.
---

# Codestyle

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
    raw_source, raw_id = raw_value.rsplit("/", 1)
    source = raw_source.strip()
    raw_id = raw_id.strip()
    if not source or not raw_id:
        return None
    try:
        message_id = int(raw_id)
    except ValueError:
        return None
    if message_id <= 0:
        return None
    return message_id
```

Хорошо:

```python
def parse_id(raw_value: object) -> int | None:
    if not isinstance(raw_value, str):
        return None

    raw_source, raw_id = raw_value.rsplit("/", 1)
    source = raw_source.strip()
    raw_id = raw_id.strip()

    if not source or not raw_id:
        return None

    try:
        message_id = int(raw_id)
    except ValueError:
        return None

    if message_id <= 0:
        return None

    return message_id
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
