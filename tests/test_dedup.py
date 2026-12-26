from __future__ import annotations

import pytest

from sieve_jobs.dedup import (
    FingerprintRecord,
    build_fingerprint,
    extract_core,
    find_duplicate,
    hamming_distance,
    normalize_line,
    similarity,
)
from sieve_jobs.dedup.normalize import is_eligible


def test_normalize_line_cleans_contacts_links_and_preserves_tech_tokens() -> None:
    line = (
        "C++ и C#, node.js, .NET, full-stack, 5/2! "
        "Пишите https://example.com/job, mail@example.com, +7 (999) 123-45-67, "
        "@hr_manager #python 🚀 Ёлка"
    )

    normalized = normalize_line(line)

    assert normalized.startswith(
        "c++ и c# node.js .net full-stack 5/2"
    )
    assert "example" not in normalized
    assert "mail" not in normalized
    assert "999" not in normalized
    assert "hr_manager" not in normalized
    assert "python" not in normalized
    assert "елка" in normalized
    assert "🚀" not in normalized


def test_extract_core_splits_html_lines_and_drops_footer() -> None:
    html = (
        "<p>Требуется Python-разработчик.</p>"
        "<div>Москва</div>"
        "<div>Remote</div>"
        "<p>———</p>"
        "<p>Источник: https://t.me/example</p>"
        "<p>Подписывайтесь на наш канал</p>"
    )

    core = extract_core(html)

    assert core.startswith("требуется python-разработчик")
    assert "москва remote" in core
    assert "———" not in core
    assert "источник" not in core
    assert "подписывайтесь" not in core


def test_extract_core_keeps_short_informative_lines() -> None:
    core = extract_core(
        "<div>Москва</div><div>Remote</div>"
        "<div>Company: Acme</div>"
        "<div>Python developer with Django and PostgreSQL experience</div>"
    )

    assert core.startswith("москва remote company acme")
    assert "django" in core


def test_extract_core_normalizes_contacts_and_footer_does_not_truncate_fixed_length() -> None:
    long_body = " ".join(["python разработчик backend"] * 80)
    core = extract_core(
        f"<p>{long_body}</p><p>Откликнуться</p><p>другой текст</p>"
    )

    assert len(core) > 700
    assert "откликнуться" not in core
    assert "другой текст" not in core


def test_eligibility_requires_minimum_chars_and_tokens() -> None:
    assert not is_eligible("коротко")
    assert not is_eligible("python backend developer remote job")  # 35 chars
    assert not is_eligible("python " * 3 + "a" * 20)  # 4 tokens
    eligible = "python backend developer remote job with django"
    assert is_eligible(eligible)


def test_simhash_normalization_makes_similar_vacancies_identical() -> None:
    first = (
        "<p>Ищем Python-разработчика в команду. "
        "Django, PostgreSQL, Docker, удалёнка.</p>"
        "<p>https://example.com/job hr@example.com</p>"
        "<p>Подписывайтесь на канал</p>"
    )
    second = (
        "<p>Ищем python-разработчика в команду! "
        "Django, PostgreSQL, Docker, удаленка.</p>"
        "<p>@manager</p>"
        "<p>Источник: t.me/example</p>"
    )

    first_fp = build_fingerprint(first)
    second_fp = build_fingerprint(second)

    assert first_fp is not None
    assert second_fp is not None
    assert first_fp.simhash == second_fp.simhash
    assert first_fp.text_length == second_fp.text_length
    assert hamming_distance(first_fp.simhash, second_fp.simhash) == 0
    assert len(first_fp.simhash) == 32
    int(first_fp.simhash, 16)


def test_simhash_far_for_different_texts_and_skips_short_core() -> None:
    first = build_fingerprint(
        "<p>Требуется Python разработчик. Django, PostgreSQL, Docker, Linux, remote.</p>"
    )
    second = build_fingerprint(
        "<p>Услуги репетитора по английскому языку для детей и взрослых.</p>"
    )

    assert first is not None
    assert second is not None
    assert hamming_distance(first.simhash, second.simhash) > 40
    assert build_fingerprint("<p>Коротко</p>") is None
    assert build_fingerprint("") is None


def test_find_duplicate_checks_both_hamming_and_threshold() -> None:
    candidate = build_fingerprint(
        "<p>Требуется Python разработчик. Django, PostgreSQL, Docker, Linux, remote.</p>"
    )
    assert candidate is not None

    candidate_value = int(candidate.simhash, 16)

    def record(bits: int, *, text_length: int = 100) -> FingerprintRecord:
        value = candidate_value ^ ((1 << bits) - 1)
        return FingerprintRecord(
            source="source",
            source_message_id=bits,
            simhash=f"{value:032x}",
            text_length=text_length,
        )

    at_boundary = record(14)
    assert (
        find_duplicate(
            candidate,
            [at_boundary],
            max_hamming=14,
            threshold=0.89,
        )
        is not None
    )
    assert (
        find_duplicate(
            candidate,
            [record(15)],
            max_hamming=14,
            threshold=0.0,
        )
        is None
    )
    assert (
        find_duplicate(
            candidate,
            [record(12)],
            max_hamming=14,
            threshold=0.95,
        )
        is None
    )
    assert similarity(14) == pytest.approx(114 / 128)
    assert similarity(0) == 1.0


def test_find_duplicate_prefers_max_text_length() -> None:
    candidate = build_fingerprint(
        "<p>Требуется Python разработчик. Django, PostgreSQL, Docker, Linux, remote.</p>"
    )
    assert candidate is not None
    records = [
        FingerprintRecord(
            source="short",
            source_message_id=1,
            simhash=candidate.simhash,
            text_length=100,
        ),
        FingerprintRecord(
            source="long",
            source_message_id=2,
            simhash=candidate.simhash,
            text_length=200,
        ),
    ]

    match = find_duplicate(
        candidate,
        records,
        max_hamming=14,
        threshold=0.89,
    )

    assert match is not None
    assert (match.source, match.source_message_id) == ("long", 2)
    assert match.text_length == 200


def test_content_hash_removed_from_prepared_message() -> None:
    from sieve_jobs.message import PreparedMessage
    from sieve_jobs.processor import post_utils

    assert not hasattr(PreparedMessage, "content_hash")
    assert not hasattr(post_utils, "fallback_content_hash")
