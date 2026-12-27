from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from sieve_jobs.publication.parser import parse_channel_page
from sieve_jobs.sanitizer import is_allowed_url, sanitize_html, truncate_html

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def load_fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_sanitizes_devs_it_emoji_hashtags_and_attributes() -> None:
    messages = parse_channel_page(load_fixture("devs_it_page1.html"))
    result = "\n".join(
        sanitize_html(message.text_html)
        for message in messages
        if message.text_html is not None
    )

    assert "#intern" in result
    assert "#удаленка" in result
    assert "☑️" in result
    assert "❗️" in result
    assert "<b>" in result
    assert "<br" not in result
    assert "\n" in result

    for forbidden in (
        "class=",
        "style=",
        "onclick",
        "target=",
        "rel=",
        "tg-emoji",
        "?q=",
        "emoji-id",
    ):
        assert forbidden not in result


def test_sanitizes_pythonrabota_links_and_blockquote() -> None:
    messages = parse_channel_page(load_fixture("pythonrabota_page2.html"))
    result = "\n".join(
        sanitize_html(message.text_html)
        for message in messages
        if message.text_html is not None
    )

    assert '<a href="https://' in result
    assert "?q=%23" not in result
    assert "#remote" in result
    assert "<blockquote>" in result
    assert "</blockquote>" in result
    assert "<u>" in result
    assert "onclick" not in result
    assert "target=" not in result


def test_sanitizes_runello_relative_links_and_emoji_wrappers() -> None:
    messages = parse_channel_page(load_fixture("runello_rus_python_page1.html"))
    result = "\n".join(
        sanitize_html(message.text_html)
        for message in messages
        if message.text_html is not None
    )

    assert "Python-разработчик" in result
    assert "#python" in result
    assert "?q=" not in result
    assert "🤫" in result
    assert "class=" not in result
    assert "style=" not in result


def test_sanitizes_unknown_tags_malformed_markup_and_unsafe_links() -> None:
    raw_html = (
        "<script>alert('x')</script>"
        "<span>plain <b>bold <i>italic</b> tail</i></span>"
        '<a href="javascript:alert(1)">bad</a> '
        '<a href="?q=%23tag">#tag</a> '
        '<a href="//example.com/path">proto</a> '
        '<a href="https://example.com/a?x=1&amp;y=2">good</a> '
        '<a href="tg://resolve?domain=demo">tg</a> '
        '<span class="tg-spoiler">secret</span>'
        '<code class="language-python"><b>print(1)</b></code>'
        "<blockquote>quote<br/>next</blockquote>"
    )

    result = sanitize_html(raw_html)

    assert "script" not in result
    assert "alert" not in result
    assert "javascript:" not in result
    assert 'href="//example.com' not in result
    assert "?q=" not in result
    assert "bad" in result
    assert "#tag" in result
    assert "proto" in result
    assert '<a href="https://example.com/a?x=1&amp;y=2">good</a>' in result
    assert '<a href="tg://resolve?domain=demo">tg</a>' in result
    assert "<tg-spoiler>secret</tg-spoiler>" in result
    assert "<code>print(1)</code>" in result
    assert "<blockquote>quote\nnext</blockquote>" in result
    assert "<span>" not in result
    assert "class=" not in result
    assert "tail" in result

    soup = BeautifulSoup(result, "html.parser")
    assert soup.find("script") is None
    assert soup.find("span") is None


def test_allows_only_absolute_http_https_and_tg_urls() -> None:
    assert is_allowed_url("https://example.com/job")
    assert is_allowed_url("http://example.com")
    assert is_allowed_url("tg://resolve?domain=demo")
    assert is_allowed_url("  https://example.com/path  ")

    assert not is_allowed_url("")
    assert not is_allowed_url("?q=%23python")
    assert not is_allowed_url("//example.com/path")
    assert not is_allowed_url("javascript:alert(1)")
    assert not is_allowed_url("mailto:user@example.com")
    assert not is_allowed_url("https://")
    assert not is_allowed_url("https://example.com/has space")
    assert not is_allowed_url(None)


def test_truncates_html_and_closes_open_tags() -> None:
    result = truncate_html("<b>" + "a" * 5000 + "</b>", 100)

    assert result == "<b>" + "a" * 100 + "</b>"


def test_truncation_handles_nested_markup_and_exact_limit() -> None:
    assert truncate_html("<b><i>abc</i>def</b>", 4) == "<b><i>abc</i>d</b>"
    assert truncate_html("<b>abc</b>", 3) == "<b>abc</b>"
    assert truncate_html("<b>abc</b>", 10) == "<b>abc</b>"
    assert truncate_html("<b>abc</b>", 0) == ""


def test_truncation_counts_utf16_units_and_rejects_negative_limit() -> None:
    result = truncate_html("<b>😀abc</b>", 3)

    assert result == "<b>😀a</b>"
    assert len(result.encode("utf-16-le")) // 2 == len("<b></b>") + 3

    with pytest.raises(ValueError, match="max_length"):
        truncate_html("<b>abc</b>", -1)
