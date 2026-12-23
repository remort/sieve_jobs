from __future__ import annotations

import json
from typing import Any

import pytest
import requests

from sieve_jobs.filtering import (
    DEFAULT_CONFIDENCE_THRESHOLD,
    MAX_CLASSIFIER_TEXT_CHARS,
    ClassificationError,
    ClassificationResult,
    GroqClassifier,
    Tag,
    TagClassificationResult,
    clean_post_text,
    should_filter,
)

API_KEY = "gsk-super-secret-key"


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

    def post(self, url: str, **kwargs: Any) -> Any:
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
) -> tuple[GroqClassifier, FakeSession, list[float]]:
    session = FakeSession(responses)
    sleeps: list[float] = []
    classifier = GroqClassifier(
        API_KEY,
        base_url="https://api.groq.com/openai/v1/",
        model="openai/gpt-oss-20b",
        tag_model=tag_model,
        timeout=12.0,
        max_retries=max_retries,
        retry_delay_sec=retry_delay_sec,
        session=session,  # type: ignore[arg-type]
        sleep=sleeps.append,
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


def test_classify_sends_openai_compatible_request_and_parses_json() -> None:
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

    result = classifier.classify("<b>Ищу работу Python-разработчиком</b>")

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


def test_classify_accepts_json_in_code_fence() -> None:
    content = "```json\n" + json.dumps(
        {
            "category": "vacancy",
            "confidence": 0.9,
            "reason": "работодатель",
        },
        ensure_ascii=False,
    ) + "\n```"
    classifier, _, _ = make_classifier([FakeResponse(content=content)])

    result = classifier.classify("Ищем Python-разработчика")

    assert result.category == "vacancy"
    assert result.confidence == 0.9
    assert not result.should_filter()


def test_classify_raises_on_broken_model_json_without_retry() -> None:
    classifier, session, sleeps = make_classifier(
        [FakeResponse(content='{"category": "vacancy", "confidence": ')]
    )

    with pytest.raises(ClassificationError, match="invalid JSON"):
        classifier.classify("post")

    assert len(session.calls) == 1
    assert sleeps == []


def test_classify_raises_on_broken_http_json() -> None:
    classifier, session, _ = make_classifier([FakeResponse(json_error=True)])

    with pytest.raises(ClassificationError, match="not valid JSON"):
        classifier.classify("post")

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
def test_classify_validates_model_json_fields(payload: dict[str, Any]) -> None:
    classifier, _, _ = make_classifier([json_response(payload)])

    with pytest.raises(ClassificationError):
        classifier.classify("post")


def test_classify_retries_429_and_5xx_with_backoff() -> None:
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

    result = classifier.classify("Реклама курса")

    assert result.category == "ad"
    assert len(session.calls) == 3
    assert sleeps == [5.0, 2.0]


def test_classify_retries_network_errors_and_hides_token() -> None:
    classifier, session, sleeps = make_classifier(
        [requests.ConnectionError(f"boom {API_KEY}")] * 4
    )

    with pytest.raises(ClassificationError) as exc_info:
        classifier.classify("post")

    assert len(session.calls) == 4
    assert sleeps == [1.0, 2.0, 4.0]
    assert API_KEY not in str(exc_info.value)
    assert "<token>" in str(exc_info.value)


def test_classify_does_not_retry_non_retryable_status() -> None:
    classifier, session, sleeps = make_classifier(
        [FakeResponse(status_code=401)]
    )

    with pytest.raises(ClassificationError, match="HTTP 401"):
        classifier.classify("post")

    assert len(session.calls) == 1
    assert sleeps == []


def test_classify_raises_on_empty_text() -> None:
    classifier, session, _ = make_classifier([])

    with pytest.raises(ClassificationError, match="empty"):
        classifier.classify("<div>   </div>")

    assert session.calls == []


def test_should_filter_requires_filtered_category_and_threshold() -> None:
    assert should_filter("resume", DEFAULT_CONFIDENCE_THRESHOLD)
    assert should_filter("ad", 0.95)
    assert should_filter("commercial_offer", 0.85)
    assert not should_filter("resume", 0.79)
    assert not should_filter("vacancy", 0.99)
    assert not should_filter("other", 0.99)


def test_classify_tags_sends_tag_prompt_and_parses_tags() -> None:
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

    result = classifier.classify_tags("<b>Ищем Python-разработчика</b>")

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


def test_classify_tags_uses_separate_tag_model_and_normalizes_aliases() -> None:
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

    result = classifier.classify_tags("Ищем Go-разработчика")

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
def test_classify_tags_validates_model_json_fields(
    payload: dict[str, Any],
) -> None:
    classifier, _, _ = make_classifier([json_response(payload)])

    with pytest.raises(ClassificationError):
        classifier.classify_tags("post")


def test_classify_tags_raises_on_broken_model_json() -> None:
    classifier, session, _ = make_classifier(
        [FakeResponse(content='{"tags": [')]
    )

    with pytest.raises(ClassificationError, match="tag classifier returned invalid JSON"):
        classifier.classify_tags("post")

    assert len(session.calls) == 1
