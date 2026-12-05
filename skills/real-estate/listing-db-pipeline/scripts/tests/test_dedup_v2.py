"""去重 v2 測試（Ed 2026-12-05）：去重信心度、街巷相同、格局（幾房幾廳幾衛）、
價格不作為相同與否依據（>10% 只降信心度）、封面特徵值剛好相同可逕認相同。"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from housedb import db, match  # noqa: E402


def _prop(conn, **f):
    base = dict(kind="住宅", city="台北市", district="中山區", road="A路",
                lat=25.07, lng=121.52, building_type="公寓", floor=3, total_floors=5,
                building_ping=30.0, main_ping=25.0)
    base.update(f)
    cols = ", ".join(base)
    return conn.execute(f"INSERT INTO property ({cols}) VALUES "
                        f"({', '.join('?' * len(base))})", list(base.values())).lastrowid


def _listing(conn, source_id, *, pid=None, price=20_000_000, photo=None, **attrs):
    a = dict(road="A路", floor=3, total_floors=5, building_ping=30.0, main_ping=25.0,
             total_price=price, coords=[[25.07, 121.52]], kind="住宅")
    a.update(attrs)
    conn.execute(
        """INSERT INTO listing (source, source_id, listing_type, kind, url, attrs,
                                property_id, is_active, first_seen, last_seen)
           VALUES (?,?,?,?,?,?,?,1,'2026-12-01T00:00:00+00:00','2026-12-04T00:00:00+00:00')""",
        ("591", source_id, "sale", "住宅", f"https://test/{source_id}", json.dumps(a), pid))
    lid = conn.execute("SELECT MAX(id) FROM listing").fetchone()[0]
    conn.execute("INSERT INTO listing_snapshot (listing_id, fetched_at, price) VALUES (?,?,?)",
                 (lid, "2026-12-04T00:00:00+00:00", price))
    if photo:  # (sha256, dhash)：塞進 photo/listing_photo 讓 load_listings 看得到
        row = conn.execute("SELECT id FROM photo WHERE sha256=?", (photo[0],)).fetchone()
        pid_photo = row[0] if row else conn.execute(
            "INSERT INTO photo (sha256, path, dhash, created_at) VALUES (?,?,?,'x')",
            (photo[0], f"/p/{photo[0]}.jpg", photo[1])).lastrowid
        conn.execute("INSERT INTO listing_photo (listing_id, photo_id, position) VALUES (?,?,0)",
                     (lid, pid_photo))
    conn.commit()
    return lid


def _run(conn):
    match.run(conn, db.load_listings(conn))


def test_different_lane_vetoed(tmp_path):
    """同路段但不同巷弄：即使其他條件全同，也不可判同一物件（Ed 指定街巷優先）。"""
    conn = db.connect(str(tmp_path / "t.db"))
    _listing(conn, "X1", address="A路100巷5弄3號")
    _listing(conn, "X2", address="A路200巷2弄1號")
    _run(conn)
    assert conn.execute("SELECT COUNT(*) FROM property").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM match_pair WHERE score>=0.5").fetchone()[0] == 0, \
        "不同巷弄不該被視為可能相同"


def test_same_lane_different_number_merges(tmp_path):
    conn = db.connect(str(tmp_path / "t.db"))
    _listing(conn, "Y1", address="A路100巷5弄3號")
    _listing(conn, "Y2", address="A路100巷5弄5號")
    _run(conn)
    assert conn.execute("SELECT COUNT(*) FROM property WHERE duplicated=0").fetchone()[0] == 1


def test_price_gap_neutral_but_lowers_confidence(tmp_path):
    """價差 10% 內不影響；>10% 仍合併（軟去重），但信心度扣 0.1 並註記。"""
    conn = db.connect(str(tmp_path / "t.db"))
    _listing(conn, "P1", price=20_000_000)
    _listing(conn, "P2", price=16_000_000)  # 差 20%
    _run(conn)
    assert conn.execute("SELECT COUNT(*) FROM property WHERE duplicated=0").fetchone()[0] == 1
    row = conn.execute("SELECT dedup_confidence, dedup_review, dedup_note FROM listing "
                       "WHERE duplicated<>0").fetchone()
    assert row[0] == 0.9 and row[1] == 0 and "價格差超過10%" in row[2]


def test_layout_rooms_baths(tmp_path):
    """3房2廳2衛 vs 3房2廳1衛：可合併但分數降低；房數差 >1：逕判不同。"""
    conn = db.connect(str(tmp_path / "t.db"))
    _listing(conn, "L1", rooms=3, halls=2, baths=2)
    _listing(conn, "L2", rooms=3, halls=2, baths=1)
    _listing(conn, "L3", rooms=5, halls=2, baths=2)
    _run(conn)
    same = conn.execute("SELECT property_id FROM listing WHERE source_id IN ('L1','L2') "
                        "AND property_id IS NOT NULL").fetchall()
    assert len({r[0] for r in same}) == 1, "衛浴差異不該拆開"
    l3 = conn.execute("SELECT property_id, duplicated FROM listing WHERE source_id='L3'").fetchone()
    assert l3[0] is None or l3[1] == 0, "房數差 2 應為不同物件"


def test_photo_exact_merges_without_coords(tmp_path):
    """座標與坪數都缺，但封面特徵值剛好相同 → 逕認相同（Ed 12-05）。"""
    conn = db.connect(str(tmp_path / "t.db"))
    ph = ("sha-abc", "dhash-1111")
    _listing(conn, "PH1", photo=ph, coords=[], building_ping=None, main_ping=None, floor=None)
    _listing(conn, "PH2", photo=ph, coords=[], building_ping=None, main_ping=None, floor=None)
    _run(conn)
    pids = conn.execute("SELECT property_id FROM listing WHERE property_id IS NOT NULL "
                        "AND property_id IN (SELECT id FROM property WHERE duplicated=0)").fetchall()
    assert len({r[0] for r in pids}) == 1


def test_confidence_fields(tmp_path):
    """主要記錄信心度 NULL；重複記錄有分數、低信心（<0.90）標記人工複核。"""
    conn = db.connect(str(tmp_path / "t.db"))
    _listing(conn, "C1", address="A路100巷1弄2號")
    _listing(conn, "C2", address="A路100巷1弄2號")
    _listing(conn, "C3", address="A路100巷1弄2號", price=20_000_000,
             building_ping=20.0, main_ping=17.0)  # 坪數差 33% → 降分
    _run(conn)
    main = conn.execute("SELECT dedup_confidence FROM listing WHERE duplicated=0 "
                        "AND property_id IN (SELECT property_id FROM listing "
                        "WHERE source_id IN ('C1','C2') AND duplicated<>0)").fetchall()
    assert all(r[0] is None for r in main), "主要記錄不需要信心度"
    dup = conn.execute("SELECT dedup_confidence, dedup_review FROM listing "
                       "WHERE source_id IN ('C1','C2') AND duplicated<>0").fetchone()
    assert dup[0] is not None and dup[0] >= 0.90
    grp = conn.execute("SELECT property_id FROM listing WHERE source_id='C1'").fetchone()[0]
    dup2 = conn.execute("SELECT property_id, duplicated FROM listing WHERE source_id='C2'").fetchone()
    assert dup2[0] == grp, "C1/C2 同物件"
    c3 = conn.execute("SELECT property_id FROM listing WHERE source_id='C3'").fetchone()[0]
    assert c3 != grp, "坪數差過大應判定為不同物件，不該被誤併"
