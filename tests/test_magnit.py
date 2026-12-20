import pytest

from brands.sources import magnit
from samples import magnit_category_html, magnit_product_html


def test_parse_category_dedups_in_order():
    html = magnit_category_html(["/product/1-a", "/product/2-b"]) + '<a href="/product/1-a?x=1">'
    assert magnit.parse_category(html) == ["/product/1-a", "/product/2-b"]


def test_page_shop_reads_the_shop_the_catalog_was_built_for():
    assert magnit.page_shop(magnit_category_html(["/product/1-a"], shop="996307")) == "996307"
    assert magnit.page_shop("<html><body>страница без данных приложения</body></html>") is None
    assert magnit.page_shop('<script id="__NUXT_DATA__">[{"goodsShopCode": 9}]</script>') is None  # форма другая


def test_page_shop_reads_request_state_in_the_current_catalog():
    html = ('<script id="__NUXT_DATA__" type="application/json">'
            '[{"state":1},{"$srequestShopCode":2,"$srequestShopType":3},"996307","dostavka"]</script>')
    assert magnit.page_shop(html) == "996307"


def test_page_shop_prefers_goods_shop_when_both_fields_are_present():
    html = ('<script id="__NUXT_DATA__">'
            '[{"goodsShopCode":1,"$srequestShopCode":2},"992301","996307"]</script>')
    assert magnit.page_shop(html) == "992301"


@pytest.mark.parametrize("data", ['[{"$srequestShopCode":-1},"996307"]',
                                  '[{"$srequestShopCode":1},["Ref",1]]'])
def test_page_shop_rejects_invalid_nuxt_references(data):
    assert magnit.page_shop(f'<script id="__NUXT_DATA__">{data}</script>') is None


def test_parse_product_string_and_object_brand():
    p = magnit.parse_product(magnit_product_html(path="/product/1000035376-moy", sku="1000035376",
                                                 name="Нектар Мой", brand="Мой", manufacturer="Сады Придонья"))
    assert (p.sku, p.brand, p.manufacturer, p.url) == ("1000035376", "Мой", "Сады Придонья",
                                                       "https://magnit.ru/product/1000035376-moy")
    q = magnit.parse_product(magnit_product_html(path="/product/2-r", sku="2", name="n", brand="Rich",
                                                 brand_as_object=True))
    assert q.brand == "Rich" and q.manufacturer is None


def test_parse_product_without_brand_or_ld_json():
    assert magnit.parse_product(magnit_product_html(path="/product/3-x", sku="3", name="n", brand=None)) is None
    assert magnit.parse_product("<html></html>") is None


REVIEWER = "Анна Отзывова"


def card_with_reviews(*, path="/product/1-moy", sku="1", name="Нектар Мой", brand="Мой",
                      manufacturer="ООО «Сады Придонья»") -> bytes:
    """Карточка как на magnit.ru: в JSON-LD Product есть отзывы с именами авторов, и на странице — тоже."""
    review = ('"review": [{"@type": "Review", "author": {"@type": "Person", "name": "' + REVIEWER + '"}, '
              '"datePublished": "2026-09-01", "reviewBody": "Вкусно", '
              '"reviewRating": {"@type": "Rating", "ratingValue": 5}}], "sku": ')
    html = magnit_product_html(path=path, sku=sku, name=name, brand=brand, manufacturer=manufacturer)
    html = html.replace('"sku": ', review, 1).replace("</html>", f'<div class="review">{REVIEWER}: вкусно</div></html>')
    assert REVIEWER in html and html.count(REVIEWER) == 2
    return html.encode("utf-8")


def test_product_only_keeps_product_fields_without_reviews():
    card = card_with_reviews()
    clean = magnit.product_only(card)
    assert REVIEWER.encode() not in clean and b"review" not in clean and b"price" not in clean
    assert magnit.parse_product(clean.decode()) == magnit.parse_product(card.decode())
    assert magnit.product_only(clean) == clean  # повторное применение ничего не меняет


def test_product_only_hides_entrepreneur_and_drops_pages_without_product():
    clean = magnit.product_only(card_with_reviews(manufacturer="ИП Сидоров Сидор Сидорович"))
    assert "Сидоров".encode() not in clean
    assert magnit.parse_product(clean.decode()).manufacturer == "индивидуальный предприниматель"
    assert magnit.product_only(f"<html>{REVIEWER}</html>".encode()) == b""


@pytest.mark.parametrize("missing", ["brand", "sku"])
def test_incomplete_product_does_not_hide_the_next_product_or_its_filtered_copy(missing):
    incomplete = ('<script type="application/ld+json">'
                  '{"@type":"Product","brand":"Мой","sku":"0"}</script>')
    incomplete = incomplete.replace('"brand":"Мой",' if missing == "brand" else ',"sku":"0"', "")
    card = incomplete.encode() + card_with_reviews()
    expected = magnit.parse_product(card_with_reviews().decode())
    assert magnit.parse_product(card.decode()) == expected
    clean = magnit.product_only(card)
    assert magnit.parse_product(clean.decode()) == expected
    assert REVIEWER.encode() not in clean and b"review" not in clean
    assert magnit.product_only(clean) == clean


def test_urls():
    assert magnit.category_url("63797-x", shop="992301", shop_type="dostavka", page=1) == \
        "https://magnit.ru/catalog/63797-x?shopCode=992301&shopType=dostavka"
    assert magnit.category_url("63797-x", shop="992301", shop_type="dostavka", page=2).endswith("&page=2")
    assert magnit.product_url("/product/1-a", shop="1", shop_type="t") == \
        "https://magnit.ru/product/1-a?shopCode=1&shopType=t"


@pytest.mark.parametrize("shop", ["996307", "992301"])
def test_selected_store_in_nuxt(shop):
    data = '[{"$sselectedStore":1},["Ref",2],{"externalId":3},{"storeCode":4},"%s"]' % shop
    html = '<script id="__NUXT_DATA__">' + data + '</script>'
    assert magnit.page_shop(html) == shop
    assert magnit.page_shop(html.replace("storeCode", "other")) is None
