from brands import db, store
from brands.persons import find_leaks
from brands.steps import owners
from fakes import FakeEgrul
from samples import PERSON_STRINGS, SOLE_RU, egrul_fixture, egrul_owned_by, egrul_sole_shareholder, egrul_text


def org(con, inn):
    return store.upsert_org(con, store.Org(id=store.ru_org_id(inn), name=inn, kind="ru", country="RU", inn=inn))


def claims(con, subject):
    rows = con.execute("SELECT relation, object, share_exact FROM claim WHERE subject = ?", (subject,))
    return sorted(tuple(r) for r in rows)


def test_foreign_founder(con, settings):
    org(con, "7701215046")
    owners.run(con, FakeEgrul(companies={"7701215046": egrul_fixture("multon-partners")}), settings)
    assert claims(con, "org:ru:7701215046") == [("owner", "org:xx:NL:58229906", 100.0)]
    nl = con.execute("SELECT kind, country, reg_no FROM org WHERE id = 'xx:NL:58229906'").fetchone()
    assert tuple(nl) == ("foreign", "NL", "58229906")
    me = con.execute("SELECT name, okved, owners_checked_at FROM org WHERE id = 'ru:7701215046'").fetchone()
    assert tuple(me) == ('ООО "МУЛТОН ПАРТНЕРС"', "11.07.2", "2026-10-08T12:00:00+00:00")


def test_walks_up_to_joint_stock_company(con, settings):
    org(con, "7802849641")
    fake = FakeEgrul(companies={"7802849641": egrul_fixture("baltika"), "7802956097": egrul_fixture("vg-invest")})
    assert owners.run(con, fake, settings)["checked"] == 2
    assert claims(con, "org:ru:7802849641") == [("owner", "org:ru:7802956097", 100.0)]
    assert claims(con, "org:ru:7802956097") == [("chain_end", "end:ao_not_disclosed", None)]


def test_sole_shareholder_is_the_owner_and_english_name_is_kept(con, settings):
    org(con, "3800000220")
    owners.run(con, FakeEgrul(companies={"3800000220": egrul_sole_shareholder(SOLE_RU)}), settings, max_orgs=1)
    assert claims(con, "org:ru:3800000220") == [("owner", "org:ru:7706697347", 100.0)]  # не конец цепочки
    me = con.execute("SELECT opf_code, name_en FROM org WHERE id = 'ru:3800000220'").fetchone()
    assert tuple(me) == ("12267", "IRKUTSKENERGO JSC")


def test_max_orgs_counts_failed_requests(con, settings):
    # ошибки ЕГРЮЛ не двигали счётчик checked: max_orgs не ограничивал запросы по сбойным ИНН
    org(con, "5000000001")
    org(con, "5000000002")
    egrul = FakeEgrul()
    assert owners.run(con, egrul, settings, max_orgs=1) == {"checked": 0, "errors": 1, "stopped": 0}
    assert len(egrul.calls) == 1


def test_joint_stock_company_with_form_inside_name_is_not_disclosed(con, settings):
    org(con, "5000000001")
    text = egrul_text("5000000001", "ИРКУТСКОЕ АКЦИОНЕРНОЕ ОБЩЕСТВО ЭНЕРГЕТИКИ И ЭЛЕКТРИФИКАЦИИ", 'АО "ТЕСТ"',
                      register_holder=True)
    owners.run(con, FakeEgrul(companies={"5000000001": text}), settings)
    assert claims(con, "org:ru:5000000001") == [("chain_end", "end:ao_not_disclosed", None)]


def test_persons_are_aggregated_without_storing_them(con, settings):
    org(con, "5000000001")
    text = egrul_text("5000000001", 'АКЦИОНЕРНОЕ ОБЩЕСТВО "ТЕСТ"', 'АО "ТЕСТ"',
                      participants=[("person", "Петров Пётр Петрович", "500000000001", 40),
                                    ("ru", "5000000002", "1000000000003", 'ООО "РОДИТЕЛЬ"', 60)])
    owners.run(con, FakeEgrul(companies={"5000000001": text}), settings)
    assert claims(con, "org:ru:5000000001") == [("chain_end", "end:persons", 40.0),
                                                ("owner", "org:ru:5000000002", 60.0)]
    assert find_leaks(db.dump_text(con), PERSON_STRINGS) == []
    copies = [p.read_text(encoding="utf-8") for p in (settings.cache_dir / "copies").rglob("*.bin")]
    assert copies and find_leaks(copies, PERSON_STRINGS) == []


def test_person_owner_from_real_extract(con, settings):
    org(con, "1102062110")
    owners.run(con, FakeEgrul(companies={"1102062110": egrul_fixture("person-owner")}), settings)
    assert claims(con, "org:ru:1102062110") == [("chain_end", "end:persons", 100.0)]
    assert find_leaks(db.dump_text(con), ["ИВАНОВ"]) == []


def test_restricted_state_and_public(con, settings):
    for inn in ("5000000006", "7702352454", "2309085638"):
        org(con, inn)
    restricted = egrul_text("5000000006", 'ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ "СКРЫТОЕ"', 'ООО "СКРЫТОЕ"',
                            restricted=True)
    fake = FakeEgrul(companies={"5000000006": restricted, "7702352454": egrul_fixture("state-owner"),
                                "2309085638": egrul_fixture("magnit-pao")})
    owners.run(con, fake, settings)
    assert claims(con, "org:ru:5000000006") == [("chain_end", "end:access_restricted", None)]
    assert claims(con, "org:ru:7702352454") == [("chain_end", "end:state", None)]
    assert claims(con, "org:ru:2309085638") == [("chain_end", "end:public_company", None)]


def test_unknown_country_does_not_break(con, settings):
    org(con, "5000000201")
    text = egrul_text("5000000201", 'ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ "Ю201"', 'ООО "Ю201"',
                      participants=[("foreign", "ОФШОР ЛТД", "Земля Санникова", "777", 100)])
    owners.run(con, FakeEgrul(companies={"5000000201": text}), settings)
    row = con.execute("SELECT id, country, country_raw FROM org WHERE kind = 'foreign'").fetchone()
    assert tuple(row) == ("xx:ZZ:777", None, "Земля Санникова")


def test_foreign_founder_known_from_gleif_under_greek_letters_is_reused(con, settings):
    # компания пришла из GLEIF с номером греческими буквами («ΗΕ…»), выписка ЕГРЮЛ пишет его кириллицей («НЕ …»):
    # это одно юрлицо, а не два с одним LEI
    store.upsert_org(con, store.Org(id="xx:CY:ΗΕ243380", name="Growthway Investments Limited", kind="foreign",
                                    country="CY", reg_no="ΗΕ243380", lei="SYNTHLEI0000000CY001"))
    org(con, "5000000201")
    text = egrul_text("5000000201", 'ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ "Ю201"', 'ООО "Ю201"',
                      participants=[("foreign", "ГРОУСВЭЙ ИНВЕСТМЕНТС ЛИМИТЕД", "Кипр", "НЕ 243380", 100)])
    owners.run(con, FakeEgrul(companies={"5000000201": text}), settings)
    assert claims(con, "org:ru:5000000201") == [("owner", "org:xx:CY:ΗΕ243380", 100.0)]
    assert con.execute("SELECT COUNT(*) FROM org WHERE kind = 'foreign'").fetchone()[0] == 1


def test_ownership_cycle_terminates(con, settings):
    org(con, "5000000101")
    fake = FakeEgrul(companies={"5000000101": egrul_owned_by("5000000101", "5000000102"),
                                "5000000102": egrul_owned_by("5000000102", "5000000101")})
    assert owners.run(con, fake, settings)["checked"] == 2


def test_broken_extract_does_not_block_the_queue(con, settings):
    org(con, "5000000301")
    org(con, "7701215046")
    fake = FakeEgrul(companies={"5000000301": "мусор вместо выписки", "7701215046": egrul_fixture("multon-partners")})
    counts = owners.run(con, fake, settings)
    assert counts["errors"] == 1 and counts["checked"] == 1
    assert owners.run(con, fake, settings)["errors"] == 0  # сломанная запись отложена, а не повторяется каждую ночь


def test_egrul_error_is_retried_after_a_week_not_nightly(con, settings):
    org(con, "5000000401")
    fake = FakeEgrul()  # ИНН нет в ЕГРЮЛ — EgrulError
    assert owners.run(con, fake, settings)["errors"] == 1
    assert owners.run(con, fake, settings)["errors"] == 0
    assert len(fake.calls) == 1


def test_service_failure_keeps_owners_due(con, settings, tmp_path):
    import httpx

    from brands.http import Http
    from brands.sources.egrul import Egrul

    org(con, "7701215046")
    http = Http(tmp_path / "cache", {"default": 0.0}, transport=httpx.MockTransport(
        lambda request: httpx.Response(500 if request.method == "POST" else 404)), sleep=lambda s: None)
    client = Egrul(http)
    assert owners.run(con, client, settings)["errors"] == 1
    assert con.execute("SELECT owners_checked_at FROM org").fetchone()[0] is None


def test_captcha_stops_and_fresh_orgs_are_skipped(con, settings):
    org(con, "7701215046")
    assert owners.run(con, FakeEgrul(limit_after=0), settings)["stopped"] == 1
    fake = FakeEgrul(companies={"7701215046": egrul_fixture("multon-partners")})
    owners.run(con, fake, settings)
    assert owners.run(con, fake, settings)["checked"] == 0  # проверено сегодня — повторно не нужно


def test_unchanged_extract_does_not_add_a_source(con, settings):
    org(con, "7701215046")
    fake = FakeEgrul(companies={"7701215046": egrul_fixture("multon-partners")})
    owners.run(con, fake, settings)
    con.execute("UPDATE org SET owners_checked_at = NULL")
    owners.run(con, fake, settings)
    assert con.execute("SELECT COUNT(*) FROM source WHERE publisher = 'egrul'").fetchone()[0] == 1


def test_old_minority_and_self_stake_without_control_are_not_current(con, settings):
    from brands.steps import girbo

    org(con, "5000000001")
    text = egrul_text("5000000001", 'АКЦИОНЕРНОЕ ОБЩЕСТВО "ТЕСТ"', 'АО "ТЕСТ"', register_holder=True,
                      participants=[("ru", "5000000002", "1000000000003", "ООО Доля", 30),
                                    ("ru", "5000000001", "1000000000001", "АО Тест", 60)])
    owners.run(con, FakeEgrul(companies={"5000000001": text}), settings)
    assert claims(con, "org:ru:5000000001") == [("chain_end", "end:ao_not_disclosed", None)]
    assert [r["inn"] for r in girbo.target_orgs(con)] == ["5000000001"]
