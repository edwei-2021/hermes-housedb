"""軟去重測試（Ed 2026-12-04）：重複紀錄一律保留、duplicated 指向主要紀錄、
搜尋預設跳過重複、主要頁面下架時由重複紀錄接班。"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from housedb import db, lifecycle, match  # noqa: E402


def _prop(conn, **f):
    base = dict(kind="住宅", city="台北市", district="中山區", road="中山北路",
                lat=25.07, lng=121.52, building_type="公寓", floor=3, total_floors=5,
                building_ping=30.0, main_ping=25.0)
    base.update(f)
    cols = ", ".join(base)
    return conn.execute(f"INSERT INTO property ({cols}) VALUES "
                        f"({', '.join('?' * len(base))})", list(base.values())).lastrowid


def _listing(conn, source, source_id, url, *, pid=None, active=1, **attrs):
    attrs.setdefault("total_price", 20_000_000)
    attrs.setdefault("coords", [[25.07, 121.52]])
    attrs.setdefault("kind", "住宅")
    conn.execute(
        """INSERT INTO listing (source, source_id, listing_type, kind, url, attrs,
                                property_id, is_active, first_seen, last_seen)
           VALUES (?,?,?,?,?,?,?,?,'2026-12-01T00:00:00+00:00','2026-12-04T00:00:00+00:00')""",
        (source, source_id, "sale", "住宅", url, json.dumps(attrs), pid, active))
    lid = conn.execute("SELECT MAX(id) FROM listing").fetchone()[0]
    conn.execute("INSERT INTO listing_snapshot (listing_id, fetched_at, price) VALUES (?,?,?)",
                 (lid, "2026-12-04T00:00:00+00:00", attrs["total_price"]))
    conn.commit()
    return lid


def _unit_attrs(road, floor, price=20_000_000):
    return dict(road=road, floor=floor, total_floors=5, building_ping=30.0, main_ping=25.0,
                total_price=price, coords=[[25.07, 121.52]])


def _same_unit(road, floor):
    return ({"source": "591", "source_id": f"A{road}{floor}", "url": f"https://591.test/{road}{floor}"},
            {"source": "sinyi", "source_id": f"B{road}{floor}", "url": f"https://sinyi.test/{road}{floor}"})


def test_duplicates_kept_and_pointer(tmp_path):
    conn = db.connect(str(tmp_path / "t.db"))
    for road, floor in (("A路", 3), ("B路", 2)):
        a, b = _same_unit(road, floor)
        pa, pb = _prop(conn, road=road, floor=floor), _prop(conn, road=road, floor=floor)
        _listing(conn, a["source"], a["source_id"], a["url"], pid=pa, **_unit_attrs(road, floor))
        _listing(conn, b["source"], b["source_id"], b["url"], pid=pb, **_unit_attrs(road, floor))
    match.run(conn, db.load_listings(conn))
    dups = conn.execute("SELECT id, duplicated FROM property WHERE duplicated <> 0").fetchall()
    assert len(dups) == 2, "重複的標的紀錄要保留並標記 duplicated"
    assert conn.execute("SELECT COUNT(*) FROM property").fetchone()[0] == 4, "一律不刪"
    for d in dups:
        main = conn.execute("SELECT id FROM property WHERE id=? AND duplicated=0",
                            (d["duplicated"],)).fetchone()
        assert main is not None
    conn.close()


def test_search_skips_duplicates(tmp_path):
    from housedb import query
    conn = db.connect(str(tmp_path / "t.db"))
    a, b = _same_unit("C路", 3)
    pa, pb = _prop(conn, road="C路", floor=3), _prop(conn, road="C路", floor=3)
    _listing(conn, a["source"], a["source_id"], a["url"], pid=pa, **_unit_attrs("C路", 3))
    _listing(conn, b["source"], b["source_id"], b["url"], pid=pb, **_unit_attrs("C路", 3))
    match.run(conn, db.load_listings(conn))
    assert conn.execute("SELECT COUNT(*) FROM property WHERE duplicated<>0").fetchone()[0] == 1
    assert query.search(conn, road="C路")["total"] == 1, "搜尋預設跳過重複紀錄"
    assert query.search(conn, road="C路", include_duplicates=True)["total"] == 2
    conn.close()


def test_primary_promotion_on_delisting(tmp_path):
    from housedb import lifecycle
    conn = db.connect(str(tmp_path / "t.db"))
    pid = _prop(conn, road="D路", floor=4)
    l1 = _listing(conn, "591", "D1", "https://591.test/D1", pid=pid, price=20_000_000)
    l2 = _listing(conn, "sinyi", "D2", "https://sinyi.test/D2", pid=pid, price=20_000_000)
    lifecycle.refresh(conn, at="2026-12-04T01:00:00+00:00")
    # 主要刊登只有一筆（duplicated=0），另一筆指向主要刊登
    rows = {r["id"]: r["duplicated"] for r in
            conn.execute("SELECT id, duplicated FROM listing WHERE property_id=?", (pid,))}
    assert list(rows.values()).count(0) == 1
    primary = next(i for i, d in rows.items() if d == 0)
    other = next(i for i in rows if i != primary)
    assert rows[other] == primary
    # 主要刊登下架 → 刷新後由剩下的刊登接班，且下架紀錄不刪
    gone_id, other_id = primary, other
    conn.execute("UPDATE listing SET is_active=0, gone_at='2026-12-05T00:00:00+00:00', "
                 "gone_reason='404' WHERE id=?", (gone_id,))
    conn.commit()
    lifecycle.refresh(conn, at="2026-12-05T01:00:00+00:00")
    assert conn.execute("SELECT duplicated FROM listing WHERE id=?", (other_id,)).fetchone()[0] == 0
    assert conn.execute("SELECT duplicated FROM listing WHERE id=?", (gone_id,)).fetchone()[0] == other_id
    assert conn.execute("SELECT url FROM listing WHERE id=?", (gone_id,)).fetchone()[0], "下架網址要留著"
    conn.close()


def test_property_level_promotion(tmp_path):
    conn = db.connect(str(tmp_path / "t.db"))
    m = _prop(conn, road="E路", floor=5)
    d = _prop(conn, road="E路", floor=5)
    conn.execute("UPDATE property SET duplicated=? WHERE id=?", (m, d))
    lm = _listing(conn, "591", "E1", "https://591.test/E1", pid=m, price=20_000_000, active=0)
    ld = _listing(conn, "sinyi", "E2", "https://sinyi.test/E2", pid=d, price=20_000_000, active=1)
    assert lifecycle.promote_duplicates(conn, at="2026-12-05T02:00:00+00:00") == 1
    assert conn.execute("SELECT duplicated FROM property WHERE id=?", (d,)).fetchone()[0] == 0
    assert conn.execute("SELECT duplicated FROM property WHERE id=?", (m,)).fetchone()[0] == d
    ev = conn.execute("SELECT type FROM property_event WHERE property_id=? AND type='duplicate_promoted'",
                      (d,)).fetchone()
    assert ev is not None
    conn.close()
