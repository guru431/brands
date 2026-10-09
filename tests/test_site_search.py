from brands.site.data import Data
from brands.site.search import search_index
from sitedata import make_export


def test_search_index_covers_brands_orgs_and_groups(con, settings):
    docs = {doc["id"]: doc for doc in search_index(Data.load(make_export(con, settings)))}
    dobryy = docs["b:dobryy"]
    assert (dobryy["t"], dobryy["n"], dobryy["u"], dobryy["s"]) == ("b", "Добрый", "/brand/dobryy/",
                                                                    "Соки, нектары, морсы")
    assert "dobryy" in dobryy["a"].split()
    assert "рич" in docs["b:rich"]["a"].split()
    multon = docs["o:7701215046"]
    assert multon["i"] == "7701215046" and multon["s"] == "Россия" and multon["u"] == "/company/7701215046/"
    group = docs["g:ch-che-000-000-001"]
    assert group["u"] == "/group/ch-che-000-000-001/" and group["s"] == "2 бренда" and group["i"] == ""
    assert "g:7701215046" not in docs  # «Мултон» — не верхний владелец
    assert len({d["id"] for d in docs.values()}) == len(docs)
