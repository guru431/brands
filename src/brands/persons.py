"""Признаки физлиц и поиск утечек: ни ФИО, ни ИНН физлиц не попадают в базу и выгрузки."""
from __future__ import annotations

import re
from collections.abc import Iterable

# 12 цифр подряд, не внутри латинского буквенно-цифрового токена (хеши sha256 — не утечка) и не последняя группа
# UUID (8-4-4-4-12 шестнадцатеричных знаков: группа бывает из одних цифр).
_PERSON_INN_RE = re.compile(r"(?<![0-9A-Za-z_])(?<![0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-)"
                            r"\d{12}(?![0-9A-Za-z_])")

# Признаки юрлица в наименовании иностранного правообладателя — латиница и русская транскрипция, как пишет
# Роспатент. Нет признака — правообладатель может быть физлицом, его наименование не сохраняется.
_FOREIGN_ORG_MARKERS = re.compile(
    r"\b(inc|incorporated|ltd|limited|llc|corp|corporation|company|co|plc|ag|sa|bv|nv|"
    r"gmbh|kg|s\.?p\.?a|s\.?r\.?l|sas|sarl|ab|a/s|oy|oyj|pty|pte|holding|holdings|group|foods|"
    r"beverages|brands|international|industries|инк|лтд|лимитед|корпорейшн|корпорация|компани|"
    r"компания|плс|аг|са|би\.?\s?ви|бв|н\.?\s?ви|нв|гмбх|кг|с\.?п\.?а|срл|сас|сарл|аб|ой|"
    r"холдинг|холдингс|груп|групп|группа|фудс|бевериджес|брендс|интернешнл|индастриз)\b",
    re.IGNORECASE,
)
# Формы из двух букв с точками выглядят как инициалы: «Ivanov B.V.» — человек, «Royal Friesland N.V.» — компания.
# Признаком юрлица они служат только после названия из двух и более слов.
_DOTTED_FORM = re.compile(r"^\s*\w[\w'’&-]*(?:[\s,]+\w[\w'’&-]*)+[\s,]+(?:s\.\s?a|b\.\s?v|n\.\s?v)\b", re.IGNORECASE)


# Индивидуальный предприниматель или глава КФХ — это человек: его ФИО не сохраняется (спецификация, 3.6).
_INDIVIDUAL_RE = re.compile(
    r"(?<![^\W_])(?:и\.\s*п\.|к\.\s*ф\.\s*х\.|"
    r"(?:ип|индивидуальн\w+\s+предпринимател\w+|(?:глава\s+)?к\.?\s*\(?ф\.?\)?\s*х|"
    r"крестьянск\w+\s+\(?фермерск\w+\)?\s+хозяйств\w+)(?![^\W_]))",
    re.IGNORECASE,
)


def is_individual(name: str | None) -> bool:
    return bool(_INDIVIDUAL_RE.search(name or ""))


def is_person_inn(inn: str | None) -> bool:
    value = (inn or "").strip()
    return len(value) == 12 and value.isascii() and value.isdigit()


def foreign_holder_is_org(name: str | None) -> bool:
    if is_individual(name):
        return False
    return bool(_FOREIGN_ORG_MARKERS.search(name or "") or _DOTTED_FORM.search(name or ""))


def find_leaks(texts: Iterable[str], forbidden: Iterable[str] = ()) -> list[str]:
    """Утечки: 12-значные числа (ИНН физлиц) и строки из forbidden (без учёта регистра). ФИО сама функция не
    распознаёт: без forbidden «0 утечек» значит только «нет 12-значных чисел». Имена проверяют тесты источников —
    на фикстурах с известными запрещёнными строками (samples.PERSON_STRINGS)."""
    needles = [f.lower() for f in forbidden if f]
    leaks: list[str] = []
    for text in texts:
        leaks += _PERSON_INN_RE.findall(text)
        if not needles:
            continue
        low = text.lower()
        leaks += [n for n in needles if n in low]
    return leaks


def mask_person_inns(text: str) -> str:
    """12-значные числа (то же правило, что в find_leaks) → «<ИНН>»: в тексте декларации это бывает и артикул, и ИНН."""
    return _PERSON_INN_RE.sub("<ИНН>", text)
