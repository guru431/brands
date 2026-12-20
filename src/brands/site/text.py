"""Подписи и форматирование для страниц: уровни, коды конца цепочки, доли, даты, страны, транслитерация."""
from __future__ import annotations

from datetime import date
from urllib.parse import urlsplit

from brands import countries
from brands.norm import norm_name, translit

LEVELS = {"registry": "реестр", "company_report": "отчёт компании", "press": "пресса, 2+ источника",
          "unconfirmed": "не подтверждено"}
STEP_KINDS = {"trademark": "Товарный знак", "holder": "Правообладатель знака", "manufacturer": "Производитель",
              "owner": "Владелец", "end": "Дальше"}
END_LABELS = {
    "persons": "Дальше — физические лица (не показываем)",
    "ao_not_disclosed": "Учредитель — АО; акционеры АО в ЕГРЮЛ не раскрываются",
    "access_restricted": "Сведения об участниках скрыты (ПП № 1625 / № 729)",
    "foreign_untraced": "Иностранная компания; дальше данных нет",
    "public_company": "Публичная компания, акции обращаются на бирже",
    "state": "Государство (РФ, субъект, муниципалитет)",
    "fund": "Паевой инвестиционный фонд; владельцы паёв не раскрываются",
    "not_researched": "Не исследовано",
}
# Короткая подпись конца цепочки для строки под названием владельца (сайт 3).
END_SHORT = {"persons": "владельцы — частные лица", "ao_not_disclosed": "акционеры не раскрываются",
             "access_restricted": "сведения об участниках скрыты", "foreign_untraced": "дальше данных нет",
             "public_company": "публичная компания", "state": "государство", "fund": "паевой фонд"}
HEAT = ((5, "h1"), (10, "h2"), (20, "h3"), (35, "h4"))
TM_STATUS = {"active": "действует", "expired": "не действует"}
PUBLISHERS = {"egrul": "ЕГРЮЛ", "gleif": "GLEIF", "rospatent": "Роспатент", "magnit.ru": "Магнит",
              "bo.nalog.gov.ru": "ГИР БО (пояснения к отчётности)", "fsa.gov.ru": "Росаккредитация (декларации)"}
# countries.name() поднимает только первую букву: названия из нескольких имён собственных — здесь.
_COUNTRY_OVERRIDES = {"RU": "Россия", "US": "США", "GB": "Великобритания", "AE": "ОАЭ",
                      "VG": "Британские Виргинские острова", "KR": "Республика Корея", "MD": "Молдова",
                      "IM": "Остров Мэн", "ZA": "Южная Африка", "ZZ": "страна не указана"}
# Латиница → кириллица для поиска («rich» → «рич»): сначала длинные сочетания.
_TO_CYR = (("shch", "щ"), ("zh", "ж"), ("kh", "х"), ("ts", "ц"), ("ch", "ч"), ("sh", "ш"), ("yu", "ю"), ("ya", "я"),
           ("yo", "е"), ("a", "а"), ("b", "б"), ("c", "к"), ("d", "д"), ("e", "е"), ("f", "ф"), ("g", "г"),
           ("h", "х"), ("i", "и"), ("j", "дж"), ("k", "к"), ("l", "л"), ("m", "м"), ("n", "н"), ("o", "о"),
           ("p", "п"), ("q", "к"), ("r", "р"), ("s", "с"), ("t", "т"), ("u", "у"), ("v", "в"), ("w", "в"),
           ("x", "кс"), ("y", "й"), ("z", "з"))


def pct(share: float | None) -> str:
    if share is None:
        return ""
    return f"{share:.2f}".rstrip("0").rstrip(".").replace(".", ",") + "%"


def share(value: float) -> str:
    """Доля полки: «<1%», «4,5%», «23%»; ноль — «0%». Пороги — по значению, округлённому до одного знака."""
    rounded = round(value, 1)
    if value > 0 and rounded < 1:
        return "<1%"
    # половина — вверх: f"{10.5:.0f}" дало бы «10» (округление к чётному)
    return (f"{rounded:.1f}".replace(".", ",") if 0 < rounded < 10 else str(int(value + 0.5))) + "%"


def heat(value: float) -> str:
    """Ступень шкалы матрицы по доле: до 5, 5–10, 10–20, 20–35, больше 35 %; ноль — без цвета."""
    if value <= 0:
        return ""
    return next((cls for limit, cls in HEAT if value <= limit), "h5")


def heat_legend() -> list[tuple[str, str]]:
    """Подписи шкалы матрицы — из тех же порогов, что и heat()."""
    out, low = [], None
    for limit, cls in HEAT:
        out.append((cls, f"до {limit}%" if low is None else f"{low}–{limit}%"))
        low = limit
    return out + [("h5", f"больше {low}%")]


def ru_date(iso: str | None) -> str:
    if not iso:
        return ""
    try:
        day = date.fromisoformat(iso[:10])
    except ValueError:
        return ""
    return f"{day.day:02}.{day.month:02}.{day.year:04}"


def plural(n: int, forms: tuple[str, str, str]) -> str:
    n10, n100 = n % 10, n % 100
    if n10 == 1 and n100 != 11:
        form = forms[0]
    elif 2 <= n10 <= 4 and not 12 <= n100 <= 14:
        form = forms[1]
    else:
        form = forms[2]
    return f"{n} {form}"


def number(n: float) -> str:
    """Число товаров: целое — «3»; у бренда, поделённого между владельцами, — с одним знаком: «0,3»."""
    tenths = int(n * 10 + 0.5)
    return str(tenths // 10) if tenths % 10 == 0 else f"{tenths // 10},{tenths % 10}"


def amount(n: float, forms: tuple[str, str, str]) -> str:
    """Число с подписью: «3 товара», а дробное — «0,3 товара» (родительный падеж единственного числа)."""
    shown = number(n)
    return f"{shown} {forms[1]}" if "," in shown else plural(int(shown), forms)


def country_name(code: str | None) -> str:
    if not code:
        return ""
    return _COUNTRY_OVERRIDES.get(code) or countries.name(code) or code


def publisher_name(publisher: str) -> str:
    return PUBLISHERS.get(publisher, publisher)


def web_url(url: str | None) -> str | None:
    """Внешний адрес для ссылки — только http(s) с хостом; иное (javascript:, data:, пусто) ссылкой не выводится."""
    url = (url or "").strip()
    try:
        parts = urlsplit(url)
    except ValueError:  # «http://[bad/x» из чужих данных не должен ронять сборку сайта
        return None
    return url if parts.scheme.lower() in ("http", "https") and parts.netloc else None


def end_label(code: str, share: float | None = None, country: str | None = None) -> str:
    if code == "persons" and share is not None:
        return f"Дальше — физические лица, {pct(share)} (не показываем)"
    if code == "foreign_untraced" and country:
        return f"Иностранная компания ({country_name(country)}); дальше данных нет"
    label = END_LABELS.get(code, code)
    return f"{label}, {pct(share)}" if share is not None else label


def to_cyrillic(s: str) -> str:
    out, i = [], 0
    while i < len(s):
        for latin, cyr in _TO_CYR:
            if s.startswith(latin, i):
                out.append(cyr)
                i += len(latin)
                break
        else:
            out.append(s[i])
            i += 1
    return "".join(out)


def search_variants(name: str) -> list[str]:
    """Написания для поиска: латиницей и кириллицей, без регистра и кавычек; исходное нормализованное — первым."""
    base = norm_name(name)
    latin = translit(base)
    variants = [base, latin, to_cyrillic(latin)]
    return list(dict.fromkeys(v for v in variants if v))
