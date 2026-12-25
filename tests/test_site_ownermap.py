"""Карта владельцев на синтетической выгрузке (tests/sitedata.py)."""
from brands.site import ownermap, tree
from brands.site.data import Data
from sitedata import AG, HOLDINGS, LOOP_B, MAGNIT, NASTY


def names(node: dict) -> list[str]:
    return [node["name"]] + [name for child in node["children"] for name in names(child)]


def grow(d: Data, groups: int, brands_of=lambda i: 1 + i % 3) -> None:
    """Ещё groups владельцев с марками: копии «Магнита» и «Моей цены» с новыми id; марки стоят прямо под владельцем."""
    chain = d.brands["moya-tsena"]["chains"][0]
    for i in range(groups):
        top = f"org:ru:9{i:09d}"
        d.orgs[top] = {**d.orgs[MAGNIT], "id": top, "slug": f"9{i:09d}", "name": f"ООО «Владелец {i}»", "display": "",
                       "top": top, "children": [], "owners": []}
        ids = [f"g{i}b{k}" for k in range(brands_of(i))]
        for b in ids:
            d.brands[b] = {**d.brands["moya-tsena"], "id": b, "name": f"Марка {b}", "tops": [top],
                           "chains": [{**chain, "top": top, "start_ref": top}], "shelf": {"water": i % 3}}
        d.groups[top] = {"org": top, "brands": ids, "by_category": {}}


def boxes_overlap(a: dict, b: dict) -> bool:
    return (a["x"] < b["x"] + b["w"] and b["x"] < a["x"] + a["w"]
            and a["y"] < b["y"] + b["h"] and b["y"] < a["y"] + a["h"])


def test_sheet_has_every_group_in_order_and_ownerless_brands_apart(d):
    sheet = ownermap.sheet(d)
    # выше дерево — раньше; при равной высоте — по доле всей полки, как на /companies/
    assert [t["ref"] for t in sheet["trees"]] == [AG, MAGNIT, NASTY, LOOP_B]
    assert [p["name"] for p in sheet["lost"]] == ["Пустой"]
    assert sheet["width"] == ownermap.MIN_WIDTH and sheet["shares"] and sheet["missing"] == 0
    ag = sheet["trees"][0]["root"]
    assert (ag["url"], ag["note"], ag["kind"]) == ("/group/ch-che-000-000-001/", "40%", "top")


def test_trees_do_not_overlap_and_sheet_keeps_its_proportion(d):
    grow(d, 120)
    sheet = ownermap.sheet(d)
    trees = sheet["trees"]
    assert len(trees) == 124
    assert not [(a["ref"], b["ref"]) for i, a in enumerate(trees) for b in trees[i + 1:] if boxes_overlap(a, b)]
    for t in trees:
        assert ownermap.PAD <= t["x"] and t["x"] + t["w"] <= sheet["width"] - ownermap.PAD
        assert ownermap.PAD <= t["y"] and t["y"] + t["h"] <= sheet["field_top"]
    assert 1.5 <= sheet["width"] / sheet["height"] <= 2.0


def test_one_huge_group_fits_the_sheet(d):
    """Группа на сотню марок выше любого листа: упаковка не зацикливается, лист не уже дерева."""
    grow(d, 1, brands_of=lambda i: 130)
    sheet = ownermap.sheet(d)
    big = sheet["trees"][0]
    assert big["h"] > 4000 and (big["x"], big["y"]) == (ownermap.PAD, ownermap.PAD)
    assert all(t["x"] + t["w"] <= sheet["width"] - ownermap.PAD for t in sheet["trees"])
    assert sheet["height"] >= big["h"] + 2 * ownermap.PAD


def test_brand_with_two_owners_stands_in_both_trees(d):
    rich = d.brands["rich"]
    rich["tops"] = [AG, MAGNIT]
    rich["chains"] = rich["chains"] + [dict(d.brands["moya-tsena"]["chains"][0])]  # вторая цепочка — до «Магнита»
    d.groups[MAGNIT]["brands"].append("rich")
    sheet = ownermap.sheet(d)
    with_rich = [t["ref"] for t in sheet["trees"] if "Rich" in names(t["root"])]
    assert sorted(with_rich) == sorted([AG, MAGNIT])
    assert "Rich" not in [p["name"] for p in sheet["lost"]]


def test_group_without_scheme_is_owner_with_its_brands(d):
    del d.orgs[HOLDINGS]  # звено цепочки пропало из выгрузки — схемы группы нет
    assert tree.group_tree(d, AG) is None
    root = ownermap.group(d, AG)
    assert [(n["name"], n["kind"], n["url"]) for n in root["children"]] == [
        ("Добрый", "brand", "/brand/dobryy/"), ("Rich", "brand", "/brand/rich/")]
    assert (root["kind"], root["url"], root["note"]) == ("top", "/group/ch-che-000-000-001/", "40%")
    d.groups[AG]["brands"] = ["gone"]  # марок группы в выгрузке нет — рисовать нечего
    assert ownermap.group(d, AG) is None


def test_brand_the_scheme_does_not_reach_stands_under_the_owner(d):
    """Цепочка Rich начинается с юрлица, которого нет в выгрузке: в схему группы марка не попадает, а на карте стоит
    под владельцем напрямую — молча она с карты не пропадает."""
    d.brands["rich"]["chains"][0]["start_ref"] = "org:ru:7000000000"
    assert "Rich" not in names(tree.group_tree(d, AG))
    root = ownermap.group(d, AG)
    assert [(n["name"], n["kind"], n["url"]) for n in root["children"]] == [
        ("Coca-Cola HBC Holdings B.V.", "org", "/company/nl-58229906/"), ("Rich", "brand", "/brand/rich/")]
    assert names(root).count("Добрый") == 1  # марка из схемы второй раз не ставится
    assert ownermap.sheet(d)["missing"] == 0


def test_owner_share_is_shown_only_with_items_on_shelf(d):
    for brand in d.brands.values():
        brand["shelf"] = {}
    sheet = ownermap.sheet(d)
    assert not sheet["shares"] and all(t["root"]["note"] == "" for t in sheet["trees"])
    assert 'class="note"' not in str(ownermap.svg(sheet))
    assert sheet["trees"][0]["ref"] == AG  # без товаров порядок — по числу брендов


def test_brand_of_owner_missing_from_export_is_not_called_ownerless(d):
    del d.orgs[NASTY]  # владельца «Тёмного» нет в выгрузке: группы на карте нет, но бренд не «без владельца»
    sheet = ownermap.sheet(d)
    assert NASTY not in [t["ref"] for t in sheet["trees"]]
    assert [p["name"] for p in sheet["lost"]] == ["Пустой"]
    assert sheet["missing"] == 1  # такой бренд на карту не попал — сборка называет их число (map_missing)


def test_lost_field_wraps_pills_inside_the_sheet(d):
    for i in range(40):
        d.brands[f"u{i:02d}"] = {**d.brands["pustoy"], "id": f"u{i:02d}", "name": f"Ничья марка {i:02d}",
                                 "shelf": {"water": i % 4}}
    sheet = ownermap.sheet(d)
    pills = sheet["lost"]
    assert len(pills) == 41
    # сначала марки с большим числом товаров, при равенстве — по названию
    assert [p["name"] for p in pills][:3] == ["Ничья марка 03", "Ничья марка 07", "Ничья марка 11"]
    rows = sorted({p["y"] for p in pills})
    assert len(rows) > 1 and rows[0] == sheet["field_top"] + ownermap.TITLE_H
    for p in pills:
        assert 2 * ownermap.PAD <= p["x"] and p["x"] + p["w"] <= sheet["width"] - 2 * ownermap.PAD
    assert rows[-1] + tree.HEIGHT + 2 * ownermap.PAD == sheet["height"]


def test_svg_has_links_group_boxes_and_escaped_names(d):
    sheet = ownermap.sheet(d)
    markup = str(ownermap.svg(sheet))
    assert markup.startswith(f'<svg class="tree map" aria-label="Карта владельцев" width="{sheet["width"]:g}"')
    assert 'role="img"' not in markup and markup.count('<g class="grp"') == 4
    assert 'href="/group/ch-che-000-000-001/"' in markup and 'href="/brand/pustoy/"' in markup
    assert '<tspan class="note" dx="8">40%</tspan>' in markup
    assert ">Владелец не установлен — 1 бренд</text>" in markup and 'class="n-lost"' in markup
    assert "<script>" not in markup and "&lt;script&gt;" in markup
    assert markup == str(ownermap.svg(ownermap.sheet(d)))  # тот же вход — те же байты


def test_group_box_has_id_of_its_slug_the_hash_of_the_list_link(d):
    """id дерева — адрес участка: ссылка #g=<slug> из списка групп прокручивает к нему и без скрипта."""
    sheet = ownermap.sheet(d)
    markup = str(ownermap.svg(sheet))
    slugs = [t["slug"] for t in sheet["trees"]]
    assert slugs[0] == "ch-che-000-000-001" and len(set(slugs)) == len(slugs)
    t = sheet["trees"][0]
    assert f'<g class="grp" id="g=ch-che-000-000-001" transform="translate({t["x"]:g} {t["y"]:g})">' in markup
    assert markup.count(' id="g=') == len(sheet["trees"])


def test_index_points_every_group_and_brand_on_the_map_to_its_box(d):
    sheet = ownermap.sheet(d)
    entries = ownermap.index(sheet)
    groups = [e for e in entries if e["t"] == "g"]
    brands = [e for e in entries if e["t"] == "b"]
    assert [e["k"] for e in groups] == [t["slug"] for t in sheet["trees"]]  # группы — в порядке листа
    ag, tree_ag = groups[0], sheet["trees"][0]
    # прямоугольник группы map.js берёт из SVG (дерево с id «g=<slug>»), в индексе его нет
    assert ag == {"t": "g", "k": "ch-che-000-000-001", "n": tree_ag["root"]["name"], "s": "2 бренда",
                  "u": "/group/ch-che-000-000-001/"}
    assert sorted(e["k"] for e in brands) == sorted(d.brands)  # каждая марка карты, по разу
    assert [e["n"].casefold() for e in brands] == sorted(e["n"].casefold() for e in brands)
    dobryy = next(e for e in brands if e["k"] == "dobryy")
    assert dobryy["g"] == "ch-che-000-000-001" and dobryy["u"] == "/group/ch-che-000-000-001/"
    assert dobryy["s"] == tree_ag["root"]["name"] and dobryy["h"] == tree.HEIGHT
    # плашка марки — внутри прямоугольника своего дерева
    assert tree_ag["x"] <= dobryy["x"] and dobryy["x"] + dobryy["w"] <= tree_ag["x"] + tree_ag["w"]
    assert tree_ag["y"] <= dobryy["y"] and dobryy["y"] + dobryy["h"] <= tree_ag["y"] + tree_ag["h"]
    pustoy, pill = next(e for e in brands if e["k"] == "pustoy"), sheet["lost"][0]
    assert (pustoy["x"], pustoy["y"], pustoy["w"], pustoy["u"], pustoy["g"]) == (pill["x"], pill["y"], pill["w"], None, None)
    assert pustoy["s"] == "владелец не установлен"


def test_brand_with_two_owners_is_one_index_entry_naming_both(d):
    rich = d.brands["rich"]
    rich["tops"] = [AG, MAGNIT]
    rich["chains"] = rich["chains"] + [dict(d.brands["moya-tsena"]["chains"][0])]
    d.groups[MAGNIT]["brands"].append("rich")
    sheet = ownermap.sheet(d)
    found = [e for e in ownermap.index(sheet) if e["k"] == "rich"]
    owners = [t["root"]["name"] for t in sheet["trees"] if "Rich" in names(t["root"])]
    assert len(found) == 1 and found[0]["s"] == ", ".join(owners) and found[0]["g"] == sheet["trees"][0]["slug"]


def test_group_rows_go_by_brand_count_then_name(d):
    grow(d, 3, brands_of=lambda i: 2)
    rows = ownermap.group_rows(ownermap.sheet(d))
    assert [(-r["n"], r["name"].casefold()) for r in rows] == sorted((-r["n"], r["name"].casefold()) for r in rows)
    assert rows[0]["n"] == 2 and rows[-1]["n"] == 1
    ag = next(r for r in rows if r["slug"] == "ch-che-000-000-001")
    assert (ag["url"], ag["brands"]) == ("/group/ch-che-000-000-001/", "2 бренда")
    assert len(rows) == 4 + 3


def test_two_factories_in_same_group_give_one_map_target(d):
    sheet = ownermap.sheet(d)
    top = next(t for t in sheet["trees"] if t["ref"] == AG)
    top["root"]["children"].append({**top["root"]["children"][0], "name": "Второй завод"})
    entry, = [e for e in ownermap.index(sheet) if e["k"] == "rich"]
    assert entry["g"] == top["slug"] and "groups" not in entry
