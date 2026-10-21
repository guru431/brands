from brands import makers
from samples import declare_pair, legacy, shelf_pair


def test_label_orgs(con, settings):
    legacy(con, "Добрый", "Мултон Партнерс", "ru:7701215046")        # прежняя пара с утверждением
    shelf_pair(con, "Новинка", "Мултон Партнерс")                     # новая марка под прежним названием (Review Focus 4)
    legacy(con, "Магнит", "Тандер", "ru:2310031475", claim=False)     # собственная марка сети
    declare_pair(con, shelf_pair(con, "Snickers", "Марс", "candy-chocolate"), "Марс", "5045016560")
    declare_pair(con, shelf_pair(con, "Twix", "Марс", "candy-chocolate"), "Марс", "5045016560", org_id="ru:5045016560")
    declare_pair(con, legacy(con, "Пекарня Sofi", "София", "ru:6319217778"), "София", outcome="removed")
    orgs = makers.label_orgs(con, ["2310031475"])
    assert orgs[("dobryy", "мултон партнерс")] == "ru:7701215046"
    assert orgs[("novinka", "мултон партнерс")] is None
    assert orgs[("magnit", "тандер")] == "ru:2310031475"
    assert orgs[("snickers", "марс")] is None and orgs[("twix", "марс")] == "ru:5045016560"
    assert orgs[("pekarnya-sofi", "софия")] is None
