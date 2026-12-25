"""Схема группы на синтетической выгрузке (tests/sitedata.py)."""
from brands.site import tree
from sitedata import AG, HOLDINGS, LOOP_B, MULTON, NASTY


def test_tree_lists_orgs_down_to_brands(d):
    root = tree.group_tree(d, AG)
    assert (root["name"], root["kind"], root["url"]) == ("Coca-Cola HBC AG", "top", "/company/ch-che-000-000-001/")
    (nl,) = root["children"]
    (multon,) = nl["children"]
    assert (nl["name"], nl["kind"], multon["name"]) == ("Coca-Cola HBC Holdings B.V.", "org", "ООО «Мултон Партнерс»")
    # бренды — под юрлицом, с которого начинается цепочка; по убыванию числа товаров
    assert [(b["name"], b["kind"], b["url"]) for b in multon["children"]] == [
        ("Добрый", "brand", "/brand/dobryy/"), ("Rich", "brand", "/brand/rich/")]


def test_tree_highlights_brand_and_lists_controlled_company(d):
    multon = tree.group_tree(d, AG, "rich")["children"][0]["children"][0]
    assert [b["kind"] for b in multon["children"]] == ["brand", "hl"]
    (a,) = tree.group_tree(d, LOOP_B)["children"]
    assert a["name"] == "ООО «Петля-А»" and [b["name"] for b in a["children"]] == ["Петля"]


def test_brand_scheme_keeps_path_and_nearest_brands(d):
    """На карточке бренда — путь от владельца до марки и соседние марки той же компании, а не вся группа."""
    rich = d.brands["rich"]
    for i in range(10):  # ещё десять марок «Мултона»
        d.brands[f"x{i}"] = {**rich, "id": f"x{i}", "name": f"Марка {i}", "shelf": {}}
    other = "org:ru:7800000009"  # вторая ветка группы со своей маркой
    d.orgs[other] = {**d.orgs[MULTON], "id": other, "name": "ООО «Вторая ветка»", "display": "", "children": []}
    d.orgs[HOLDINGS]["children"].append(other)
    d.brands["y"] = {**rich, "id": "y", "name": "Чужая", "chains": [{**rich["chains"][0], "start_ref": other}]}
    d.groups[AG]["brands"] += [f"x{i}" for i in range(10)] + ["y"]
    whole = tree.group_tree(d, AG)["children"][0]
    assert [n["name"] for n in whole["children"]] == ["ООО «Вторая ветка»", "ООО «Мултон Партнерс»"]
    assert len(whole["children"][1]["children"]) == 12
    (nl,) = tree.group_tree(d, AG, "rich")["children"]
    (multon,) = nl["children"]  # чужая ветка на карточке не показывается
    names = [b["name"] for b in multon["children"]]
    assert names == ["Добрый", "Rich"] + [f"Марка {i}" for i in range(tree.NEAR - 1)]
    last = tree.group_tree(d, AG, "x9")["children"][0]["children"][0]["children"]
    assert [b["name"] for b in last] == ["Добрый", "Rich"] + [f"Марка {i}" for i in range(tree.NEAR - 2)] + ["Марка 9"]
    assert [b["kind"] for b in last][-1] == "hl"


def test_org_with_two_parents_stands_under_the_controlling_one(d):
    """Юрлицо группы с двумя родителями из той же группы — под тем, у кого доля больше, а не под первым по алфавиту."""
    minor = "org:ru:7800000009"
    d.orgs[minor] = {**d.orgs[HOLDINGS], "id": minor, "name": "Aaa Minor B.V.", "display": "", "children": [MULTON]}
    d.orgs[AG]["children"].append(minor)
    owner = d.orgs[MULTON]["owners"][0]
    d.orgs[MULTON]["owners"] = [{**owner, "ref": minor, "share": 40.0, "control": False},
                              {**owner, "share": 30.0, "control": True}]
    (branch,) = tree.group_tree(d, AG)["children"]
    assert branch["name"] == "Coca-Cola HBC Holdings B.V." and branch["children"][0]["name"] == "ООО «Мултон Партнерс»"


def test_scheme_links_are_exposed_to_screen_readers(d):
    """role="img" прятал ссылки схемы от скринридера, а список-дубль на широком экране скрыт."""
    markup = str(tree.svg(tree.group_tree(d, AG)))
    assert 'role="img"' not in markup and 'aria-label="Схема группы"' in markup


def test_group_without_brands_in_tree_has_no_scheme(d):
    assert tree.group_tree(d, "org:ru:7000000000") is None  # юрлица нет в выгрузке
    del d.orgs[HOLDINGS]  # звено цепочки пропало — до брендов «Мултона» не дойти
    assert tree.group_tree(d, AG) is None


def test_svg_escapes_and_truncates(d):
    markup = str(tree.svg(tree.group_tree(d, NASTY)))
    assert markup.startswith('<svg class="tree"') and 'href="/brand/temnyy/"' in markup
    assert "<script>" not in markup and "&lt;script&gt;" in markup
    long = {"name": "Я" * 40, "url": None, "kind": "top",
            "children": [{"name": "Б", "url": "/brand/b/", "kind": "brand", "children": []}]}
    out = str(tree.svg(long))
    assert ">" + "Я" * 31 + "…<" in out and "<title>" + "Я" * 40 + "</title>" in out
    assert out.count("<path ") == 1 and out.count("<rect ") == 2


def test_draw_gives_the_fragment_and_size_behind_svg(d):
    body, width, height = tree.draw(tree.group_tree(d, AG))
    assert body.startswith("<path ") and "<svg" not in body
    assert str(tree.svg(tree.group_tree(d, AG))) == (
        f'<svg class="tree" aria-label="Схема группы" width="{width + 2:g}" height="{height + 2:g}" '
        f'viewBox="-1 -1 {width + 2:g} {height + 2:g}">{body}</svg>')
    assert height == tree.ROW + tree.HEIGHT  # два листа: «Добрый» и Rich


def test_owner_pill_has_slack_for_bold_name_and_room_for_note(d):
    plain = tree.group_tree(d, AG)  # схема группы и бренда: у плашки владельца запас под жирное название
    body, _, _ = tree.draw(plain)
    # знаков в подписи («Coca-Cola HBC AG» — 16) и TOP_SLACK сверх обычной ширины
    assert plain["w"] == tree.fit("Coca-Cola HBC AG")[1] + 16 + tree.TOP_SLACK and "<tspan" not in body
    (nl,) = plain["children"]
    assert nl["w"] == tree.fit(nl["name"])[1]  # юрлицо группы не жирное — плашка обычная
    noted = {**tree.group_tree(d, AG), "note": "40%"}  # владелец на карте: ещё место под долю
    body, _, _ = tree.draw(noted)
    assert noted["w"] == plain["w"] + round(7.6 * 4)
    assert '>Coca-Cola HBC AG<tspan class="note" dx="8">40%</tspan></text>' in body
    bare = {**tree.group_tree(d, AG), "note": ""}  # владелец карты без доли: места под долю нет
    body, _, _ = tree.draw(bare)
    assert bare["w"] == plain["w"] and "<tspan" not in body


def test_fit_truncates_label_and_pill_draws_a_lost_brand():
    assert tree.fit("Я" * 40) == ("Я" * 31 + "…", 269)
    label, width = tree.fit("Пустой")
    markup = tree.pill({"name": "Пустой", "label": label, "w": width, "x": 10, "y": 20, "kind": "lost",
                        "url": "/brand/pustoy/"})
    assert markup.startswith('<a href="/brand/pustoy/"><g class="n-lost"><title>Пустой</title><rect x="10" y="20"')
    assert f'width="{width}"' in markup and 'rx="14"' in markup


def test_highlighted_brand_gets_bold_width():
    node = {"name": "Шоколадный мир", "kind": "hl", "children": [], "url": None}
    tree.draw(node)
    assert node["w"] == tree.fit(node["name"])[1] + len(node["label"]) + tree.TOP_SLACK
