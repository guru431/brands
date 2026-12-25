import csv
import io
import shutil
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from brands.persons import find_leaks
from brands.sources import fsa
from samples import PERSON_STRINGS

FIXTURE = Path(__file__).parent / "fixtures" / "fsa" / "rds-sample.csv"


@pytest.mark.parametrize("outcome", ["complete", "consumer_error", "archive_error"])
def test_open_member_closes_the_returned_stream_and_reaps_process(tmp_path, monkeypatch, outcome):
    proc = Mock(stdout=io.BytesIO(b"header\nrow\n"), returncode=2 if outcome == "archive_error" else 0)
    proc.poll.return_value = None if outcome == "consumer_error" else proc.returncode
    proc.wait.return_value = proc.returncode
    monkeypatch.setattr(fsa.subprocess, "Popen", lambda *args, **kwargs: proc)
    stream = None

    def read():
        nonlocal stream
        with fsa.open_member(tmp_path / "sample.7z", "sample.csv") as stream:
            if outcome == "consumer_error":
                raise ValueError("consumer stopped")
            assert stream.read() == "header\nrow\n"

    if outcome == "complete":
        read()
    else:
        with pytest.raises(ValueError if outcome == "consumer_error" else RuntimeError):
            read()
    assert stream.closed and proc.stdout.closed
    assert proc.wait.called
    assert proc.kill.called == (outcome == "consumer_error")


def test_parse_rows_drops_persons_and_invalid():
    with FIXTURE.open(encoding="utf-8-sig", newline="") as fh:
        rows = list(fsa.parse_rows(fh))
    assert [r.number for r in rows] == ["ЕАЭС N RU Д-RU.1", "ЕАЭС N RU Д-RU.2", "ЕАЭС N RU Д-RU.5"]
    mars, orbit, loreal = rows
    assert (mars.maker_inn, mars.applicant_inn) == ("5045016560", "5045016560")
    assert "<ИНН>" in mars.text and "123456789012" not in mars.text
    assert orbit.applicant_name is None and orbit.maker_inn is None
    assert orbit.maker_name == "Mars Wrigley Confectionery UK Limited"
    assert loreal.maker_name is None and loreal.text.startswith("L'Oréal Paris; Garnier ; ")
    assert find_leaks([repr(rows)], PERSON_STRINGS) == []


HEADER = ("Номер ДС;Дата рег;Статус;Тип заявителя;Заявитель;ИНН Заявителя;Тип изготовителя;Изготовитель;"
          "ИНН производителя;Торговая марка;Полное наименование\n")


def rows_of(*lines: str) -> list[fsa.Decl]:
    return list(fsa.parse_rows(io.StringIO(HEADER + "".join(line + "\n" for line in lines), newline="")))


def test_foreign_side_without_inn_and_legal_type_needs_a_company_form():
    # «Иностранное лицо» без ИНН (так выпуски пишут и зарубежную фирму, и человека) или тип не указан: «John Smith» может
    # быть человеком — название не берётся; «Zuegg S.p.A.» — юрлицо; «Юридическое лицо» без ИНН берётся и без формы
    person, untyped, company, typed = rows_of(
        'N1;2026-08-01;Действует;Юридическое лицо;ООО "ВВОЗ";7700000001;Иностранное лицо;John Smith;;;Джем',
        'N2;2026-08-01;Действует;Юридическое лицо;ООО "ВВОЗ";7700000001;;Джон Смит;;;Джем',
        'N3;2026-08-01;Действует;Юридическое лицо;ООО "ВВОЗ";7700000001;Иностранное лицо;Zuegg S.p.A.;;;Джем',
        'N4;2026-08-01;Действует;Юридическое лицо;ООО "ВВОЗ";7700000001;Юридическое лицо;Zuegg;;;Джем')
    assert person.maker_name is None and untyped.maker_name is None
    assert company.maker_name == "Zuegg S.p.A." and typed.maker_name == "Zuegg"


def test_product_codes_are_kept_when_the_column_is_there():
    text = HEADER.replace("\n", ";Коды ОКПД2 / ТНВЭД\n") + (
        'N1;2026-08-01;Действует;Юридическое лицо;ООО "МАРС";5045016560;;;;;Шоколад;"1806 31 000 0; 1905"\n')
    (row,) = fsa.parse_rows(io.StringIO(text, newline=""))
    assert row.codes == "1806310000;1905"
    assert rows_of('N2;2026-08-01;Действует;Юридическое лицо;ООО "МАРС";5045016560;;;;;Шоколад')[0].codes is None


def test_twelve_digit_numbers_in_names_are_masked():
    # казахстанские товарищества пишут БИН в названии; 12 цифр — и у ИИН человека: в зеркало число не идёт
    (row,) = rows_of('N1;2026-08-01;Действует;Юридическое лицо;Товарищество с ограниченной ответственностью «Казына». '
                     'Бизнес-идентификационный номер 123456789012;;;;;;Джем')
    assert row.applicant_name.endswith("номер <ИНН>") and find_leaks([repr(row)]) == []


def old_row(sep: str, number: str, status: str, applicant: tuple[str, str, str], maker: tuple[str, str, str],
            product: str = "Шоколад SNICKERS", info: str = "масса 50 г") -> str:
    """Строка старого формата (structure-20190917.csv): applicant и maker — (вид лица, ИНН, название)."""
    values = dict.fromkeys(fsa.OLD_FIELDS, "null")
    values.update(id_decl="1", reg_number=number, decl_status=status, date_beginning="2022-04-05", product_name=product,
                  asproduct_info=info, applicant_type="Изготовитель", person_applicant_type=applicant[0],
                  applicant_inn=applicant[1], applicant_name=applicant[2], manufacturer_type=maker[0],
                  manufacturer_inn=maker[1], manufacturer_name=maker[2])
    buf = io.StringIO()
    csv.writer(buf, delimiter=sep, lineterminator="\n").writerow(values.values())
    return buf.getvalue()


def test_old_format_with_and_without_header_is_read_like_the_current_one():
    # архив за 2022 год: апрель — сентябрь через «|» с английской шапкой, октябрь через запятую без шапки
    mars = ("Юридическое лицо", "5045016560", 'ООО "МАРС"')
    for sep, header in (("|", True), (",", False)):
        text = ("|".join(fsa.OLD_FIELDS) + "\n" if header else "") + "".join([
            old_row(sep, "N1", "Действует", mars, mars),
            old_row(sep, "N2", "Действует", ("Индивидуальный предприниматель", "770000000001", "Иванов Иван Иванович"),
                    ("Иностранное лицо", "null", "John Smith")),
            old_row(sep, "N3", "Недействителен", mars, mars)])
        rows = list(fsa.parse_rows(io.StringIO(text, newline="")))
        assert [r.number for r in rows] == ["N1"]
        assert (rows[0].maker_inn, rows[0].reg_date, rows[0].text) == ("5045016560", "2022-04-05",
                                                                         " ; Шоколад SNICKERS масса 50 г")
        assert find_leaks([repr(rows)], PERSON_STRINGS + ["John Smith"]) == []


def test_csv_without_a_needed_column_is_a_format_error():
    with pytest.raises(fsa.FormatError):
        list(fsa.parse_rows(io.StringIO(HEADER.replace("ИНН производителя", "ИНН изготовителя"), newline="")))


def test_period_and_archive_names():
    assert fsa.period_of("rds20221101-20221130.csv") == fsa.period_of("rds_20221101-20221130.csv") == "20221101-20221130"
    assert fsa.period_of("rds_20260801_20260831.csv") == "20260801-20260831"
    html = '<a href="/opendata/7736638268-rds/data-20260831-structure-20260907.7z">x</a> data-20221231-structure-20250701.7z'
    assert fsa.archive_names(html) == ["data-20221231-structure-20250701.7z", "data-20260831-structure-20260907.7z"]
    assert fsa.archive_date("data-20260831-structure-20260907.7z") == "2026-08-31"


@pytest.mark.slow
def test_members_and_open_member_read_a_real_7z(tmp_path):
    """Нужен 7z: архив из фикстуры — список файлов и чтение без распаковки на диск."""
    archive = tmp_path / "data-20260831-structure-20260907.7z"
    sample = tmp_path / "rds-20260801-20260831.csv"
    shutil.copyfile(FIXTURE, sample)
    subprocess.run(["7z", "a", str(archive), str(sample)], check=True, capture_output=True, timeout=20)
    (member,) = fsa.members(archive)
    assert member.name == sample.name and member.period == "20260801-20260831" and member.modified
    with fsa.open_member(archive, member.name) as fh:
        assert len(list(fsa.parse_rows(fh))) == 3
    assert fh.closed


def test_active_and_revoked_numbers_filtered_before_storage():
    rows = HEADER + "123456789012;;Действует;;;;;ООО Завод;5045016560;Марка;Товар\n" + (
        "ИП Тест;;Недействительна;;;;;;;;\nДС-1;;Недействительна;;;;;;;;\n")
    result = list(fsa.parse_rows(io.StringIO(rows), include_revoked=True))
    assert [(r.number, r.revoked) for r in result] == [("ДС-1", True)]


@pytest.mark.parametrize("name", ["-x", "@list", "../r.csv", "a\\b.csv", "?.csv", "x\n.csv"])
def test_unsafe_7z_member_fails_before_launch(tmp_path, name):
    with pytest.raises(fsa.FormatError), fsa.open_member(tmp_path / "x.7z", name):
        pytest.fail("unreachable")
