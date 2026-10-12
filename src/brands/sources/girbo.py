"""ГИР БО (bo.nalog.gov.ru): годовая бухгалтерская отчётность и пояснения к ней — PDF (спецификация 2026-10-11-brands-
stage2b-girbo, раздел 3). API не документирован: адреса взяты из бандла приложения сайта (проба 2026-10-11). Ответы идут
мимо дискового кеша: в пояснениях есть ФИО директоров и акционеров-физлиц."""
from __future__ import annotations

import re
from dataclasses import dataclass

from brands.http import FetchError, Http

BASE = "https://bo.nalog.gov.ru"
PUBLISHER = "bo.nalog.gov.ru"
ANNUAL = 12  # typeCorrections[].type годовой отчётности (у организации bfoPeriodTypes [12])
_TAGS = re.compile(r"<[^>]+>")
_SHAPE = (KeyError, TypeError, ValueError, AttributeError)


class GirboError(RuntimeError):
    """Сбой источника: не-200, ответ не JSON или без ожидаемых полей, файл не PDF. Это не «пояснений нет»."""


@dataclass(frozen=True)
class Report:
    """Годовой отчёт: период, id корректировки (по нему скачиваются пояснения), есть ли пояснения."""
    period: int
    correction_id: int
    has_notes: bool

    @property
    def notes_url(self) -> str:
        return f"{BASE}/download/clarification/{self.correction_id}"

    @property
    def period_end(self) -> str:
        return f"{self.period}-12-31"


def usable(period: int, today) -> bool:
    """Годен отчёт не раньше позапрошлого года (спецификация, 3.3): в 2026 — за 2024 или 2025."""
    return period >= today.year - 2


class Girbo:
    def __init__(self, http: Http):
        self.http = http

    def _get(self, url: str):
        try:
            fetched = self.http.get(url)  # без max_age_days — мимо дискового кеша
        except FetchError as exc:  # и RobotsDenied
            raise GirboError(str(exc)) from exc
        if fetched.status != 200:
            raise GirboError(f"{url}: HTTP {fetched.status}")
        return fetched

    def _json(self, url: str):
        fetched = self._get(url)
        try:
            return fetched.json()
        except ValueError as exc:
            raise GirboError(f"{url}: ответ не JSON") from exc

    def org_id(self, inn: str) -> int | None:
        """Номер организации ГИР БО по точному ИНН (в ответе ИНН обёрнут подсветкой <strong>); нет — None."""
        data = self._json(f"{BASE}/advanced-search/organizations/search?query={inn}&page=0")
        try:
            for row in data["content"]:
                if _TAGS.sub("", str(row.get("inn") or "")).strip() == inn:
                    return int(row["id"])
        except _SHAPE as exc:
            raise GirboError(f"поиск ГИР БО по ИНН {inn}: неожиданный ответ ({type(exc).__name__})") from exc
        return None

    def latest_report(self, org_id: int) -> Report | None:
        """Годовой отчёт с наибольшим периодом; годовых отчётов нет — None. Список отчётов без поля typeCorrections
        или с типом не числом — другая форма ответа: это ошибка источника, а не «отчётов нет»."""
        data = self._json(f"{BASE}/nbo/organizations/{org_id}/bfo/")
        best = None
        try:
            if not isinstance(data, list):
                raise TypeError("не список")
            for bfo in data:
                for tc in bfo["typeCorrections"]:
                    if not isinstance(tc["type"], int):
                        raise TypeError("type не число")
                    if tc["type"] != ANNUAL:
                        continue
                    corr = tc["correction"]
                    clarification = corr.get("clarification") or {}
                    report = Report(int(bfo["period"]), int(corr["id"]), bool(clarification.get("fileMetadata")))
                    if best is None or report.period > best.period:
                        best = report
        except _SHAPE as exc:
            raise GirboError(f"отчёты ГИР БО организации {org_id}: неожиданный ответ ({type(exc).__name__})") from exc
        return best

    def download(self, url: str) -> bytes:
        """PDF пояснений: сервер отдаёт application/octet-stream — проверяется сигнатура (перед ней допустимы
        служебные байты: по стандарту она лежит в первых 1024 байтах файла)."""
        content = self._get(url).content
        if b"%PDF" not in content[:1024]:
            raise GirboError(f"{url}: не PDF")
        return content
