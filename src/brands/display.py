"""Читаемое название юрлица: реестр пишет «ООО "ПЕПСИКО ХОЛДИНГС"» (спецификация сайта 3, раздел 3.2)."""
from __future__ import annotations

import re
from collections.abc import Mapping

LONG_FORMS = (("ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ", "ООО"), ("ПУБЛИЧНОЕ АКЦИОНЕРНОЕ ОБЩЕСТВО", "ПАО"),
              ("НЕПУБЛИЧНОЕ АКЦИОНЕРНОЕ ОБЩЕСТВО", "АО"), ("АКЦИОНЕРНОЕ ОБЩЕСТВО", "АО"),
              ("ЗАКРЫТОЕ АКЦИОНЕРНОЕ ОБЩЕСТВО", "ЗАО"), ("ОТКРЫТОЕ АКЦИОНЕРНОЕ ОБЩЕСТВО", "ОАО"),
              ("СОВМЕСТНОЕ ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ", "СООО"),
              ("ИНОСТРАННОЕ ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ", "ИООО"),
              ("ФЕДЕРАЛЬНОЕ ГОСУДАРСТВЕННОЕ УНИТАРНОЕ ПРЕДПРИЯТИЕ", "ФГУП"))
_FORM_RE = re.compile(r'(СООО|ИООО|ФГУП|ООО|ПАО|ЗАО|ОАО|НАО|АО)(?=[\s"«„“])')
_QUOTES_RE = re.compile(r'["«»„“”]')
_RUN_RE = re.compile(r"[^\W\d_]+")
_ROMAN_RE = re.compile(r"[IVX]+")  # «АРИЗОНА-II», «XXI ВЕК»: римская цифра остаётся прописной
VOWELS = frozenset("АЕЁИОУЫЭЮЯAEIOUY")
# Формы, которые правило «три буквы и меньше» или «без гласных» прописными не оставит.
KEEP = frozenset({"МКООО", "МКАО", "МКПАО"})
# Служебные и короткие слова, которые не сокращения.
WORDS = {"THE": "The", "AND": "and", "OF": "of", "И": "и", "НА": "на", "ДЛЯ": "для", "ДОМ": "Дом", "МИР": "Мир",
         "ЛЕС": "Лес", "САД": "Сад", "ЮГ": "Юг", "ДОН": "Дон", "ВОД": "Вод", "ФУД": "Фуд", "РУС": "Рус", "ВЕК": "Век",
         "ДЕ": "де", "ГМБХ": "ГмбХ", "ДВЕ": "Две", "ИМ": "им", "ВАН": "Ван", "ЕДЫ": "Еды",
         "РОТ": "Рот", "ФИШ": "Фиш", "ЭНД": "энд"}


def _word(word: str, short_is_abbreviation: bool) -> str:
    if word in WORDS:
        return WORDS[word]
    if _ROMAN_RE.fullmatch(word):
        return word
    if word in KEEP or not VOWELS.intersection(word) or (short_is_abbreviation and len(word) <= 3):
        return word
    return word[0] + word[1:].lower()


def _token(token: str) -> str:
    """Слово между пробелами. Три буквы и меньше — сокращение (ТД, ЗМВ), но не внутри слова через дефис (ЭКО-ЛАБ)."""
    alone = len(_RUN_RE.findall(token)) == 1
    return _RUN_RE.sub(lambda m: _word(m.group(), alone), token)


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
    rest = " ".join(_token(token) for token in _QUOTES_RE.sub(" ", rest).split())
    return f"{form} «{rest}»" if form else rest
