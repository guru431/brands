"""Читаемое название юрлица: реестр пишет «ООО "ПЕПСИКО ХОЛДИНГС"» (спецификация сайта 3, раздел 3.2)."""
from __future__ import annotations

import re
from collections.abc import Mapping

LONG_FORMS = (("ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ", "ООО"), ("ПУБЛИЧНОЕ АКЦИОНЕРНОЕ ОБЩЕСТВО", "ПАО"),
              ("НЕПУБЛИЧНОЕ АКЦИОНЕРНОЕ ОБЩЕСТВО", "АО"), ("АКЦИОНЕРНОЕ ОБЩЕСТВО", "АО"))
_FORM_RE = re.compile(r'(ООО|ПАО|ЗАО|ОАО|НАО|АО)(?=[\s"«„“])')
_QUOTES_RE = re.compile(r'["«»„“”]')
_RUN_RE = re.compile(r"[^\W\d_]+")
VOWELS = frozenset("АЕЁИОУЫЭЮЯAEIOUY")
# Формы, которые правило «три буквы и меньше» или «без гласных» прописными не оставит.
KEEP = frozenset({"МКООО", "МКАО", "МКПАО"})
# Служебные и короткие слова, которые не сокращения.
WORDS = {"THE": "The", "AND": "and", "OF": "of", "И": "и", "НА": "на", "ДЛЯ": "для", "ДОМ": "Дом", "МИР": "Мир",
         "ЛЕС": "Лес", "САД": "Сад", "ЮГ": "Юг", "ДОН": "Дон"}


def _run(match: re.Match) -> str:
    word = match.group()
    if word in WORDS:
        return WORDS[word]
    if word in KEEP or len(word) <= 3 or not VOWELS.intersection(word):
        return word
    return word[0] + word[1:].lower()


def org_display(name: str, org_id: str = "", overrides: Mapping[str, str] | None = None) -> str:
    """Название для показа. Меняется только название, записанное целиком прописными; таблица правок сильнее правила."""
    if overrides and org_id in overrides:
        return overrides[org_id]
    text = " ".join(name.split())
    upper = text.upper()
    for long, short in LONG_FORMS:
        if upper.startswith(long):
            text = short + text[len(long):]
            break
    match = _FORM_RE.match(text)
    form, rest = (match.group(1), text[match.end():].strip()) if match else ("", text)
    if not rest.isupper():
        return text
    rest = _RUN_RE.sub(_run, " ".join(_QUOTES_RE.sub(" ", rest).split()))
    return f"{form} «{rest}»" if form else rest
