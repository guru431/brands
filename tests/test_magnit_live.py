import pytest

from brands.http import Http
from brands.sources import magnit


@pytest.mark.integration
@pytest.mark.parametrize("shop", ["996307", "992301"])
def test_live_category_and_product(tmp_path, shop):
    http = Http(tmp_path / "c", {"default": 3.0})
    try:
        page = http.get(magnit.category_url("63797-testmmsoki_i_morsy", shop=shop, shop_type="dostavka", page=1),
                        headers=magnit.shop_cookie(shop))
        assert page.status == 200 and magnit.page_shop(page.text()) == shop
        paths = magnit.parse_category(page.text())
        assert paths
        card = http.get(magnit.product_url(paths[0], shop=shop, shop_type="dostavka"), keep=magnit.product_only)
        product = magnit.parse_product(card.text())
        assert product and product.brand
    finally:
        http.close()
