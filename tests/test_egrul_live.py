"""Живой egrul.nalog.ru: выписка и поиск «Мултон Партнерс» (ЕГРЮЛ на 09.10.2026)."""
import pytest

from brands import config, countries
from brands.http import Http
from brands.sources.egrul import Egrul

pytestmark = pytest.mark.integration


def test_live_extract_and_search(tmp_path):
    http = Http(tmp_path / "cache", config.load().host_intervals)
    try:
        client = Egrul(http)
        candidates, _ = client.search("МУЛТОН ПАРТНЕРС")
        assert "7701215046" in {c.inn for c in candidates}
        card, _ = client.company("7701215046")
        assert client.used == 1
        (holder,) = card.founders_foreign
        assert (holder.reg_no, holder.share, countries.to_iso(holder.country_raw)) == ("58229906", 100.0, "NL")
    finally:
        http.close()
