"""ЕГРЮЛ ФНС (egrul.nalog.ru): поиск юрлица и выписка PDF → CompanyCard. Бесплатно, без ключа и регистрации.

В поисковом ответе и в выписке есть ФИО и ИНН руководителя и участников-физлиц. Поэтому запросы идут мимо дискового
кеша `Http` (без max_age_days), PDF разбирается в памяти, а сохраняется только копия по разрешающему списку полей:
физлица в ней — число и суммарная доля. Капчу (`captchaRequired`) не решаем: EgrulLimit останавливает шаг.
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import io
import json
import re
from collections.abc import Callable
from dataclasses import dataclass

from brands.http import FetchError, Http

BASE = "https://egrul.nalog.ru"
STATUS_POLLS = 10
MAX_PAGES = 40
# Сбои сервиса (сеть, HTTP, не JSON, не PDF) подряд — значит, лёг egrul, а не юрлицо: шаг останавливается.
SERVICE_FAILURES_TO_STOP = 3
# После основного вида деятельности нужного уже нет (участники, держатель реестра и прекращение стоят раньше):
# у АО «Тандер» в выписке 4381 страница истории, читать её целиком — 40 с на одно юрлицо.
_ENOUGH = ("Сведения о дополнительных видах деятельности", "Сведения о лицензиях", "Сведения о филиалах",
           "Сведения о записях, внесенных")


class EgrulError(RuntimeError):
    pass


class EgrulServiceError(EgrulError):
    """Временный сбой сервиса: конкретное юрлицо не проверено и не откладывается как ошибочное."""


class EgrulLimit(EgrulError):
    """Капча, лимит запросов или три сбоя сервиса — запросы останавливаются до следующего запуска."""


@dataclass(frozen=True)
class FounderRu:
    inn: str
    ogrn: str | None
    name: str
    share: float | None
    since: str | None
    restricted: bool


@dataclass(frozen=True)
class FounderForeign:
    name: str
    country_raw: str | None
    reg_no: str | None
    share: float | None
    since: str | None
    restricted: bool


@dataclass(frozen=True)
class OrgCandidate:
    inn: str
    ogrn: str | None
    name_short: str
    name_full: str
    okved: str | None
    region: str | None
    active: bool


@dataclass(frozen=True)
class CompanyCard:
    inn: str
    ogrn: str | None
    name: str
    opf_code: str | None
    okved: str | None
    website: str | None
    liquidated: bool
    restricted: bool
    founders_ru: tuple[FounderRu, ...]
    founders_foreign: tuple[FounderForeign, ...]
    persons_count: int
    persons_share: float | None
    state_share: float | None
    has_state: bool
    funds_count: int
    register_holder: bool
    trademarks: tuple[str, ...]
    name_en: str | None = None


# --- разбор текста выписки ---------------------------------------------------------------------------------------

# Колонтитул страницы вклинивается в любое место текста, в том числе внутрь блока участника.
_FOOTER = re.compile(r"Страница \d+ из \s*\nВыписка из ЕГРЮЛ\n\d\d\.\d\d\.\d{4} \d\d:\d\d(?: ОГРН \d+)?\n\d+\n")
_FIELD = re.compile(r"^(\d+) (.*)$")
_DATE = re.compile(r"(\d\d)\.(\d\d)\.(\d{4})")
_PARTICIPANTS = "Сведения об участниках / учредителях юридического лица"
# У АО с одним акционером вместо раздела участников — этот раздел; доли в процентах в нём нет: она 100%.
_SOLE = "Сведения о единственном акционере"
_ENGLISH = "Сведения о наличии у юридического лица наименования на английском языке"
# Разделы, которыми кончается раздел участников. Любой другой заголовок внутри него — подраздел блока участника
# (орган власти от имени РФ, залогодержатель, управляющая компания): его ОГРН, ИНН и наименование — не участника.
_AFTER_PARTICIPANTS = ("Сведения об учете в налоговом органе", "Сведения о регистрации в качестве страхователя",
                       "Сведения о видах экономической деятельности", "Сведения о держателе реестра",
                       "Сведения о лицензиях", "Сведения о филиалах", "Сведения о записях",
                       "Сведения о правопредшественнике", "Сведения о правопреемнике",
                       "Сведения о доле в уставном капитале")
_BLOCK = "ГРН и дата внесения в ЕГРЮЛ сведений о данном лице"
_ROLE = "Участник / учредитель"  # государство: «Участник / учредитель Российская Федерация»
_SHARE_LABELS = ("Размер доли", "Номинальная стоимость доли")
# ЗАО и ОАО, не переименованные после 2014 года, — непубличные АО: ОАО не значит, что акции обращаются на бирже.
# Форма ищется целыми словами: «НЕПУБЛИЧНОЕ …» не совпадает с «ПУБЛИЧНОЕ …».
_OPF = (("ПУБЛИЧНОЕ АКЦИОНЕРНОЕ ОБЩЕСТВО", "12247"), ("НЕПУБЛИЧНОЕ АКЦИОНЕРНОЕ ОБЩЕСТВО", "12267"),
        ("АКЦИОНЕРНОЕ ОБЩЕСТВО", "12267"), ("ЗАКРЫТОЕ АКЦИОНЕРНОЕ ОБЩЕСТВО", "12267"),
        ("ОТКРЫТОЕ АКЦИОНЕРНОЕ ОБЩЕСТВО", "12267"), ("ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ", "12300"))


def _opf_code(full: str) -> str | None:
    """ОПФ по описательной части полного наименования — до первой кавычки: «ИРКУТСКОЕ АКЦИОНЕРНОЕ ОБЩЕСТВО
    ЭНЕРГЕТИКИ И ЭЛЕКТРИФИКАЦИИ» — АО, а «АКЦИОНЕРНОЕ ОБЩЕСТВО» внутри кавычек — часть собственного имени."""
    descriptive = " ".join(re.split(r'["«]', full, maxsplit=1)[0].split())
    return next((code for form, code in _OPF if re.search(rf"\b{form}\b", descriptive)), None)


@dataclass
class _Event:
    kind: str  # "hdr" — заголовок раздела, "fld" — нумерованный показатель (подпись и значение одной строкой)
    text: str


def _events(text: str) -> list[_Event]:
    lines = [line.strip() for line in _FOOTER.sub("", text).splitlines()]
    if "1 2 3" in lines:  # шапка таблицы «№ п/п | показатель | значение»: до неё показателей нет
        lines = lines[lines.index("1 2 3") + 1:]
    events: list[_Event] = []
    number = 0
    for line in lines:
        if not line or re.fullmatch(r"\d{1,3}", line):  # порядковый номер участника или органа в списке
            continue
        m = _FIELD.match(line)
        if m and int(m.group(1)) == number + 1:  # показатели пронумерованы подряд — по номеру их и различаем
            number += 1
            events.append(_Event("fld", m.group(2)))
        elif line.startswith("Сведения ") and number:
            events.append(_Event("hdr", line))
        elif events:
            events[-1].text += " " + line
    return events


def _after(text: str, label: str) -> str | None:
    return text[len(label):].strip() if text.startswith(label) else None


def _first(fields: list[str], label: str) -> str | None:
    return next((value for text in fields if (value := _after(text, label)) is not None), None)


def _digits(value: str | None) -> str | None:
    return re.sub(r"\D", "", value or "") or None


def _iso(text: str | None) -> str | None:
    dates = _DATE.findall(text or "")
    if not dates:
        return None
    day, month, year = dates[-1]
    try:
        return dt.date(int(year), int(month), int(day)).isoformat()
    except ValueError as exc:
        raise EgrulError("в выписке некорректная календарная дата") from exc


def _number(value: str | None) -> float | None:
    m = re.match(r"\s*(\d+(?:[.,]\d+)?)", value or "")
    return float(m.group(1).replace(",", ".")) if m else None


def _fraction(value: str | None) -> float | None:
    m = re.search(r"(\d+)\s*/\s*(\d+)", value or "")
    return round(int(m.group(1)) / int(m.group(2)) * 100, 4) if m and int(m.group(2)) else None


def _share(fields: list[str]) -> float | None:
    """Доля в процентах: проценты, десятичная или простая дробь. Из номинала и уставного капитала здесь не считается:
    их вносят разные записи, и они расходятся (у ФГУП «Росморпорт» номинал доли РФ — 53% нынешнего уставного фонда);
    см. _nominal_shares."""
    if (n := _number(_first(fields, "Размер доли (в процентах)"))) is not None:
        return round(n, 4)
    if (n := _number(_first(fields, "Размер доли (в десятичных дробях)"))) is not None:
        return round(n * 100, 4)
    for label in ("Размер доли (в простых дробях)", "Размер доли (в простой дроби)",
                  "Номинальная стоимость доли (в рублях)"):
        if (n := _fraction(_first(fields, label))) is not None:  # дробь бывает и в строке номинала: «7969347 100/100»
            return n
    return None


def _nominal_shares(blocks: list[list[str]], capital: float | None) -> list[float] | None:
    """Доли из номиналов, когда процента нет ни у одного участника («Лебедянский Холдингс»): только если номиналы всех
    участников в сумме дают уставный капитал — тогда записи согласованы."""
    nominals = [_number(_first(block, "Номинальная стоимость доли (в рублях)")) for block in blocks]
    if not capital or not nominals or None in nominals or abs(sum(nominals) - capital) >= 0.01:
        return None
    return [round(n / capital * 100, 4) for n in nominals]


def _restricted(text: str) -> bool:
    return bool(re.search(r"доступ[^.]{0,40}ограничен", text.lower()))


def _total(shares: list[float | None]) -> float | None:
    if not shares or any(s is None for s in shares):
        return None
    return round(sum(shares), 4)


def _blocks(events: list[_Event]) -> tuple[list[tuple[bool, list[str]]], bool]:
    """Блоки участников (с признаком «из раздела единственного акционера») и признак «доступ к сведениям ограничен».

    Блок начинается с «Участник / учредитель …» (государство) или с «ГРН … сведений о данном лице». Подзаголовок внутри
    раздела закрывает текущий блок: поля после него (обременение, залогодержатель) пропускаются до начала следующего
    блока, а блоки после первого подзаголовка — органы власти, залогодержатели, управляющие компании — участниками
    не считаются, если в них нет доли: у участника доля есть всегда.
    """
    blocks: list[tuple[bool, bool, list[str]]] = []
    inside = sole = sub = skip = restricted = False
    for e in events:
        if e.kind == "hdr":
            if e.text.startswith((_PARTICIPANTS, _SOLE)):
                inside, sole, sub, skip = True, e.text.startswith(_SOLE), False, False
                restricted |= _restricted(e.text)
            elif inside and e.text.startswith(_AFTER_PARTICIPANTS):
                inside = False
            elif inside:
                sub = skip = True
            continue
        if not inside:
            continue
        restricted |= _restricted(e.text)
        only_role = (bool(blocks) and bool(blocks[-1][2]) and blocks[-1][2][0].startswith(_ROLE)
                     and not any(t.startswith(_BLOCK) for t in blocks[-1][2]))
        if e.text.startswith(_ROLE) or (e.text.startswith(_BLOCK) and not only_role):
            blocks.append((sole, sub, []))
            skip = False
        elif skip:
            continue
        if blocks:
            blocks[-1][2].append(e.text)
    return [(so, b) for so, s, b in blocks if not s or any(t.startswith(_SHARE_LABELS) for t in b)], restricted


def parse_extract(text: str, inn: str) -> CompanyCard:
    """Текст выписки (pypdf) → карточка юрлица. Физлица — только число и суммарная доля."""
    events = _events(text)
    fields = [e.text for e in events if e.kind == "fld"]
    heads = [e.text for e in events if e.kind == "hdr"]
    header = text[:2000]
    full = _first(fields, "Полное наименование на русском языке")
    if not full:
        raise EgrulError(f"в выписке по ИНН {inn} нет наименования")
    m = re.search(r"^ИНН ([\d ]+)$", header, re.M)
    found_inn = _digits(m.group(1)) if m else _digits(_first(fields, "ИНН юридического лица"))
    if not found_inn:
        raise EgrulError(f"в выписке по ИНН {inn} нет ИНН юридического лица")
    if found_inn != inn:
        raise EgrulError(f"выписка о другом юрлице: ИНН {found_inn} вместо {inn}")
    m = re.search(r"^ОГРН ([\d ]+)$", header, re.M)
    ogrn = _digits(m.group(1)) if m else _digits(_first(fields, "ОГРН"))

    section, okved, english, capital = "", None, [], None
    for e in events:
        if e.kind == "hdr":
            section = e.text
        elif okved is None and section.startswith("Сведения об основном виде деятельности"):
            value = _after(e.text, "Код и наименование вида деятельности")
            code = re.match(r"\d\d(?:\.\d{1,2}){0,2}", value or "")
            okved = code.group(0) if code else None
        elif section.startswith(_ENGLISH):
            english.append(e.text)
        elif capital is None and section.startswith("Сведения об уставном капитале"):
            capital = _number(_after(e.text, "Размер (в рублях)"))

    blocks, restricted = _blocks(events)
    sole_blocks = sum(sole for sole, _ in blocks)
    shares = [_share(block) for _, block in blocks]
    if shares and all(s is None for s in shares):
        shares = _nominal_shares([block for _, block in blocks], capital) or shares
    ru, foreign, persons, state, funds = [], [], [], [], 0
    for (sole, block), share in zip(blocks, shares):
        since = _iso(_first(block, _BLOCK))
        founder_restricted = _restricted(" ".join(block))
        if share is None and sole and sole_blocks == 1:  # единственный акционер — 100%, процента в выписке нет
            share = 100.0
        if any(t.startswith(_ROLE) for t in block):
            state.append(share)
        elif any("паевого инвестиционного фонда" in t.lower() for t in block):
            funds += 1
        elif _first(block, "Страна происхождения") is not None:
            foreign.append(FounderForeign(_first(block, "Полное наименование") or "",
                                          _first(block, "Страна происхождения"),
                                          _first(block, "Регистрационный номер"), share, since, founder_restricted))
        elif any(t.startswith("Фамилия") for t in block) or len(_digits(_first(block, "ИНН")) or "") == 12:
            persons.append(share)
        elif len(org_inn := _digits(_first(block, "ИНН")) or "") == 10:
            ru.append(FounderRu(org_inn, _digits(_first(block, "ОГРН")),
                                _first(block, "Полное наименование") or org_inn, share, since, founder_restricted))
    return CompanyCard(
        inn=inn, ogrn=ogrn, name=_first(fields, "Сокращенное наименование на русском языке") or full,
        opf_code=_opf_code(full), okved=okved, website=None,
        liquidated=any(h.startswith("Сведения о прекращении юридического лица") for h in heads),
        restricted=restricted, founders_ru=tuple(ru), founders_foreign=tuple(foreign),
        persons_count=len(persons), persons_share=_total(persons), state_share=_total(state), has_state=bool(state),
        funds_count=funds, register_holder=any(h.startswith("Сведения о держателе реестра акционеров") for h in heads),
        trademarks=(), name_en=(_first(english, "Сокращенное наименование на английском языке")
                                or _first(english, "Полное наименование на английском языке")))


def section_headers(text: str) -> list[str]:
    """Заголовки разделов выписки — для проверки вёрстки (`egrul-card --headers`): значений показателей в них нет."""
    return [e.text[:160] for e in _events(text) if e.kind == "hdr"]


def card_bytes(card: CompanyCard) -> bytes:
    """Копия источника: поля карточки и ничего больше (номера выписки нет — тогда повторная проверка без изменений
    не заводит новый источник). Физлиц в карточке нет по построению: только число и доля."""
    return json.dumps(dataclasses.asdict(card), ensure_ascii=False, sort_keys=True).encode("utf-8")


# --- поиск ---------------------------------------------------------------------------------------------------------

_SEARCH_KEEP = ("c", "n", "i", "o", "rn", "e", "k")  # без g (руководитель — физлицо) и t (токен сессии)


def _company_inn(row: dict) -> str | None:
    inn = str(row.get("i") or "")
    return inn if row.get("k") == "ul" and len(inn) == 10 and inn.isascii() and inn.isdigit() else None


def parse_search(rows: list[dict]) -> list[OrgCandidate]:
    out = []
    for row in rows:
        inn = _company_inn(row)
        if inn is None:
            continue
        out.append(OrgCandidate(inn, row.get("o") or None, row.get("c") or "", row.get("n") or "", None,
                                row.get("rn") or None, active=not row.get("e")))
    return out


def fits_page(rows: list[dict]) -> bool:
    """Выдача целиком на странице: в первой строке tot — сколько найдено всего (страница — 20 строк). Счётчика нет —
    полноту не проверить, ответ «нет»."""
    if not rows:
        return True
    try:
        return int(rows[0]["tot"]) <= len(rows)
    except (KeyError, TypeError, ValueError):
        return False


def search_bytes(rows: list[dict]) -> bytes:
    """Копия поиска — только юрлица: строка ИП (k="fl") — это ФИО и ИНН физлица."""
    return json.dumps([{k: r[k] for k in _SEARCH_KEEP if k in r} for r in rows if _company_inn(r)],
                      ensure_ascii=False, sort_keys=True).encode("utf-8")


# --- клиент --------------------------------------------------------------------------------------------------------

def pdf_text(content: bytes) -> str:
    """Текст выписки постранично — до раздела после основного вида деятельности (не больше MAX_PAGES страниц)."""
    from pypdf import PdfReader

    try:
        pages, parts = PdfReader(io.BytesIO(content)).pages, []
        for page in pages[:MAX_PAGES]:
            parts.append(page.extract_text() or "")
            if any(mark in parts[-1] for mark in _ENOUGH):
                break
    except Exception as exc:  # pypdf бросает свои PdfReadError, ValueError, KeyError на испорченном файле
        raise EgrulError(f"PDF выписки не читается: {exc}") from exc
    return "\n".join(parts)


class Egrul:
    """Клиент egrul.nalog.ru. limit — сколько поисков и выписок за один запуск (бережём сервис ФНС)."""

    def __init__(self, http: Http, *, limit: int = 300, pdf_to_text: Callable[[bytes], str] = pdf_text):
        self.http, self.limit, self.pdf_to_text = http, limit, pdf_to_text
        self.used = 0
        self.failures = 0  # сбоев сервиса подряд
        self.succeeded = False  # хотя бы одна законченная проверка в этом запуске
        self.captcha = False
        self._session = False
        self._extract_tokens: dict[str, str] = {}
        self._cards: dict[str, CompanyCard] = {}

    def _down(self, message: str) -> EgrulError:
        """Сбой сервиса, а не юрлица: после SERVICE_FAILURES_TO_STOP подряд — остановка шага, очередь не трогается."""
        self.failures += 1
        if self.failures >= SERVICE_FAILURES_TO_STOP:
            return EgrulLimit(f"egrul.nalog.ru: {self.failures} сбоя подряд, последний — {message}; "
                              "шаг остановлен до следующего запуска")
        return EgrulServiceError(message)

    def _json(self, fetched) -> dict:
        if fetched.status != 200:
            raise self._down(f"{fetched.url}: HTTP {fetched.status}")
        try:
            data = fetched.json()
        except ValueError as exc:
            raise self._down(f"{fetched.url}: ответ не JSON") from exc
        if not isinstance(data, dict):
            raise self._down(f"{fetched.url}: ответ не объект JSON")
        if data.get("captchaRequired"):
            self.captcha = True
            raise EgrulLimit("egrul.nalog.ru просит капчу — шаг остановлен до следующего запуска")
        return data

    def _get(self, path: str, **params):
        try:
            return self.http.get(f"{BASE}/{path}", params=params or None)
        except FetchError as exc:
            raise self._down(str(exc)) from exc

    def _rows(self, query: str, region: str = "", *, exact: bool = False) -> list[dict]:
        self._extract_tokens.clear()
        if self.failures >= SERVICE_FAILURES_TO_STOP:
            raise EgrulLimit("egrul.nalog.ru недоступен — новые запросы отложены до следующего запуска")
        if self.used >= self.limit:
            raise EgrulLimit(f"достигнут лимит {self.limit} запросов к ЕГРЮЛ за запуск")
        self.used += 1
        if not self._session:  # cookie сессии; httpx.Client хранит её сам
            index = self._get("index.html")
            if index.status != 200:
                raise self._down(f"{index.url}: HTTP {index.status}")
            if index.content.lstrip().startswith(b"{"):
                self._json(index)  # сервис может вернуть captchaRequired вместо HTML формы
            self._session = True
        form = {"vyp3CaptchaToken": "", "page": "", "query": query, "region": region, "PreventChromeAutocomplete": ""}
        if exact:
            form["nameEq"] = "on"  # флажок «точное соответствие наименования» формы поиска
        try:
            posted = self.http.post_form(f"{BASE}/", form)
        except FetchError as exc:
            raise self._down(str(exc)) from exc
        token = self._json(posted).get("t")
        if not token:
            raise self._down(f"поиск «{query}»: нет токена в ответе")
        response = self._json(self._get(f"search-result/{token}", r="1", _="1"))
        rows = response.get("rows")
        if (response.get("status") in ("wait", "pending", "error") or response.get("errors")
                or not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows)):
            raise self._down(f"поиск «{query}»: нет итогового списка строк в ответе")
        # От последней выдачи оставляем только ИНН юрлиц и токены для выбора одной выписки.
        self._extract_tokens = {inn: r["t"] for r in rows if (inn := _company_inn(r)) and r.get("t")}
        return rows

    def search(self, query: str, *, region: str = "") -> tuple[list[OrgCandidate], bytes]:
        rows = self._rows(query, region)
        result = parse_search(rows), search_bytes(rows)
        self.failures = 0
        self.succeeded = True
        return result

    def search_exact(self, query: str) -> list[OrgCandidate] | None:
        """Юрлица, в наименовании которых запрос стоит дословно. Обычный поиск ищет по любому слову и отдаёт первые
        20 строк из тысяч (проба 2026-10-12: «нарт инвест» — 57 тыс. строк, с флажком — две), так что единственное
        точное совпадение на его первой странице — ещё не единственное в реестре. None — и эта выдача не
        уместилась на странице: за ней могут быть другие одноимённые."""
        rows = self._rows(query, exact=True)
        result = parse_search(rows) if fits_page(rows) else None
        self.failures = 0
        self.succeeded = True
        return result

    def company(self, inn: str) -> tuple[CompanyCard, bytes]:
        if inn not in self._cards:
            self._cards[inn] = parse_extract(self.extract_text(inn), inn)
        card = self._cards[inn]
        self.succeeded = True
        return card, card_bytes(card)

    def extract_text(self, inn: str) -> str:
        """Текст выписки (в нём есть физлица: только в память, не на диск и не в журнал)."""
        if inn not in self._extract_tokens:
            self._rows(inn)
        token = self._extract_tokens.get(inn)
        self._extract_tokens.clear()  # одна выписка на единицу лимита, включая попытку со сбоем
        if not token:
            raise EgrulError(f"ИНН {inn} не найден в ЕГРЮЛ")
        self._json(self._get(f"vyp-request/{token}", r="", _="1"))
        for _ in range(STATUS_POLLS):
            if self._json(self._get(f"vyp-status/{token}", r="1", _="1")).get("status") == "ready":
                break
        else:
            raise self._down(f"выписка по ИНН {inn} не готова за {STATUS_POLLS} опросов")
        pdf = self._get(f"vyp-download/{token}")
        if pdf.status != 200 or not pdf.content.startswith(b"%PDF"):
            raise self._down(f"выписка по ИНН {inn}: HTTP {pdf.status}, не PDF")
        try:
            text = self.pdf_to_text(pdf.content)
        except EgrulError as exc:  # «%PDF» в начале, а файл не разбирается (оборванная загрузка) — тоже сбой сервиса
            raise self._down(str(exc)) from exc
        self.failures = 0
        return text
