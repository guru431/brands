import dataclasses
import datetime as dt

import pytest

from brands import clock, resolve, store
from brands.norm import match_key, org_query
from samples import declare_pair, legacy, shelf_pair, upsert_ru_org


def src(con, kind, publisher, tag=""):
    return store.add_source(con, url=f"https://{publisher}/{tag or kind}", kind=kind, publisher=publisher,
                            content=f"{kind}|{publisher}|{tag}".encode())


def add(con, subject, relation, obj, source_id, *, llm=False, **kw):
    store.add_claim(con, subject=subject, relation=relation, obj=obj, source_id=source_id,
                    method="llm" if llm else "parser", quote="sha256:t" if llm else None, **kw)


def build(con, *, confirm=True, retailers=frozenset()):
    edges = resolve.build_edges(resolve.load_claims(con), retailer_refs=retailers, confirm_tm=confirm)
    return {e.key: e for e in edges}


def press_twice(con, subject, relation, obj):
    for publisher in ("one.ru", "two.ru"):
        add(con, subject, relation, obj, src(con, "press", publisher, obj), llm=True)


def test_registry_beats_press(con):
    add(con, "org:a", "owner", "org:b", src(con, "registry", "egrul"), share_exact=100.0)
    press_twice(con, "org:a", "owner", "org:c")
    edges = build(con)
    assert "org:a|owner|org:b" in edges and "org:a|owner|org:c" not in edges


def test_fillable_end_is_replaced_by_confirmed_press(con):
    add(con, "org:x", "chain_end", "end:foreign_untraced", src(con, "registry", "gleif"))
    press_twice(con, "org:x", "chain_end", "end:public_company")
    edges = build(con)
    assert edges["org:x|chain_end|end:public_company"].level == "press"
    assert "org:x|chain_end|end:foreign_untraced" not in edges


def test_single_press_source_stays_unconfirmed_next_to_end(con):
    add(con, "org:x", "chain_end", "end:foreign_untraced", src(con, "registry", "gleif"))
    add(con, "org:x", "chain_end", "end:public_company", src(con, "press", "one.ru"), llm=True)
    edges = build(con)
    assert edges["org:x|chain_end|end:public_company"].level == "unconfirmed"
    assert edges["org:x|chain_end|end:foreign_untraced"].level == "registry"


def test_restricted_end_is_not_filled_from_press(con):
    add(con, "org:x", "chain_end", "end:access_restricted", src(con, "registry", "egrul"))
    press_twice(con, "org:x", "owner", "org:y")
    assert list(build(con)) == ["org:x|chain_end|end:access_restricted"]


def test_retailer_label_is_company_report(con):
    add(con, "brand:d", "manufacturer", "org:m", src(con, "retailer", "magnit.ru"))
    assert build(con)["brand:d|manufacturer|org:m"].level == "company_report"


def test_only_latest_registry_snapshot_counts(con):
    first = store.add_source(con, url="https://egrul.nalog.ru/#inn=1", kind="registry", publisher="egrul",
                             content=b"v1")
    add(con, "org:a", "owner", "org:b", first, share_exact=100.0)
    clock.set_now(clock.now() + dt.timedelta(days=7))
    second = store.add_source(con, url="https://egrul.nalog.ru/#inn=1", kind="registry", publisher="egrul",
                              content=b"v2")
    add(con, "org:a", "owner", "org:c", second, share_exact=100.0)
    edges = build(con)
    assert "org:a|owner|org:c" in edges and "org:a|owner|org:b" not in edges


def chain(con, holder="org:m"):
    add(con, "brand:d", "manufacturer", "org:m", src(con, "retailer", "magnit.ru", "p1"))
    add(con, "brand:d", "uses_trademark", "tm:1", src(con, "press", "one.ru", "tm"), llm=True)
    add(con, "tm:1", "holder", holder, src(con, "registry", "rospatent"))
    add(con, "org:m", "owner", "org:nl", src(con, "registry", "egrul", "m"), share_exact=100.0)
    add(con, "org:nl", "owner", "org:ch", src(con, "registry", "gleif", "nl"))


def test_top_owner_through_confirmed_trademark(con):
    chain(con)
    edges = build(con)
    assert edges["brand:d|uses_trademark|tm:1"].level == "press"
    assert resolve.top_owners(list(edges.values()))["brand:d"] == ("trademark", ["org:ch"])


def test_unrelated_holder_leaves_link_unconfirmed(con):
    chain(con, holder="org:z")
    edges = build(con)
    assert edges["brand:d|uses_trademark|tm:1"].level == "unconfirmed"
    assert resolve.top_owners(list(edges.values()))["brand:d"] == ("manufacturer", ["org:ch"])


def test_unconfirmed_holder_does_not_confirm_a_trademark(con):
    add(con, "brand:d", "manufacturer", "org:m", src(con, "retailer", "magnit.ru"))
    add(con, "brand:d", "uses_trademark", "tm:1", src(con, "press", "one.ru"))
    add(con, "tm:1", "holder", "org:m", src(con, "press", "one.ru"))
    assert build(con)["brand:d|uses_trademark|tm:1"].level == "unconfirmed"


def test_retailer_holder_confirms_and_switch_disables(con):
    chain(con, holder="org:ru:2310031475")
    retailers = frozenset({"org:ru:2310031475"})
    assert build(con, retailers=retailers)["brand:d|uses_trademark|tm:1"].level == "press"
    assert build(con, retailers=retailers, confirm=False)["brand:d|uses_trademark|tm:1"].level == "unconfirmed"


def test_control_rules():
    def e(subject, obj, share, relation="owner", level="registry"):
        return resolve.Edge(subject, relation, obj, share, None, None, None, level, (1,), "t")

    idx = resolve.index([e("a", "b", 40.0), e("a", "c", 60.0), e("p", "q", 50.0), e("p", "r", 50.0),
                         e("s", "t", None), e("s", "end:persons", 70.0, relation="chain_end"),
                         e("u", "v", None, level="unconfirmed")])
    assert resolve.controlling(idx, "a") == "c"
    assert resolve.controlling(idx, "p") is None
    assert resolve.controlling(idx, "s") is None
    assert resolve.controlling(idx, "u") is None


def edge(subject, obj, share, relation="owner", level="registry"):
    return resolve.Edge(subject, relation, obj, share, None, None, None, level, (1,), "t")


@pytest.mark.parametrize("code", ["persons", "state", "fund", "access_restricted", "public_company"])
@pytest.mark.parametrize("share", [None, 30.0])
def test_owner_of_unknown_share_next_to_other_holders_is_not_control(code, share):
    # «юрлицо — доля неизвестна, физлица — доля неизвестна»: юрлицо не единственный участник
    idx = resolve.index([edge("a", "b", None), edge("a", f"end:{code}", share, relation="chain_end")])
    assert resolve.controlling(idx, "a") is None


def test_sole_owner_of_unknown_share_is_control():
    idx = resolve.index([edge("a", "b", None),
                         edge("f", "g", None), edge("f", "end:not_researched", None, relation="chain_end"),
                         edge("z", "y", None), edge("z", "end:persons", 0.0, relation="chain_end")])
    assert resolve.controlling(idx, "a") == "b"
    assert resolve.controlling(idx, "f") == "g"  # конец из FILLABLE — не участник
    assert resolve.controlling(idx, "z") == "y"  # явная доля 0 — других участников нет


def test_competing_control_links_stop_the_chain():
    idx = resolve.index([edge("a", "b", 100.0), edge("a", "c", 100.0), edge("m", "n", 50.0)])
    assert resolve.controlling(idx, "a") is None
    assert resolve.controlling(resolve.index(list(reversed(idx["a"]))), "a") is None
    assert resolve.controlling(idx, "m", controlled={("m", "n")}) == "n"
    two = resolve.index([edge("m", "n", 50.0), edge("m", "k", 60.0)])
    assert resolve.controlling(two, "m", controlled={("m", "n")}) is None


def page_version(con, url, content, owner, *, days=0):
    clock.set_now(clock.now() + dt.timedelta(days=days))
    sid = store.add_source(con, url=url, kind="company_report", publisher="site.example", content=content)
    add(con, "org:x", "owner", owner, sid, llm=True, share_exact=100.0)


def test_new_version_of_a_page_replaces_its_former_owner(con):
    page_version(con, "https://site.example/about", b"v1", "org:old")
    page_version(con, "https://site.example/about", b"v2", "org:new", days=7)
    edges = build(con)
    assert "org:x|owner|org:new" in edges and "org:x|owner|org:old" not in edges
    assert con.execute("SELECT COUNT(*) FROM claim WHERE relation = 'owner'").fetchone()[0] == 2  # история


def test_same_content_read_again_is_the_latest_version(con):
    page_version(con, "https://site.example/about", b"v1", "org:old")
    page_version(con, "https://site.example/about", b"v2", "org:new", days=7)
    page_version(con, "https://site.example/about", b"v1", "org:old", days=7)  # страницу вернули к прежнему тексту
    edges = build(con)
    assert "org:x|owner|org:old" in edges and "org:x|owner|org:new" not in edges


def test_contradicting_pages_are_a_conflict_not_a_choice_by_row_order(con, settings):
    add(con, "brand:d", "manufacturer", "org:x", src(con, "retailer", "magnit.ru", "p1"))
    page_version(con, "https://site.example/a", b"a", "org:old")
    page_version(con, "https://site.example/b", b"b", "org:new")
    claims = resolve.load_claims(con)
    for order in (claims, list(reversed(claims))):
        edges = resolve.build_edges(order)
        assert {"org:x|owner|org:old", "org:x|owner|org:new"} <= {e.key for e in edges}
        assert resolve.top_owners(edges)["brand:d"] == ("manufacturer", ["org:x"])
    result = resolve.run(con, settings)
    assert result.stats["control_conflicts"] == 1
    assert resolve.load_build_tops(con, result.build_id)["brand:d"][1] == ["org:x"]


def test_ended_relation_found_again_in_an_old_document_is_not_published(con):
    add(con, "org:x", "owner", "org:old", src(con, "press", "one.ru", "x"), llm=True, valid_to="2021-01-01")
    add(con, "org:x", "owner", "org:old", src(con, "press", "two.ru", "x"), llm=True, valid_to="2021-01-01")
    add(con, "org:y", "owner", "org:z", src(con, "registry", "egrul", "y"), valid_to=clock.today().isoformat())
    edges = build(con)
    assert "org:x|owner|org:old" not in edges
    assert "org:y|owner|org:z" in edges  # последний день действия — ещё действует


def test_cycle_terminates():
    def e(subject, obj):
        return resolve.Edge(subject, "owner", obj, 100.0, None, None, None, "registry", (1,), "t")

    path = resolve.walk_up(resolve.index([e("a", "b"), e("b", "a")]), "a")
    assert path == ["a", "b"]
    edges = [e("org:a", "org:b"), e("org:b", "org:a")]
    edges += [dataclasses.replace(e(f"brand:{tag}", f"org:{tag}"), relation="manufacturer") for tag in ("a", "b")]
    assert resolve.top_owners(edges) == {"brand:a": ("manufacturer", []), "brand:b": ("manufacturer", [])}


def test_snapshot_order_when_source_returns_to_an_old_version_in_one_second(con):
    def observe(payload, owner):
        source = store.add_source(con, url="https://registry.example/company", kind="registry",
                                  publisher="egrul", content=payload)
        add(con, "org:child", "owner", f"org:{owner}", source, share_exact=100)

    observe(b"a", "first")
    observe(b"b", "second")
    assert set(build(con)) == {"org:child|owner|org:second"}
    observe(b"a", "first")
    assert set(build(con)) == {"org:child|owner|org:first"}


def seed_catalog(con, n):
    for i in range(n):
        org = f"org:ru:50000003{i:02d}"
        add(con, f"brand:b{i}", "manufacturer", org, src(con, "retailer", "magnit.ru", f"p{i}"))
        sid = store.add_source(con, url=f"https://egrul.nalog.ru/#inn={i}", kind="registry", publisher="egrul",
                               content=f"v1-{i}".encode())
        add(con, org, "owner", "org:ru:5000000400", sid, share_exact=100.0)


def move(con, i):
    sid = store.add_source(con, url=f"https://egrul.nalog.ru/#inn={i}", kind="registry", publisher="egrul",
                           content=f"v2-{i}".encode())
    add(con, f"org:ru:50000003{i:02d}", "owner", "org:ru:5000000500", sid, share_exact=100.0)


def test_reviewed_build_stays_held_when_facts_change_during_review(con, settings):
    seed_catalog(con, 25)
    original = resolve.run(con, settings)
    move(con, 0)
    move(con, 1)
    held = resolve.run(con, settings)
    move(con, 2)
    refreshed = resolve.run(con, settings, reviewed_build=held.build_id)
    assert refreshed.status == "held" and refreshed.build_id != held.build_id
    assert resolve.latest_ok_build(con) == original.build_id
    assert resolve.run(con, settings, reviewed_build=refreshed.build_id).status == "ok"


def test_breaker_holds_mass_change_until_accepted(con, settings):
    seed_catalog(con, 25)
    first = resolve.run(con, settings)
    assert first.status == "ok" and first.stats["with_owner"] == 25
    clock.set_now(clock.now() + dt.timedelta(days=1))
    move(con, 0)
    move(con, 1)
    held = resolve.run(con, settings)
    assert held.status == "held" and held.stats["ratio_top"] == 0.08
    from brands.owner_queue import review_build
    changes = review_build(con, settings, held.build_id)
    assert "снято" in changes and "добавлено" in changes and "5000000500" in changes
    assert resolve.latest_ok_build(con) == first.build_id
    accepted = resolve.run(con, settings, reviewed_build=held.build_id)
    assert accepted.status == "ok" and resolve.latest_ok_build(con) == accepted.build_id
    assert "top:brand:b0" in {c["entity"] for c in accepted.changes}
    logged = con.execute("SELECT COUNT(*) FROM change_log WHERE build_id = ?", (accepted.build_id,)).fetchone()[0]
    assert logged == len(accepted.changes)


def test_breaker_ignores_small_catalog(con, settings):
    seed_catalog(con, 5)
    resolve.run(con, settings)
    clock.set_now(clock.now() + dt.timedelta(days=1))
    move(con, 0)
    assert resolve.run(con, settings).status == "ok"


def check(con, key, result):
    subject, relation, obj = key.split("|")
    claim_id = con.execute("SELECT id FROM claim WHERE subject = ? AND relation = ? AND object = ?",
                           (subject, relation, obj)).fetchone()[0]
    con.execute("INSERT INTO claim_check(claim_id, checked_at, result) VALUES (?, ?, ?)",
                (claim_id, clock.now_iso(), result))


def test_refuted_claim_is_hidden_until_its_source_is_collected_again(con):
    key = "brand:b|manufacturer|org:m"
    add(con, "brand:b", "manufacturer", "org:m", src(con, "retailer", "magnit.ru", "p1"))
    check(con, key, "unavailable")
    assert key in build(con)  # источник недоступен — не опровержение
    check(con, key, "refuted")
    assert key not in build(con)
    check(con, key, "confirmed")
    assert key in build(con)  # решает последняя проверка
    check(con, key, "refuted")
    clock.set_now(clock.now() + dt.timedelta(days=1))
    src(con, "retailer", "magnit.ru", "p1")  # та же карточка собрана заново позже проверки
    assert key in build(con)


def shelf_label(con, sku, maker, inn, brand="Добрый"):
    """Карточка sku на полке называет производителем maker (юрлицо с ИНН inn) — пара, сопоставленная до сверки с
    реестром деклараций: строка shelf_item перезаписана, название разрешено, утверждение с карточки добавлено."""
    brand_id = store.upsert_brand(con, brand, "juice")
    org_id = store.upsert_org(con, store.Org(id=store.ru_org_id(inn), name=maker, kind="ru", country="RU", inn=inn))
    url = f"https://magnit.ru/product/{sku}-x"
    sid = store.add_source(con, url=url, kind="retailer", publisher="magnit.ru", content=f"{sku}|{maker}".encode())
    con.execute("INSERT OR REPLACE INTO shelf_item(retailer, sku, name, brand_raw, manufacturer_raw, manufacturer_norm, "
                "category_id, url, source_id, brand_id, observed_at) VALUES ('magnit', ?, 'n', ?, ?, ?, 'juice', ?, ?, "
                "?, ?)", (sku, brand, maker, maker.lower(), url, sid, brand_id, clock.now_iso()))
    con.execute("INSERT OR IGNORE INTO manufacturer_name(name_norm, raw_name, org_id, status, method, confidence) "
                "VALUES (?, ?, ?, 'resolved', 'parser', 1.0)", (maker.lower(), maker, org_id))
    store.add_claim(con, subject=f"brand:{brand_id}", relation="manufacturer", obj=f"org:{org_id}", source_id=sid,
                    method="parser", confidence=1.0)
    return f"brand:{brand_id}|manufacturer|org:{org_id}"


def published(con, settings):
    build_id = resolve.run(con, settings, accept_held=True).build_id
    return {e.key for e in resolve.load_build_edges(con, build_id)}


def test_label_error_added_after_publication_drops_the_link(con, settings):
    # ошибку карточки нашли уже после публикации звена (жалоба) и внесли пару в [magnit] label_errors
    link = shelf_label(con, "1", "Сады", "3400000011")
    assert link in published(con, settings)
    errors = frozenset({(org_query("Сады"), match_key("Добрый"))})
    assert link not in published(con, dataclasses.replace(settings, label_errors=errors))


def test_spelling_variants_are_merged_before_the_build(con, settings):
    # дубль из двух написаний марки заведён до записи в [brand_variants]: сборка сливает его сама
    shelf_label(con, "1", "Кока-Кола", "7701215046", brand="Bonaaqua")
    link = shelf_label(con, "2", "Кока-Кола", "7701215046", brand="BonAqua")
    assert [r[0] for r in con.execute("SELECT id FROM brand ORDER BY id")] == ["bonaaqua", "bonaqua"]
    edges = published(con, settings)
    assert link in edges and not any(e.startswith("brand:bonaaqua|") for e in edges)
    assert [r[0] for r in con.execute("SELECT id FROM brand")] == ["bonaqua"]
    tops = resolve.load_build_tops(con, resolve.latest_ok_build(con))
    assert list(tops) == ["brand:bonaqua"]


def test_links_of_a_merged_variant_are_not_removed_links_for_the_breaker(con, settings):
    # дубль слит после прошлой сборки: его звенья пропали вместе с ним — правка данных, а не снятые связи
    plain = dataclasses.replace(settings, brand_variants={}, breaker_min_brands=1)
    shelf_label(con, "1", "Кока-Кола", "7701215046", brand="Bonaaqua")
    shelf_label(con, "2", "Кока-Кола", "7701215046", brand="BonAqua")
    assert resolve.run(con, plain).status == "ok"
    merged = resolve.run(con, dataclasses.replace(plain, brand_variants=settings.brand_variants))
    assert merged.stats["brands_merged"] == 1 and merged.stats["ratio_removed"] == 0.0 and merged.status == "ok"


def test_namesakes_are_split_before_the_build(con, settings):
    # тёзка заведён до записи в [brand_namesakes]: «Добрый» в сырах — другая марка; сборка делит бренд сама, а смена
    # владельца — правка данных, не сделка: мимо журнала изменений и предохранителя
    shelf_label(con, "1", "Сады", "3400000011")
    shelf_label(con, "2", "Молзавод", "3400000029")
    con.execute("UPDATE shelf_item SET category_id = 'cheese' WHERE sku = '2'")
    con.execute("INSERT INTO brand_category(brand_id, category_id) VALUES ('dobryy', 'cheese')")
    first = resolve.run(con, settings, accept_held=True)
    assert resolve.load_build_tops(con, first.build_id)["brand:dobryy"][1] == ["org:ru:3400000011",
                                                                              "org:ru:3400000029"]
    split = dataclasses.replace(settings, brand_namesakes={"dobryy": frozenset({"dairy"})})
    second = resolve.run(con, split)
    assert second.status == "ok" and second.stats["brands_split"] == 1 and second.stats["ratio_top"] == 0.0
    tops = resolve.load_build_tops(con, second.build_id)
    assert tops["brand:dobryy"][1] == ["org:ru:3400000011"]
    assert tops["brand:dobryy-dairy"][1] == ["org:ru:3400000029"]
    assert not any(c["entity"].startswith(("top:brand:dobryy", "edge:brand:dobryy")) for c in second.changes)
    assert resolve.run(con, split).stats["brands_split"] == 0


def test_namesake_split_in_a_held_build_stays_out_of_the_log_once_accepted(con, settings):
    # Предохранитель сохраняет кандидат, а раздельные марки появляются в базе при принятии.
    shelf_label(con, "1", "Сады", "3400000011")
    shelf_label(con, "2", "Молзавод", "3400000029")
    shelf_label(con, "3", "Сады", "3400000011", brand="Сок")
    con.execute("UPDATE shelf_item SET category_id = 'cheese' WHERE sku = '2'")
    resolve.run(con, settings, accept_held=True)
    shelf_label(con, "3", "Молзавод", "3400000029", brand="Сок")  # настоящая смена владельца — её держит предохранитель
    split = dataclasses.replace(settings, brand_namesakes={"dobryy": frozenset({"dairy"})}, breaker_min_brands=1)
    held = resolve.run(con, split)
    assert held.status == "held" and held.stats["brands_split"] == 1
    accepted = resolve.run(con, split, accept_held=True)
    assert accepted.status == "ok" and accepted.stats["brands_split"] == 1
    assert resolve.load_build_tops(con, accepted.build_id)["brand:dobryy-dairy"][1] == ["org:ru:3400000029"]
    assert not any(c["entity"].startswith(("top:brand:dobryy", "edge:brand:dobryy")) for c in accepted.changes)


def test_namesake_card_read_before_the_first_split_is_still_a_split(con, settings):
    # после записи в [brand_namesakes] карточку сыра перечитали раньше сборки: товар уже у тёзки, но сборка всё равно
    # делит бренд — смена владельца у «Доброго» не уходит в журнал изменений и в предохранитель
    from brands.steps import manufacturers

    shelf_label(con, "1", "Сады", "3400000011")
    shelf_label(con, "2", "Молзавод", "3400000029")
    con.execute("UPDATE shelf_item SET category_id = 'cheese' WHERE sku = '2'")
    resolve.run(con, settings, accept_held=True)
    split = dataclasses.replace(settings, brand_namesakes={"dobryy": frozenset({"dairy"})})
    new = store.upsert_brand(con, "Добрый", "cheese", section="dairy")  # как shelf.read_product с новым конфигом
    sid = con.execute("SELECT source_id FROM shelf_item WHERE sku = '2'").fetchone()[0]
    con.execute("UPDATE shelf_item SET brand_id = ? WHERE sku = '2'", (new,))
    store.add_claim(con, subject=f"brand:{new}", relation="sold_in", obj="retailer:magnit", source_id=sid,
                    method="parser")
    manufacturers.link_brands(con, split)
    second = resolve.run(con, split)
    assert second.stats["brands_split"] == 1 and second.stats["ratio_top"] == 0.0
    tops = resolve.load_build_tops(con, second.build_id)
    assert tops["brand:dobryy"][1] == ["org:ru:3400000011"] and tops["brand:dobryy-dairy"][1] == ["org:ru:3400000029"]
    assert not any(c["entity"].startswith(("top:brand:dobryy", "edge:brand:dobryy")) for c in second.changes)


def test_changed_label_manufacturer_drops_former_link(con, settings):
    old = shelf_label(con, "1", "Сады", "3400000011")
    assert old in published(con, settings)
    clock.set_now(clock.now() + dt.timedelta(days=30))
    new = shelf_label(con, "1", "Мултон", "7701215046")  # та же карточка, производитель на этикетке другой
    assert con.execute("SELECT COUNT(*) FROM claim WHERE relation = 'manufacturer'").fetchone()[0] == 2  # история
    edges = published(con, settings)
    assert new in edges and old not in edges


def test_maker_of_a_vanished_sku_no_longer_names_the_owner(con, settings):
    # товар Y давно пропал с полки, его строка shelf_item осталась; свежий товар делает X — звено «бренд → Y» снято.
    # У бренда без свежих товаров производители — по всем его строкам, как прежде
    old = shelf_label(con, "1", "Сады", "3400000011")
    only_old = shelf_label(con, "3", "Сады", "3400000011", brand="Сок")
    clock.set_now(clock.now() + dt.timedelta(days=60))
    fresh = shelf_label(con, "2", "Мултон", "7701215046")
    edges = published(con, settings)
    assert fresh in edges and old not in edges and only_old in edges


def test_two_skus_of_brand_keep_both_manufacturers(con, settings):
    a = shelf_label(con, "1", "Сады", "3400000011")
    b = shelf_label(con, "2", "Мултон", "7701215046")
    assert {a, b} <= published(con, settings)


def test_edge_id_is_short_sha256():
    import hashlib

    key = "brand:b|manufacturer|org:m"
    assert resolve.edge_id(key) == hashlib.sha256(key.encode()).hexdigest()[:16]


def girbo_src(con, period: int, retrieved: str) -> int:
    sid = store.add_source(con, url=f"https://bo.nalog.gov.ru/download/clarification/{period}", kind="company_report",
                           publisher="bo.nalog.gov.ru", content=str(period).encode(), published_at=f"{period}-12-31")
    con.execute("UPDATE source SET retrieved_at = ? WHERE id = ?", (retrieved, sid))
    return sid


def test_newer_girbo_notes_replace_older(con):
    add(con, "org:ao", "chain_end", "end:ao_not_disclosed", src(con, "registry", "egrul"))
    add(con, "org:ao", "owner", "org:b", girbo_src(con, 2024, "2025-05-01T00:00:00+00:00"), llm=True, share_exact=100.0)
    add(con, "org:ao", "owner", "org:c", girbo_src(con, 2025, "2026-05-01T00:00:00+00:00"), llm=True, share_exact=100.0)
    edges = build(con)
    assert "org:ao|owner|org:c" in edges and "org:ao|owner|org:b" not in edges
    assert edges["org:ao|owner|org:c"].level == "company_report"
    assert "org:ao|chain_end|end:ao_not_disclosed" not in edges


def test_expired_girbo_claims_fall_back_to_registry_end(con):
    # сейчас 2026-10-08: годны пояснения за 2024 и 2025 годы
    add(con, "org:ao", "chain_end", "end:ao_not_disclosed", src(con, "registry", "egrul"))
    add(con, "org:ao", "owner", "org:b", girbo_src(con, 2023, "2024-05-01T00:00:00+00:00"), llm=True)
    assert list(build(con)) == ["org:ao|chain_end|end:ao_not_disclosed"]


def test_registry_owner_beats_girbo_notes(con):
    add(con, "org:ao", "owner", "org:r", src(con, "registry", "egrul"), share_exact=100.0)
    add(con, "org:ao", "owner", "org:b", girbo_src(con, 2025, "2026-05-01T00:00:00+00:00"), llm=True)
    assert list(build(con)) == ["org:ao|owner|org:r"]


def test_other_company_reports_are_not_snapshots(con):
    for tag in ("a", "b"):
        sid = store.add_source(con, url=f"https://site.example/{tag}", kind="company_report",
                               publisher="site.example", content=tag.encode())
        add(con, "org:x", "owner", f"org:{tag}", sid, llm=True)
    assert {"org:x|owner|org:a", "org:x|owner|org:b"} <= set(build(con))


GROUP_REPORT = "https://data.fca.org.uk/artefacts/NSM/report.zip"
AO, GROUP = "org:ru:7810249327", "org:nm:CH:cocacolahbcag"
SUBSIDIARY_PAGE = f"""[[page]]
org = "ru:7810249327"
url = "{GROUP_REPORT}"
kind = "company_report"
subsidiary_of = {{ name = "Coca-Cola HBC AG", country = "CH" }}
"""


def half_owned(con, url=GROUP_REPORT):
    """Бренд → производитель-АО → группа с долей 50%, звено — по странице url (отчёт компании)."""
    add(con, "brand:d", "manufacturer", AO, src(con, "retailer", "magnit.ru", "p1"))
    sid = store.add_source(con, url=url, kind="company_report", publisher="fca.org.uk", content=b"note 15")
    add(con, AO, "owner", GROUP, sid, llm=True, share_exact=50.0)


def top_of(con, settings):
    build_id = resolve.run(con, settings, accept_held=True).build_id
    return resolve.load_build_tops(con, build_id)["brand:d"][1]


def test_half_owned_subsidiary_from_the_group_report_is_controlled_by_the_group(con, settings):
    # АО «Мултон»: у Coca-Cola HBC 50% — по доле это не контроль, и вершиной оставалось само АО. Но группа называет
    # его дочерней компанией в годовом отчёте (запись owner-pages с subsidiary_of) — решение владельца 2026-10-13
    half_owned(con)
    assert top_of(con, settings) == [AO]
    settings.owner_pages_path.write_text(SUBSIDIARY_PAGE, encoding="utf-8")
    assert top_of(con, settings) == [GROUP]


def test_half_share_from_another_page_is_still_not_control(con, settings):
    # 50% из другой страницы (не из списка дочерних компаний группы) контроля не дают
    half_owned(con, url="https://news.example/multon")
    settings.owner_pages_path.write_text(SUBSIDIARY_PAGE, encoding="utf-8")
    assert top_of(con, settings) == [AO]


def build_with_labels(con, settings) -> list[resolve.Edge]:
    """Рёбра с проверкой «этикетка сменилась» (shelf_makers по юрлицам пар), сеть — АО «Тандер»."""
    return resolve.build_edges(resolve.load_claims(con),
                               makers=resolve.shelf_makers(con, settings.label_errors, ["2310031475"]))


def claims_for(con, brand_id: str, org_id: str) -> None:
    """Два утверждения «бренд → производитель → org_id»: с карточки строки полки бренда и из реестра (источник
    maker_check) — как ставит manufacturers.link_brands."""
    card = con.execute("SELECT source_id FROM shelf_item WHERE brand_id = ?", (brand_id,)).fetchone()[0]
    registry = con.execute("SELECT source_id FROM maker_check WHERE brand_id = ?", (brand_id,)).fetchone()[0]
    for sid in (card, registry):
        store.add_claim(con, subject=f"brand:{brand_id}", relation="manufacturer", obj=f"org:{org_id}",
                        source_id=sid, method="parser")


def test_replaced_pair_publishes_the_registry_org_only(con, settings):
    # прежняя «София» выбрана по догадке, реестр называет другую: старое звено не публикуется, новое — «реестр»
    brand = legacy(con, "Пекарня Sofi", "София", "ru:6319217778")
    upsert_ru_org(con, "5036177547")
    declare_pair(con, brand, "София", "5036177547", outcome="replaced", org_id="ru:5036177547")
    claims_for(con, brand, "ru:5036177547")
    edges = {(e.subject, e.relation, e.object): e.level for e in build_with_labels(con, settings)}
    assert ("brand:pekarnya-sofi", "manufacturer", "org:ru:6319217778") not in edges
    assert edges[("brand:pekarnya-sofi", "manufacturer", "org:ru:5036177547")] == "registry"


def test_variant_merge_moves_the_registry_check_of_the_pair(con, settings):
    # дубль «Bonaaqua» ([brand_variants] боевого конфига) сверен с реестром: при слиянии строка сверки уходит к бренду,
    # иначе удаление дубля упирается во внешний ключ maker_check и сборка падает
    old = shelf_pair(con, "Bonaaqua", "Кока-Кола", "water")
    declare_pair(con, old, "Кока-Кола", "7701215046", org_id="ru:7701215046")
    assert resolve.run(con, settings, accept_held=True).stats["brands_merged"] == 1
    assert [tuple(r) for r in con.execute("SELECT brand_id, name_norm FROM maker_check")] == [("bonaqua", "кока-кола")]


def test_namesake_split_gives_the_registry_check_to_the_namesake(con, settings):
    # «President» в гигиене — другая марка ([brand_namesakes] боевого конфига): сверка пары уходит к тёзке вместе с товаром
    brand = shelf_pair(con, "President", "Бетафарма", "personal-hygiene")
    declare_pair(con, brand, "Бетафарма", "7700000077", org_id="ru:7700000077")
    assert resolve.run(con, settings, accept_held=True).stats["brands_split"] == 1
    assert [tuple(r) for r in con.execute("SELECT brand_id, name_norm FROM maker_check")] == [
        ("president-hygiene", "бетафарма")]


def test_registry_claim_goes_stale_when_the_label_changes(con, settings):
    brand = shelf_pair(con, "Snickers", "Марс", "candy-chocolate")
    upsert_ru_org(con, "5045016560")
    declare_pair(con, brand, "Марс", "5045016560", org_id="ru:5045016560")
    claims_for(con, brand, "ru:5045016560")
    con.execute("UPDATE shelf_item SET manufacturer_raw = 'Ригли', manufacturer_norm = 'ригли'")  # этикетка сменилась
    assert ("brand:snickers", "manufacturer", "org:ru:5045016560") not in {
        (e.subject, e.relation, e.object) for e in build_with_labels(con, settings)}


def test_held_report_lists_removed_ends_even_when_tops_are_unchanged(con, settings):
    from brands.owner_queue import review_build

    for i in range(20):
        org = f"org:ru:50000003{i:02d}"
        add(con, f"brand:b{i}", "manufacturer", org, src(con, "retailer", "magnit.ru", f"p{i}"))
        add(con, org, "chain_end", "end:persons", src(con, "registry", "egrul", f"c{i}"),
            valid_to=clock.today().isoformat() if i < 4 else None)
    resolve.run(con, settings)
    clock.set_now(clock.now() + dt.timedelta(days=1))
    held = resolve.run(con, settings)
    assert held.status == "held" and held.stats["ratio_top"] == 0
    report = review_build(con, settings, held.build_id)
    assert report.count("снято") == 4 and "https://egrul/c3" in report and "- b3 " in report
    assert "- b4 " not in report


@pytest.mark.parametrize("kind,second,expected,level", [
    ("company_report", None, 60, "company_report"), ("press", None, None, "press"),
    ("press", 60.001, 60, "press"), ("company_report", 40, None, "unconfirmed")])
def test_share_agreement(con, kind, second, expected, level):
    for publisher, share in [("a.ru", 60), ("b.ru", second)]:
        add(con, "org:x", "owner", "org:y", src(con, kind, publisher), llm=True, share_exact=share)
    link = build(con)["org:x|owner|org:y"]
    assert link.level == level and link.share_exact == expected and len(link.source_ids) == 2


def test_combined_control_excludes_conflicting_and_cyclic_votes():
    edges = [edge("a", "b", 30), edge("a", "c", 30), edge("b", "d", 80), edge("c", "d", 60)]
    assert resolve.walk_up(resolve.index(edges), "a") == ["a", "d"]
    for bad in [edge("b", "e", 70), edge("d", "b", 100), edge("d", "a", 100)]:
        assert resolve.controlling(resolve.index(edges + [bad]), "a") is None


def test_shared_manufacturer_uses_the_builds_combined_control(con, settings, monkeypatch):
    for brand in ("a", "b"):
        add(con, f"brand:{brand}", "manufacturer", "org:m", src(con, "retailer", "magnit.ru", brand))
    for parent in ("x", "y"):
        add(con, "org:m", "owner", f"org:{parent}", src(con, "registry", "egrul"), share_exact=30)
        add(con, f"org:{parent}", "owner", "org:g", src(con, "registry", "egrul", parent), share_exact=100)
    calculate, calls = resolve.combined_control, []

    def counted(index, ref, controlled):
        calls.append(ref)
        return calculate(index, ref, controlled)

    monkeypatch.setattr(resolve, "combined_control", counted)
    result = resolve.run(con, settings)
    assert result.stats["combined_control"] == {"org:m": "org:g"}
    assert resolve.load_build_tops(con, result.build_id) == {
        "brand:a": ("manufacturer", ["org:g"]), "brand:b": ("manufacturer", ["org:g"])}
    assert calls.count("org:m") == 1


def test_assignment_of_one_group_to_previously_unknown_brands_is_held(con, settings):
    for i in range(25):
        add(con, f"brand:b{i}", "sold_in", "retailer:magnit", src(con, "retailer", "magnit.ru", str(i)))
    assert resolve.run(con, settings).status == "ok"
    for i in range(3):
        add(con, f"brand:b{i}", "manufacturer", "org:a", src(con, "retailer", "magnit.ru", str(i)))
    result = resolve.run(con, settings)
    assert result.status == "held" and result.stats["ratio_assignment"] == 0.12


def test_shelf_breaker_counts_fresh_items_not_just_brands(con, settings):
    for sku in range(25):
        shelf_label(con, str(sku), "Завод", "3400000011", f"Марка{sku}")
    for sku in range(25, 50):
        shelf_label(con, str(sku), "Завод", "3400000011", "Марка0")
    assert resolve.run(con, settings).status == "ok"
    clock.set_now(clock.now() + dt.timedelta(days=1))
    for sku in (0, *range(25, 50)):
        shelf_label(con, str(sku), "Фабрика", "3400000029", "Марка0")
    result = resolve.run(con, settings)
    assert result.stats["ratio_top"] == 0.04 and result.stats["ratio_shelf"] == 0.52 and result.status == "held"


def test_consolidation_of_russian_group(con):
    from brands.owner_pages import OwnerPage

    store.upsert_org(con, store.Org("ru:5000000001", "МКАО Группа", "ru", inn="5000000001"))
    sid = src(con, "company_report", "group.example", "list")
    page = OwnerPage("ru:5000000002", "https://group.example/list", "company_report", None, "",
                     subsidiary_of=("Группа", "RU"))
    child, group = "org:ru:5000000002", "org:ru:5000000001"
    edges = [dataclasses.replace(edge(child, group, 50), source_ids=(sid,))]
    assert resolve.consolidated(con, edges, [page]) == {(child, group)}
