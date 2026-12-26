from brands import clock, store
from brands.http import FetchError
from brands.sources.gleif import API, Gleif, LeiRecord, Parent
from brands.steps import foreign
from fakes import FakeGleif, mock_http
from samples import LEI_AG, LEI_BV

BV = LeiRecord(LEI_BV, "Coca-Cola HBC Holdings B.V.", "NL", "58229906")
AG = LeiRecord(LEI_AG, "Coca-Cola HBC AG", "CH", "CHE-000.000.001")


def nl_org(con):
    return store.upsert_org(con, store.Org(id="xx:NL:58229906", name="КОКА-КОЛА ЭЙЧБИСИ ХОЛДИНГС Б.В.",
                                           kind="foreign", country="NL", reg_no="58229906"))


def ends(con, subject):
    return [r[0] for r in con.execute("SELECT object FROM claim WHERE subject = ? AND relation = 'chain_end'",
                                      (subject,))]


def test_parent_chain_to_untraced_top(con, settings):
    nl_org(con)
    fake = FakeGleif(records={("58229906", "NL"): BV},
                     parents={LEI_BV: Parent(AG, None), LEI_AG: Parent(None, "NON_CONSOLIDATING")})
    counts = foreign.run(con, fake, settings)
    assert counts == {"checked": 2, "found": 1, "parents": 1, "errors": 0}
    owner = con.execute("SELECT object FROM claim WHERE subject = 'org:xx:NL:58229906' AND relation = 'owner'")
    assert [r[0] for r in owner] == ["org:xx:CH:CHE-000.000.001"]
    assert ends(con, "org:xx:CH:CHE-000.000.001") == ["end:foreign_untraced"]
    assert con.execute("SELECT lei, name_en FROM org WHERE id = 'xx:NL:58229906'").fetchone()["lei"] == LEI_BV


def test_fresh_parent_is_linked_without_rechecking_its_chain(con, settings):
    child = nl_org(con)
    parent = foreign.org_for_record(con, AG)
    checked_at = clock.days_ago_iso(1)
    con.execute("UPDATE org SET owners_checked_at = ? WHERE id = ?", (checked_at, parent))
    fake = FakeGleif(records={("58229906", "NL"): BV}, parents={LEI_BV: Parent(AG, None)})

    assert foreign.run(con, fake, settings) == {"checked": 1, "found": 1, "parents": 1, "errors": 0}
    owner = con.execute("SELECT object FROM claim WHERE subject = ? AND relation = 'owner'", (f"org:{child}",))
    assert owner.fetchone()[0] == f"org:{parent}"
    assert con.execute("SELECT owners_checked_at FROM org WHERE id = ?", (parent,)).fetchone()[0] == checked_at


def test_natural_persons_reason_ends_with_persons(con, settings):
    nl_org(con)
    fake = FakeGleif(records={("58229906", "NL"): BV}, parents={LEI_BV: Parent(None, "NATURAL_PERSONS")})
    foreign.run(con, fake, settings)
    assert ends(con, "org:xx:NL:58229906") == ["end:persons"]


def test_sole_proprietor_parent_ends_with_persons_and_no_name_is_stored(con, settings):
    # родитель — запись SOLE_PROPRIETOR: это человек, его имя в org не пишется, цепочка кончается на физлицах
    nl_org(con)
    person = LeiRecord("SYNTHLEI0000000PERS2", "Hans Muster", "DE", None, category="SOLE_PROPRIETOR")
    fake = FakeGleif(records={("58229906", "NL"): BV}, parents={LEI_BV: Parent(person, None)})
    foreign.run(con, fake, settings)
    assert ends(con, "org:xx:NL:58229906") == ["end:persons"]
    assert con.execute("SELECT COUNT(*) FROM org WHERE name LIKE '%Muster%' OR lei = ?", (person.lei,)).fetchone()[0] == 0


def test_no_known_person_is_untraced_not_persons(con, settings):
    # NO_KNOWN_PERSON в GLEIF — контролирующего лица нет (распылённый капитал), а не «владельцы — физлица».
    nl_org(con)
    fake = FakeGleif(records={("58229906", "NL"): BV}, parents={LEI_BV: Parent(None, "NO_KNOWN_PERSON")})
    foreign.run(con, fake, settings)
    assert ends(con, "org:xx:NL:58229906") == ["end:foreign_untraced"]


def test_not_found_is_untraced(con, settings):
    nl_org(con)
    foreign.run(con, FakeGleif(), settings)
    assert ends(con, "org:xx:NL:58229906") == ["end:foreign_untraced"]


def test_first_found_lei_stores_the_latin_name(con, settings):
    # юридическое название бывает на языке страны: в name_en — латинское, как у юрлица из org_for_record
    nl_org(con)
    kr = LeiRecord(LEI_BV, "롯데칠성음료(주)", "NL", "58229906",
                   names=("롯데칠성음료(주)", "LOTTE CHILSUNG BEVERAGE Co., Ltd."))
    foreign.run(con, FakeGleif(records={("58229906", "NL"): kr}), settings)
    name_en = con.execute("SELECT name_en FROM org WHERE id = 'xx:NL:58229906'").fetchone()[0]
    assert name_en == "LOTTE CHILSUNG BEVERAGE Co., Ltd."


def test_broken_gleif_record_of_one_org_does_not_stop_the_queue(con, settings):
    # испорченный ответ по одному юрлицу (родитель без LEI и номера — StoreError) ронял весь шаг: остальные юрлица
    # очереди за прогон не проверялись
    nl_org(con)
    store.upsert_org(con, store.Org(id="xx:NL:2", name="Second B.V.", kind="foreign", country="NL", reg_no="2"))
    broken = LeiRecord("", "", None, None)
    fake = FakeGleif(records={("58229906", "NL"): BV}, parents={LEI_BV: Parent(broken, None)})
    counts = foreign.run(con, fake, settings)
    assert counts["errors"] == 1 and counts["checked"] == 1
    assert con.execute("SELECT count(owners_checked_at) FROM org").fetchone()[0] == 2
    assert con.execute("SELECT lei FROM org WHERE id = 'xx:NL:58229906'").fetchone()[0] is None
    assert con.execute("SELECT COUNT(*) FROM claim WHERE subject = 'org:xx:NL:58229906'").fetchone()[0] == 0


def test_invalid_gleif_record_frees_the_next_runs_quota(con, settings, tmp_path):
    child = nl_org(con)
    invalid = Gleif(mock_http(tmp_path, {f"{API}/lei-records?": (200, b'{"data":[{"id":"bad"}]}', "application/json")}))
    assert foreign.run(con, invalid, settings, max_orgs=1)["errors"] == 1
    assert con.execute("SELECT owners_checked_at FROM org WHERE id = ?", (child,)).fetchone()[0] == clock.now_iso()
    store.upsert_org(con, store.Org(id="xx:NL:2", name="Second B.V.", kind="foreign", country="NL", reg_no="2"))
    assert foreign.run(con, FakeGleif(), settings, max_orgs=1)["checked"] == 1
    assert ends(con, "org:xx:NL:2") == ["end:foreign_untraced"] and not ends(con, f"org:{child}")


def test_max_orgs_per_run(con, settings):
    nl_org(con)
    store.upsert_org(con, store.Org(id="xx:NL:2", name="Second B.V.", kind="foreign", country="NL", reg_no="2"))
    assert foreign.run(con, FakeGleif(), settings, max_orgs=1)["checked"] == 1


def test_max_orgs_counts_failed_requests(con, settings):
    # GLEIF недоступен: ошибки не двигали счётчик checked, и за запуск запрашивалась вся очередь
    nl_org(con)
    store.upsert_org(con, store.Org(id="xx:NL:2", name="Second B.V.", kind="foreign", country="NL", reg_no="2"))

    class Down(FakeGleif):
        def find(self, **kw):
            self.searched.append(kw["reg_no"])
            raise FetchError("GLEIF: HTTP 503")

    gleif = Down()
    assert foreign.run(con, gleif, settings, max_orgs=1) == {"checked": 0, "found": 0, "parents": 0, "errors": 1}
    assert len(gleif.searched) == 1
    assert con.execute("SELECT count(owners_checked_at) FROM org").fetchone()[0] == 0


def test_registry_and_gleif_spell_one_number_in_different_alphabets(con, settings):
    # кипрский номер: GLEIF пишет «ΗΕ…» греческими буквами, ЕГРЮЛ — «НЕ …» кириллицей; новый id — латиницей
    greek, cyrillic = "ΗΕ243380", "НЕ 243380"
    assert store.foreign_org_id(country="CY", reg_no=greek) == store.foreign_org_id(country="CY", reg_no=cyrillic) \
        == "xx:CY:HE243380"
    # юрлицо из выписки ЕГРЮЛ, заведённое до этой правки: id с кириллицей остаётся, запись GLEIF его узнаёт
    store.upsert_org(con, store.Org(id="xx:CY:НЕ243380", name="ГРОУСВЭЙ ИНВЕСТМЕНТС ЛИМИТЕД", kind="foreign",
                                    country="CY", reg_no=cyrillic))
    record = LeiRecord("SYNTHLEI0000000CY001", "Growthway Investments Limited", "CY", greek)
    assert foreign.org_for_record(con, record) == "xx:CY:НЕ243380"
    row = con.execute("SELECT name, name_en, lei FROM org WHERE kind = 'foreign'").fetchall()
    assert [tuple(r) for r in row] == [("ГРОУСВЭЙ ИНВЕСТМЕНТС ЛИМИТЕД", "Growthway Investments Limited",
                                         "SYNTHLEI0000000CY001")]


def test_parent_with_known_lei_is_reused(con, settings):
    nl_org(con)
    store.upsert_org(con, store.Org(id="xx:CH:OLD", name="Кока-Кола ЭйчБиСи АГ", kind="foreign", country="CH",
                                    lei=LEI_AG))
    fake = FakeGleif(records={("58229906", "NL"): BV}, parents={LEI_BV: Parent(AG, None)})
    foreign.run(con, fake, settings)
    owner = con.execute("SELECT object FROM claim WHERE relation = 'owner'").fetchone()[0]
    assert owner == "org:xx:CH:OLD"
    assert con.execute("SELECT COUNT(*) FROM org WHERE kind = 'foreign'").fetchone()[0] == 2
