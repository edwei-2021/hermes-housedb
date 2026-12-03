"""實價登錄 CSV 匯入（lvr_ref）的測試：合成 CSV（big5 與 utf-8-sig），離線。

涵蓋：買賣與租賃的標頭對應（單價元 vs 單價元(每月)）、big5 編碼、
地址拆出 city/district/road、重複匯入去重、refs_for 過濾與時間窗。
"""
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from housedb import db, lvr_ref  # noqa: E402

SALE_CSV = """都市,鄉鎮市區,地址,交易日,總價元,單價元,類型
台北市,中山區,台北市中山區中山北路一段100巷3弄5號,114.05.06,"35,000,000","1,150,000",房地Second型交易
台北市,大安區,台北市大安區和平東路二段200巷7號,115.10.01,"80,000,000","2,300,000",房地Second型交易
"""

RENT_CSV = """鄉鎮市區,建物位置,交易日,單價元(每月),租賃Types
中山區,台北市中山區中山北路一段100巷9號,115.08.15,"22,000",住宅
"""


@pytest.fixture
def sale_big5(tmp_path):
    p = tmp_path / "sale_big5.csv"
    p.write_bytes(SALE_CSV.encode("big5"))
    return p


@pytest.fixture
def conn(tmp_path):
    return db.connect(str(tmp_path / "l.db"))


def test_import_sale_big5(sale_big5, conn):
    n = lvr_ref.import_csv(conn, sale_big5, "lvr_sale")
    assert n == 2
    rows = [dict(r) for r in conn.execute("SELECT * FROM price_ref ORDER BY date")]
    assert all(r["source"] == "lvr_sale" for r in rows)
    first = rows[0]
    assert first["door"] == "台北市中山區中山北路一段100巷3弄5號"
    assert first["city"] == "台北市" and first["district"] == "中山區"
    assert "中山北路" in (first["road"] or "")
    assert first["date"] == "2025-05-06"                  # 民國年轉 ISO
    assert first["total"] == 35_000_000 and first["unit_price"] == 1_150_000


def test_import_rent_utf8_sig(tmp_path, conn):
    p = tmp_path / "rent.csv"
    p.write_bytes(RENT_CSV.encode("utf-8-sig"))
    assert lvr_ref.import_csv(conn, p, "lvr_rent") == 1
    r = conn.execute("SELECT date, unit_price, note FROM price_ref").fetchone()
    assert r[0] == "2026-08-15"
    assert r[1] == 22_000                                  # 租賃單價 = 元/月
    assert r[2] == "住宅"


def test_import_twice_dedupes(sale_big5, conn):
    assert lvr_ref.import_csv(conn, sale_big5, "lvr_sale") == 2
    assert lvr_ref.import_csv(conn, sale_big5, "lvr_sale") == 0   # 同檔重匯不重複
    assert conn.execute("SELECT COUNT(*) FROM price_ref").fetchone()[0] == 2


def test_bad_source_rejected(sale_big5, conn):
    with pytest.raises(ValueError):
        lvr_ref.import_csv(conn, sale_big5, "lvr_other")


def test_refs_for_filters(sale_big5, tmp_path, conn):
    lvr_ref.import_csv(conn, sale_big5, "lvr_sale")
    rent = tmp_path / "r.csv"
    rent.write_bytes(RENT_CSV.encode("big5"))
    lvr_ref.import_csv(conn, rent, "lvr_rent")

    assert len(lvr_ref.refs_for(conn)) == 3
    assert len(lvr_ref.refs_for(conn, source="lvr_rent")) == 1
    zh = lvr_ref.refs_for(conn, district="中山區")
    assert len(zh) == 2 and {r["source"] for r in zh} == {"lvr_sale", "lvr_rent"}
    assert len(lvr_ref.refs_for(conn, road="和平東路")) == 1
    # 時間窗：超過 days 的舊紀錄被隔開
    old_date = (date.today() - timedelta(days=1200)).isoformat()
    conn.execute("INSERT INTO price_ref (source, city, district, door, date, total, unit_price)"
                 " VALUES ('lvr_sale','台北市','中山區','台北市中山區舊址1號',?,1000,50000)",
                 (old_date,))
    conn.commit()
    ids = {r["door"] for r in lvr_ref.refs_for(conn, district="中山區", days=1095)}
    assert "台北市中山區舊址1號" not in ids and len(ids) == 2
    all_ids = {r["door"] for r in lvr_ref.refs_for(conn, district="中山區", days=0)}
    assert "台北市中山區舊址1號" in all_ids and len(all_ids) == 3   # days=0 不加時間窗
