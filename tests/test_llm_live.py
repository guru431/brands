import os

import pytest

from brands import config, llm
from brands.cli import load_env_file
from brands.http import Http


@pytest.mark.integration
def test_gateway_extracts_an_obvious_owner(tmp_path):
    os.environ.pop("BRANDS_NO_DOTENV", None)
    load_env_file(config.ROOT / ".env")
    client = llm.from_env(Http(tmp_path / "c", {"default": 0.0}))
    text = "Единственным участником ООО «Мултон Партнерс» с долей 100% является Coca-Cola HBC Holdings B.V."
    claims = llm.extract_ownership(client, subject="ООО «Мултон Партнерс»", text=text)
    assert any(c.relation == "owner" and "Coca-Cola HBC" in c.object_name for c in claims)
