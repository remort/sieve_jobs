from pathlib import Path

import pytest

from sieve_jobs.config import (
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
    SOURCE_CHANNELS_ENV,
    ConfigError,
    load_config,
)


@pytest.fixture(autouse=True)
def default_channels_env(monkeypatch):
    monkeypatch.setenv(SOURCE_CHANNELS_ENV, "pythonrabota,@devs_it")
    monkeypatch.setenv(GROQ_API_KEY_1_ENV, "gsk-default")


def write_config(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "config.yaml"
    path.write_text(body, encoding="utf-8")
    return path


BASE_CONFIG_CORE = """
target_channel: "@target"
database_path: "data/test.sqlite3"
poll_interval_sec: 30
request_delay_sec: 0.5
initial_mode: new_only
backfill_posts: 10
"""

TAGS_CONFIG = """
tags:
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
tag_aliases:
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
"""

BASE_CONFIG = BASE_CONFIG_CORE + TAGS_CONFIG


def clear_filter_env(monkeypatch):
    monkeypatch.delenv(BOT_TOKEN_ENV, raising=False)
    monkeypatch.delenv(GROQ_API_KEY_1_ENV, raising=False)
    monkeypatch.delenv(FILTER_BASE_URL_ENV, raising=False)
    monkeypatch.delenv(FILTER_MODEL_ENV, raising=False)
    monkeypatch.delenv(FILTER_TAG_MODEL_ENV, raising=False)


def test_loads_valid_config_and_resolves_database_path(tmp_path, monkeypatch):
    monkeypatch.delenv(BOT_TOKEN_ENV, raising=False)
    config = load_config(write_config(tmp_path, BASE_CONFIG))

    assert config.target_channel == "@target"
    assert [channel.username for channel in config.channels] == ["pythonrabota", "devs_it"]
    assert config.database_path == (tmp_path / "data" / "test.sqlite3").resolve()
    assert config.poll_interval_sec == 30.0
    assert config.request_delay_sec == 0.5
    assert config.initial_mode == "new_only"
    assert config.backfill_posts == 10
    assert config.tags[0] == "python"
    assert config.tags[-1] == "other"
    assert config.tag_aliases["golang"] == "go"
    assert config.bot_token is None
    assert config.dedup_max_hamming == DEFAULT_DEDUP_MAX_HAMMING
    assert config.dedup_threshold == DEFAULT_DEDUP_THRESHOLD


def test_reads_bot_token_from_env_and_requires_it(tmp_path, monkeypatch):
    config_path = write_config(tmp_path, BASE_CONFIG)
    monkeypatch.delenv(BOT_TOKEN_ENV, raising=False)

    with pytest.raises(ConfigError, match=BOT_TOKEN_ENV):
        load_config(config_path, require_bot_token=True)

    monkeypatch.setenv(BOT_TOKEN_ENV, " 123:token ")
    config = load_config(config_path, require_bot_token=True)
    assert config.bot_token == "123:token"
    assert "123:token" not in repr(config)


def test_rejects_duplicate_channels_case_insensitively(tmp_path, monkeypatch):
    monkeypatch.delenv(BOT_TOKEN_ENV, raising=False)
    monkeypatch.setenv(SOURCE_CHANNELS_ENV, "pythonrabota,@devs_it,DEVS_IT")
    with pytest.raises(ConfigError, match="duplicate channel"):
        load_config(write_config(tmp_path, BASE_CONFIG))


def test_rejects_invalid_initial_mode(tmp_path, monkeypatch):
    monkeypatch.delenv(BOT_TOKEN_ENV, raising=False)
    body = BASE_CONFIG.replace("initial_mode: new_only", "initial_mode: everything")
    with pytest.raises(ConfigError, match="initial_mode"):
        load_config(write_config(tmp_path, body))


def test_rejects_missing_channels(tmp_path, monkeypatch):
    monkeypatch.delenv(BOT_TOKEN_ENV, raising=False)
    monkeypatch.delenv(SOURCE_CHANNELS_ENV, raising=False)
    with pytest.raises(ConfigError, match=SOURCE_CHANNELS_ENV):
        load_config(write_config(tmp_path, BASE_CONFIG))


def test_example_config_loads_channels_from_env(monkeypatch):
    monkeypatch.delenv(BOT_TOKEN_ENV, raising=False)
    monkeypatch.setenv(GROQ_API_KEY_1_ENV, "gsk-test")
    example = Path(__file__).resolve().parent.parent / "config.example.yaml"
    config = load_config(example)
    assert [channel.username for channel in config.channels] == [
        "pythonrabota",
        "devs_it",
    ]


def test_source_channels_env_supports_newlines_and_rejects_invalid_values(
    tmp_path, monkeypatch
):
    monkeypatch.delenv(BOT_TOKEN_ENV, raising=False)
    monkeypatch.setenv(SOURCE_CHANNELS_ENV, " @pythonrabota\n devs_it , forpython ")
    config = load_config(write_config(tmp_path, BASE_CONFIG))
    assert [channel.username for channel in config.channels] == [
        "pythonrabota",
        "devs_it",
        "forpython",
    ]

    monkeypatch.setenv(SOURCE_CHANNELS_ENV, "bad-user")
    with pytest.raises(ConfigError, match=SOURCE_CHANNELS_ENV):
        load_config(write_config(tmp_path, BASE_CONFIG))

    monkeypatch.setenv(SOURCE_CHANNELS_ENV, " , \n ")
    with pytest.raises(ConfigError, match=SOURCE_CHANNELS_ENV):
        load_config(write_config(tmp_path, BASE_CONFIG))


def test_requires_classifier_api_key_or_provider(tmp_path, monkeypatch):
    clear_filter_env(monkeypatch)
    with pytest.raises(ConfigError, match=GROQ_API_KEY_1_ENV):
        load_config(write_config(tmp_path, BASE_CONFIG))


def test_reads_groq_settings_from_env_and_hides_api_key(tmp_path, monkeypatch):
    clear_filter_env(monkeypatch)
    monkeypatch.setenv(GROQ_API_KEY_1_ENV, " gsk-secret ")
    monkeypatch.setenv(FILTER_BASE_URL_ENV, " http://localhost:11434/v1 ")
    monkeypatch.setenv(FILTER_MODEL_ENV, " qwen2.5:7b ")
    config = load_config(write_config(tmp_path, BASE_CONFIG))

    assert config.groq_api_key_1 == "gsk-secret"
    assert config.filter_base_url == "http://localhost:11434/v1"
    assert config.filter_model == "qwen2.5:7b"
    assert config.filter_tag_model is None
    assert "gsk-secret" not in repr(config)


def test_reads_tag_settings_and_normalizes_target_channel_tags(tmp_path, monkeypatch):
    monkeypatch.setenv(FILTER_TAG_MODEL_ENV, " llama-3.1-8b-instant ")
    body = BASE_CONFIG + """
target_channel_tags: ["Python", "dev-ops", "tech support", "python3"]
tag_threshold: 0.75
"""
    config = load_config(write_config(tmp_path, body))

    assert config.target_channel_tags == ("python", "devops", "support")
    assert config.tag_threshold == 0.75
    assert config.filter_tag_model == "llama-3.1-8b-instant"


def test_tag_settings_default_to_empty_target_channel_tags(tmp_path):
    config = load_config(write_config(tmp_path, BASE_CONFIG))

    assert config.target_channel_tags == ()
    assert config.tag_threshold == DEFAULT_TAG_THRESHOLD

    config = load_config(
        write_config(tmp_path, BASE_CONFIG + "target_channel_tags: []\n")
    )
    assert config.target_channel_tags == ()


def test_rejects_invalid_tag_threshold(tmp_path):
    body = BASE_CONFIG + """
target_channel_tags: ["python"]
tag_threshold: 1.5
"""
    with pytest.raises(ConfigError, match="tag_threshold"):
        load_config(write_config(tmp_path, body))


def test_reads_dedup_settings(tmp_path):
    body = BASE_CONFIG + """
dedup_max_hamming: 12
dedup_threshold: 0.90
"""
    config = load_config(write_config(tmp_path, body))

    assert config.dedup_max_hamming == 12
    assert config.dedup_threshold == 0.9


def test_dedup_uses_defaults_and_rejects_invalid_values(tmp_path):
    config = load_config(write_config(tmp_path, BASE_CONFIG))
    assert config.dedup_max_hamming == DEFAULT_DEDUP_MAX_HAMMING
    assert config.dedup_threshold == DEFAULT_DEDUP_THRESHOLD

    with pytest.raises(ConfigError, match="dedup_max_hamming"):
        load_config(
            write_config(tmp_path, BASE_CONFIG + "dedup_max_hamming: 129\n")
        )

    with pytest.raises(ConfigError, match="dedup_max_hamming"):
        load_config(
            write_config(tmp_path, BASE_CONFIG + "dedup_max_hamming: -1\n")
        )

    with pytest.raises(ConfigError, match="dedup_threshold"):
        load_config(
            write_config(tmp_path, BASE_CONFIG + "dedup_threshold: 1.5\n")
        )


CLASSIFIER_CONFIG = BASE_CONFIG + """
target_channel_tags: ["python"]
classifier:
  providers:
    gemini:
      base_url: "https://generativelanguage.googleapis.com/v1beta/openai/"
      api_key_env: "GEMINI_API_KEY"
    openrouter:
      base_url: "https://openrouter.ai/api/v1"
      api_key_env: "OPENROUTER_API_KEY"
    groq:
      base_url: "https://api.groq.com/openai/v1"
      api_key_env: "GROQ_API_KEY_1"
  classify:
    - { provider: gemini, model: "gemini-3.5-flash-lite" }
    - { provider: openrouter, model: "openrouter-model" }
    - { provider: groq, model: "openai/gpt-oss-20b" }
  tags:
    - { provider: openrouter, model: "openrouter-model" }
    - { provider: gemini, model: "gemini-3.5-flash-lite" }
    - { provider: groq, model: "openai/gpt-oss-20b" }
"""


def clear_all_classifier_env(monkeypatch):
    clear_filter_env(monkeypatch)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)


def test_parses_classifier_routes_and_skips_providers_without_keys(
    tmp_path, monkeypatch
):
    clear_all_classifier_env(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", " gem-secret ")
    config = load_config(write_config(tmp_path, CLASSIFIER_CONFIG))

    assert [
        (item.provider, item.model, item.base_url)
        for item in config.classifier_classify
    ] == [
        (
            "gemini",
            "gemini-3.5-flash-lite",
            "https://generativelanguage.googleapis.com/v1beta/openai",
        )
    ]
    assert [
        (item.provider, item.model) for item in config.classifier_tags
    ] == [("gemini", "gemini-3.5-flash-lite")]
    assert config.classifier_classify[0].api_key == "gem-secret"
    assert "gem-secret" not in repr(config)
    assert "gem-secret" not in repr(config.classifier_classify[0])


def test_classifier_tags_defaults_to_classify_routes(tmp_path, monkeypatch):
    clear_all_classifier_env(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "gem-secret")
    body = BASE_CONFIG + """
classifier:
  providers:
    gemini:
      base_url: "https://generativelanguage.googleapis.com/v1beta/openai"
      api_key_env: "GEMINI_API_KEY"
  classify:
    - { provider: gemini, model: "gemini-3.5-flash-lite" }
"""
    config = load_config(write_config(tmp_path, body))

    assert config.classifier_tags == config.classifier_classify


def test_classifier_requires_at_least_one_configured_provider(tmp_path, monkeypatch):
    clear_all_classifier_env(monkeypatch)
    with pytest.raises(ConfigError, match="GEMINI_API_KEY"):
        load_config(write_config(tmp_path, CLASSIFIER_CONFIG))


def test_rejects_unknown_classifier_provider_and_invalid_structure(
    tmp_path, monkeypatch
):
    clear_all_classifier_env(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "gem-secret")

    body = CLASSIFIER_CONFIG.replace("provider: groq", "provider: unknown")
    with pytest.raises(ConfigError, match="unknown provider"):
        load_config(write_config(tmp_path, body))

    body = BASE_CONFIG + "classifier: []\n"
    with pytest.raises(ConfigError, match="classifier must be a mapping"):
        load_config(write_config(tmp_path, body))

    body = BASE_CONFIG + """
classifier:
  providers:
    gemini:
      base_url: "https://example.test"
      api_key_env: "GEMINI_API_KEY"
  classify: []
"""
    with pytest.raises(ConfigError, match="non-empty list"):
        load_config(write_config(tmp_path, body))


def test_removed_mode_keys_are_not_part_of_config(tmp_path):
    body = BASE_CONFIG + """
filter_mode: "shadow"
tag_mode: "shadow"
dedup_mode: "shadow"
"""
    config = load_config(write_config(tmp_path, body))
    assert not hasattr(config, "filter_mode")
    assert not hasattr(config, "tag_mode")
    assert not hasattr(config, "dedup_mode")
    assert config.personal_deliveries_enabled is False


def test_reads_personal_deliveries_enabled_flag_and_rejects_non_bool(tmp_path):
    config = load_config(
        write_config(tmp_path, BASE_CONFIG + "personal_deliveries_enabled: true\n")
    )
    assert config.personal_deliveries_enabled is True

    with pytest.raises(ConfigError, match="personal_deliveries_enabled"):
        load_config(
            write_config(tmp_path, BASE_CONFIG + 'personal_deliveries_enabled: "yes"\n')
        )


def test_tags_are_required_and_must_include_other(tmp_path):
    with pytest.raises(ConfigError, match="tags"):
        load_config(write_config(tmp_path, BASE_CONFIG_CORE))

    body = BASE_CONFIG_CORE + """
tags: ["python", "devops"]
tag_aliases: {}
"""
    with pytest.raises(ConfigError, match="other"):
        load_config(write_config(tmp_path, body))


def test_rejects_invalid_tags_and_aliases(tmp_path):
    body = BASE_CONFIG.replace(
        "  - python\n",
        "  - python\n  - " + "a" * 49 + "\n",
        1,
    )
    with pytest.raises(ConfigError, match="too long"):
        load_config(write_config(tmp_path, body))

    body = BASE_CONFIG.replace("  - python\n", "  - python\n  - python\n", 1)
    with pytest.raises(ConfigError, match="duplicate tag"):
        load_config(write_config(tmp_path, body))

    body = BASE_CONFIG.replace("  python3: python\n", "  python3: unknown\n")
    with pytest.raises(ConfigError, match="unknown tag"):
        load_config(write_config(tmp_path, body))

    body = BASE_CONFIG.replace("  python3: python\n", "  python: python\n")
    with pytest.raises(ConfigError, match="conflicts with canonical tag"):
        load_config(write_config(tmp_path, body))

    body = BASE_CONFIG.replace("  python3: python\n", "  js-2: javascript\n  js_2: python\n")
    with pytest.raises(ConfigError, match="duplicate tag alias"):
        load_config(write_config(tmp_path, body))


def test_aliases_are_optional(tmp_path):
    body = BASE_CONFIG_CORE + """
tags: ["python", "other"]
"""
    config = load_config(write_config(tmp_path, body))
    assert config.tag_aliases == {}


def test_target_channel_tags_reject_unknown_tag(tmp_path):
    body = BASE_CONFIG + 'target_channel_tags: ["python", "unknown-tag"]\n'
    with pytest.raises(ConfigError, match="unknown tag"):
        load_config(write_config(tmp_path, body))
