"""Формы «Ошибка в этом звене?» и отметка «перепроверено» на сайте (спецификация 2б, 7.1)."""
import re

import pytest

from brands import export, resolve
from brands.site import build
from sitedata import AG, HOLDINGS, MULTON, make_export

FORM_ID = re.compile(r'name="e" value="([0-9a-f]{16})"')


@pytest.fixture
def export_dir(con, settings):
    return make_export(con, settings)


def page(out, path):
    return (out / path.lstrip("/") / "index.html").read_text(encoding="utf-8")


def test_every_chain_step_has_a_form_with_a_published_id(site_out):
    out = site_out
    build_marker, *ids = (out / "report" / "ids.txt").read_text(encoding="utf-8").split()
    assert build_marker.startswith("build=")
    card = page(out, "/brand/dobryy/")
    assert len(FORM_ID.findall(card)) == 5  # знак, правообладатель, два владельца, конец цепочки
    assert resolve.edge_id(f"{MULTON}|owner|{HOLDINGS}") in FORM_ID.findall(card)
    every = {i for p in out.rglob("*.html") for i in FORM_ID.findall(p.read_text(encoding="utf-8"))}
    assert every and every <= set(ids) and ids == sorted(ids)
    assert 'action="/report.php"' in card and 'name="website"' in card


def test_unconfirmed_links_and_company_page_have_forms(site_out):
    out = site_out
    temnyy = page(out, "/brand/temnyy/")
    assert resolve.edge_id("brand:temnyy|uses_trademark|tm:999002") in FORM_ID.findall(temnyy)
    company = page(out, "/company/ch-che-000-000-001/")
    assert resolve.edge_id(f"{AG}|chain_end|end:public_company") in FORM_ID.findall(company)
    assert "Не исследовано" not in FORM_ID.sub("", temnyy).split("Не исследовано")[0][-200:]  # у синтетического шага формы нет


def test_rechecked_date_is_shown(con, settings, export_dir):
    claim = con.execute("SELECT id FROM claim WHERE subject = ? AND relation = 'owner' AND object = ?",
                        (MULTON, HOLDINGS)).fetchone()[0]
    con.execute("INSERT INTO claim_check(claim_id, checked_at, result) VALUES (?, '2026-10-08T12:00:00+00:00', "
                "'confirmed')", (claim,))
    export.run(con, settings)
    build.build(export_dir, settings.site)
    assert "перепроверено 08.10.2026" in page(settings.site.out_dir, "/brand/dobryy/")


def test_thanks_page_and_handler_are_published(site_out):
    out = site_out
    assert "noindex" in page(out, "/report/thanks/")
    assert (out / "report.php").read_bytes() == (build.HERE / "php" / "report.php").read_bytes()
