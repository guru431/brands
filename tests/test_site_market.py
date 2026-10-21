"""Доля полки на синтетической выгрузке: 10 товаров (tests/sitedata.py)."""
import pytest

from brands.site import market
from brands.site.data import Data
from sitedata import AG, LOOP_B, MAGNIT, NASTY, make_export


@pytest.fixture
def d(con, settings):
    return Data.load(make_export(con, settings))


def test_niches_and_totals(d):
    m = market.market(d)
    assert m.niches == ("water", "soda", "juice", "tea-kvass") and m.total == 10
    assert m.items == {"water": 4, "soda": 1, "juice": 4, "tea-kvass": 1}
    assert market.market(d) is m  # считается один раз на сборку


def test_rows_share_and_position(d):
    (juice,) = market.rows(d, "juice")
    assert (juice["ref"], juice["items"], juice["share"], juice["pos"]) == (AG, 4, 100.0, 1)
    assert juice["brands"] == [("dobryy", 3), ("rich", 1)]
    assert [(r["ref"], r["share"]) for r in market.rows(d, "water")] == [(MAGNIT, 50.0)]
    assert market.unknown(d, "water") == {"items": 2, "share": 50.0, "brands": [("pustoy", 2)]}
    assert market.unknown(d, "juice") == {"items": 0, "share": 0.0, "brands": []}


def test_section_aggregates_niches_and_ranks(d):
    rows = market.rows(d, "drinks")
    assert [(r["ref"], r["share"], r["pos"]) for r in rows] == [(AG, 40.0, 1), (MAGNIT, 20.0, 2), (NASTY, 10.0, 3),
                                                              (LOOP_B, 10.0, 4)]
    assert market.ranking(d) == [AG, MAGNIT, NASTY, LOOP_B] and market.owner_items(d, AG) == 4
    assert market.unknown(d, "drinks")["share"] == 20.0 and market.whole(d, "drinks") == 10


def test_brand_with_two_owners_is_split(d):
    d.brands["rich"]["tops"] = [AG, MAGNIT]
    d.memo.clear()
    assert {r["ref"]: r["items"] for r in market.rows(d, "juice")} == {AG: 3.5, MAGNIT: 0.5}
    assert sum(r["share"] for r in market.rows(d, "juice")) == 100.0


def test_conditional_split_and_single_group_view(d):
    """Равное деление марки между группами — договорённость расчёта: сколько товаров поделено и как выглядят доли
    без таких марок (другой знаменатель); действующий расчёт не меняется."""
    assert market.split(d, "juice") == {"items": 0.0, "brands": 0}
    d.brands["rich"]["tops"] = [AG, MAGNIT]
    d.memo.clear()
    assert market.split(d, "juice") == {"items": 1.0, "brands": 1}
    assert market.split(d, "drinks") == {"items": 1.0, "brands": 1}
    single = market.single(d, "juice")
    assert single["total"] == 3 and single["split_items"] == 1.0 and single["unknown_items"] == 0
    assert single["rows"] == [{"ref": AG, "items": 3, "share": 100.0}]
    water = market.single(d, "water")  # без группы — тоже вне знаменателя этого вида
    assert water["total"] == 2 and water["unknown_items"] == 2 and water["rows"] == [{"ref": MAGNIT, "items": 2,
                                                                                       "share": 100.0}]
    assert {r["ref"]: r["items"] for r in market.rows(d, "juice")} == {AG: 3.5, MAGNIT: 0.5}  # основной расчёт прежний


def test_owner_niches(d):
    (juice,) = market.owner_niches(d, AG)
    assert (juice["niche"], juice["share"], juice["pos"], juice["of"]) == ("juice", 100.0, 1, 1)
    assert market.owner_niches(d, "org:ru:7000000000") == []


def test_matrix_of_section(d):
    mx = market.matrix(d, "drinks")
    assert mx["niches"] == ["water", "soda", "juice", "tea-kvass"]
    assert mx["rows"][0] == {"ref": AG, "share": 40.0, "cells": [0.0, 0.0, 100.0, 0.0]}
    assert mx["unknown"] == {"share": 20.0, "cells": [50.0, 0.0, 0.0, 0.0]}
    assert len(market.matrix(d, "drinks", limit=2)["rows"]) == 2


def test_category_without_items_has_no_market(d):
    assert market.rows(d, "energy-beer") == [] and market.whole(d, "energy-beer") == 0
    assert market.matrix(d, "dairy") is None
    assert market.unknown(d, "energy-beer") == {"items": 0, "share": 0.0, "brands": []}


def test_unknown_category_in_shelf_is_skipped(d):
    d.brands["rich"]["shelf"] = {"gone": 5}
    d.memo.clear()
    assert market.market(d).total == 9
