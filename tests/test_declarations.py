import dataclasses
import datetime as dt
import io
import sqlite3
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest

from brands import clock, health, resolve, store
from brands.http import Http
from brands.persons import find_leaks
from brands.sources import fsa
from brands.steps import declarations, manufacturers
from fakes import FakeEgrul
from samples import PERSON_STRINGS, egrul_text, legacy, shelf_pair, upsert_ru_org

FIXTURE = Path(__file__).parent / "fixtures" / "fsa" / "rds-sample.csv"


class CutStream(httpx.SyncByteStream):
    def __iter__(self):
        yield b"7z" * 1024
        raise httpx.RemoteProtocolError("peer closed connection without sending complete message body")


def fake_release(tmp_path, monkeypatch, archives: dict, text: str | None = None) -> Http:
    """Выпуски реестра без настоящих архивов: паспорт со ссылками, байты архива (или "cut" — обрыв потока), а список
    файлов архива и их текст подменены — фикстура задачи 2 (или text), у каждого файла свои номера деклараций."""
    passport = "".join(f'<a href="//fsa.gov.ru/opendata/7736638268-rds/{name}">{name}</a>' for name in archives)

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if url == fsa.PASSPORT_URL:
            return httpx.Response(200, content=passport.encode(), headers={"content-type": "text/html"})
        name = url.removeprefix(fsa.PASSPORT_URL)
        if archives.get(name) == "cut":
            return httpx.Response(200, stream=CutStream())
        if name in archives:
            return httpx.Response(200, content=name.encode())
        return httpx.Response(404)

    text = text or FIXTURE.read_text(encoding="utf-8-sig")

    @contextmanager
    def open_member(path, member):
        assert path.is_file()
        yield io.StringIO(text.replace("Д-RU.", f"Д-RU.{member}."), newline="")

    monkeypatch.setattr(fsa, "require_7z", lambda: None)
    monkeypatch.setattr(fsa, "members", lambda path: [fsa.Member(m, fsa.period_of(m), modified)
                                                      for m, modified in archives[path.name]])
    monkeypatch.setattr(fsa, "open_member", open_member)
    return Http(tmp_path / "cache", {"default": 0.0}, transport=httpx.MockTransport(handler), sleep=lambda s: None)


def test_update_loads_each_archive_once(con, settings, tmp_path, monkeypatch):
    http = fake_release(tmp_path, monkeypatch, {"data-20260731-structure-20260818.7z": [("rds_20260701_20260731.csv", "2026-08-01")],
                                                "data-20260831-structure-20260907.7z": [("rds_20260801_20260831.csv", "2026-09-01")]})
    dcon = fsa.connect(settings.declarations_path)
    counts = declarations.update(con, dcon, http, settings)
    assert counts == {"archives_new": 2, "archives_superseded": 0, "errors": 0, "periods_loaded": 2, "rows": 6}
    src = con.execute("SELECT url, kind, publisher, published_at FROM source WHERE publisher = 'fsa.gov.ru'").fetchall()
    assert {tuple(r) for r in src} == {(fsa.PASSPORT_URL, "registry", "fsa.gov.ru", "2026-07-31"),
                                       (fsa.PASSPORT_URL, "registry", "fsa.gov.ru", "2026-08-31")}
    assert not list((settings.cache_dir / "fsa").glob("*"))      # архивы с ФИО удалены
    assert declarations.update(con, dcon, http, settings)["archives_new"] == 0
    assert dcon.execute("SELECT COUNT(*) FROM decl").fetchone()[0] == 6
    dump = [repr(tuple(r)) for t in ("decl", "decl_org") for r in dcon.execute(f"SELECT * FROM {t}")]
    assert find_leaks(dump, PERSON_STRINGS) == []


def test_same_period_from_newer_file_replaces_rows(con, settings, tmp_path, monkeypatch):
    # ноябрь 2022: в архиве дважды — старый файл без подчёркивания и новый, побольше (Review Focus 2)
    http = fake_release(tmp_path, monkeypatch, {"data-20221231-structure-20250701.7z": [
        ("rds20221101-20221130.csv", "2023-03-30"), ("rds_20221101-20221130.csv", "2025-06-03")]})
    dcon = fsa.connect(settings.declarations_path)
    assert declarations.update(con, dcon, http, settings)["periods_loaded"] == 1
    assert tuple(dcon.execute("SELECT member, modified FROM decl_file").fetchone()) == ("rds_20221101-20221130.csv", "2025-06-03")
    assert dcon.execute("SELECT COUNT(*) FROM decl").fetchone()[0] == 3


def test_same_period_in_a_later_archive_loads_only_if_newer(con, settings, tmp_path, monkeypatch):
    # майский файл 2025 года лежит в двух архивах с одинаковым modified — второй раз не грузится, строки не удваиваются
    may = [("rds_20250501_20250531.csv", "2025-06-04")]
    http = fake_release(tmp_path, monkeypatch, {"data-20250430-structure-20250604.7z": may,
                                                "data-20250531-structure-20250604.7z": may})
    dcon = fsa.connect(settings.declarations_path)
    counts = declarations.update(con, dcon, http, settings)
    assert (counts["archives_new"], counts["periods_loaded"]) == (2, 1)
    assert dcon.execute("SELECT COUNT(*) FROM decl").fetchone()[0] == 3


def test_cut_archive_is_skipped_and_retried(con, settings, tmp_path, monkeypatch):
    # сервер обрывает выпуск на середине (Review Focus 1): ошибка источника видна в errors (неделя ошибок — проблема)
    http = fake_release(tmp_path, monkeypatch, {"data-20250930-structure-20251010.7z": "cut",
                                                "data-20260831-structure-20260907.7z": [("rds_20260801_20260831.csv", "2026-09-01")]})
    dcon = fsa.connect(settings.declarations_path)
    counts = declarations.update(con, dcon, http, settings)
    assert (counts["archives_new"], counts["errors"]) == (1, 1)
    assert fsa.loaded_archives(dcon) == {"data-20260831-structure-20260907.7z"}
    assert not list((settings.cache_dir / "fsa").glob("*.part"))
    assert declarations.update(con, dcon, http, settings)["errors"] == 1


def test_archive_with_already_loaded_data_is_not_downloaded(con, settings, tmp_path, monkeypatch):
    # data-20221231-structure-20250604.7z сервер обрывает на ~1 ГБ каждый месяц, а его месяцы есть в …-20250701
    downloads = []
    http = fake_release(tmp_path, monkeypatch, {"data-20221231-structure-20250604.7z": "cut",
                                                "data-20221231-structure-20250701.7z": [("rds_20221201-20221231.csv", "2025-06-03")]})
    http.download = lambda url, dest, real=http.download: downloads.append(url) or real(url, dest)
    dcon = fsa.connect(settings.declarations_path)
    for _ in range(2):
        counts = declarations.update(con, dcon, http, settings)
        assert (counts["archives_superseded"], counts["errors"]) == (1, 0)
    assert downloads == [fsa.PASSPORT_URL + "data-20221231-structure-20250701.7z"]


def test_superseded_needs_the_same_data_date_and_a_newer_structure():
    loaded = {"data-20221231-structure-20250701.7z"}
    assert fsa.superseded("data-20221231-structure-20250604.7z", loaded)
    assert not fsa.superseded("data-20221231-structure-20270101.7z", loaded)   # переиздание с новой структурой
    assert not fsa.superseded("data-20230131-structure-20250604.7z", loaded)


def mirror(con, settings, *decls):
    """Зеркало с одним выпуском (источник в основной базе заводит сверка): строки (текст, (изготовитель, ИНН | None)
    [, (заявитель, ИНН | None)]), номер и дата регистрации — по порядку."""
    dcon = fsa.connect(settings.declarations_path)
    fsa.add_archive(dcon, "data-20260831-structure-20260907.7z")
    add_month(dcon, "08", *decls)
    return dcon


def add_month(dcon, month: str, *decls) -> None:
    """Декларации месяца 2026-<month> в выпуске зеркала (строки — как у mirror, четвёртым — коды ТН ВЭД / ОКПД2)."""
    rows = []
    for i, (text, maker, *rest) in enumerate(decls, 1):
        applicant = rest[0] if rest else (None, None)
        rows.append(fsa.Decl(number=f"ЕАЭС N RU Д-RU.{month}.{i}", reg_date=f"2026-{month}-{i:02d}", text=text,
                             maker_name=maker[0], maker_inn=maker[1], applicant_name=applicant[0],
                             applicant_inn=applicant[1], codes=rest[1] if len(rest) > 1 else None))
    period = f"2026{month}01-2026{month}28"
    fsa.load_member(dcon, "data-20260831-structure-20260907.7z",
                    fsa.Member(f"rds_{period.replace('-', '_')}.csv", period, f"2026-{month}-28"), rows)


def published_edges(con, settings) -> set[tuple[str, str, str]]:
    build_id = resolve.run(con, settings, accept_held=True).build_id
    return {(e.subject, e.relation, e.object) for e in resolve.load_build_edges(con, build_id)}


def mars_card() -> FakeEgrul:
    return FakeEgrul(companies={"5045016560": egrul_text("5045016560", 'ООО "МАРС"', 'ООО "МАРС"')})


def test_registry_link_survives_a_new_namesake_in_the_registry(con, settings):
    # сквозь check → manufacturers → resolve; ещё один тёзка в реестре звено, поставленное реестром, не снимает
    # (спецификация, раздел 5)
    shelf_pair(con, "Snickers", "Марс", "candy-chocolate")
    dcon = mirror(con, settings, ("Шоколадный батончик SNICKERS", ('ООО "МАРС"', "5045016560")))
    declarations.check(con, dcon, settings)
    manufacturers.run(con, mars_card(), settings)
    link = ("brand:snickers", "manufacturer", "org:ru:5045016560")
    assert link in published_edges(con, settings)
    add_month(dcon, "09", ("Батончик SNICKERS, ввоз", ('ООО "МАРС"', "7700000094")))
    assert declarations.check(con, dcon, settings)["confirmed"] == 1
    assert link in published_edges(con, settings)


def test_section_link_stays_while_nothing_contradicts_it(con, settings):
    shelf_pair(con, "Snickers", "Марс", "candy-chocolate")
    shelf_pair(con, "Коркунов", "Марс", "candy-chocolate")
    dcon = mirror(con, settings, ("SNICKERS", ('ООО "МАРС"', "5045016560")))
    declarations.check(con, dcon, settings)
    manufacturers.run(con, mars_card(), settings)
    add_month(dcon, "09", ("Батончик SNICKERS, ввоз", ('ООО "МАРС"', "7700000094")))
    declarations.check(con, dcon, settings)
    assert ("brand:korkunov", "manufacturer", "org:ru:5045016560") in published_edges(con, settings)


def test_replaced_pair_keeps_its_org_when_a_third_namesake_appears(con, settings):
    legacy(con, "Пекарня Sofi", "София", "ru:6319217778")
    dcon = mirror(con, settings, ("Пекарня Sofi хлеб", ('ООО "СОФИЯ"', "5036177547"), (None, None), "1905901000"))
    declarations.check(con, dcon, settings)
    manufacturers.run(con, FakeEgrul(companies={"5036177547": egrul_text("5036177547", 'ООО "СОФИЯ"', 'ООО "СОФИЯ"')}),
                      settings)
    add_month(dcon, "09", ("Пекарня Sofi батон", ('ООО "СОФИЯ"', "5000000088"), (None, None), "1905901000"))
    declarations.check(con, dcon, settings)
    row = con.execute("SELECT outcome, inn, org_id FROM maker_check").fetchone()
    assert tuple(row) == ("confirmed", "5036177547", "ru:5036177547")


def test_prior_inn_among_the_brand_declarations_is_not_contradicted(con, settings):
    # прежнее юрлицо декларирует бренд под другим названием, а тёзка этикетки — тоже: противоречия нет
    legacy(con, "Мираж", "Мираж", "ru:7700000016")
    dcon = mirror(con, settings, ("Конфеты МИРАЖ", ('ООО "КОНДИТЕРСКАЯ ФАБРИКА"', "7700000016")),
                  ("Торт МИРАЖ", ('ООО "МИРАЖ"', "7700000023")))
    declarations.check(con, dcon, settings)
    assert tuple(con.execute("SELECT outcome, inn FROM maker_check").fetchone()) == ("confirmed", "7700000016")


@pytest.mark.parametrize("codes, sections", [
    ("8525", frozenset()),                                    # радиоаппаратура: ни одного раздела полки
    ("1905909000", declarations.FOOD), ("401201109", declarations.FOOD),   # ТН ВЭД без ведущего нуля — молоко
    ("10.82.22.110", declarations.FOOD), ("3304300000", frozenset({"hygiene"})), ("3402", frozenset({"household"})),
    ("6203110000;1806", declarations.FOOD), ("", None), (None, None),
    ("; 9403;bad;²; 10.82.22.110 ;", declarations.FOOD),
    (";12ab;10.foo; 3402 ;", declarations.HOUSEHOLD),
])
def test_sections_of_codes(codes, sections):
    assert declarations.sections_of(codes) == sections


def test_declaration_from_another_product_area_gives_no_link(con, settings):
    # репетиция 2026-10-21: печенье «Полет» и ООО «Полет», которое декларирует детектор «Полет»
    shelf_pair(con, "Полет", "Полет", "cookies-wafers")
    dcon = mirror(con, settings, ("Детектор «Полет»", ('ООО "ПОЛЕТ"', "7708436090"), (None, None), "8525"))
    declarations.check(con, dcon, settings)
    assert con.execute("SELECT outcome FROM maker_check").fetchone()[0] == "none"


def test_namesake_from_another_product_area_does_not_contradict(con, settings):
    # репетиция: сушки «Бостон+» (ООО «Бостон +», хлебобулочные) и швейное ООО «Бостон» — звено остаётся
    legacy(con, "Бостон+", "Бостон+", "ru:6167089568", category="cookies-wafers")
    dcon = mirror(con, settings, ("Куртка мужская Бостон", ('ООО "БОСТОН"', "7325052780"), (None, None), "6203110000"))
    declarations.check(con, dcon, settings)
    assert con.execute("SELECT outcome FROM maker_check").fetchone()[0] == "none"


def test_declaration_without_codes_does_not_contradict(con, settings):
    # репетиция: зубной порошок «Аванта» (АО «Аванта») и стиральный порошок ООО «Аванта» в выпуске 2022 года без кодов
    legacy(con, "Аванта", "Аванта", "ru:2309013175", category="personal-hygiene")
    dcon = mirror(con, settings, ("Стиральный порошок торговой марки АВАНТА", ('ООО "АВАНТА"', "2369008853")))
    declarations.check(con, dcon, settings)
    assert con.execute("SELECT outcome FROM maker_check").fetchone()[0] == "none"


def test_namesake_from_the_same_product_area_contradicts(con, settings):
    # репетиция: вода «Серебряная» Усть-Быстра — ростовский ООО «Аквадар», а не смоленский
    legacy(con, "Серебряная", "Аквадар", "ru:6732008087", category="water")
    dcon = mirror(con, settings, ("Напитки под торговой маркой «СЕРЕБРЯНАЯ»", ('ООО "АКВАДАР"', "6165091770"),
                                  (None, None), "2201101100"))
    declarations.check(con, dcon, settings)
    assert tuple(con.execute("SELECT outcome, inn FROM maker_check").fetchone()) == ("replaced", "6165091770")


def test_label_error_pair_gives_neither_link_nor_section_outcome(con, settings):
    # боевой прогон 2026-10-22: пара «Красный Октябрь» в [magnit] label_errors звена не получила, но её исход new перешёл
    # к «Алёнке» с той же подписью на этикетке (new_section) — и «Алёнка» получила дагестанское ООО с виноградом
    shelf_pair(con, "Красный Октябрь", "Красный Октябрь", "candy-chocolate")
    shelf_pair(con, "Алёнка", "Красный Октябрь", "candy-chocolate")
    dcon = mirror(con, settings, ("Виноград свежий, изготовитель ООО «Красный Октябрь»",
                                  ('ООО "КРАСНЫЙ ОКТЯБРЬ"', "0500005416"), (None, None), "0806101000"))
    declarations.check(con, dcon, settings)
    assert dict(con.execute("SELECT brand_id, outcome FROM maker_check").fetchall()) == {
        "krasnyy-oktyabr": "none", "alenka": "none"}


def test_section_link_goes_when_its_pair_is_banned_later(con, settings):
    # боевой прогон 2026-10-22: «Алёнка» получила звено по разделу от пары «Красный Октябрь», а потом владелец записал
    # эту пару в label_errors — звено по разделу держится на соседях и уходит вместе с ними
    unbanned = dataclasses.replace(settings, label_errors=frozenset())
    shelf_pair(con, "Красный Октябрь", "Красный Октябрь", "candy-chocolate")
    shelf_pair(con, "Алёнка", "Красный Октябрь", "candy-chocolate")
    dcon = mirror(con, settings, ("Виноград свежий, изготовитель ООО «Красный Октябрь»",
                                  ('ООО "КРАСНЫЙ ОКТЯБРЬ"', "0500005416"), (None, None), "0806101000"))
    declarations.check(con, dcon, unbanned)
    egrul = FakeEgrul(companies={"0500005416": egrul_text("0500005416", 'ООО "КРАСНЫЙ ОКТЯБРЬ"', 'ООО "КРАСНЫЙ ОКТЯБРЬ"')})
    manufacturers.run(con, egrul, unbanned)
    assert ("brand:alenka", "manufacturer", "org:ru:0500005416") in published_edges(con, unbanned)
    declarations.check(con, dcon, settings)
    assert con.execute("SELECT outcome FROM maker_check WHERE brand_id = 'alenka'").fetchone()[0] == "none"
    assert ("brand:alenka", "manufacturer", "org:ru:0500005416") not in published_edges(con, settings)
    assert health.check_db(con, settings) == {}
    assert con.execute("SELECT COUNT(*) FROM manufacturer_inferred").fetchone()[0] == 1
    # Утверждение из самого реестра нельзя помечать как перенос по карточке.
    con.execute("INSERT INTO manufacturer_inferred SELECT c.id FROM claim c JOIN source s ON s.id=c.source_id "
                "WHERE c.relation='manufacturer' AND s.kind='registry'")
    assert health.check_db(con, settings) == {"inferred": 1}


def test_empty_period_is_a_format_error_and_keeps_former_rows(settings):
    # формат выпуска сменился — ни одной декларации с юрлицом: период не заменяется пустым, шаг падает
    dcon = fsa.connect(settings.declarations_path)
    add_month(dcon, "08", ("SNICKERS", ('ООО "МАРС"', "5045016560")))
    with pytest.raises(fsa.FormatError):
        fsa.load_member(dcon, "data-x.7z", fsa.Member("rds_20260801_20260828.csv", "20260801-20260828", "2026-12-01"),
                        [])
    assert dcon.execute("SELECT COUNT(*) FROM decl").fetchone()[0] == 1


def test_changed_columns_fail_the_step(con, settings, tmp_path, monkeypatch):
    renamed = FIXTURE.read_text(encoding="utf-8-sig").replace("ИНН производителя", "ИНН изготовителя")
    http = fake_release(tmp_path, monkeypatch, {"data-20260831-structure-20260907.7z": [
        ("rds_20260801_20260831.csv", "2026-09-01")]}, text=renamed)
    with pytest.raises(fsa.FormatError):
        declarations.update(con, fsa.connect(settings.declarations_path), http, settings)


def test_archives_left_by_a_killed_run_are_removed(con, settings, tmp_path, monkeypatch):
    # прошлый запуск убит (таймаут юнита, OOM): finally не сработал, архив с ФИО остался на диске
    leftover = settings.cache_dir / "fsa"
    leftover.mkdir(parents=True)
    (leftover / "data-20260731-structure-20260818.7z").write_bytes(b"7z")
    (leftover / "data-20260831-structure-20260907.7z.part").write_bytes(b"7z")
    http = fake_release(tmp_path, monkeypatch, {})
    with pytest.raises(fsa.FormatError, match="нет ссылок"):
        declarations.update(con, fsa.connect(settings.declarations_path), http, settings)
    assert not list(leftover.glob("*"))


def test_snickers_gets_the_registry_inn(con, settings):
    shelf_pair(con, "Snickers", "Марс", "candy-chocolate")
    dcon = mirror(con, settings, ("Шоколадный батончик SNICKERS", ('ООО "МАРС"', "5045016560")))
    assert declarations.check(con, dcon, settings)["new"] == 1
    row = con.execute("SELECT outcome, inn, decl_no, source_id FROM maker_check WHERE brand_id = 'snickers'").fetchone()
    assert row["outcome"] == "new" and row["inn"] == "5045016560" and row["decl_no"]
    # источника выпуска в основной базе не было — сверка его завела
    assert tuple(con.execute("SELECT url, publisher, published_at FROM source WHERE id = ?", (row["source_id"],))
                 .fetchone()) == (fsa.PASSPORT_URL, fsa.PUBLISHER, "2026-08-31")


def test_archive_source_is_found_by_the_archive_name(con, settings):
    # номеров источников в зеркале нет (зеркало с репетиции на копии базы ссылалось бы на чужие): источник выпуска
    # находится по имени, и его retrieved_at не сдвигается — по нему resolve и перепроверка судят о свежести
    archive = "data-20260831-structure-20260907.7z"
    sid = store.add_source(con, url=fsa.PASSPORT_URL, kind="registry", publisher=fsa.PUBLISHER, content=archive.encode(),
                           published_at="2026-08-31")
    retrieved = con.execute("SELECT retrieved_at FROM source WHERE id = ?", (sid,)).fetchone()[0]
    shelf_pair(con, "Snickers", "Марс", "candy-chocolate")
    dcon = mirror(con, settings, ("SNICKERS", ('ООО "МАРС"', "5045016560")))
    clock.set_now(clock.now() + dt.timedelta(days=1))
    declarations.check(con, dcon, settings)
    assert con.execute("SELECT source_id FROM maker_check").fetchone()[0] == sid
    assert con.execute("SELECT retrieved_at FROM source WHERE id = ?", (sid,)).fetchone()[0] == retrieved


def test_number_with_a_wrong_check_digit_is_not_an_inn(con, settings):
    # 10 цифр — ещё не ИНН: зарубежный налоговый номер (турецкий VKN) или опечатка реестра ушли бы в выписку ЕГРЮЛ
    shelf_pair(con, "Zuegg", "Zuegg", "jam-honey")
    dcon = mirror(con, settings, ("Джем ZUEGG", ("ZUEGG S.P.A.", "1234567890")))
    declarations.check(con, dcon, settings)
    assert tuple(con.execute("SELECT outcome, inn, foreign_name FROM maker_check").fetchone()) == (
        "foreign", None, "ZUEGG S.P.A.")


def test_contradiction_waits_while_a_release_is_missing(con, settings):
    # выпуск в этом запуске не загрузился: прежний ИНН мог быть только в нём — звено не заменяется и не снимается
    legacy(con, "Серебряная", "Аквадар", "ru:6732008087", category="water")
    legacy(con, "Каравай", "Каравай", "ru:5200000110")
    water, bread = ((None, None), "2201101100"), ((None, None), "1905901000")
    dcon = mirror(con, settings, ("Напитки под торговой маркой «СЕРЕБРЯНАЯ»", ('ООО "АКВАДАР"', "6165091770"), *water),
                  ("Хлеб Каравай", ('ООО "КАРАВАЙ"', "3801008303"), *bread),
                  ("Батон Каравай", ('ООО "КАРАВАЙ"', "6163156397"), *bread))

    def outcomes() -> list[str]:
        return sorted(r[0] for r in con.execute("SELECT outcome FROM maker_check"))

    assert declarations.check(con, dcon, settings, complete=False)["deferred"] == 2
    assert outcomes() == []
    declarations.check(con, dcon, settings)
    assert outcomes() == ["removed", "replaced"]


def test_mirror_without_the_legacy_columns(settings):
    # зеркало до 2026-10-22: имя выпуска в каждой строке, номер источника, индекс по периоду — уходят при открытии
    path = settings.declarations_path
    path.parent.mkdir(parents=True, exist_ok=True)
    old = sqlite3.connect(path)
    old.executescript("""
        CREATE TABLE decl_archive (name TEXT PRIMARY KEY, source_id INTEGER NOT NULL, loaded_at TEXT NOT NULL);
        CREATE TABLE decl_file (period TEXT PRIMARY KEY, archive TEXT NOT NULL, member TEXT NOT NULL,
                                modified TEXT NOT NULL, rows INTEGER NOT NULL);
        CREATE TABLE decl_org (id INTEGER PRIMARY KEY, inn TEXT NOT NULL DEFAULT '', name TEXT NOT NULL, UNIQUE (inn, name));
        CREATE TABLE decl (period TEXT NOT NULL, archive TEXT NOT NULL, number TEXT NOT NULL, reg_date TEXT,
                           text TEXT NOT NULL, maker_id INTEGER REFERENCES decl_org(id),
                           applicant_id INTEGER REFERENCES decl_org(id), codes TEXT);
        CREATE INDEX decl_period ON decl(period);
        INSERT INTO decl_archive VALUES ('data-20260831-structure-20260907.7z', 11187, '2026-10-22T06:00:00+00:00');
        INSERT INTO decl_file VALUES ('20260801-20260831', 'data-20260831-structure-20260907.7z', 'rds.csv', '2026-09-01', 1);
        INSERT INTO decl_org VALUES (1, '5045016560', 'ООО "МАРС"');
        INSERT INTO decl VALUES ('20260801-20260831', 'data-20260831-structure-20260907.7z', 'N1', '2026-08-01',
                                 'SNICKERS', 1, NULL, NULL);
    """)
    old.close()
    dcon = fsa.connect(path)
    assert [r[1] for r in dcon.execute("PRAGMA table_info(decl)")] == [
        "period", "number", "reg_date", "text", "maker_id", "applicant_id", "codes"]
    assert [r[1] for r in dcon.execute("PRAGMA table_info(decl_archive)")] == ["name", "loaded_at"]
    assert dcon.execute("SELECT name FROM sqlite_master WHERE type = 'index' AND name = 'decl_period'").fetchone() is None
    assert fsa.loaded_archives(dcon) == {"data-20260831-structure-20260907.7z"}
    assert declarations._candidates(dcon, {"snickers"})["snickers"][0].archive == "data-20260831-structure-20260907.7z"


def test_same_name_in_the_same_section_is_reused(con, settings):
    shelf_pair(con, "Snickers", "Марс", "candy-chocolate")
    shelf_pair(con, "Коркунов", "Марс", "candy-chocolate")      # «Коркунов» в декларациях не найден
    shelf_pair(con, "Хрустим", "Марс", "chips")                # другой раздел — тот же «Марс» не доказан
    dcon = mirror(con, settings, ("SNICKERS", ('ООО "МАРС"', "5045016560")))
    declarations.check(con, dcon, settings)
    out = dict(con.execute("SELECT brand_id, outcome FROM maker_check").fetchall())
    assert out == {"snickers": "new", "korkunov": "new_section", "khrustim": "none"}
    shelf_pair(con, "Q", "Марс", "candy-chocolate")
    declarations.check(con, dcon, settings)
    direct = declarations.explain(con, dcon, settings, "q", "марс")
    assert direct["transfer"]["origin"] == "snickers" and "короткий" in direct["direct_reason"]
    impacts = declarations.review(con, 1, number=direct["transfer"]["decl_no"])
    assert {x["brand"] for x in impacts["dependencies"]} == {"snickers", "korkunov", "q"}
    transfer = declarations.explain(con, dcon, settings, "korkunov", "марс")["transfer"]
    assert transfer["origin"] == "snickers" and transfer["roles"] == ["изготовитель"]
    assert declarations.review(con, 5)["соседняя марка"]["sample"][0]["declaration"] == transfer["decl_no"]


def test_missing_transfers_rehearsal_preserves_both_databases(con, settings):
    from brands import db
    from tools.check_transfers import rehearse

    shelf_pair(con, "Snickers", "Марс", "candy-chocolate")
    shelf_pair(con, "Коркунов", "Марс", "candy-chocolate")
    shelf_pair(con, "Хрустим", "Марс", "chips")
    dcon = mirror(con, settings, ("SNICKERS", ('ООО "МАРС"', "5045016560")))
    # Старая сверка оставляла только исход и ИНН. Для второй пары раздел уже другой.
    con.executemany("INSERT INTO maker_check(brand_id,name_norm,outcome,inn,checked_at) "
                    "VALUES (?, 'марс', 'new_section', '5045016560', ?)",
                    [(brand, clock.now_iso()) for brand in ("korkunov", "khrustim")])
    dcon.execute("DROP TABLE decl_revoked")
    before = db.dump_text(con), db.dump_text(dcon)
    result = rehearse(settings)
    assert result["before"] == {"missing_transfer": 2}
    assert result["checked_at"] == {clock.now_iso(): 2}
    assert result["outcomes"] == {"new_section": 1, "none": 1}
    assert result["restored_same_inn"] == 1 and result["after"] == {}
    assert not result["revocations_available"]
    assert (db.dump_text(con), db.dump_text(dcon)) == before
    assert health.check_db(con, settings) == {"missing_transfer": 2}
    dcon.executescript(fsa.MIRROR_SCHEMA)
    dcon.execute("INSERT INTO decl_revoked SELECT period, number FROM decl")
    revoked = rehearse(settings)
    assert revoked["revocations_available"] and revoked["restored_same_inn"] == 0
    assert revoked["outcomes"] == {"none": 2}
    dcon.execute("DELETE FROM decl_archive")
    with pytest.raises(ValueError, match="загрузка выпуска"):
        rehearse(settings)


def test_transfer_requires_overlap_with_the_declaration_sections(con, settings):
    shelf_pair(con, "Snickers", "Марс", "candy-chocolate")
    shelf_pair(con, "Коркунов", "Марс", "personal-hygiene")
    con.execute("INSERT INTO shelf_item SELECT retailer, 'snickers-hygiene', name, brand_raw, manufacturer_raw, "
                "manufacturer_norm, 'personal-hygiene', url, source_id, brand_id, observed_at FROM shelf_item "
                "WHERE brand_id = 'snickers'")
    dcon = mirror(con, settings, ("SNICKERS", ('ООО "МАРС"', "5045016560"), (None, None), "1905901000"))
    declarations.check(con, dcon, settings)
    assert dict(con.execute("SELECT brand_id, outcome FROM maker_check")) == {"snickers": "new", "korkunov": "none"}


def test_legacy_pairs_confirmed_replaced_removed_kept(con, settings):
    legacy(con, "Добрый", "Мултон Партнерс", "ru:7701215046")
    legacy(con, "Пекарня Sofi", "София", "ru:6319217778")
    legacy(con, "Каравай", "Каравай", "ru:5200000110")
    legacy(con, "Rich", "Мултон", "ru:7810249327")
    legacy(con, "Ariel", "Procter & Gamble", "xx:US:20677")
    bread = (None, None), "1905901000"  # ТН ВЭД: хлебобулочные изделия — та же товарная область, что у полки
    dcon = mirror(con, settings,
                  ("Нектар ДОБРЫЙ", ('ООО "МУЛТОН ПАРТНЕРС"', "7701215046")),
                  ("Пекарня Sofi хлеб", ('ООО "СОФИЯ"', "5036177547"), *bread),
                  ("Хлеб Каравай", ('ООО "КАРАВАЙ"', "3801008303"), *bread),
                  ("Батон Каравай", ('ООО "КАРАВАЙ"', "6163156397"), *bread),
                  ("Сок RICH", ('ООО "МУЛТОН ПАРТНЕРС"', "7701215046")),
                  ("Порошок ARIEL", ('ООО "ПРОКТЕР ЭНД ГЭМБЛ"', "7701639976")))
    declarations.check(con, dcon, settings)
    out = {r[0]: (r[1], r[2], r[3]) for r in con.execute("SELECT brand_id, outcome, inn, org_id FROM maker_check")}
    assert out == {"dobryy": ("confirmed", "7701215046", "ru:7701215046"),
                   "pekarnya-sofi": ("replaced", "5036177547", None),
                   "karavay": ("removed", None, None),
                   "rich": ("none", None, None),       # частичное совпадение — не противоречие
                   "ariel": ("none", None, None)}      # российская «дочка» зарубежного юрлица — звено не меняется


def test_common_word_brand_needs_a_single_strict_match(con, settings):
    # Review Focus 3: «Тема» — слово в сотнях деклараций; у новой пары два строгих ИНН — звена нет
    shelf_pair(con, "Тема", "Тема", "dairy-kids")
    dcon = mirror(con, settings, ("Пюре ТЕМА", ('ООО "ТЕМА"', "7700000016")),
                  ("Каша ТЕМА", ('ООО "ТЕМА"', "7700000023")), ("Книга на тему", ('ООО "ДРУГОЕ"', "7700000030")))
    declarations.check(con, dcon, settings)
    assert con.execute("SELECT outcome FROM maker_check").fetchone()[0] == "none"


def test_foreign_maker_without_inn(con, settings):
    shelf_pair(con, "Zuegg", "Zuegg", "jam-honey")
    dcon = mirror(con, settings, ("Джем ZUEGG", ("ZUEGG S.P.A.", None), ('ООО "ЛЕНМИКС"', "7811406773")))
    declarations.check(con, dcon, settings)
    assert tuple(con.execute("SELECT outcome, foreign_name FROM maker_check").fetchone()) == ("foreign", "ZUEGG S.P.A.")


def test_recheck_keeps_the_card_org_and_drops_gone_pairs(con, settings):
    shelf_pair(con, "Snickers", "Марс", "candy-chocolate")
    dcon = mirror(con, settings, ("SNICKERS", ('ООО "МАРС"', "5045016560")))
    declarations.check(con, dcon, settings)
    upsert_ru_org(con, "5045016560")  # юрлицо заводит manufacturers по выписке
    con.execute("UPDATE maker_check SET org_id = 'ru:5045016560'")
    declarations.check(con, dcon, settings)
    assert con.execute("SELECT org_id FROM maker_check").fetchone()[0] == "ru:5045016560"
    con.execute("DELETE FROM shelf_item")
    declarations.check(con, dcon, settings)
    assert con.execute("SELECT COUNT(*) FROM maker_check").fetchone()[0] == 0


@pytest.mark.slow
def test_all_dependent_labels_and_alternatives_are_visible_on_card_and_review(con, settings):
    from brands import export
    from brands.site import build

    for name in ("Snickers", "Коркунов", "Q", "Z"):
        shelf_pair(con, name, "Марс", "candy-chocolate")
    doc = ("SNICKERS", ('ООО "МАРС"', "5045016560"))
    dcon = mirror(con, settings, doc, doc)
    declarations.check(con, dcon, settings)
    result = declarations.review(con, 1, number="ЕАЭС N RU Д-RU.08.2")["dependencies"]
    assert len(result) == 4 and all(r["items"] == 1 and len(r["alternatives"]) == 1 for r in result)
    assert len(declarations.review(con, 1, origin=("snickers", "марс"))["dependencies"]) == 4
    manufacturers.run(con, mars_card(), settings)
    published_edges(con, settings)
    export.run(con, settings)
    build.build(settings.export_dir, settings.site)
    card = (settings.site.out_dir / "brand/korkunov/index.html").read_text(encoding="utf-8")
    assert "такой же этикетке" in card and '/brand/snickers/' in card
    assert "data-20260831-structure-20260907.7z" in card
    assert "Выпуск реестра" in card and "ЕАЭС N RU Д-RU.08.2" in card and "изготовитель" in card


def test_revoked_after_confirmation_and_repeat(con, settings):
    from brands import clock

    shelf_pair(con, "Snickers", "Марс", "candy-chocolate")
    dcon = mirror(con, settings, ("Snickers", ("Марс", "5045016560")))
    declarations.check(con, dcon, settings)
    manufacturers.run(con, mars_card(), settings)
    cid, number = con.execute("SELECT c.id, c.quote FROM claim c JOIN source s ON s.id=c.source_id "
                              "WHERE s.publisher=?", (fsa.PUBLISHER,)).fetchone()
    fsa.load_member(dcon, "data-20260831-structure-20260907.7z",
                    fsa.Member("rds.csv", "20260901-20260930", "2026-09-30"),
                    [fsa.Decl(number, None, "", None, None, None, None, revoked=True)])
    for _ in range(2):
        declarations.check(con, dcon, settings)
    con.execute("INSERT INTO claim_check(claim_id,checked_at,result) VALUES (?,?,'confirmed')", (cid, clock.now_iso()))
    declarations.check(con, dcon, settings)
    assert [r[0] for r in con.execute("SELECT result FROM claim_check WHERE claim_id=? ORDER BY id", (cid,))] == [
        "refuted", "confirmed", "refuted"]


def test_revoked_foreign_match_falls_back_to_another_document(con, settings):
    shelf_pair(con, "Zuegg", "Zuegg", "jam-honey")
    doc = ("ZUEGG", ("Zuegg S.P.A.", None))
    dcon = mirror(con, settings, doc, doc)
    assert declarations.check(con, dcon, settings)["foreign"] == 1
    org = store.upsert_org(con, store.Org("xx:IT:123", "Zuegg S.P.A.", "foreign", country="IT"))
    con.execute("UPDATE maker_check SET org_id=?", (org,))
    sid, number = con.execute("SELECT source_id, decl_no FROM maker_check").fetchone()
    store.add_claim(con, subject="brand:zuegg", relation="manufacturer", obj="org:" + org,
                    source_id=sid, method="parser", quote=number)
    dcon.execute("INSERT INTO decl_revoked VALUES ('202610', ?)", (number,))
    assert declarations.check(con, dcon, settings)["foreign"] == 1
    assert con.execute("SELECT decl_no FROM maker_check").fetchone()[0].endswith(".1")
