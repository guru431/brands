from brands.site.search import search_index


def test_search_index_covers_brands_orgs_and_groups(d):
    docs = {doc["id"]: doc for doc in search_index(d)}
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
