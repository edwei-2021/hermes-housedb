"""搜尋、空間索引與 blocking 的測試。"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from housedb import db, match, parsers, query  # noqa: E402
from housedb.parsers.base import empty_listing  # noqa: E402

FIX = Path(__file__).resolve().parents[2] / "examples" / "fixtures"
DEDUP_SET = ["591_20810925.json", "sinyi_6128CP.json", "synthetic_591_neighbor.json",
             "synthetic_591_rent.json", "synthetic_sinyi_3F.json"]


@pytest.fixture
def conn(tmp_path):
    c = db.connect(str(tmp_path / "s.db"))
    for name in DEDUP_SET:
        snap = json.loads((FIX / name).read_text(encoding="utf-8"))
        db.upsert_listing(c, parsers.parse(snap), snap["fetched_at"], db.save_raw(c, snap))
    c.commit()
    match.run(c, db.load_listings(c))
    return c


def pid_of(conn, source, sid):
    return conn.execute("SELECT property_id FROM listing WHERE source=? AND source_id=?",
                        (source, sid)).fetchone()[0]


# ---------------------------------------------------------------- 指定物件

def test_search_by_url_with_query_string(conn):
    r = query.search(conn, url="https://sale.591.com.tw/home/house/detail/2/20810925.html?utm=x")
    assert r["total"] == 1
    srcs = {(l["source"], l["source_id"]) for l in r["properties"][0]["listings"]}
    assert ("sinyi", "6128CP") in srcs and ("591", "99999901") in srcs


def test_search_by_source_id(conn):
    r = query.search(conn, source="sinyi", source_id="6128CP")
    assert r["properties"][0]["property_id"] == pid_of(conn, "591", "20810925")


def test_search_unknown_listing(conn):
    r = query.search(conn, url="https://www.sinyi.com.tw/buy/house/NOPE00")
    assert r["total"] == 0 and r["notes"]


def test_search_before_dedupe(tmp_path):
    c = db.connect(str(tmp_path / "n.db"))
    snap = json.loads((FIX / "sinyi_6128CP.json").read_text(encoding="utf-8"))
    db.upsert_listing(c, parsers.parse(snap), snap["fetched_at"], None)
    r = query.search(c, source="sinyi", source_id="6128CP")
    assert r["total"] == 0 and "dedupe" in r["notes"][0] and r["listings"]


# ---------------------------------------------------------------- 位置

def test_rtree_built_and_synced(conn):
    assert db.has_rtree(conn)
    n_prop = conn.execute("SELECT COUNT(*) FROM property WHERE lat IS NOT NULL").fetchone()[0]
    assert conn.execute("SELECT COUNT(*) FROM property_rtree").fetchone()[0] == n_prop
    match.run(conn, db.load_listings(conn))       # 重跑後不能殘留舊的點
    assert conn.execute("SELECT COUNT(*) FROM property_rtree").fetchone()[0] == n_prop


def test_search_near_radius_and_sort(conn):
    center = (25.058703, 121.539745)               # 信義 6128CP 的座標
    r = query.search(conn, near=center, radius_m=20)
    ids = [p["property_id"] for p in r["properties"]]
    assert pid_of(conn, "sinyi", "6128CP") in ids
    assert pid_of(conn, "591", "99999902") not in ids          # 隔壁棟約 40 公尺
    r = query.search(conn, near=center, radius_m=100)
    d = [p["distance_m"] for p in r["properties"]]
    assert len(d) == 3 and d == sorted(d)


def test_search_near_property_excludes_self(conn):
    me = pid_of(conn, "sinyi", "6128CP")
    r = query.search(conn, near_property=me, radius_m=100)
    assert me not in [p["property_id"] for p in r["properties"]] and r["total"] == 2


def test_bbox_fallback_without_rtree(conn):
    conn.execute("DROP TABLE property_rtree")
    assert not db.has_rtree(conn)
    r = query.search(conn, near=(25.058703, 121.539745), radius_m=100)
    assert r["total"] == 3


# ---------------------------------------------------------------- 條件

def test_search_filters(conn):
    r = query.search(conn, road="合江", listing_type="sale", max_price=20_800_000, min_rooms=4)
    assert [l["source_id"] for p in r["properties"] for l in p["listings"]] == ["TEST3F"]
    r = query.search(conn, min_ping=29, building_type="公寓")
    assert r["total"] == 1 and r["properties"][0]["building_ping"] == 29.8
    r = query.search(conn, listing_type="rent")
    assert r["total"] == 1 and all(l["listing_type"] == "rent" for l in r["properties"][0]["listings"])
    r = query.search(conn, multi_listing=True)
    assert r["total"] == 1
    r = query.search(conn, floor=3)
    assert r["total"] == 1


def test_sort_and_limit(conn):
    r = query.search(conn, listing_type="sale", sort="price", limit=2)
    prices = [p["min_sale_price"] for p in r["properties"]]
    assert r["total"] == 3 and len(prices) == 2 and prices == sorted(prices)
    r = query.search(conn, sort="listings", limit=1)
    assert len(r["properties"][0]["listings"]) == 3


@pytest.mark.parametrize("s,lt,exp", [("2000", None, 20_000_000), ("2000萬", "sale", 20_000_000),
                                      ("25000", "rent", 25_000), ("1.2億", None, 120_000_000)])
def test_parse_price_arg(s, lt, exp):
    assert query.parse_price_arg(s, lt) == exp


def test_parse_latlng_rejects_swapped():
    with pytest.raises(ValueError):
        query.parse_latlng("121.5,25.05")


# ---------------------------------------------------------------- blocking

def _l(i, road="合江街", coords=None, ping=26.0, floor=4):
    d = empty_listing()
    d.update(id=i, listing_type="sale", district="中山區", road=road, building_ping=ping,
             floor=floor, coords=coords or [])
    return d


def test_blocking_same_road_far_apart_not_paired():
    a = _l(1, coords=[(25.0500, 121.5300)])
    b = _l(2, coords=[(25.0600, 121.5400)])      # 同路段但相距 1 公里以上
    assert match.candidate_pairs([a, b]) == set()


def test_blocking_road_fallback_for_missing_coords():
    a = _l(1, coords=[(25.0500, 121.5300)])
    b = _l(2)                                     # 沒有座標，只能靠路段
    c = _l(3, road="錦州街")
    assert match.candidate_pairs([a, b, c]) == {(1, 2)}


def test_blocking_skips_area_mismatch():
    a = _l(1, coords=[(25.05, 121.53)], ping=26.0)
    b = _l(2, coords=[(25.05, 121.53)], ping=30.0)
    c = _l(3, coords=[(25.05, 121.53)], ping=26.5)
    assert match.candidate_pairs([a, b, c]) == {(1, 3)}
