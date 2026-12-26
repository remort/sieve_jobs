from __future__ import annotations

FILTERED_CATEGORIES = frozenset({"resume", "ad", "commercial_offer"})
DEFAULT_CONFIDENCE_THRESHOLD = 0.8
MAX_CLASSIFIER_TEXT_CHARS = 2000
DEFAULT_TIMEOUT_SEC = 15.0
DEFAULT_MAX_RETRIES = 3
DEFAULT_RETRY_DELAY_SEC = 1.0
DEFAULT_RATE_LIMIT_REQUESTS = 10
DEFAULT_RATE_LIMIT_WINDOW_SEC = 60.0
DEFAULT_RATE_LIMIT_COOLDOWN_SEC = 60.0
RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})

SYSTEM_PROMPT = (
    "Ты классифицируешь посты из Telegram-каналов с вакансиями. "
    "Определи намерение автора поста, а не ищи ключевые слова.\n"
    "Категории:\n"
    "- vacancy — автор предлагает вакансию или ищет сотрудника (работодатель);\n"
    "- resume — автор ищет работу и публикует резюме (соискатель);\n"
    "- ad — реклама, промо-воронки, продвижение каналов и партнёрские ссылки;\n"
    "- commercial_offer — коммерческое предложение, продажа услуг, курсов, "
    "менторства или фриланс-услуг;\n"
    "- other — непонятно или не относится к перечисленным категориям.\n"
    "Верни только короткий JSON без Markdown и пояснений: "
    '{"category": "vacancy|resume|ad|commercial_offer|other", '
    '"confidence": число от 0 до 1, '
    '"reason": "краткая причина на русском"}'
)

TAG_SYSTEM_PROMPT = (
    "Ты определяешь теги вакансий из Telegram-каналов. "
    "Теги — это языки программирования, технологии, роли и направления. "
    "Указывай только теги, которые явно следуют из текста вакансии, "
    "и не придумывай теги по догадке.\n"
    "Используй канонические теги из списка: python, php, java, javascript, "
    "typescript, c++, c#, go, rust, ruby, kotlin, swift, scala, 1c, devops, "
    "qa, data, ml, backend, frontend, mobile, embedded, security, analytics, "
    "management, support, other.\n"
    "Если подходящего тега нет, используй other. Верни не больше 5 тегов.\n"
    "Ответ — только короткий JSON без Markdown и пояснений: "
    '{"tags": [{"name": "python", "confidence": число от 0 до 1}], '
    '"reason": "краткая причина на русском"}'
)
