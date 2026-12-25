import os
import tomllib

import pytest

from brands import cli, clock, config


def test_default_config_loads(settings, tmp_path):
    assert settings == config.load()  # CLI читает те же настройки с путями текущего теста
    assert settings.db_path == tmp_path / "db.sqlite"
    assert "drinks" in settings.categories
    assert set(settings.magnit_categories.values()) <= set(settings.categories)
    assert "вода газированная" in settings.generic_brand_names
    assert settings.retailer_inns["magnit"] == ("2310031475",)
    assert settings.host_intervals["magnit.ru"] == 3.0
    assert settings.trademark_web_confirm is True
    assert settings.host_intervals["egrul.nalog.ru"] == 3.0 and settings.egrul_daily_limit == 300


def test_site_shares_one_ssh_host_and_keeps_each_subdirectory(monkeypatch, tmp_path):
    monkeypatch.delenv("BRANDS_SITE_HOST", raising=False)
    config_path = tmp_path / "with-ssh.toml"
    text = config.DEFAULT_CONFIG.read_text(encoding="utf-8")
    text = text.replace('ssh_host = ""', 'ssh_host = "deploy@example.invalid"').replace(
        'publish_target = ""', 'publish_target = "public/"').replace(
        'reports_source = ""', 'reports_source = "new/"')
    config_path.write_text(text, encoding="utf-8")
    host = tomllib.loads(text)["site"]["ssh_host"]
    site = config.load(config_path).site
    assert site.publish_target == f"{host}:public/"
    assert site.reports_source == f"{host}:new/"
    monkeypatch.setenv("BRANDS_SITE_HOST", "deploy@tunnel")
    site = config.load(config_path).site
    assert site.publish_target == "deploy@tunnel:public/"
    assert site.reports_source == "deploy@tunnel:new/"
    legacy = tmp_path / "legacy.toml"
    legacy.write_text(text.replace('publish_target = "public/"', 'publish_target = "old:site/"')
                      .replace('reports_source = "new/"', 'reports_source = ""'), encoding="utf-8")
    site = config.load(legacy).site
    assert site.publish_target == "old:site/" and not site.reports_source


@pytest.mark.parametrize("host", ["", "-e", "host:path", "host name"])
def test_site_rejects_an_invalid_ssh_host(monkeypatch, tmp_path, host):
    path = tmp_path / "with-ssh.toml"
    text = config.DEFAULT_CONFIG.read_text(encoding="utf-8")
    path.write_text(text.replace('publish_target = ""', 'publish_target = "public/"'), encoding="utf-8")
    monkeypatch.setenv("BRANDS_SITE_HOST", host)
    with pytest.raises(ValueError, match="ssh_host"):
        config.load(path)


@pytest.mark.parametrize("directory", ["/", ".", "../other", "new/.."])
def test_site_rejects_an_unsafe_subdirectory(tmp_path, directory):
    text = config.DEFAULT_CONFIG.read_text(encoding="utf-8")
    path = tmp_path / "unsafe.toml"
    path.write_text(text.replace('ssh_host = ""', 'ssh_host = "deploy@example.invalid"').replace(
        'reports_source = ""', f'reports_source = "{directory}"'), encoding="utf-8")
    with pytest.raises(ValueError, match="reports_source"):
        config.load(path)


def test_unknown_category_in_magnit_mapping_is_rejected(tmp_path):
    text = config.DEFAULT_CONFIG.read_text(encoding="utf-8").replace(
        '"63793-testmmvoda" = "water"', '"63793-testmmvoda" = "nope"')
    path = tmp_path / "bad.toml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="nope"):
        config.load(path)


def test_missing_secret_raises(monkeypatch):
    monkeypatch.delenv("GATEWAY_KEY_BRANDS", raising=False)
    with pytest.raises(config.MissingSecret):
        config.secret("GATEWAY_KEY_BRANDS")


def test_env_file_values(tmp_path, monkeypatch):
    # ручной разбор оставлял комментарий в значении и срезал кавычки по краям уже обрезанной строки
    env = tmp_path / ".env"
    env.write_text("# ключи\nPLAIN=sk-1 # из vault\nexport EXPORTED=2\nQUOTED=' с пробелами '\n"
                   'HASHED="a #b"\nEMPTY=\nKEPT=new\n', encoding="utf-8")
    for key in ("PLAIN", "EXPORTED", "QUOTED", "HASHED", "EMPTY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("KEPT", "old")
    cli.load_env_file(env)
    got = {k: os.environ[k] for k in ("PLAIN", "EXPORTED", "QUOTED", "HASHED", "EMPTY", "KEPT")}
    assert got == {"PLAIN": "sk-1", "EXPORTED": "2", "QUOTED": " с пробелами ", "HASHED": "a #b", "EMPTY": "",
                   "KEPT": "old"}  # окружение процесса важнее файла


@pytest.mark.parametrize(("raw", "expected"), [
    ('"a\\\"b" # comment', 'a"b'), ("'a\\'b'", "a'b"), ('"a\'b"', "a'b"),
    (r'"C:\\data\\file"', r"C:\data\file"), (r'"x\q"', r"x\q"),
    (r"'C:\data\file'", r"C:\data\file"), ('"a #b"', "a #b"),
])
def test_env_quoted_values_preserve_content_and_decode_escapes(tmp_path, monkeypatch, raw, expected):
    monkeypatch.delenv("QUOTED_TEST", raising=False)
    path = tmp_path / ".env"
    path.write_text("QUOTED_TEST=" + raw + "\n", encoding="utf-8")
    cli.load_env_file(path)
    assert os.environ["QUOTED_TEST"] == expected


@pytest.mark.parametrize("raw", ['"secret # unmatched', '"secret"trailing', "'secret"])
def test_env_malformed_quotes_fail_without_exposing_or_setting_value(tmp_path, monkeypatch, raw):
    monkeypatch.delenv("QUOTED_TEST", raising=False)
    path = tmp_path / ".env"
    path.write_text("# header\nQUOTED_TEST=" + raw, encoding="utf-8")
    with pytest.raises(ValueError, match=r"\.env:2:") as exc:
        cli.load_env_file(path)
    assert "secret" not in str(exc.value) and "QUOTED_TEST" not in os.environ


def test_clock_is_frozen_in_tests():
    assert clock.now_iso() == "2026-10-08T12:00:00+00:00"
    assert clock.days_ago_iso(1) == "2026-10-07T12:00:00+00:00"


def test_cli_check_config(settings, capsys):
    assert cli.main(["check-config"]) == 0
    out = capsys.readouterr().out
    assert "db=" in out and "categories=29" in out and "ocr=" in out


def test_cli_init_creates_db(settings, capsys):
    assert cli.main(["init"]) == 0
    assert settings.db_path.exists()
    assert "tables=" in capsys.readouterr().out


def test_run_step_journals_partial_and_failure(settings):
    ctx = cli.Ctx(settings)
    try:
        assert cli.run_step(ctx, "demo", lambda: {"stopped": 1}) == 0
        assert cli.run_step(ctx, "boom", lambda: 1 / 0) == 1
        rows = [tuple(r) for r in ctx.con.execute("SELECT step, status FROM step_run ORDER BY id")]
        assert rows == [("demo", "partial"), ("boom", "failed")]
    finally:
        ctx.close()


def test_step_decorator_registers_command_and_table(settings, capsys):
    @cli.step("demo-step", "проверочный шаг")
    def demo(ctx):
        return {"n": 1}

    try:
        assert cli.STEPS["demo-step"] is demo
        assert cli.main(["demo-step"]) == 0
        assert 'demo-step: ok {"n": 1}' in capsys.readouterr().out
    finally:
        cli.STEPS.pop("demo-step")
        cli._COMMANDS.pop("demo-step")


def test_owner_pages_file_is_checked_by_check_config(settings, capsys):
    # тесты читают временный файл (фикстура settings), не боевой config/owner-pages.toml
    assert settings.owner_pages_path.parent != config.ROOT / "config"
    assert cli.main(["check-config"]) == 0
    assert "owner_pages=0" in capsys.readouterr().out
    settings.owner_pages_path.write_text('[[page]]\norg = "ru:1"\nurl = "https://a.ru/"\nkind = "press"\n',
                                         encoding="utf-8")
    assert cli.main(["check-config"]) == 1  # сообщение с номером записи, а не трассировка
    assert "owner-pages, запись 1: org" in capsys.readouterr().err


def test_default_owner_pages_file_is_valid(monkeypatch):
    from brands import owner_pages

    monkeypatch.delenv("BRANDS_OWNER_PAGES", raising=False)
    path = config.load().owner_pages_path
    assert path == config.ROOT / "config" / "owner-pages.toml"
    assert owner_pages.load(path)


def test_top_level_categories(settings):
    tops = [c.id for c in settings.categories.values() if c.parent is None]
    assert tops == ["drinks", "dairy", "snacks", "sweets", "household", "hygiene"]


def test_new_sections_map_to_subcategories(settings):
    tops = {settings.categories[c].parent or c for c in settings.magnit_categories.values()}
    assert tops == {c.id for c in settings.categories.values() if c.parent is None}
    assert len(settings.magnit_categories) == 24 and len(settings.categories) == 29
    assert settings.magnit_categories["64605-testmmstirka_i_uborka"] == "household"
    assert settings.categories["cheese"].parent == "dairy"


def config_with(tmp_path, old: str, new: str):
    text = config.DEFAULT_CONFIG.read_text(encoding="utf-8")
    assert old in text  # строку в конфиге поменяли — тест падает явно, а не проверяет пустое место
    path = tmp_path / "changed.toml"
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    return path


def test_third_level_of_the_category_tree_is_rejected(tmp_path):
    with pytest.raises(ValueError, match="cheese"):
        config.load(config_with(tmp_path, 'cheese = { name = "Сыры", parent = "dairy" }',
                                'cheese = { name = "Сыры", parent = "kefir-cottage" }'))


def test_girbo_settings_load(settings):
    assert settings.girbo == config.GirboSettings(max_orgs=30, max_pages=80, ocr_workers=4, recheck_days=30)
    assert settings.host_intervals["bo.nalog.gov.ru"] == 3.0


@pytest.mark.parametrize("old, new", [
    ("max_orgs = 30", "max_orgs = 0"),
    ("max_pages = 80", 'max_pages = "80"'),
    ("ocr_workers = 4", "ocr_workers = true"),  # bool — подкласс int: «true» не должно стать единицей
    ("recheck_days = 30", "# recheck_days = 30"),  # ключ пропал
    ("[girbo]", "[unused]"),  # секции нет вовсе — та же ошибка с именем ключа, а не KeyError
])
def test_bad_girbo_settings_are_rejected(tmp_path, old, new):
    with pytest.raises(ValueError, match="girbo"):
        config.load(config_with(tmp_path, old, new))


def test_zero_catalog_pages_are_rejected(tmp_path):
    # при 0 шаг shelf не читал ни страницы и падал на записи обхода (переменная страницы не заведена)
    with pytest.raises(ValueError, match="magnit.max_pages"):
        config.load(config_with(tmp_path, "max_pages = 40", "max_pages = 0"))


def test_display_names_are_loaded_and_checked(tmp_path):
    settings = config.load()
    assert settings.display_names["ru:7705034202"] == "ООО «ПепсиКо Холдингс»"
    bad = tmp_path / "brands.toml"
    bad.write_text(config.DEFAULT_CONFIG.read_text(encoding="utf-8").replace(
        '"ru:7705034202" = "ООО «ПепсиКо Холдингс»"', '"ru:7705034202" = ""'), encoding="utf-8")
    with pytest.raises(ValueError, match="display_names"):
        config.load(bad)
    bad.write_text(config.DEFAULT_CONFIG.read_text(encoding="utf-8").replace(
        '"ru:7705034202" =', '"org:ru:7705034202" ='), encoding="utf-8")
    with pytest.raises(ValueError, match="без «org:»"):  # с префиксом правка молча не сработала бы
        config.load(bad)


def test_shop_names_are_loaded_and_checked(settings, tmp_path):
    # подписи магазинов для блока «Выборка» на сайте: у каждого магазина обхода есть название
    assert settings.magnit_shop_names["992301"] == "Краснодар, Юг"
    assert set(settings.magnit_shop_names) == set(settings.magnit_shops)
    bad = tmp_path / "brands.toml"
    bad.write_text(config.DEFAULT_CONFIG.read_text(encoding="utf-8").replace(
        '"992301" = "Краснодар, Юг"', '"992301" = " "'), encoding="utf-8")
    with pytest.raises(ValueError, match="shop_names"):
        config.load(bad)
    text = config.DEFAULT_CONFIG.read_text(encoding="utf-8")
    start = text.index("[magnit.shop_names]")
    bad.write_text(text[:start] + text[text.index("\n\n", start):], encoding="utf-8")
    assert config.load(bad).magnit_shop_names == {}  # таблица необязательна: магазин показывается кодом


def test_brand_variants_are_loaded_by_match_key(settings):
    # решение по находке 2026-10-13: каталог пишет одну марку двумя способами
    assert settings.brand_variants["bonaaqua"] == "BonAqua"
    assert settings.brand_variants["peyroglyph"] == "Petroglyph"


@pytest.mark.parametrize("new, message", [
    ('"Bonaaqua" = ""', "пустое"),
    ('"Bon Aqua" = "BonAqua"', "то же написание"),            # ключи сравнения совпадают — вариант ничего не меняет
    ('"Bonaaqua" = "BonAqua"\n"BonAqua" = "Bona Aqua Voda"', "сам записан вариантом"),  # цепочка вариантов
    ('"Bonaaqua" = "BonAqua"\n"Bona-aqua" = "Другая марка"', "Bonaaqua.*Bona-aqua"),
])
def test_bad_brand_variants_are_rejected(tmp_path, new, message):
    with pytest.raises(ValueError, match=f"brand_variants.*{message}"):
        config.load(config_with(tmp_path, '"Bonaaqua" = "BonAqua"', new))


def test_brand_namesakes_are_loaded_by_match_key(settings):
    # решение владельца 2026-10-15: тёзки — разные марки под одним названием — делятся по разделу полки
    assert settings.brand_namesakes["president"] == frozenset({"hygiene"})
    assert settings.brand_namesakes["mrfox"] == frozenset({"drinks"})
    assert len(settings.brand_namesakes) == 6
    assert settings.section_of("cheese") == "dairy" and settings.section_of("dairy") == "dairy"
    assert settings.section_of("gone") == "gone"  # ниша из базы, чью категорию убрали из конфига, — сама себе раздел
    assert settings.namesake_section("president", "personal-hygiene") == "hygiene"
    assert settings.namesake_section("president", "cheese") is None
    assert settings.namesake_section("dobryy", "juice") is None


@pytest.mark.parametrize("new, message", [
    ('"President" = []', "список"),
    ('"President" = "hygiene"', "список"),                    # строка вместо списка — разделы из её букв
    ('"President" = ["personal-hygiene"]', "верхнего уровня"),  # подкатегория
    ('"President" = ["pets"]', "верхнего уровня"),             # нет такой категории
    ('"!!!" = ["hygiene"]', "пустое"),
    ('"Bonaaqua" = ["drinks"]', "вариант"),  # карточка варианта переименовывается раньше — запись не сработала бы
])
def test_bad_brand_namesakes_are_rejected(tmp_path, new, message):
    with pytest.raises(ValueError, match=f"brand_namesakes.*{message}"):
        config.load(config_with(tmp_path, '"President" = ["hygiene"]', new))


def test_offline_keeps_directory_validation(tmp_path, monkeypatch):
    monkeypatch.delenv("BRANDS_SITE_HOST", raising=False)
    path = tmp_path / "offline.toml"
    template = config.DEFAULT_CONFIG.read_text(encoding="utf-8").replace('publish_target = ""', 'publish_target = "site/"')
    path.write_text(template, encoding="utf-8")
    assert not config.load(path, require_remote=False).site.publish_target
    path.write_text(template.replace('"site/"', '"site/.."'), encoding="utf-8")
    with pytest.raises(ValueError):
        config.load(path, require_remote=False)


def test_label_error_scoped_to_named_section(tmp_path):
    path = config_with(tmp_path, "label_errors = [", 'label_errors = [\n    ["Завод", "President", "hygiene"],')
    errors = config.load(path).label_errors
    assert ("завод", "president@hygiene") in errors and ("завод", "president") not in errors
