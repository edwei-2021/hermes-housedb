"""內政部實價登錄（lvr）CSV 匯入 → price_ref 表（決定紀錄 2026-12-04 B）。

來源是使用者自行下載的 CSV 檔案（只讀，絕不修改）：
  不動產買賣 → source='lvr_sale'；租賃 → source='lvr_rent'。

欄位對應採候選名稱（內政部各期檔案欄位名稱不同）：
  鄉鎮市區 → district；地址／土地位置建物門牌／建物位置 → door；
  交易日 → date（ISO）；總價元 → total；單價元／單價元(每月) → unit_price。
city 與 road 從 door 以 normalize.normalize_address 拆解，拆不到時退回
CSV 的「都市」欄與 door 原文。CSV 編碼依次嘗試 utf-8-sig、big5、big5hkscf。
"""
from __future__ import annotations

import csv
import io
import sqlite3

from . import normalize as N

SOURCES = ("lvr_sale", "lvr_rent")
ENCODINGS = ("utf-8-sig", "big5", "big5hkscf")

# 表名稱 → 候選欄位名（依序試第一個出现的）
HEADER_CANDIDATES = {
    "city": ("都市", "縣市"),
    "district": ("鄉鎮市區",),
    "door": ("地址", "土地位置建物門牌", "建物位置"),
    "date": ("交易日",),
    "total": ("總價元",),
    "unit_price": ("單價元", "單價元(每月)", "單價元第二欄"),
    "note": ("類型", "租賃Types"),
}

PRICE_REF_SQL = """
CREATE TABLE IF NOT EXISTS price_ref (
    id         INTEGER PRIMARY KEY,
    source     TEXT NOT NULL,               -- lvr_sale / lvr_rent
    city TEXT, district TEXT, road TEXT,
    door       TEXT,                        -- 門牌原文
    date       TEXT,                        -- ISO 交易日
    total      REAL,                        -- 總價（元）
    unit_price REAL,                        -- 單價（元；租賃為元/月）
    note       TEXT
)"""


def ensure_table(conn: sqlite3.Connection) -> None:
    conn.execute(PRICE_REF_SQL)


def _decode(path) -> str:
    """讀 CSV 文字：依序嘗試 utf-8-sig / big5 / big5hkscf。"""
    data = open(path, "rb").read()
    last = None
    for enc in ENCODINGS:
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, LookupError) as e:
            last = e
    raise ValueError(f"無法用 {ENCODINGS} 解碼 {path}：{last}")


def _header_map(fieldnames) -> dict:
    """{內部鍵: CSV 實際欄名}，依候選順序。"""
    actual = {(f or "").strip(): f for f in fieldnames or []}
    out = {}
    for key, cands in HEADER_CANDIDATES.items():
        for c in cands:
            if c in actual:
                out[key] = actual[c]
                break
    return out


def _num(v):
    v = N.to_number(str(v).replace(",", "")) if v not in (None, "") else None
    return v


def import_csv(conn: sqlite3.Connection, path, source: str) -> int:
    """匯入一份 lvr CSV，回傳寫入筆數。既有的相同 (source, door, date, total) 不重複匯入。"""
    if source not in SOURCES:
        raise ValueError(f"source 必須是 {SOURCES} 之一：{source}")
    ensure_table(conn)
    text = _decode(path)
    rows = csv.DictReader(io.StringIO(text))
    cols = _header_map(rows.fieldnames)
    if "door" not in cols or "date" not in cols:
        raise ValueError(f"{path} 找不到門牌或交易日欄位（欄位：{rows.fieldnames}）")
    n = 0
    for row in rows:
        door = N.clean(row.get(cols["door"]))
        date = N.parse_date(row.get(cols["date"]))
        if not door or not date:
            continue
        addr = N.normalize_address(door)
        city = addr["city"] or (N.clean(row.get(cols["city"])) if "city" in cols else None)
        district = addr["district"] or (N.clean(row.get(cols["district"]))
                                        if "district" in cols else None)
        if city:
            city = city.replace("臺", "台")
        cur = conn.execute(
            """INSERT INTO price_ref (source, city, district, road, door, date, total, unit_price, note)
               SELECT ?,?,?,?,?,?,?,?,?
               WHERE NOT EXISTS (SELECT 1 FROM price_ref WHERE source=? AND door=? AND date=?
                                 AND ifnull(total,-1) = ifnull(?,-1))""",
            (source, city, district, addr["road"], door, date,
             _num(row.get(cols["total"])) if "total" in cols else None,
             _num(row.get(cols["unit_price"])) if "unit_price" in cols else None,
             N.clean(row.get(cols["note"])) if "note" in cols else None,
             source, door, date,
             _num(row.get(cols["total"])) if "total" in cols else None))
        n += cur.rowcount
    conn.commit()
    return n


def refs_for(conn: sqlite3.Connection, city: str | None = None, district: str | None = None,
             road: str | None = None, source: str | None = None,
             days: int = 1095) -> list[dict]:
    """查參考實價：依 city／district／road（LIKE）／source 過濾，預設近三年。"""
    ensure_table(conn)
    where, params = [], []
    if source:
        where.append("source = ?")
        params.append(source)
    if city:
        where.append("city = ?")
        params.append(N.clean(city).replace("臺", "台"))
    if district:
        where.append("district = ?")
        params.append(N.clean(district))
    if road:
        where.append("road LIKE ?")
        params.append(f"%{N.clean(road)}%")
    if days:
        from datetime import date, timedelta
        where.append("date >= ?")
        params.append((date.today() - timedelta(days=days)).isoformat())
    sql = "SELECT * FROM price_ref" + (" WHERE " + " AND ".join(where) if where else "") + \
          " ORDER BY date DESC, id"
    return [dict(r) for r in conn.execute(sql, params)]
