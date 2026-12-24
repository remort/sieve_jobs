from __future__ import annotations

from urllib.parse import urlsplit

ALLOWED_URL_SCHEMES = frozenset({"http", "https", "tg"})


def is_allowed_url(raw_url: object) -> bool:
    if not isinstance(raw_url, str):
        return False

    url = raw_url.strip()
    if not url:
        return False

    has_invalid_char = any(
        char.isspace() or ord(char) < 0x20 or ord(char) == 0x7F
        for char in url
    )
    if has_invalid_char:
        return False

    try:
        parsed = urlsplit(url)
    except ValueError:
        return False

    scheme = parsed.scheme.lower()
    if scheme not in ALLOWED_URL_SCHEMES:
        return False
    if scheme == "tg":
        return bool(parsed.netloc or parsed.path)
    return bool(parsed.netloc)
