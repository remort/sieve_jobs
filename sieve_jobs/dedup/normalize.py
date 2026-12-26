from __future__ import annotations

import re
import unicodedata

from bs4 import BeautifulSoup, NavigableString, Tag

MIN_CORE_CHARS = 40
MIN_CORE_TOKENS = 5

URL_RE = re.compile(r"(?i)(?:https?://|www\.|t\.me/)\S+")
EMAIL_RE = re.compile(r"(?i)\b[\w.+-]+@[\w.-]+\.\w+\b")
PHONE_RE = re.compile(r"(?<!\w)\+?\d[\d\s().-]{7,}\d(?!\w)")
MENTION_RE = re.compile(r"(?<!\w)@\w+")
HASH_RE = re.compile(r"(?<!\w)#[\w-]+")

ALLOWED_TOKEN_CHARS = frozenset(".+#-/")
TECH_EDGE_TOKEN_RE = re.compile(
    r"^[a-z0-9]+(?:#|\+\+)$|^\.[a-z][a-z0-9]*$"
)
FOOTER_MARKERS = (
    "like it",
    "понравилась вакансия",
    "источник",
    "откликн",
    "подпис",
    "реклама",
    "post a job",
    "по всем вопросам",
    "читать далее",
    "подробнее",
    "разместить вакансию",
    "разместить резюме",
    "купить гайд",
    "каналы сети",
    "мы в max",
    "как джуну найти",
    "теги",
    "категория",
    "наш канал",
    "наши каналы",
    "посмотреть все позиции",
    "другие вакансии",
)
BLOCK_TAGS = frozenset(
    {"p", "div", "li", "tr", "h1", "h2", "h3", "h4", "blockquote", "pre"}
)


def normalize_line(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text).casefold().replace("ё", "е")
    normalized = URL_RE.sub(" ", normalized)
    normalized = EMAIL_RE.sub(" ", normalized)
    normalized = PHONE_RE.sub(" ", normalized)
    normalized = MENTION_RE.sub(" ", normalized)
    normalized = HASH_RE.sub(" ", normalized)

    chars = [
        character
        if character.isalnum()
        or character.isspace()
        or character in ALLOWED_TOKEN_CHARS
        else " "
        for character in normalized
    ]
    tokens: list[str] = []
    for token in "".join(chars).split():
        token = token.rstrip(".")
        if not token:
            continue
        if TECH_EDGE_TOKEN_RE.fullmatch(token):
            tokens.append(token)
            continue
        stripped = token.strip(".-/+#")
        if stripped:
            tokens.append(stripped)
    return " ".join(tokens)


def _collect_lines(html: str) -> list[str]:
    soup = BeautifulSoup(html or "", "html.parser")
    parts: list[str] = []

    def walk(node: object) -> None:
        if isinstance(node, NavigableString):
            parts.append(str(node))
            return
        if not isinstance(node, Tag):
            return

        name = node.name.lower()
        if name == "br":
            parts.append("\n")
            return

        is_block = name in BLOCK_TAGS
        if is_block:
            parts.append("\n")
        for child in node.children:
            walk(child)
        if is_block:
            parts.append("\n")

    walk(soup)
    return [
        line.strip()
        for line in "".join(parts).splitlines()
        if line.strip()
    ]


def _is_footer_line(line: str) -> bool:
    return any(line.startswith(marker) for marker in FOOTER_MARKERS)


def extract_core(html: str) -> str:
    kept: list[str] = []
    for raw_line in _collect_lines(html):
        line = normalize_line(raw_line)
        if not line:
            continue
        if _is_footer_line(line):
            break
        kept.append(line)
    return " ".join(kept)


def is_eligible(core: str) -> bool:
    return (
        len(core) >= MIN_CORE_CHARS
        and len(core.split()) >= MIN_CORE_TOKENS
    )
