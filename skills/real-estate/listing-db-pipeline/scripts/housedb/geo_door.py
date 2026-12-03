"""門牌定位：唯讀查詢使用者既有的 door.db（決定紀錄 2026-12-04 B）。

這個資料庫是使用者資產：
  - 程式只用 file:...?mode=ro&immutable=1 開啟，絕對不寫入。
  - 路徑：引數 > 環境變數 HOUSEDB_DOOR_DB > 預設 /mnt/d/h-data/geo/door.db
    （預設路徑只在檔案存在時才用）。檔案不存在 → 回傳空清單，不报错。
  - 表格與欄位名稱不假設：用 PRAGMA table_info 探測，依候選名稱對應
    地址／lat／lng。
  - 數值大於 100_000 視為投影座標（如 TWD97/TM2），原值附上
    needs_projection=True 回傳——本模組不做座標轉換，交呼叫端決定。
"""
from __future__ import annotations

import os
import sqlite3
from urllib.parse import quote

DEFAULT_PATH = "/mnt/d/h-data/geo/door.db"
PROJECTED_THRESHOLD = 100_000     # 超過一定是投影座標，不是經緯度

# 候選欄位名（大小寫不敏感）：各家 door.db 的寫法不一，逐一試
ADDRESS_CANDIDATES = ("全地址", "地址", "門牌", "address", "addr", "full_address", "door")
LAT_CANDIDATES = ("lat", "latitude", "wgs84_lat", "lat_wgs84", "纬度", "緯度")
LNG_CANDIDATES = ("lng", "lon", "longitude", "wgs84_lng", "lng_wgs84", "经度", "經度")


def door_db_path(path: str | None = None) -> str | None:
    """決定要用的 door.db 路徑：引數 > 環境變數 > 預設（要存在）。都沒有 → None。"""
    for cand in (path, os.environ.get("HOUSEDB_DOOR_DB")):
        if cand:
            return cand
    return DEFAULT_PATH if os.path.exists(DEFAULT_PATH) else None


def _open_ro(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{quote(path)}?mode=ro&immutable=1", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _find_table(conn) -> str | None:
    """找含有「地址類」欄位的資料表；多張時取第一張符合的。"""
    for (table,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'"):
        cols = {r[1].lower() for r in conn.execute(f'PRAGMA table_info("{table}")')}
        if any(c in cols for c in ADDRESS_CANDIDATES):
            return table
    return None


def _pick(cols: dict[str, str], candidates) -> str | None:
    """cols: {小寫名: 原始名}。依候選順序挑實際存在的欄位名。"""
    for c in candidates:
        if c in cols:
            return cols[c]
    return None


def _probe(conn, table: str) -> dict | None:
    """映射這個資料表的地址／lat／lng 欄位；缺任一個 → None（這表不能用）。"""
    cols = {r[1].lower(): r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')}
    mapping = {"address": _pick(cols, ADDRESS_CANDIDATES),
               "lat": _pick(cols, LAT_CANDIDATES),
               "lng": _pick(cols, LNG_CANDIDATES)}
    return mapping if all(mapping.values()) else None


def _coord(v):
    """數值化並判斷是否為投影座標。回傳 (值, needs_projection)。"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None, False
    return f, abs(f) > PROJECTED_THRESHOLD


def find_doors(query: str, db_path: str | None = None, limit: int = 50) -> list[dict]:
    """在 door.db 找地址符合 query 的門牌座標。

    回傳 [{"address", "lat", "lng", "needs_projection"}]。
    找不到資料庫、找不到可用的表或沒有符合的地址 → 空清單（不丟例外）。
    needs_projection=True 時 lat/lng 是原始投影值，尚未轉換成經緯度。
    """
    path = door_db_path(db_path)
    if not path or not os.path.exists(path):
        return []
    query = (query or "").strip()
    if not query:
        return []
    try:
        with _open_ro(path) as conn:
            table = _find_table(conn)
            if not table:
                return []
            mapping = _probe(conn, table)
            if not mapping:
                return []
            sql = (f'SELECT "{mapping["address"]}" a, "{mapping["lat"]}" lat, '
                   f'"{mapping["lng"]}" lng FROM "{table}" WHERE "{mapping["address"]}" LIKE ? '
                   f"LIMIT ?")
            out = []
            for r in conn.execute(sql, (f"%{query}%", limit)):
                lat, lat_proj = _coord(r["lat"])
                lng, lng_proj = _coord(r["lng"])
                if lat is None or lng is None:
                    continue
                item = {"address": r["a"], "lat": lat, "lng": lng}
                if lat_proj or lng_proj:
                    item["needs_projection"] = True
                out.append(item)
            return out
    except sqlite3.Error:
        return []
