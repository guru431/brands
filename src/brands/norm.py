"""Нормализация названий: ключи сравнения брендов и юрлиц, slug; проверка ИНН."""
from __future__ import annotations

import re
import unicodedata

_MARKS_RE = re.compile(r"[®™©]")
_QUOTES_RE = re.compile(r"[«»\"“”„'`’‘]")
_SPACES_RE = re.compile(r"\s+")
_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ж": "zh", "з": "z", "и": "i",
    "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s",
    "т": "t", "у": "u", "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}


# Иностранные рег. номера приходят буквами трёх алфавитов: ЕГРЮЛ пишет их кириллицей, похожей на латиницу
# («СНЕ-106.839.680», «НЕ 333642»), GLEIF кипрские — греческими («ΗΕ243380»).
_LOOKALIKES = str.maketrans("АВЕКМНОРСТХУавекмнорстху" "ΑΒΕΖΗΙΚΜΝΟΡΤΥΧ",
                            "ABEKMHOPCTXYabekmhopctxy" "ABEZHIKMNOPTYX")


_INN_WEIGHTS = (2, 4, 10, 3, 5, 9, 4, 6, 8)


def inn_ok(inn: str | None) -> bool:
    """ИНН юрлица: 10 цифр с верной контрольной цифрой."""
    inn = inn or ""
    return (len(inn) == 10 and inn.isascii() and inn.isdigit()
            and sum(w * int(d) for w, d in zip(_INN_WEIGHTS, inn)) % 11 % 10 == int(inn[9]))


def latin_lookalikes(text: str) -> str:
    return text.translate(_LOOKALIKES)


def norm_name(s: str) -> str:
    s = _MARKS_RE.sub("", s or "")  # до NFKC: «™» она раскладывает в буквы «TM»
    s = unicodedata.normalize("NFKC", s).lower().replace("ё", "е")
    s = _QUOTES_RE.sub(" ", s)
    return _SPACES_RE.sub(" ", s).strip()


def translit(s: str) -> str:
    return "".join(_TRANSLIT.get(ch, ch) for ch in s.replace("ё", "е"))


def match_key(s: str) -> str:
    """Ключ сравнения: регистр, кавычки, кириллица/латиница и пунктуация не важны."""
    return re.sub(r"[^a-z0-9]", "", translit(norm_name(s)))


def ascii_key(s: str) -> str:
    """Как match_key, но буква с диакритикой теряет знак, а не выпадает («L’Oréal» → loreal). match_key не меняется:
    на нём id брендов и ключ сканера (scan-core.js)."""
    return "".join(ascii_words(s))


_TRANSLIT_TABLE = str.maketrans(_TRANSLIT)
_COMBINING_RE = re.compile(r"[̀-ͯ᪰-᫿᷀-᷿⃐-⃿︠-︯]")


def ascii_words(s: str) -> list[str]:
    """Слова текста ключами ascii_key: склейка подряд идущих слов сравнима с ascii_key названия. Транслит — до NFKD:
    она разложила бы «й» на «и» и знак. Всё на str.translate и регулярках — текст деклараций идёт миллионами строк."""
    return re.findall(r"[a-z0-9]+", _strip_marks(norm_name(s).translate(_TRANSLIT_TABLE)))


def _strip_marks(s: str) -> str:
    return _COMBINING_RE.sub("", unicodedata.normalize("NFKD", s))


def org_query(s: str) -> str:
    """Название юрлица без российской организационно-правовой формы — для поиска и сравнения."""
    return _SPACES_RE.sub(" ", _RU_FORMS_RE.sub(" ", norm_name(s))).strip()


# Зарубежные формы юрлиц — отдельными словами после norm_name: сравнение названий их отбрасывает, как org_query
# отбрасывает российские («ZUEGG S.P.A.» = «Zuegg»).
_FOREIGN_FORMS_RE = re.compile(r"(?<!\w)(s\.p\.a|spa|s\.a|sa|s\.r\.l|srl|gmbh|ag|kg|ltd|limited|inc|llc|corp|"
                               r"corporation|plc|b\.v|bv|n\.v|nv|co)\.?(?!\w)")
_SKELETON_SKIP = frozenset({"and", "end", "und", "i", "y"})
_SKELETON_SUBS = (("ph", "f"), ("ck", "k"), ("c", "k"), ("q", "k"), ("w", "v"), ("x", "ks"), ("zh", "z"),
                  ("kh", "h"), ("ts", "s"), ("ch", "s"), ("sh", "s"))


def _org_core(s: str) -> str:
    """Название юрлица без российской и зарубежной формы."""
    return _SPACES_RE.sub(" ", _FOREIGN_FORMS_RE.sub(" ", org_query(s))).strip()


def skeleton(s: str) -> str:
    """«Звуковой скелет» названия юрлица без ОПФ: латиница без «и»/«and»/«&», гласных и сдвоенных букв, c/q → k,
    w → v и т. п. — «Procter & Gamble» и «Проктер энд Гэмбл» дают одно и то же."""
    words = re.findall(r"[a-z]+", _strip_marks(translit(_org_core(s))))
    out = "".join(w for w in words if w not in _SKELETON_SKIP)
    for old, new in _SKELETON_SUBS:
        out = out.replace(old, new)
    return re.sub(r"(.)\1+", r"\1", re.sub(r"[aeiouy]", "", out))


def org_match(label: str, org_name: str) -> str | None:
    """Одно ли юрлицо называют этикетка и реестр: "exact" — равны ключи без ОПФ, "skeleton" — равны скелеты (не короче
    4), "prefix" — одно начинается с другого (ключ не короче 5 или скелет не короче 4), иначе None."""
    label_core, name_core = _org_core(label), _org_core(org_name)
    if re.findall(r"\d+", label_core) != re.findall(r"\d+", name_core):
        return None
    lk, ok = ascii_key(label_core), ascii_key(name_core)
    if lk and lk == ok:
        return "exact"
    ls, os_ = skeleton(label), skeleton(org_name)
    if ls == os_ and len(ls) >= 4:
        return "skeleton"
    for (short, long), least in ((sorted((lk, ok), key=len), 5), (sorted((ls, os_), key=len), 4)):
        if len(short) >= least and long.startswith(short):
            return "prefix"
    return None


_FORM_SHORT = {"общество с ограниченной ответственностью": "ооо", "публичное акционерное общество": "пао",
               "непубличное акционерное общество": "нао", "закрытое акционерное общество": "зао",
               "открытое акционерное общество": "оао", "акционерное общество": "ао",
               "международная компания публичное акционерное общество": "мкпао",
               "международная компания акционерное общество": "мкао",
               "международная компания общество с ограниченной ответственностью": "мкооо",
               "федеральное государственное унитарное предприятие": "фгуп",
               "государственное унитарное предприятие": "гуп", "муниципальное унитарное предприятие": "муп",
               "совместное общество с ограниченной ответственностью": "сооо",
               "иностранное общество с ограниченной ответственностью": "иооо"}
_RU_FORMS_RE = re.compile(r"\b(" + "|".join([*_FORM_SHORT, *_FORM_SHORT.values()]) + r")\b")


def org_forms(s: str) -> set[str]:
    """Российские ОПФ в тексте, сокращениями: «Публичное акционерное общество …» и «ПАО …» — {"пао"}."""
    return {_FORM_SHORT.get(m.group(1), m.group(1)) for m in _RU_FORMS_RE.finditer(norm_name(s))}


def searchable_name(name: str, quote: str) -> str:
    """Название из ответа LLM для точного поиска в ЕГРЮЛ (manufacturers.exact_org): с ОПФ — только если эта форма стоит
    и в цитате (LLM могла переписать форму неверно), иначе без ОПФ — тогда поиск формой не уточняется."""
    return name if org_forms(name) <= org_forms(quote) else org_query(name)


def is_generic(name: str, phrases) -> bool:
    """Вид товара, а не бренд: каждое слово названия есть среди слов списка (порядок слов не важен)."""
    words = set(re.findall(r"\w+", norm_name(name)))
    vocabulary = {w for p in phrases for w in re.findall(r"\w+", norm_name(p))}
    return bool(words) and words <= vocabulary


def slugify(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", translit(norm_name(s))).strip("-") or "brand"
