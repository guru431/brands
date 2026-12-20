import pytest

from brands.http import Http
from brands.sources import gleif


@pytest.mark.integration
def test_live_multon_parent(tmp_path):
    client = gleif.Gleif(Http(tmp_path / "c", {"default": 1.1}))
    record, _, _ = client.find(reg_no="58229906", country="NL")
    assert record and "Coca-Cola HBC" in record.name
    parent, _, _ = client.parent(record.lei)
    assert parent.record or parent.exception
