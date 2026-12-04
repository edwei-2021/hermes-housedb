"""坪數口徑（area_basis）的測試：單價只認權狀坪數（決定紀錄 2026-12-04 C）。

涵蓋：area_basis_of 標籤判斷、舊資料庫冪等補欄位、parser 只在來源標籤明確時
寫入口徑、查詢與單價排序對「使用／未知」口徑不顯示單價。
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from housedb import db, match, normalize as N, query  # noqa: E402
from housedb.parsers.base import empty_listing, fill_common  # noqa: E402

SNAP = {"url": "https://x.tw/1", "final_url": "https://x.tw/1", "status": 200,
        "fetched_at": "2026-12-04T00:00:00+00:00", "title": "", "text": "",
        "meta": {}, "iframes": [], "links": [], "images": [], "xhr": [], "html": ""}


# ---------------------------------------------------------------- 標籤判斷

@pytest.mark.parametrize("label, want", [
    ("權狀坪數", "權狀"),
    ("登記坪數", "權狀"),
    ("權狀面積", "權狀"),
    ("使用坪數", "使用"),
    ("使用面積", "使用"),
    ("建坪", None),          # 含糊：不猜
    ("坪數", None),
    ("主坪數", None),
    (None, None),
])
def test_area_basis_of(label, want):
    assert N.area_basis_of(label) == want


# ---------------------------------------------------------------- 遷移

def test_new_db_has_area_basis(tmp_path):
    conn = db.connect(str(tmp_path / "n.db"))
    cols = {r[1] for r in conn.execute("PRAGMA table_info(property)")}
    assert "area_basis" in cols


def test_migrate_adds_column_idempotent(tmp_path):
    """舊庫（沒有 area_basis）再連線時補上欄位；重複執行不报错、舊資料不動。"""
    path = str(tmp_path / "old.db")
    conn = db.connect(path)
    conn.execute("INSERT INTO property (id, kind, building_ping) VALUES (1, '公寓', 30.5)")
    conn.commit()
    # 模擬舊版：把欄位拿掉（SQLite 3.35+ 支援 DROP COLUMN）
    conn.execute("ALTER TABLE property DROP COLUMN area_basis")
    assert "area_basis" not in {r[1] for r in conn.execute("PRAGMA table_info(property)")}
    conn.close()

    conn = db.connect(path)                      # 重新連線時冪等補回欄位
    cols = {r[1] for r in conn.execute("PRAGMA table_info(property)")}
    assert "area_basis" in cols
    db._migrate(conn)                            # 再跑一次也不能出錯
    row = conn.execute("SELECT building_ping, area_basis FROM property WHERE id=1").fetchone()
    assert row[0] == 30.5 and row[1] is None     # 舊資料口徑維持未知


# ---------------------------------------------------------------- parser

@pytest.mark.parametrize("labels, text, want", [
    (["權狀坪數"], "權狀坪數：30.5坪", "權狀"),
    (["登記坪數"], "登記坪數 22.1 坪", "權狀"),
    (["使用坪數"], "使用坪數：25坪", "使用"),
    (["建坪"], "建坪：30坪", None),               # 來源沒說口徑 → 不寫
    (["權狀坪數"], "建坪：30坪", None),           # 標籤沒命中 → 維持 None
])
def test_fill_common_sets_basis_only_when_explicit(labels, text, want):
    d = empty_listing()
    d["listing_type"] = "sale"
    fill_common(d, text, {"building_ping": labels}, SNAP)
    assert d["area_basis"] == want
    if want is not None:
        assert d["building_ping"] is not None    # 口徑明確時坪數照抓


# ---------------------------------------------------------------- 單價只認權狀

def _listing(source, sid, url, price, ping, basis, road):
    d = empty_listing()
    d.update(source=source, source_id=sid, url=url, listing_type="sale", kind="公寓",
             title=f"測試物件{sid}", price=price, building_ping=ping, area_basis=basis,
             city="台北市", district="中山區", road=road)
    return d


@pytest.fixture
def two_houses(tmp_path):
    """兩間同樣 3,000萬/30坪 的房子：一間口徑權狀、一間口徑使用。"""
    conn = db.connect(str(tmp_path / "a.db"))
    now = "2026-12-04T00:00:00+00:00"
    db.upsert_listing(conn, _listing("t1", "A", "https://t.tw/1", 30_000_000, 30.0, "權狀", "甲路1巷"), now, None)
    db.upsert_listing(conn, _listing("t1", "B", "https://t.tw/2", 30_000_000, 30.0, "使用", "乙路2巷"), now, None)
    db.upsert_listing(conn, _listing("t1", "C", "https://t.tw/3", 30_000_000, 30.0, None, "丙路3巷"), now, None)
    conn.commit()
    match.run(conn, db.load_listings(conn))
    return conn


def props_by_sid(conn):
    out = {}
    for p in query.search(conn, source="t1", limit=10)["properties"]:
        sid = p["listings"][0]["source_id"]
        out[sid] = p
    return out


def test_unit_price_only_for_registered_area(two_houses):
    ps = props_by_sid(two_houses)
    assert ps["A"]["unit_price"] == 1_000_000          # 3,000萬 / 30 坪（權狀）
    assert ps["B"]["unit_price"] is None               # 使用坪：不顯示單價
    assert ps["C"]["unit_price"] is None               # 口徑未知：不顯示單價


def test_unit_price_sort_ignores_other_basis(two_houses):
    r = query.search(two_houses, listing_type="sale", sort="unit_price", limit=10)
    priced = [p for p in r["properties"] if p.get("unit_price") is not None]
    assert {p["listings"][0]["source_id"] for p in priced} == {"A"}
