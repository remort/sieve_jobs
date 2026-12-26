from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

from .models import Config, ConfigError, ClassifierBackendConfig, SourceConfig
from .values import (
    BOT_TOKEN_ENV,
    DEFAULT_DEDUP_MAX_HAMMING,
    DEFAULT_DEDUP_THRESHOLD,
    DEFAULT_FILTER_BASE_URL,
    DEFAULT_FILTER_MODEL,
    DEFAULT_TAG_THRESHOLD,
    GROQ_API_KEY_1_ENV,
    FILTER_BASE_URL_ENV,
    FILTER_MODEL_ENV,
    FILTER_TAG_MODEL_ENV,
    SOURCES_ENV,
    VALID_DEDUP_MODES,
    VALID_INITIAL_MODES,
    is_valid_username,
    normalize_tag,
)


def _number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{name} must be a number")
    return float(value)


def _positive_number(value: Any, name: str) -> float:
    number = _number(value, name)
    if number <= 0:
        raise ConfigError(f"{name} must be greater than zero")
    return number


def _non_negative_number(value: Any, name: str) -> float:
    number = _number(value, name)
    if number < 0:
        raise ConfigError(f"{name} must not be negative")
    return number


def _non_negative_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{name} must be an integer")
    if value < 0:
        raise ConfigError(f"{name} must not be negative")
    return value


def _bounded_int(value: Any, name: str, *, minimum: int, maximum: int) -> int:
    number = _non_negative_int(value, name)
    if not minimum <= number <= maximum:
        raise ConfigError(f"{name} must be between {minimum} and {maximum}")
    return number


def _probability(value: Any, name: str) -> float:
    number = _number(value, name)
    if not 0 <= number <= 1:
        raise ConfigError(f"{name} must be between 0 and 1")
    return number


def _parse_mode(
    data: dict[str, Any],
    *,
    key: str,
    default: str,
    valid_values: tuple[str, ...],
) -> str:
    value = data.get(key, default)
    if value is False and "off" in valid_values:
        value = "off"
    if not isinstance(value, str) or value not in valid_values:
        raise ConfigError(f"{key} must be one of: " + ", ".join(valid_values))
    return value


def _parse_target_tags(raw_tags: Any) -> tuple[str, ...]:
    if raw_tags is None:
        return ()
    if not isinstance(raw_tags, list):
        raise ConfigError("target_tags must be a list of strings")

    tags: list[str] = []
    for index, item in enumerate(raw_tags, start=1):
        if not isinstance(item, str) or not item.strip():
            raise ConfigError(f"target_tags[{index}] must be a non-empty string")
        tag = normalize_tag(item)
        if not tag:
            raise ConfigError(f"target_tags[{index}] must be a non-empty string")
        if tag not in tags:
            tags.append(tag)
    return tuple(tags)


def _parse_sources(raw_sources: str | None) -> tuple[SourceConfig, ...]:
    if raw_sources is None or not raw_sources.strip():
        raise ConfigError(f"environment variable {SOURCES_ENV} is not set")

    items: list[str] = []
    for line in raw_sources.splitlines():
        items.extend(part.strip() for part in line.split(",") if part.strip())
    if not items:
        raise ConfigError(
            f"environment variable {SOURCES_ENV} must contain at least one source"
        )

    sources: list[SourceConfig] = []
    seen: set[str] = set()
    for index, raw_username in enumerate(items, start=1):
        username = raw_username.lstrip("@")
        if not username:
            raise ConfigError(f"{SOURCES_ENV}[{index}] must not be empty")
        if not is_valid_username(username):
            raise ConfigError(
                f"{SOURCES_ENV}[{index}] contains invalid characters: "
                f"{username!r}"
            )
        key = username.casefold()
        if key in seen:
            raise ConfigError(f"duplicate source username: {username}")
        seen.add(key)
        sources.append(SourceConfig(username=username))
    return tuple(sources)


def _parse_target_channel(data: dict[str, Any]) -> str:
    target_channel = data.get("target_channel")
    if not isinstance(target_channel, str) or not target_channel.strip():
        raise ConfigError("target_channel must be a non-empty string")
    return target_channel.strip()


def _parse_database_path(data: dict[str, Any], config_path: Path) -> Path:
    raw_path = data.get("database_path", "data/sieve_jobs.sqlite3")
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ConfigError("database_path must be a non-empty string")

    database_path = Path(raw_path.strip()).expanduser()
    if not database_path.is_absolute():
        database_path = config_path.parent / database_path
    return database_path.resolve()


def _env_value(name: str) -> str | None:
    raw_value = os.environ.get(name)
    if raw_value is None:
        return None
    value = raw_value.strip()
    return value or None


def _required_env(name: str, *, required: bool) -> str | None:
    value = _env_value(name)
    if required and value is None:
        raise ConfigError(f"environment variable {name} is not set")
    return value


def _read_config_mapping(config_path: Path) -> dict[str, Any]:
    try:
        raw_text = config_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"cannot read config file {config_path}: {exc}") from exc

    try:
        data = yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid YAML in {config_path}: {exc}") from exc

    if not isinstance(data, dict):
        raise ConfigError("config root must be a mapping")
    return data


def _parse_classifier_providers(
    raw_providers: Any,
) -> dict[str, tuple[str, str | None, str]]:
    if not isinstance(raw_providers, dict) or not raw_providers:
        raise ConfigError("classifier.providers must be a non-empty mapping")

    providers: dict[str, tuple[str, str | None, str]] = {}
    for raw_name, raw_provider in raw_providers.items():
        if not isinstance(raw_name, str) or not raw_name.strip():
            raise ConfigError("classifier.providers names must be non-empty strings")
        if not isinstance(raw_provider, dict):
            raise ConfigError(
                f"classifier.providers.{raw_name} must be a mapping"
            )

        base_url = raw_provider.get("base_url")
        if not isinstance(base_url, str) or not base_url.strip():
            raise ConfigError(
                f"classifier.providers.{raw_name}.base_url must be a non-empty string"
            )

        api_key_env = raw_provider.get("api_key_env")
        if not isinstance(api_key_env, str) or not api_key_env.strip():
            raise ConfigError(
                f"classifier.providers.{raw_name}.api_key_env "
                "must be a non-empty string"
            )

        name = raw_name.strip()
        env_name = api_key_env.strip()
        providers[name] = (
            base_url.strip().rstrip("/"),
            _env_value(env_name),
            env_name,
        )
    return providers


def _parse_classifier_routes(
    raw_routes: Any,
    providers: dict[str, tuple[str, str | None, str]],
    *,
    label: str,
) -> tuple[ClassifierBackendConfig, ...]:
    if not isinstance(raw_routes, list) or not raw_routes:
        raise ConfigError(f"classifier.{label} must be a non-empty list")

    backends: list[ClassifierBackendConfig] = []
    seen: set[tuple[str, str]] = set()
    missing_envs: set[str] = set()

    for index, item in enumerate(raw_routes, start=1):
        if not isinstance(item, dict):
            raise ConfigError(f"classifier.{label}[{index}] must be a mapping")

        provider = item.get("provider")
        if not isinstance(provider, str) or not provider.strip():
            raise ConfigError(
                f"classifier.{label}[{index}].provider must be a non-empty string"
            )
        provider = provider.strip()
        if provider not in providers:
            raise ConfigError(
                f"classifier.{label}[{index}] references unknown provider: {provider}"
            )

        model = item.get("model")
        if not isinstance(model, str) or not model.strip():
            raise ConfigError(
                f"classifier.{label}[{index}].model must be a non-empty string"
            )
        model = model.strip()

        base_url, api_key, env_name = providers[provider]
        if api_key is None:
            missing_envs.add(env_name)
            continue

        key = (provider, model)
        if key in seen:
            continue
        seen.add(key)
        backends.append(
            ClassifierBackendConfig(
                provider=provider,
                base_url=base_url,
                model=model,
                api_key=api_key,
            )
        )

    if not backends:
        env_list = ", ".join(sorted(missing_envs)) or "no providers"
        raise ConfigError(
            f"classifier.{label} has no configured providers; "
            f"set environment variables: {env_list}"
        )
    return tuple(backends)


def _parse_classifier_config(
    data: dict[str, Any],
) -> tuple[tuple[ClassifierBackendConfig, ...], tuple[ClassifierBackendConfig, ...]]:
    raw_classifier = data.get("classifier")
    if raw_classifier is None:
        return (), ()
    if not isinstance(raw_classifier, dict):
        raise ConfigError("classifier must be a mapping")

    providers = _parse_classifier_providers(raw_classifier.get("providers"))
    classify = _parse_classifier_routes(
        raw_classifier.get("classify"), providers, label="classify"
    )
    raw_tags = raw_classifier.get("tags")
    if raw_tags is None:
        tags = classify
    else:
        tags = _parse_classifier_routes(raw_tags, providers, label="tags")
    return classify, tags


def _build_config(
    data: dict[str, Any],
    config_path: Path,
    *,
    require_bot_token: bool,
) -> Config:
    target_channel = _parse_target_channel(data)
    sources = _parse_sources(_env_value(SOURCES_ENV))
    database_path = _parse_database_path(data, config_path)

    poll_interval_sec = _positive_number(
        data.get("poll_interval_sec", 120), "poll_interval_sec"
    )
    request_delay_sec = _non_negative_number(
        data.get("request_delay_sec", 1.5), "request_delay_sec"
    )
    initial_mode = _parse_mode(
        data, key="initial_mode", default="new_only", valid_values=VALID_INITIAL_MODES
    )
    backfill_posts = _non_negative_int(
        data.get("backfill_posts", 50), "backfill_posts"
    )

    target_tags = _parse_target_tags(data.get("target_tags", []))
    tag_threshold = _probability(
        data.get("tag_threshold", DEFAULT_TAG_THRESHOLD), "tag_threshold"
    )
    dedup_mode = _parse_mode(
        data, key="dedup_mode", default="off", valid_values=VALID_DEDUP_MODES
    )
    dedup_max_hamming = _bounded_int(
        data.get("dedup_max_hamming", DEFAULT_DEDUP_MAX_HAMMING),
        "dedup_max_hamming",
        minimum=0,
        maximum=128,
    )
    dedup_threshold = _probability(
        data.get("dedup_threshold", DEFAULT_DEDUP_THRESHOLD),
        "dedup_threshold",
    )

    classifier_classify, classifier_tags = _parse_classifier_config(data)

    bot_token = _required_env(BOT_TOKEN_ENV, required=require_bot_token)
    if classifier_classify:
        groq_api_key_1 = _env_value(GROQ_API_KEY_1_ENV)
    else:
        groq_api_key_1 = _required_env(GROQ_API_KEY_1_ENV, required=True)
    filter_base_url = _env_value(FILTER_BASE_URL_ENV) or DEFAULT_FILTER_BASE_URL
    filter_model = _env_value(FILTER_MODEL_ENV) or DEFAULT_FILTER_MODEL
    filter_tag_model = _env_value(FILTER_TAG_MODEL_ENV)

    return Config(
        target_channel=target_channel,
        sources=sources,
        database_path=database_path,
        poll_interval_sec=poll_interval_sec,
        request_delay_sec=request_delay_sec,
        initial_mode=initial_mode,
        backfill_posts=backfill_posts,
        bot_token=bot_token,
        groq_api_key_1=groq_api_key_1,
        filter_base_url=filter_base_url,
        filter_model=filter_model,
        filter_tag_model=filter_tag_model,
        target_tags=target_tags,
        tag_threshold=tag_threshold,
        dedup_mode=dedup_mode,
        dedup_max_hamming=dedup_max_hamming,
        dedup_threshold=dedup_threshold,
        classifier_classify=classifier_classify,
        classifier_tags=classifier_tags,
    )


def load_config(path: str | Path, *, require_bot_token: bool = False) -> Config:
    config_path = Path(path).expanduser()
    if not config_path.is_file():
        raise ConfigError(f"config file not found: {config_path}")

    data = _read_config_mapping(config_path)
    return _build_config(
        data, config_path, require_bot_token=require_bot_token
    )
