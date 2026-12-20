"""Ручная проверка вёрстки и JS: сайт на синтетической выгрузке (tests/sitedata.py) в data/demo-site.

Запуск: `.venv/Scripts/python -m pytest -m manual tests/test_site_demo.py`, затем
`.venv/Scripts/python -m http.server -d data/demo-site 8765` и http://localhost:8765/ в браузере.
"""
import pytest

from brands import config
from brands.site import build
from sitedata import make_export


def test_screenshot_error_on_close_names_the_page_that_failed(tmp_path, monkeypatch):
    import sys
    from unittest.mock import MagicMock

    from tools import capture_screenshots as gallery

    api = MagicMock()
    monkeypatch.setitem(sys.modules, "playwright.sync_api", api)
    browser = api.sync_playwright.return_value.__enter__.return_value.chromium.launch.return_value
    first, second = MagicMock(), MagicMock()
    browser.new_page.side_effect = [first, second]
    first.close.side_effect = lambda: first.on.call_args.args[1](Exception("late error"))
    monkeypatch.setattr(gallery, "SCREENS", [("first", "/", "h1"), ("second", "/map/", "svg")])
    with pytest.raises(RuntimeError, match="first: .*late error"):
        gallery.capture(tmp_path, tmp_path)
    assert browser.new_page.call_count == 1


@pytest.mark.manual
def test_build_demo_site(con, settings):
    out = config.ROOT / "data" / "demo-site"
    build.build(make_export(con, settings), settings.site, out)
    assert (out / "brand" / "dobryy" / "graph.json").is_file()
