"""Нормализация названий: ключи сравнения брендов и юрлиц, slug."""
from __future__ import annotations

import re
import unicodedata

_MARKS_RE = re.compile(r"[®™©]")
_QUOTES_RE = re.compile(r"[«»\"“”„'`’‘]")
_SPACES_RE = re.compile(r"\s+")
_RU_FORMS_RE = re.compile(
    r"\b(общество с ограниченной ответственностью|"
    r"(?:публичное |непубличное |закрытое |открытое )?акционерное общество|"
    r"ооо|оао|зао|пао|нао|ао)\b"
)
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


def org_query(s: str) -> str:
    """Название юрлица без российской организационно-правовой формы — для поиска и сравнения."""
    return _SPACES_RE.sub(" ", _RU_FORMS_RE.sub(" ", norm_name(s))).strip()


_FORM_SHORT = {"общество с ограниченной ответственностью": "ооо", "публичное акционерное общество": "пао",
               "непубличное акционерное общество": "нао", "закрытое акционерное общество": "зао",
               "открытое акционерное общество": "оао", "акционерное общество": "ао"}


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
