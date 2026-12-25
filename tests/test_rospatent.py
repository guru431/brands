import csv

import pytest

from brands import db, store
from brands.http import Fetched
from brands.persons import find_leaks
from brands.sources import rospatent
from samples import PERSON_STRINGS, ROSPATENT_ROWS, rospatent_csv

PASSPORT = ('<a href="https://rospatent.gov.ru/opendata/7730176088-tz/data-20260902-structure-20180828.csv">a</a>'
            '<a href="https://rospatent.gov.ru/opendata/7730176088-tz/data-20261002-structure-20180828.csv">b</a>')


def write(tmp_path, text, name="tz.csv"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_parse_rows(tmp_path):
    rows = {r.reg_no: r for r in rospatent.iter_rows(write(tmp_path, rospatent_csv()))}
    multon = rows["999001"]
    assert multon.holder_inn == "7701215046" and multon.reg_date == "2020-01-15" and multon.actual
    assert multon.card_url.startswith("https://www1.fips.ru/")
    assert rows["999002"].holder_is_person and rows["999002"].holder_name is None and rows["999002"].holder_inn is None
    assert not rows["999003"].holder_is_person and rows["999003"].holder_country == "CH"
    assert rows["999004"].holder_is_person and rows["999004"].holder_name is None
    assert not rows["999005"].actual


def test_malformed_ogrn_is_dropped():
    # В выпуске 20261002 у ООО с верным ИНН записан ОГРН из 12 цифр — по форме это ИНН физлица.
    row = rospatent.parse_row({**ROSPATENT_ROWS[0], "right holder ogrn": "100000000001"})
    assert row.holder_inn == "7701215046" and row.holder_ogrn is None


def test_load_keeps_no_persons_and_marks_missing_rows_inactive(con, tmp_path):
    counts = rospatent.load(con, write(tmp_path, rospatent_csv()), "20261002")
    assert counts == {"rows": 5, "persons": 2}
    assert find_leaks(db.dump_text(con), forbidden=PERSON_STRINGS) == []
    rospatent.load(con, write(tmp_path, rospatent_csv(ROSPATENT_ROWS[2:]), "b.csv"), "20261102")
    assert con.execute("SELECT actual FROM tm_registry WHERE reg_no = '999001'").fetchone()[0] == 0


def test_latest_csv_url():
    url, version = rospatent.latest_csv_url(PASSPORT)
    assert version == "20261002" and url.endswith("data-20261002-structure-20180828.csv")


class FakeHttp:
    def __init__(self):
        self.downloads = 0

    def get(self, url, **kwargs):
        return Fetched(url, 200, PASSPORT.encode(), "text/html; charset=utf-8", "2026-10-08T12:00:00+00:00", False)

    def download(self, url, dest):
        self.downloads += 1
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(rospatent_csv(), encoding="utf-8")
        return dest


def test_update_downloads_once_per_version(con, tmp_path):
    http = FakeHttp()
    first = rospatent.update(con, http, tmp_path / "cache")
    second = rospatent.update(con, http, tmp_path / "cache")
    assert first["rows"] == 5 and second == {"version": "20261002", "skipped": 1}
    assert http.downloads == 1
    assert rospatent.dataset_source_id(con) > 0
    assert not list((tmp_path / "cache" / "rospatent").glob("*.csv"))


def test_older_passport_does_not_download_the_registry(con, tmp_path):
    http = FakeHttp()
    store.meta_set(con, "rospatent_version", "20261102")
    assert rospatent.update(con, http, tmp_path / "cache") == {"version": "20261002", "skipped": 1}
    assert http.downloads == 0
    assert store.meta_get(con, "rospatent_version") == "20261102"


@pytest.mark.parametrize("broken", ["empty", "truncated"])
def test_incomplete_release_preserves_previous_snapshot(con, tmp_path, broken):
    former = rospatent_csv()
    rospatent.load(con, write(tmp_path, former), "20260902")
    before = db.dump_text(con)
    text = former.splitlines()[0] + "\n" if broken == "empty" else former + '\n"unfinished'
    with pytest.raises((ValueError, csv.Error)):
        rospatent.load(con, write(tmp_path, text, "new.csv"), "20261002", batch=1)
    assert db.dump_text(con) == before


def test_foreign_people_and_mixed_numbers():
    for name, country, inn in (("ИП Иванов Foods", "BY", ""), ("Глава КФХ Иванов", "RU", "1234567890"),
                               ("Ivanov Group", "ru", ""), ("Ivanov Group", "KZ", "БИН 123456789012")):
        row = rospatent.parse_row({**ROSPATENT_ROWS[0], "right holder name": name, "right holder inn": inn,
                                   "right holder country code": country})
        assert row.holder_is_person and not find_leaks([str(row)], ["Иванов", "Ivanov"])
    row = rospatent.parse_row({**ROSPATENT_ROWS[0], "right holder name": "Foods 123456789012",
                               "right holder country code": "kz", "right holder inn": "", "publication URL": "/123456789012"})
    assert row.holder_country == "KZ" and not find_leaks([str(row)])


def test_existing_registry_is_scrubbed_idempotently(con, tmp_path):
    rospatent.load(con, write(tmp_path, rospatent_csv()), "20261002")
    con.execute("UPDATE tm_registry SET holder_name = 'КФХ Тестов' WHERE reg_no='999001'")
    assert rospatent.scrub_holders(con) == 1
    assert rospatent.scrub_holders(con) == 0
    assert not find_leaks(db.dump_text(con), ["Тестов"])
    assert con.execute("SELECT COUNT(*) FROM tm_registry").fetchone()[0] == 5
