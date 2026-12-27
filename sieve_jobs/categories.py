from __future__ import annotations

CATEGORY_DESCRIPTIONS = {
    "vacancy": "автор предлагает вакансию или ищет сотрудника (работодатель)",
    "resume": "автор ищет работу и публикует резюме (соискатель)",
    "ad": "реклама, промо-воронки, продвижение каналов и партнёрские ссылки",
    "commercial_offer": (
        "коммерческое предложение, продажа услуг, курсов, менторства "
        "или фриланс-услуг"
    ),
    "other": "непонятно или не относится к перечисленным категориям",
}
VALID_FILTER_CATEGORIES = frozenset(CATEGORY_DESCRIPTIONS)
FILTERED_CATEGORIES = frozenset({"resume", "ad", "commercial_offer"})
