from html.parser import HTMLParser
from pathlib import Path

import pytest

from sieve_jobs.publication.message import (
    MAX_MESSAGE_LENGTH,
    MessagePreparationError,
    build_reply_markup,
    prepare_message,
)
from sieve_jobs.publication.models import ChannelMessage, InlineButton, MessageKind
from sieve_jobs.publication.parser import parse_channel_page

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def load_fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class _VisibleTextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def visible_text(text_html: str) -> str:
    parser = _VisibleTextParser()
    parser.feed(text_html)
    parser.close()
    return "".join(parser.parts)


def test_prepares_runello_post_with_original_link_and_buttons() -> None:
    messages = parse_channel_page(load_fixture("runello_rus_python_page1.html"))
    post = next(message for message in messages if message.channel_message_id == 1956)

    prepared = prepare_message(post)

    assert prepared.channel_id == "runello_rus_python"
    assert prepared.channel_message_id == 1956
    assert prepared.text.endswith(
        '\n\n<a href="https://t.me/runello_rus_python/1956">Оригинал · @runello_rus_python</a>'
    )
    assert "https://t.me/s/" not in prepared.text
    assert "Python-разработчик" in prepared.text
    assert "#python" in prepared.text
    assert "?q=" not in prepared.text
    assert "class=" not in prepared.text
    assert "style=" not in prepared.text

    assert prepared.reply_markup is not None
    rows = prepared.reply_markup["inline_keyboard"]
    assert len(rows) == 1
    assert [button["text"] for button in rows[0]] == ["Подробнее", "Откликнуться"]
    assert all(
        button["url"].startswith("https://t.me/RunelloBot/runello?startapp=")
        for button in rows[0]
    )


def test_prepares_devs_it_post_with_safe_text_and_no_buttons() -> None:
    messages = parse_channel_page(load_fixture("devs_it_page1.html"))
    post = messages[0]

    prepared = prepare_message(post)

    assert prepared.reply_markup is None
    assert prepared.text.endswith(
        f'\n\n<a href="{post.original_url}">Оригинал · @{post.channel_id}</a>'
    )
    assert "#intern" in prepared.text
    assert "☑️" in prepared.text
    assert "?q=" not in prepared.text
    assert "onclick" not in prepared.text
    assert "target=" not in prepared.text


def test_build_reply_markup_keeps_rows_and_skips_invalid_buttons() -> None:
    markup = build_reply_markup(
        (
            (
                InlineButton("One", "https://example.com/1"),
                InlineButton("Broken relative", "?q=%23job"),
            ),
            (
                InlineButton("Only bad", "javascript:alert(1)"),
                InlineButton("", "https://example.com/empty"),
            ),
            (
                InlineButton("Telegram", "tg://resolve?domain=demo"),
                InlineButton("Three", " http://example.com/3 "),
            ),
        )
    )

    assert markup == {
        "inline_keyboard": [
            [
                {"text": "One", "url": "https://example.com/1"},
            ],
            [
                {"text": "Telegram", "url": "tg://resolve?domain=demo"},
                {"text": "Three", "url": "http://example.com/3"},
            ],
        ]
    }


def test_build_reply_markup_returns_none_without_valid_buttons() -> None:
    assert build_reply_markup(()) is None
    assert (
        build_reply_markup(
            (
                (
                    InlineButton("Relative", "?q=%23python"),
                    InlineButton("Bad scheme", "javascript:alert(1)"),
                ),
            )
        )
        is None
    )


def test_truncates_long_post_preserves_markup_and_original_link() -> None:
    message = ChannelMessage(
        channel_id="demo",
        channel_message_id=42,
        kind=MessageKind.POST,
        published_at=None,
        text_html="<b>" + "a" * 5000 + "</b>",
    )

    prepared = prepare_message(message)

    assert prepared.text.startswith("<b>")
    assert "</b>\n\n" in prepared.text
    assert prepared.text.endswith(
        '\n\n<a href="https://t.me/demo/42">Оригинал · @demo</a>'
    )

    content = visible_text(prepared.text)
    assert len(content) == MAX_MESSAGE_LENGTH
    assert content.endswith("\n\nОригинал · @demo")
    assert prepared.text.count("<b>") == 1
    assert prepared.text.count("</b>") == 1


def test_truncates_nested_long_post_and_keeps_valid_structure() -> None:
    message = ChannelMessage(
        channel_id="demo",
        channel_message_id=43,
        kind=MessageKind.POST,
        published_at=None,
        text_html="<blockquote><b><i>" + "я" * 6000 + "</i></b></blockquote>",
    )

    prepared = prepare_message(message)

    assert prepared.text.startswith("<blockquote><b><i>")
    assert "</i></b></blockquote>\n\n" in prepared.text
    assert prepared.text.endswith(
        '\n\n<a href="https://t.me/demo/43">Оригинал · @demo</a>'
    )
    content = visible_text(prepared.text)
    assert len(content) <= MAX_MESSAGE_LENGTH
    assert len(content) == MAX_MESSAGE_LENGTH


def test_prepare_message_rejects_non_publishable_messages() -> None:
    service_message = ChannelMessage(
        channel_id="demo",
        channel_message_id=1,
        kind=MessageKind.SERVICE,
        published_at=None,
        text_html=None,
    )

    with pytest.raises(MessagePreparationError, match="no text"):
        prepare_message(service_message)


def test_prepare_message_rejects_too_small_limit() -> None:
    message = ChannelMessage(
        channel_id="demo",
        channel_message_id=2,
        kind=MessageKind.POST,
        published_at=None,
        text_html="<b>Hello</b>",
    )

    with pytest.raises(ValueError, match="max_length"):
        prepare_message(message, max_length=5)


def test_prepare_message_appends_category_before_original_link() -> None:
    message = ChannelMessage(
        channel_id="demo",
        channel_message_id=4,
        kind=MessageKind.POST,
        published_at=None,
        text_html="<b>Hello</b>",
    )

    prepared = prepare_message(message, category="vacancy")

    assert prepared.text == (
        '<b>Hello</b>\n\nКатегория: vacancy\n\n'
        '<a href="https://t.me/demo/4">Оригинал · @demo</a>'
    )


def test_prepare_message_appends_tags_after_category_before_original_link() -> None:
    message = ChannelMessage(
        channel_id="demo",
        channel_message_id=6,
        kind=MessageKind.POST,
        published_at=None,
        text_html="<b>Hello</b>",
    )

    prepared = prepare_message(
        message,
        category="vacancy",
        tags="python,devops",
    )

    assert prepared.text == (
        '<b>Hello</b>\n\nКатегория: vacancy\nТеги: python,devops\n\n'
        '<a href="https://t.me/demo/6">Оригинал · @demo</a>'
    )


def test_truncates_long_post_with_category_and_keeps_original_link() -> None:
    message = ChannelMessage(
        channel_id="demo",
        channel_message_id=5,
        kind=MessageKind.POST,
        published_at=None,
        text_html="<b>" + "a" * 5000 + "</b>",
    )

    prepared = prepare_message(
        message,
        category="resume",
        tags="python",
    )

    content = visible_text(prepared.text)
    assert len(content) == MAX_MESSAGE_LENGTH
    assert "\n\nКатегория: resume\nТеги: python\n\n" in content
    assert content.endswith("\n\nОригинал · @demo")


def test_prepare_message_for_empty_sanitized_body_keeps_original_link() -> None:
    message = ChannelMessage(
        channel_id="demo",
        channel_message_id=3,
        kind=MessageKind.POST,
        published_at=None,
        text_html="<br/><span>   </span>",
    )

    prepared = prepare_message(message)

    assert prepared.text == '<a href="https://t.me/demo/3">Оригинал · @demo</a>'


@pytest.mark.parametrize(
    "fixture_name",
    [
        "pythonrabota_page1.html",
        "pythonrabota_page2.html",
        "devs_it_page1.html",
        "runello_rus_python_page1.html",
    ],
)
def test_prepares_all_publishable_fixture_posts(fixture_name: str) -> None:
    messages = parse_channel_page(load_fixture(fixture_name))
    publishable = [message for message in messages if message.is_publishable]
    assert publishable

    for message in publishable:
        prepared = prepare_message(message)

        assert prepared.text.endswith(
            f'\n\n<a href="{message.original_url}">Оригинал · @{message.channel_id}</a>'
        )
        assert len(visible_text(prepared.text)) <= MAX_MESSAGE_LENGTH
        assert "?q=" not in prepared.text
        assert "onclick" not in prepared.text
        assert "class=" not in prepared.text
        assert "style=" not in prepared.text
