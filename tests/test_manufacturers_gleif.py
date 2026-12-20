"""Шаг manufacturers: зарубежный производитель — запись GLEIF по названию из декларации (исход сверки foreign)."""
import dataclasses
import datetime as dt

from brands import clock, store
from brands.norm import match_key, org_query
from brands.sources.gleif import LeiRecord, Parent
from brands.steps import foreign, manufacturers
from fakes import FakeEgrul, FakeGleif
from samples import declare_pair, record, shelf_pair

TCCC_US = record("UWJKFUJFZ02DKWI3RY53", "THE COCA-COLA COMPANY", "US", "88529")
TCCC_AU = record("8945007BLGJ517U74C54", "The Coca-Cola Company", "AU", "90641933027", lei_status="LAPSED")
TCCC_TRUST = record("549300Z7BL7FW8J5BL73", "The Coca-Cola Company Master Retirement Trust", "US", None)
LOTTE_KR = record("9884007VHCK33CNXZA95", "롯데칠성음료(주)", "KR", "214-81-07770",
                  other=("LOTTE CHILSUNG BEVERAGE Co., Ltd.",), lei_status="LAPSED")


def foreign_pair(con, raw: str, *brands: str, category: str = "soda") -> None:
    """Бренды на полке с производителем raw; сверка с реестром нашла raw среди изготовителей без ИНН (исход foreign)."""
    for name in brands:
        declare_pair(con, shelf_pair(con, name, raw, category), raw, outcome="foreign", foreign_name=raw)


def foreign_orgs(con) -> int:
    return con.execute("SELECT COUNT(*) FROM org WHERE kind = 'foreign'").fetchone()[0]


def test_foreign_label_maker_is_found_in_gleif(con, settings):
    foreign_pair(con, "The Coca-Cola Company", "Coca-Cola", "BonAqua")
    gleif = FakeGleif(searches={"The Coca-Cola Company": [TCCC_AU, TCCC_US, TCCC_TRUST]})
    counts = manufacturers.run(con, FakeEgrul(), settings, gleif=gleif)
    # австралийская — LEI просрочен при выданном у американской; траст — другое название: запись одна
    assert counts["foreign"] == 1 and gleif.searched == ["The Coca-Cola Company"]
    org = con.execute("SELECT kind, lei, name FROM org WHERE id = 'xx:US:88529'").fetchone()
    assert tuple(org) == ("foreign", "UWJKFUJFZ02DKWI3RY53", "THE COCA-COLA COMPANY")
    claims = con.execute("SELECT subject, object FROM claim WHERE relation = 'manufacturer' ORDER BY 1").fetchall()
    assert [tuple(c) for c in claims] == [("brand:bonaqua", "org:xx:US:88529"), ("brand:coca-cola", "org:xx:US:88529")]


def test_lapsed_lei_counts_only_without_issued_and_latin_name_is_kept(con, settings):
    foreign_pair(con, "Lotte Chilsung Beverage", "Chupa Chups")
    gleif = FakeGleif(searches={"Lotte Chilsung Beverage": [LOTTE_KR]})
    assert manufacturers.run(con, FakeEgrul(), settings, gleif=gleif)["foreign"] == 1
    org = con.execute("SELECT id, name, name_en FROM org WHERE lei = ?", (LOTTE_KR.lei,)).fetchone()
    assert tuple(org) == ("xx:KR:214-81-07770", "LOTTE CHILSUNG BEVERAGE Co., Ltd.", "LOTTE CHILSUNG BEVERAGE Co., Ltd.")


def test_sole_proprietor_is_not_a_candidate(con, settings):
    # имя человека из записи SOLE_PROPRIETOR не должно стать юрлицом в базе и на сайте (физлица не хранятся)
    foreign_pair(con, "Hans Muster", "Muster Bräu")
    person = dataclasses.replace(record("SYNTHLEI0000000PERS1", "Hans Muster", "DE", None), category="SOLE_PROPRIETOR")
    counts = manufacturers.run(con, FakeEgrul(), settings, gleif=FakeGleif(searches={"Hans Muster": [person]}))
    assert (counts["foreign"], counts["rejected"]) == (0, 1) and foreign_orgs(con) == 0


def test_label_error_pair_gets_no_brand_link(con, settings):
    # карточки «Магнита» называют Lotte Chilsung производителем Vinut — ошибка этикетки (решение владельца 2026-10-10)
    foreign_pair(con, "Lotte Chilsung Beverage", "Chupa Chups", "Vinut")
    errors = frozenset({(org_query("Lotte Chilsung Beverage"), match_key("Vinut"))})
    gleif = FakeGleif(searches={"Lotte Chilsung Beverage": [LOTTE_KR]})
    manufacturers.run(con, FakeEgrul(), dataclasses.replace(settings, label_errors=errors), gleif=gleif)
    links = [r[0] for r in con.execute("SELECT subject FROM claim WHERE relation = 'manufacturer'")]
    assert links == ["brand:chupa-chups"]


def test_owner_decision_on_label_errors_is_in_config(settings):
    assert (org_query("Lotte Chilsung Beverage"), match_key("Абрау-Дюрсо")) in settings.label_errors
    assert (org_query("Lotte Chilsung Beverage"), match_key("Vinut")) in settings.label_errors
    # тёзки из реестра деклараций, решение владельца 2026-10-22
    for name in ("Акс", "Магнат", "Красный Октябрь"):
        assert (org_query(name), match_key(name)) in settings.label_errors


def test_cyrillic_name_is_not_searched_in_gleif(con, settings):
    foreign_pair(con, "Меркурий", "Barinoff")
    gleif = FakeGleif()
    manufacturers.run(con, FakeEgrul(), settings, gleif=gleif)
    assert gleif.searched == []


def test_mixed_script_name_is_not_searched_in_gleif(con, settings):
    # ключ сравнения выбрасывает кириллицу: «Lotte Рус» дало бы ключ «lotte» и совпало бы с чужой Lotte GmbH
    foreign_pair(con, "Lotte Рус", "Lotte")
    gleif = FakeGleif(searches={"Lotte Рус": [record("529900QRCCPP1C970V05", "Lotte GmbH & Co. KG", "DE", "HRA 1")]})
    assert manufacturers.run(con, FakeEgrul(), settings, gleif=gleif)["foreign"] == 0
    assert gleif.searched == []


def test_lei_being_transferred_counts_as_issued(con, settings):
    # PENDING_TRANSFER и PENDING_ARCHIVAL — LEI действует, запись переводят к другому оператору
    foreign_pair(con, "The Coca-Cola Company", "Coca-Cola")
    moving = record(TCCC_US.lei, TCCC_US.name, "US", "88529", lei_status="PENDING_TRANSFER")
    gleif = FakeGleif(searches={"The Coca-Cola Company": [TCCC_AU, moving]})
    assert manufacturers.run(con, FakeEgrul(), settings, gleif=gleif)["foreign"] == 1
    assert con.execute("SELECT org_id FROM maker_check").fetchone()[0] == "xx:US:88529"


def test_label_error_covers_another_spelling_of_the_brand(con, settings):
    # запрет из конфига привязан к бренду, а не к написанию на карточке: второе написание того же бренда его не обходит
    foreign_pair(con, "Lotte Chilsung Beverage", "Vinut")
    con.execute("INSERT INTO brand_alias(alias_norm, brand_id) VALUES (?, 'vinut')", (match_key("Vinut Juice"),))
    con.execute("UPDATE shelf_item SET brand_raw = 'Vinut Juice'")
    errors = frozenset({(org_query("Lotte Chilsung Beverage"), match_key("Vinut"))})
    gleif = FakeGleif(searches={"Lotte Chilsung Beverage": [LOTTE_KR]})
    counts = manufacturers.run(con, FakeEgrul(), dataclasses.replace(settings, label_errors=errors), gleif=gleif)
    assert counts["claims"] == 0


def test_label_without_name_after_legal_form_is_not_searched(con, settings):
    foreign_pair(con, "Company Ltd", "Brand")
    gleif = FakeGleif()
    manufacturers.run(con, FakeEgrul(), settings, gleif=gleif)
    assert gleif.searched == []


def test_gleif_failure_is_retried_later_not_fatal(con, settings):
    foreign_pair(con, "The Coca-Cola Company", "Coca-Cola")
    counts = manufacturers.run(con, FakeEgrul(), settings, gleif=FakeGleif(fail_search=True))
    assert counts["errors"] == 1 and counts["foreign"] == 0
    gleif = FakeGleif(searches={"The Coca-Cola Company": [TCCC_US]})
    manufacturers.run(con, FakeEgrul(), settings, gleif=gleif)
    assert gleif.searched == []  # повтор — через RETRY_DAYS, не следующей ночью
    clock.set_now(clock.now() + dt.timedelta(days=manufacturers.RETRY_DAYS + 1))
    assert manufacturers.run(con, FakeEgrul(), settings, gleif=gleif)["foreign"] == 1


def test_org_known_by_lei_is_reused(con, settings):
    store.upsert_org(con, store.Org(id="xx:US:OLD", name="КОКА-КОЛА", kind="foreign", country="US", lei=TCCC_US.lei))
    foreign_pair(con, "The Coca-Cola Company", "Coca-Cola")
    manufacturers.run(con, FakeEgrul(), settings, gleif=FakeGleif(searches={"The Coca-Cola Company": [TCCC_US]}))
    assert con.execute("SELECT org_id FROM maker_check").fetchone()[0] == "xx:US:OLD"
    assert foreign_orgs(con) == 1


def test_foreign_maker_gets_parent_from_foreign_step(con, settings):
    foreign_pair(con, "Sanpellegrino", "Sanpellegrino")
    sp = record("5493005U41TTFH9Z8665", "SANPELLEGRINO S.P.A", "IT", "SYNTH-IT-1")
    parent = LeiRecord("SYNTHLEI0000000NES01", "Nestlé S.A.", "CH", "SYNTH-CH-1")  # синтетика
    gleif = FakeGleif(searches={"Sanpellegrino": [sp]},
                      parents={sp.lei: Parent(parent, None), parent.lei: Parent(None, "NO_KNOWN_PERSON")})
    manufacturers.run(con, FakeEgrul(), settings, gleif=gleif)
    foreign.run(con, gleif, settings)
    owner = con.execute("SELECT object FROM claim WHERE subject = 'org:xx:IT:SYNTH-IT-1' AND relation = 'owner'")
    assert [r[0] for r in owner] == ["org:xx:CH:SYNTH-CH-1"]
