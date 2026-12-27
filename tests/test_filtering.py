from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from sieve_jobs.filtering import (
    DEFAULT_CONFIDENCE_THRESHOLD,
    MAX_CLASSIFIER_TEXT_CHARS,
    ClassificationError,
    ClassificationResult,
    GroqClassifier,
    OpenAICompatibleClassifier,
    RateLimiter,
    RouterClassifier,
    Tag,
    TagClassificationResult,
    clean_post_text,
    get_global_rate_limiter,
    should_filter,
)

API_KEY = "gsk-super-secret-key"

TEST_TAGS = (
    "python",
    "javascript",
    "typescript",
    "go",
    "php",
    "backend",
    "devops",
    "support",
    "ml",
    "other",
)
TEST_TAG_ALIASES = {
    "python3": "python",
    "js": "javascript",
    "ts": "typescript",
    "golang": "go",
    "techsupport": "support",
    "tech_support": "support",
    "ai": "ml",
}


class FakeResponse:
    def __init__(
        self,
        payload: Any = None,
        *,
        status_code: int = 200,
        headers: dict[str, str] | None = None,
        content: str | None = None,
        json_error: bool = False,
    ) -> None:
        self.payload = payload
        self.status_code = status_code
        self.headers = headers or {}
        self.content = content
        self.json_error = json_error

    def json(self) -> Any:
        if self.json_error:
            raise ValueError("not json")
        if self.payload is not None:
            return self.payload
        return {
            "choices": [
                {
                    "message": {
                        "content": self.content,
                    }
                }
            ]
        }


class FakeSession:
    def __init__(self, responses: list[Any]) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def post(self, url: str, **kwargs: Any) -> Any:
        self.calls.append({"url": url, **kwargs})
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def make_classifier(
    responses: list[Any],
    *,
    max_retries: int = 3,
    retry_delay_sec: float = 1.0,
    tag_model: str | None = None,
    rate_limiter: Any = None,
) -> tuple[GroqClassifier, FakeSession, list[float]]:
    session = FakeSession(responses)
    sleeps: list[float] = []

    async def record_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    classifier = GroqClassifier(
        API_KEY,
        tags=TEST_TAGS,
        tag_aliases=TEST_TAG_ALIASES,
        base_url="https://api.groq.com/openai/v1/",
        model="openai/gpt-oss-20b",
        tag_model=tag_model,
        timeout=12.0,
        max_retries=max_retries,
        retry_delay_sec=retry_delay_sec,
        session=session,  # type: ignore[arg-type]
        sleep=record_sleep,
        rate_limiter=rate_limiter
        if rate_limiter is not None
        else RateLimiter(
            limit=1000,
            window_sec=1.0,
            sleep=record_sleep,
        ),
    )
    return classifier, session, sleeps


def json_response(payload: dict[str, Any]) -> FakeResponse:
    return FakeResponse(content=json.dumps(payload, ensure_ascii=False))


def test_clean_post_text_strips_html_and_truncates() -> None:
    raw_html = "<b>Вакансия</b><br>Python <i>разработчик</i>" + ("x" * 3000)

    cleaned = clean_post_text(raw_html)

    assert "<b>" not in cleaned
    assert "Вакансия" in cleaned
    assert "Python" in cleaned
    assert "разработчик" in cleaned
    assert len(cleaned) <= MAX_CLASSIFIER_TEXT_CHARS

    with pytest.raises(ValueError, match="max_chars"):
        clean_post_text("text", max_chars=0)


async def test_classify_sends_openai_compatible_request_and_parses_json() -> None:
    classifier, session, sleeps = make_classifier(
        [
            json_response(
                {
                    "category": "resume",
                    "confidence": 0.93,
                    "reason": "соискатель ищет работу",
                }
            )
        ]
    )

    result = await classifier.classify("<b>Ищу работу Python-разработчиком</b>")

    assert result == ClassificationResult(
        category="resume",
        confidence=0.93,
        reason="соискатель ищет работу",
    )
    assert result.should_filter()
    assert sleeps == []
    assert len(session.calls) == 1
    call = session.calls[0]
    assert call["url"] == "https://api.groq.com/openai/v1/chat/completions"
    assert call["headers"]["Authorization"] == f"Bearer {API_KEY}"
    assert call["headers"]["Content-Type"] == "application/json"
    assert call["timeout"] == 12.0
    assert call["json"]["model"] == "openai/gpt-oss-20b"
    assert call["json"]["temperature"] == 0
    messages = call["json"]["messages"]
    assert messages[0]["role"] == "system"
    assert "Категории" in messages[0]["content"]
    assert messages[1] == {
        "role": "user",
        "content": "Ищу работу Python-разработчиком",
    }


async def test_classify_accepts_json_in_code_fence() -> None:
    content = "```json\n" + json.dumps(
        {
            "category": "vacancy",
            "confidence": 0.9,
            "reason": "работодатель",
        },
        ensure_ascii=False,
    ) + "\n```"
    classifier, _, _ = make_classifier([FakeResponse(content=content)])

    result = await classifier.classify("Ищем Python-разработчика")

    assert result.category == "vacancy"
    assert result.confidence == 0.9
    assert not result.should_filter()


async def test_classify_raises_on_broken_model_json_without_retry() -> None:
    classifier, session, sleeps = make_classifier(
        [FakeResponse(content='{"category": "vacancy", "confidence": ')]
    )

    with pytest.raises(ClassificationError, match="invalid JSON"):
        await classifier.classify("post")

    assert len(session.calls) == 1
    assert sleeps == []


async def test_classify_raises_on_broken_http_json() -> None:
    classifier, session, _ = make_classifier([FakeResponse(json_error=True)])

    with pytest.raises(ClassificationError, match="not valid JSON"):
        await classifier.classify("post")

    assert len(session.calls) == 1


@pytest.mark.parametrize(
    "payload",
    [
        {"category": "promo", "confidence": 0.9, "reason": "x"},
        {"category": "vacancy", "confidence": 1.5, "reason": "x"},
        {"category": "vacancy", "confidence": "high", "reason": "x"},
        {"category": "vacancy", "confidence": 0.9},
        {"category": 123, "confidence": 0.9, "reason": "x"},
    ],
)
async def test_classify_validates_model_json_fields(payload: dict[str, Any]) -> None:
    classifier, _, _ = make_classifier([json_response(payload)])

    with pytest.raises(ClassificationError):
        await classifier.classify("post")


async def test_classify_retries_429_and_5xx_with_backoff() -> None:
    classifier, session, sleeps = make_classifier(
        [
            FakeResponse(status_code=429, headers={"Retry-After": "5"}),
            FakeResponse(status_code=500),
            json_response(
                {
                    "category": "ad",
                    "confidence": 0.85,
                    "reason": "реклама",
                }
            ),
        ]
    )

    result = await classifier.classify("Реклама курса")

    assert result.category == "ad"
    assert len(session.calls) == 3
    assert sleeps == [5.0, 2.0]


async def test_classify_retries_network_errors_and_hides_token() -> None:
    classifier, session, sleeps = make_classifier(
        [httpx.ConnectError(f"boom {API_KEY}")] * 4
    )

    with pytest.raises(ClassificationError) as exc_info:
        await classifier.classify("post")

    assert len(session.calls) == 4
    assert sleeps == [1.0, 2.0, 4.0]
    assert API_KEY not in str(exc_info.value)
    assert "<token>" in str(exc_info.value)


async def test_classify_does_not_retry_non_retryable_status() -> None:
    classifier, session, sleeps = make_classifier(
        [FakeResponse(status_code=401)]
    )

    with pytest.raises(ClassificationError, match="HTTP 401"):
        await classifier.classify("post")

    assert len(session.calls) == 1
    assert sleeps == []


async def test_classify_raises_on_empty_text() -> None:
    classifier, session, _ = make_classifier([])

    with pytest.raises(ClassificationError, match="empty"):
        await classifier.classify("<div>   </div>")

    assert session.calls == []


def test_should_filter_requires_filtered_category_and_threshold() -> None:
    assert should_filter("resume", DEFAULT_CONFIDENCE_THRESHOLD)
    assert should_filter("ad", 0.95)
    assert should_filter("commercial_offer", 0.85)
    assert not should_filter("resume", 0.79)
    assert not should_filter("vacancy", 0.99)
    assert not should_filter("other", 0.99)


async def test_classify_tags_sends_tag_prompt_and_parses_tags() -> None:
    classifier, session, sleeps = make_classifier(
        [
            json_response(
                {
                    "tags": [
                        {"name": "Python", "confidence": 0.95},
                        {"name": "DevOps", "confidence": 0.72},
                    ],
                    "reason": "вакансия Python-разработчика",
                }
            )
        ]
    )

    result = await classifier.classify_tags("<b>Ищем Python-разработчика</b>")

    assert result == TagClassificationResult(
        tags=(
            Tag(name="python", confidence=0.95),
            Tag(name="devops", confidence=0.72),
        ),
        reason="вакансия Python-разработчика",
    )
    assert result.confident_tags(threshold=0.8) == ("python",)
    assert result.confident_tags(threshold=0.7) == ("python", "devops")
    assert sleeps == []
    assert len(session.calls) == 1
    call = session.calls[0]
    assert call["json"]["model"] == "openai/gpt-oss-20b"
    messages = call["json"]["messages"]
    assert "теги" in messages[0]["content"].lower()
    assert messages[1] == {
        "role": "user",
        "content": "Ищем Python-разработчика",
    }


async def test_classify_tags_uses_separate_tag_model_and_normalizes_aliases() -> None:
    classifier, session, _ = make_classifier(
        [
            json_response(
                {
                    "tags": [
                        {"name": "golang", "confidence": 0.9},
                        {"name": "tech support", "confidence": 0.8},
                        "js",
                    ],
                    "reason": "вакансия",
                }
            )
        ],
        tag_model="llama-3.1-8b-instant",
    )

    result = await classifier.classify_tags("Ищем Go-разработчика")

    assert session.calls[0]["json"]["model"] == "llama-3.1-8b-instant"
    assert [tag.name for tag in result.tags] == [
        "go",
        "support",
        "javascript",
    ]
    assert result.tags[2].confidence == 1.0


@pytest.mark.parametrize(
    "payload",
    [
        {"reason": "x"},
        {"tags": "python", "reason": "x"},
        {"tags": [{"name": "python", "confidence": 1.5}], "reason": "x"},
        {"tags": [{"name": "python", "confidence": "high"}], "reason": "x"},
        {"tags": [{"name": "", "confidence": 0.9}], "reason": "x"},
        {"tags": [123], "reason": "x"},
        {"tags": []},
    ],
)
async def test_classify_tags_validates_model_json_fields(
    payload: dict[str, Any],
) -> None:
    classifier, _, _ = make_classifier([json_response(payload)])

    with pytest.raises(ClassificationError):
        await classifier.classify_tags("post")


async def test_classify_tags_raises_on_broken_model_json() -> None:
    classifier, session, _ = make_classifier(
        [FakeResponse(content='{"tags": [')]
    )

    with pytest.raises(ClassificationError, match="tag classifier returned invalid JSON"):
        await classifier.classify_tags("post")

    assert len(session.calls) == 1


def test_rate_limiter_validates_arguments() -> None:
    with pytest.raises(ValueError, match="limit"):
        RateLimiter(limit=0, window_sec=1.0)
    with pytest.raises(ValueError, match="window_sec"):
        RateLimiter(limit=1, window_sec=0)


async def test_rate_limiter_queues_calls_in_sliding_window() -> None:
    current_time = 0.0
    sleeps: list[float] = []

    def fake_monotonic() -> float:
        return current_time

    async def fake_sleep(seconds: float) -> None:
        nonlocal current_time
        sleeps.append(seconds)
        current_time += seconds

    limiter = RateLimiter(
        limit=2,
        window_sec=10.0,
        monotonic=fake_monotonic,
        sleep=fake_sleep,
    )

    await limiter.acquire()
    current_time = 4.0
    await limiter.acquire()
    current_time = 5.0
    await limiter.acquire()

    assert sleeps == [5.0]
    assert current_time == 10.0

    current_time = 10.0
    await limiter.acquire()
    assert sleeps == [5.0, 4.0]
    assert current_time == 14.0


def test_global_rate_limiter_is_singleton() -> None:
    assert get_global_rate_limiter() is get_global_rate_limiter()


class RecordingRateLimiter:
    def __init__(self) -> None:
        self.calls = 0

    async def acquire(self) -> None:
        self.calls += 1


async def test_classifier_uses_global_rate_limiter_by_default(monkeypatch) -> None:
    limiter = RecordingRateLimiter()
    monkeypatch.setattr(
        "sieve_jobs.filtering.client.get_global_rate_limiter",
        lambda: limiter,
    )
    session = FakeSession(
        [
            json_response(
                {
                    "category": "vacancy",
                    "confidence": 0.9,
                    "reason": "вакансия",
                }
            )
        ]
    )
    classifier = GroqClassifier(
        API_KEY,
        tags=TEST_TAGS,
        tag_aliases=TEST_TAG_ALIASES,
        session=session,  # type: ignore[arg-type]
        sleep=lambda seconds: None,  # type: ignore[arg-type]
    )

    await classifier.classify("Ищем Python-разработчика")

    assert limiter.calls == 1


async def test_classifier_applies_rate_limiter_before_each_retry() -> None:
    limiter = RecordingRateLimiter()
    classifier, session, _ = make_classifier(
        [
            FakeResponse(status_code=500),
            json_response(
                {
                    "category": "vacancy",
                    "confidence": 0.9,
                    "reason": "вакансия",
                }
            ),
        ],
        max_retries=1,
        retry_delay_sec=0,
        rate_limiter=limiter,
    )

    result = await classifier.classify("Ищем Python-разработчика")

    assert result.category == "vacancy"
    assert len(session.calls) == 2
    assert limiter.calls == 2


def make_router_backend(
    responses: list[Any],
    *,
    provider: str,
    model: str,
    max_retries: int = 1,
    retry_delay_sec: float = 0.5,
    retry_on_rate_limit: bool = False,
) -> tuple[OpenAICompatibleClassifier, FakeSession, list[float]]:
    session = FakeSession(responses)
    sleeps: list[float] = []

    async def record_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    backend = OpenAICompatibleClassifier(
        API_KEY,
        tags=TEST_TAGS,
        tag_aliases=TEST_TAG_ALIASES,
        base_url=f"https://{provider}.test/v1",
        model=model,
        provider=provider,
        max_retries=max_retries,
        retry_delay_sec=retry_delay_sec,
        retry_on_rate_limit=retry_on_rate_limit,
        session=session,  # type: ignore[arg-type]
        sleep=record_sleep,
        rate_limiter=RateLimiter(
            limit=1000,
            window_sec=1.0,
            sleep=record_sleep,
        ),
    )
    return backend, session, sleeps


def classify_response(
    category: str = "vacancy",
    confidence: float = 0.9,
    reason: str = "вакансия",
) -> FakeResponse:
    return json_response(
        {
            "category": category,
            "confidence": confidence,
            "reason": reason,
        }
    )


async def test_classifier_fails_fast_on_429_when_rate_limit_retry_disabled() -> None:
    backend, session, sleeps = make_router_backend(
        [FakeResponse(status_code=429, headers={"Retry-After": "7"})],
        provider="gemini",
        model="gemini-test",
        max_retries=2,
    )

    with pytest.raises(ClassificationError) as exc_info:
        await backend.classify("post")

    assert exc_info.value.status_code == 429
    assert exc_info.value.retry_after == 7.0
    assert len(session.calls) == 1
    assert sleeps == []


async def test_classifier_extracts_retry_after_from_error_body() -> None:
    payload = {
        "error": {
            "code": 429,
            "details": [{"retryDelay": "26001s"}],
        }
    }
    backend, _, _ = make_router_backend(
        [FakeResponse(payload=payload, status_code=429)],
        provider="gemini",
        model="gemini-test",
    )

    with pytest.raises(ClassificationError) as exc_info:
        await backend.classify("post")

    assert exc_info.value.status_code == 429
    assert exc_info.value.retry_after == 26001.0


async def test_router_falls_back_on_429_and_skips_cooled_backend() -> None:
    primary, primary_session, _ = make_router_backend(
        [
            FakeResponse(status_code=429, headers={"Retry-After": "120"}),
            classify_response(category="vacancy", confidence=0.95),
        ],
        provider="gemini",
        model="gemini-test",
    )
    fallback, fallback_session, _ = make_router_backend(
        [
            classify_response(category="ad", confidence=0.9, reason="реклама"),
            classify_response(category="ad", confidence=0.9, reason="реклама"),
        ],
        provider="openrouter",
        model="openrouter-test",
    )
    current_time = 100.0
    router = RouterClassifier(
        (primary, fallback),
        (primary, fallback),
        now=lambda: current_time,
    )

    first = await router.classify("первый пост")

    assert first.category == "ad"
    assert len(primary_session.calls) == 1
    assert len(fallback_session.calls) == 1

    second = await router.classify("второй пост")

    assert second.category == "ad"
    assert len(primary_session.calls) == 1
    assert len(fallback_session.calls) == 2

    current_time += 121.0
    third = await router.classify("третий пост")

    assert third.category == "vacancy"
    assert len(primary_session.calls) == 2
    assert len(fallback_session.calls) == 2


async def test_router_falls_back_on_invalid_json() -> None:
    primary, primary_session, _ = make_router_backend(
        [FakeResponse(content='{"category": ')],
        provider="gemini",
        model="gemini-test",
    )
    fallback, fallback_session, _ = make_router_backend(
        [classify_response(category="resume", confidence=0.88)],
        provider="openrouter",
        model="openrouter-test",
    )
    router = RouterClassifier((primary, fallback), (primary, fallback))

    result = await router.classify("ищу работу")

    assert result.category == "resume"
    assert len(primary_session.calls) == 1
    assert len(fallback_session.calls) == 1


async def test_router_disables_backend_after_auth_error() -> None:
    primary, primary_session, _ = make_router_backend(
        [FakeResponse(status_code=401)],
        provider="gemini",
        model="gemini-test",
    )
    fallback, fallback_session, _ = make_router_backend(
        [
            classify_response(category="vacancy"),
            classify_response(category="vacancy"),
        ],
        provider="openrouter",
        model="openrouter-test",
    )
    router = RouterClassifier((primary, fallback), (primary, fallback))

    await router.classify("первый пост")
    await router.classify("второй пост")

    assert len(primary_session.calls) == 1
    assert len(fallback_session.calls) == 2


async def test_router_uses_separate_backends_for_tags() -> None:
    classify_backend, classify_session, _ = make_router_backend(
        [classify_response(category="vacancy")],
        provider="gemini",
        model="gemini-test",
    )
    tag_backend, tag_session, _ = make_router_backend(
        [
            json_response(
                {
                    "tags": [{"name": "python", "confidence": 0.9}],
                    "reason": "python vacancy",
                }
            )
        ],
        provider="openrouter",
        model="openrouter-test",
    )
    router = RouterClassifier((classify_backend,), (tag_backend,))

    result = await router.classify_tags("Ищем Python-разработчика")

    assert [tag.name for tag in result.tags] == ["python"]
    assert classify_session.calls == []
    assert len(tag_session.calls) == 1


async def test_router_raises_when_all_backends_fail() -> None:
    primary, _, _ = make_router_backend(
        [FakeResponse(status_code=500), FakeResponse(status_code=500)],
        provider="gemini",
        model="gemini-test",
    )
    fallback, _, _ = make_router_backend(
        [FakeResponse(status_code=503), FakeResponse(status_code=503)],
        provider="openrouter",
        model="openrouter-test",
    )
    router = RouterClassifier((primary, fallback), (primary, fallback))

    with pytest.raises(ClassificationError, match="HTTP 503"):
        await router.classify("post")


async def test_tag_prompt_uses_configured_tags_and_unknown_tag_falls_back_to_other(
) -> None:
    classifier, session, _ = make_classifier(
        [
            json_response(
                {
                    "tags": [{"name": "invented-role", "confidence": 0.9}],
                    "reason": "вакансия",
                }
            )
        ]
    )

    result = await classifier.classify_tags("Ищем специалиста")

    system_prompt = session.calls[0]["json"]["messages"][0]["content"]
    assert "python" in system_prompt
    assert "javascript" in system_prompt
    assert "other" in system_prompt
    assert [tag.name for tag in result.tags] == ["other"]
