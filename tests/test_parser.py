from datetime import timezone
from pathlib import Path

from sieve_jobs.publication.models import MessageKind
from sieve_jobs.publication.parser import parse_channel_page

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def load_fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_parses_pythonrabota_posts() -> None:
    messages = parse_channel_page(load_fixture("pythonrabota_page1.html"))

    assert len(messages) == 20
    assert [message.channel_message_id for message in messages] == [
        2476, 2477, 2478, 2479, 2480,
        2481, 2482, 2483, 2484, 2485,
        2486, 2487, 2488, 2490, 2491,
        2492, 2493, 2494, 2495, 2496,
    ]
    assert all(message.kind is MessageKind.POST for message in messages)
    assert all(message.channel_id == "pythonrabota" for message in messages)
    assert all(message.is_publishable for message in messages)

    first = messages[0]
    assert first.published_at is not None
    assert first.published_at.tzinfo is not None
    assert first.published_at.astimezone(timezone.utc).isoformat() == (
        "2026-12-08T13:34:42+00:00"
    )
    assert first.text_html is not None
    assert "<b>Подборка каналов" in first.text_html
    assert 'href="https://t.me/jobs404"' in first.text_html
    assert first.buttons == ()
    assert first.original_url == "https://t.me/pythonrabota/2476"


def test_parses_devs_it_markup_relative_links_and_gaps() -> None:
    messages = parse_channel_page(load_fixture("devs_it_page1.html"))

    assert len(messages) == 20
    ids = [message.channel_message_id for message in messages]
    assert ids[:4] == [6083, 6085, 6087, 6089]
    assert ids[-1] == 6115
    assert sum(message.kind is MessageKind.EMPTY for message in messages) == 2

    first = messages[0]
    assert first.kind is MessageKind.POST
    assert first.text_html is not None
    assert 'href="?q=%23intern"' in first.text_html
    assert "<br/>" in first.text_html
    assert 'class="emoji"' in first.text_html
    assert "tgme_widget_message_text" not in first.text_html


def test_parses_runello_service_message_and_buttons() -> None:
    messages = parse_channel_page(load_fixture("runello_rus_python_page1.html"))

    assert len(messages) == 17
    by_id = {message.channel_message_id: message for message in messages}

    service = by_id[1]
    assert service.kind is MessageKind.SERVICE
    assert service.text_html is None
    assert service.is_publishable is False
    assert service.buttons == ()

    post = by_id[1956]
    assert post.kind is MessageKind.POST
    assert post.published_at is not None
    assert post.published_at.isoformat() == "2026-12-08T05:00:50+00:00"
    assert post.text_html is not None
    assert "Python-разработчик" in post.text_html
    assert len(post.buttons) == 1
    assert len(post.buttons[0]) == 2

    details, apply_button = post.buttons[0]
    assert details.text == "Подробнее"
    assert apply_button.text == "Откликнуться"
    assert details.url.startswith("https://t.me/RunelloBot/runello?startapp=")
    assert apply_button.url.startswith("https://t.me/RunelloBot/runello?startapp=")
    assert details.url != apply_button.url

    assert sum(bool(message.buttons) for message in messages) == 15


def test_parses_multiple_button_rows_and_skips_empty_messages() -> None:
    html = """
    <div class="tgme_widget_message" data-post="demo/10">
      <div class="tgme_widget_message_text">Hello <b>world</b></div>
      <div class="tgme_widget_message_inline_keyboard">
        <div class="tgme_widget_message_inline_row">
          <a class="tgme_widget_message_inline_button" href="https://example.com/1">
            <span class="tgme_widget_message_inline_button_text">One</span>
          </a>
          <a class="tgme_widget_message_inline_button" href="https://example.com/2">
            <span class="tgme_widget_message_inline_button_text">Two</span>
          </a>
        </div>
        <div class="tgme_widget_message_inline_row">
          <a class="tgme_widget_message_inline_button" href="https://example.com/3">
            <span class="tgme_widget_message_inline_button_text">Three</span>
          </a>
        </div>
      </div>
    </div>
    <div class="tgme_widget_message" data-post="demo/11">
      <div class="tgme_widget_message_photo_wrap"></div>
    </div>
    <div class="tgme_widget_message service_message" data-post="demo/12">
      <div class="tgme_widget_message_text">Channel created</div>
    </div>
    <div class="tgme_widget_message" data-post="bad">
      <div class="tgme_widget_message_text">Broken</div>
    </div>
    """

    messages = parse_channel_page(html)

    assert [message.channel_message_id for message in messages] == [10, 11, 12]
    assert messages[0].text_html == "Hello <b>world</b>"
    assert messages[1].kind is MessageKind.EMPTY
    assert messages[1].text_html is None
    assert messages[1].is_publishable is False
    assert messages[2].kind is MessageKind.SERVICE

    rows = messages[0].buttons
    assert len(rows) == 2
    assert [(button.text, button.url) for button in rows[0]] == [
        ("One", "https://example.com/1"),
        ("Two", "https://example.com/2"),
    ]
    assert [(button.text, button.url) for button in rows[1]] == [
        ("Three", "https://example.com/3"),
    ]


def test_tolerates_missing_date_and_empty_rows() -> None:
    html = """
    <div class="tgme_widget_message" data-post="demo/20">
      <div class="tgme_widget_message_text">Text</div>
      <div class="tgme_widget_message_inline_keyboard">
        <div class="tgme_widget_message_inline_row">
          <a class="tgme_widget_message_inline_button" href="">
            <span class="tgme_widget_message_inline_button_text">Broken</span>
          </a>
        </div>
      </div>
    </div>
    """

    messages = parse_channel_page(html)

    assert len(messages) == 1
    assert messages[0].published_at is None
    assert messages[0].buttons == ()
