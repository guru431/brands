import pytest

from brands.http import Http
from brands.sources import rospatent


@pytest.mark.integration
def test_passport_lists_csv(tmp_path):
    http = Http(tmp_path / "cache", {"default": 1.0})
    url, version = rospatent.latest_csv_url(http.get(rospatent.PASSPORT_URL).text())
    assert version >= "20261002" and url.endswith(".csv")
