from brands.site import text


def test_site_settings_load(settings, tmp_path):
    site = settings.site
    assert site.base_url == "https://ktovladeet.ru" and site.public is True
    assert site.contact_email == ""
    assert site.out_dir == tmp_path / "site"
    assert site.publish_port == 22 and site.htpasswd_path == "/etc/brands/site.htpasswd"
    assert site.publish_target == site.reports_source == ""


def test_web_url_only_http_and_never_raises():
    assert text.web_url("https://egrul.nalog.ru/x") == "https://egrul.nalog.ru/x"
    assert text.web_url(" JavaScript:alert(1)") is None and text.web_url("") is None
    assert text.web_url("http://[bad/x") is None  # urlsplit бросает ValueError — сборка сайта не падает


def test_share_date_and_plural():
    assert text.pct(100.0) == "100%" and text.pct(50.5) == "50,5%" and text.pct(None) == ""
    assert text.ru_date("2026-10-08T12:00:00+00:00") == "08.10.2026" and text.ru_date(None) == ""
    assert [text.plural(n, ("бренд", "бренда", "брендов")) for n in (1, 2, 5, 11, 21, 112)] == [
        "1 бренд", "2 бренда", "5 брендов", "11 брендов", "21 бренд", "112 брендов"]


def test_country_and_end_labels():
    assert text.country_name("CH") == "Швейцария" and text.country_name("RU") == "Россия"
    assert text.country_name("QQ") == "QQ" and text.country_name(None) == ""
    # capitalize() дал бы «Южная африка» и «Остров мэн»; «острова» в KY — нарицательное
    assert [text.country_name(c) for c in ("ZA", "IM", "KY")] == ["Южная Африка", "Остров Мэн", "Каймановы острова"]
    assert text.end_label("persons", 40.0) == "Дальше — физические лица, 40% (не показываем)"
    assert text.end_label("foreign_untraced", None, "NL") == "Иностранная компания (Нидерланды); дальше данных нет"
    assert text.end_label("public_company") == "Публичная компания, акции обращаются на бирже"
    assert text.publisher_name("bo.nalog.gov.ru") == "ГИР БО (пояснения к отчётности)"


def test_registry_of_declarations_has_a_readable_publisher():
    assert text.publisher_name("fsa.gov.ru") == "Росаккредитация (декларации)"


def test_search_variants_cover_both_scripts():
    assert text.search_variants("Добрый") == ["добрый", "dobryy", "добрйй"]
    assert text.search_variants("Rich") == ["rich", "рич"]
    assert text.search_variants("«Сок» Ё")[0] == "сок е"


def test_share_format_and_heat_steps():
    assert [text.share(v) for v in (0, 0.4, 0.94, 0.96, 4.54, 9.94, 9.96, 23.4, 100)] == [
        "0%", "<1%", "<1%", "1,0%", "4,5%", "9,9%", "10%", "23%", "100%"]
    assert [text.heat(v) for v in (0, 0.1, 5, 5.1, 10, 20, 35, 35.1)] == ["", "h1", "h1", "h2", "h2", "h3", "h4", "h5"]


def test_share_rounds_half_up():
    assert [text.share(v) for v in (10.5, 11.5, 12.5, 99.5)] == ["11%", "12%", "13%", "100%"]


def test_number_and_amount_of_items_split_between_owners():
    items = ("товар", "товара", "товаров")
    assert [text.number(v) for v in (3, 3.0, 0.5, 1 / 3, 0.25, 2.5)] == ["3", "3", "0,5", "0,3", "0,3", "2,5"]
    assert [text.amount(v, items) for v in (1, 3.0, 5, 0.5, 1 / 3, 3.5)] == [
        "1 товар", "3 товара", "5 товаров", "0,5 товара", "0,3 товара", "3,5 товара"]


def test_heat_legend_follows_thresholds():
    assert text.heat_legend() == [("h1", "до 5%"), ("h2", "5–10%"), ("h3", "10–20%"), ("h4", "20–35%"),
                                  ("h5", "больше 35%")]
