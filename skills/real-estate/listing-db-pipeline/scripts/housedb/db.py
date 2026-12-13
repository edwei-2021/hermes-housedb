"""SQLite 儲存層（schema 第 2 版）。

兩個層級：
  listing   銷售頁面：某平台上的一筆刊登（一個網址）
  property  標的物：實體的房屋或土地。同一個標的物可以有多個銷售頁面

資訊分三種來源保存，全部可以回溯：
  1. 原始資料：頁面快照、截圖、照片（檔案，見 store.py），永不覆寫
  2. 解析結果：listing.attrs（去重用的標準欄位）、listing.raw_attrs（頁面上所有「標籤：值」）
  3. 屬性表 listing_attr：任何來源（parser、AI、人工）補充的欄位，附來源、模型、信心、依據

表結構刻意和 PostgreSQL 相容；換成 PostGIS 時主要改空間索引。
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from . import store

SCHEMA_VERSION = 2

SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_meta (key TEXT PRIMARY KEY, value TEXT);

-- 每次擷取的原始頁面。內容存在檔案（path），這裡只存索引
CREATE TABLE IF NOT EXISTS raw_page (
    id              INTEGER PRIMARY KEY,
    url             TEXT NOT NULL,
    listing_id      INTEGER,
    fetched_at      TEXT NOT NULL,
    http_status     INTEGER,
    path            TEXT,                       -- 相對於資料目錄
    sha256          TEXT,
    bytes           INTEGER,
    screenshot_path TEXT
);
CREATE INDEX IF NOT EXISTS idx_raw_listing ON raw_page(listing_id, fetched_at);

-- 標的物
CREATE TABLE IF NOT EXISTS property (
    id            INTEGER PRIMARY KEY,
    kind          TEXT,                         -- 住宅／土地／店面／辦公／廠房／車位／其他
    city TEXT, district TEXT, road TEXT,
    lat REAL, lng REAL,
    building_type TEXT,
    floor INTEGER, total_floors INTEGER,
    built_year INTEGER,
    building_ping REAL, main_ping REAL, balcony_ping REAL, public_ping REAL, land_ping REAL,
    area_basis    TEXT,                         -- 坪數口徑：權狀／使用／NULL（未知）。單價只認權狀
    rooms INTEGER, halls INTEGER, baths INTEGER,
    -- 生命週期（lifecycle.py 維護）
    sale_status   TEXT,                         -- on_market／presumed_sold／NULL（沒有出售頁面）
    rent_status   TEXT,                         -- on_market／presumed_rented／NULL
    status_since  TEXT,
    primary_listing_id INTEGER,                 -- 主要銷售頁面：仍在刊登中、最新刊登的那一個
    primary_url   TEXT,
    duplicated    INTEGER NOT NULL DEFAULT 0,   -- 0=主要紀錄；N=重複，指向主要紀錄 id（Ed 2026-12-04：重複不刪，只標記）
    updated_at    TEXT
);

-- 銷售頁面
CREATE TABLE IF NOT EXISTS listing (
    id            INTEGER PRIMARY KEY,
    source        TEXT NOT NULL,
    source_id     TEXT NOT NULL,
    listing_type  TEXT NOT NULL,                -- sale / rent
    kind          TEXT,
    url           TEXT,
    title         TEXT,
    description   TEXT,
    agency        TEXT,
    posted_at     TEXT,                         -- 頁面上的刊登或更新日期（有的話）
    property_id   INTEGER REFERENCES property(id),
    match_score   REAL,
    duplicated    INTEGER NOT NULL DEFAULT 0,   -- 0=該標的物的主要刊登；N=重複刊登，指向主要刊登 id
    attrs         TEXT NOT NULL,                -- JSON：標準欄位（去重與搜尋用）
    raw_attrs     TEXT,                         -- JSON：頁面上所有「標籤：值」，原樣保存
    first_seen    TEXT, last_seen TEXT,
    is_active     INTEGER DEFAULT 1,
    gone_at       TEXT, gone_reason TEXT,
    UNIQUE (source, source_id)
);
CREATE INDEX IF NOT EXISTS idx_listing_property ON listing(property_id);
CREATE INDEX IF NOT EXISTS idx_listing_url ON listing(url);

-- 價格歷史：每次擷取一筆
CREATE TABLE IF NOT EXISTS listing_snapshot (
    id          INTEGER PRIMARY KEY,
    listing_id  INTEGER NOT NULL REFERENCES listing(id),
    fetched_at  TEXT NOT NULL,
    price       INTEGER,                        -- 出售總價或月租，單位：元
    deposit     INTEGER,
    extra       TEXT,
    raw_page_id INTEGER REFERENCES raw_page(id)
);
CREATE INDEX IF NOT EXISTS idx_snapshot_listing ON listing_snapshot(listing_id, fetched_at);

-- 彈性屬性：parser、AI、人工都可以補充；同一頁面同一個鍵、同一個來源只保留最新一筆
CREATE TABLE IF NOT EXISTS listing_attr (
    id          INTEGER PRIMARY KEY,
    listing_id  INTEGER NOT NULL REFERENCES listing(id),
    key         TEXT NOT NULL,                  -- 例如「管理費」「廁所開窗」「使用分區」
    value       TEXT,
    num         REAL,                           -- 值裡的數字（可以做大小比較）
    unit        TEXT,
    source      TEXT NOT NULL,                  -- parser / ai / manual
    model       TEXT,                           -- AI 模型名稱，或判定者
    raw_page_id INTEGER,                        -- 依據哪一份快照
    confidence  REAL,
    evidence    TEXT,                           -- 原文依據
    created_at  TEXT,
    UNIQUE (listing_id, key, source)
);
CREATE INDEX IF NOT EXISTS idx_attr_key ON listing_attr(key, num);

-- 照片：檔案依內容雜湊去重
CREATE TABLE IF NOT EXISTS photo (
    id         INTEGER PRIMARY KEY,
    sha256     TEXT UNIQUE NOT NULL,
    path       TEXT NOT NULL,
    bytes      INTEGER, mime TEXT, width INTEGER, height INTEGER,
    dhash      TEXT,                            -- 感知雜湊：比對不同平台重新壓縮過的同一張照片
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS listing_photo (
    listing_id  INTEGER NOT NULL REFERENCES listing(id),
    photo_id    INTEGER NOT NULL REFERENCES photo(id),
    url         TEXT,
    position    INTEGER,
    raw_page_id INTEGER,
    PRIMARY KEY (listing_id, photo_id)
);
CREATE INDEX IF NOT EXISTS idx_photo_dhash ON photo(dhash);

-- 標的物事件：主要網址替換、推定成交、重新上架、價格變動……
CREATE TABLE IF NOT EXISTS property_event (
    id          INTEGER PRIMARY KEY,
    property_id INTEGER NOT NULL,
    at          TEXT NOT NULL,
    type        TEXT NOT NULL,
    listing_id  INTEGER,
    detail      TEXT
);
CREATE INDEX IF NOT EXISTS idx_event_property ON property_event(property_id, at);
CREATE INDEX IF NOT EXISTS idx_event_at ON property_event(at);

-- 全文：標題、說明、所有屬性、頁面文字（給 search --text 使用）
CREATE TABLE IF NOT EXISTS listing_doc (listing_id INTEGER PRIMARY KEY, text TEXT);

-- 需求：儲存的搜尋條件
CREATE TABLE IF NOT EXISTS need (
    id          INTEGER PRIMARY KEY,
    name        TEXT UNIQUE NOT NULL,
    args        TEXT NOT NULL,                  -- JSON：search 參數
    note        TEXT,
    created_at  TEXT, last_run_at TEXT
);

CREATE TABLE IF NOT EXISTS match_pair (
    a INTEGER NOT NULL, b INTEGER NOT NULL, score REAL NOT NULL, detail TEXT,
    PRIMARY KEY (a, b)
);
CREATE TABLE IF NOT EXISTS match_decision (
    a INTEGER NOT NULL, b INTEGER NOT NULL,
    same INTEGER NOT NULL, note TEXT, decided_at TEXT,
    PRIMARY KEY (a, b)
);

-- 定時擷取（crawl.py）
CREATE TABLE IF NOT EXISTS crawl_queue (
    url TEXT PRIMARY KEY, kind TEXT NOT NULL DEFAULT 'detail', seed_id INTEGER,
    priority INTEGER NOT NULL DEFAULT 5,
    status TEXT NOT NULL DEFAULT 'pending',     -- pending / done / failed / suspect / gone / paused
    attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT,
    added_at TEXT, last_attempt_at TEXT, next_attempt_at TEXT, done_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_queue_pick ON crawl_queue(status, priority, added_at);
CREATE TABLE IF NOT EXISTS crawl_seed (
    id INTEGER PRIMARY KEY, url_template TEXT UNIQUE NOT NULL, pages INTEGER NOT NULL DEFAULT 1,
    every_hours REAL NOT NULL DEFAULT 24, enabled INTEGER NOT NULL DEFAULT 1, last_run_at TEXT, note TEXT
);
CREATE TABLE IF NOT EXISTS crawl_run (
    id INTEGER PRIMARY KEY, started_at TEXT, finished_at TEXT, status TEXT,
    pages_ok INTEGER DEFAULT 0, pages_failed INTEGER DEFAULT 0, discovered INTEGER DEFAULT 0,
    new_listings INTEGER DEFAULT 0, price_changes INTEGER DEFAULT 0, gone INTEGER DEFAULT 0,
    photos INTEGER DEFAULT 0, note TEXT
);
CREATE TABLE IF NOT EXISTS crawl_state (key TEXT PRIMARY KEY, value TEXT);

CREATE INDEX IF NOT EXISTS idx_property_road ON property(district, road);
CREATE INDEX IF NOT EXISTS idx_property_latlng ON property(lat, lng);
CREATE INDEX IF NOT EXISTS idx_property_status ON property(sale_status, rent_status);
"""

RTREE_SQL = """CREATE VIRTUAL TABLE IF NOT EXISTS property_rtree
               USING rtree(id, min_lat, max_lat, min_lng, max_lng)"""
FTS_SQL = """CREATE VIRTUAL TABLE IF NOT EXISTS listing_fts USING fts5(text, tokenize='trigram')"""

# 這些標準欄位存在 listing.attrs，供去重、合併標的物與搜尋使用
ATTR_KEYS = [
    "building_ping", "main_ping", "balcony_ping", "public_ping", "land_ping",
    "public_ratio", "public_ratio_est",
    "area_basis",
    "rooms", "halls", "baths", "floor", "total_floors", "built_year",
    "building_type", "usage", "parking", "city", "district", "road", "coords", "unit_price",
]


def _migrate(conn) -> None:
    """冪等的欄位升級：舊資料庫缺新欄位時補上（PRAGMA 先查，避免重複 ALTER 出錯）。"""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(property)")}
    if "area_basis" not in cols:
        conn.execute("ALTER TABLE property ADD COLUMN area_basis TEXT")
    pcols = {r[1] for r in conn.execute("PRAGMA table_info(photo)")}
    if "stored" not in pcols:      # 1=檔案落盤（封面照）；0=只留雜湊與中繼資料，檔案不落地
        conn.execute("ALTER TABLE photo ADD COLUMN stored INTEGER NOT NULL DEFAULT 1")
    if "duplicated" not in cols:   # Ed 2026-12-04：軟去重，重複紀錄一律保留並指向主要紀錄
        conn.execute("ALTER TABLE property ADD COLUMN duplicated INTEGER NOT NULL DEFAULT 0")
    lcols = {r[1] for r in conn.execute("PRAGMA table_info(listing)")}
    if "duplicated" not in lcols:
        conn.execute("ALTER TABLE listing ADD COLUMN duplicated INTEGER NOT NULL DEFAULT 0")
    # Ed 2026-12-05：去重信心度。duplicated 的低信心記錄標 dedup_review=1 建議人工複核。
    if "dedup_confidence" not in lcols:
        conn.execute("ALTER TABLE listing ADD COLUMN dedup_confidence REAL")
    if "dedup_review" not in lcols:
        conn.execute("ALTER TABLE listing ADD COLUMN dedup_review INTEGER NOT NULL DEFAULT 0")
    if "dedup_note" not in lcols:
        conn.execute("ALTER TABLE listing ADD COLUMN dedup_note TEXT")
    if "dedup_confidence" not in cols:
        conn.execute("ALTER TABLE property ADD COLUMN dedup_confidence REAL")
    # 更新分層（第一招「縮小需求面」，Ed 2026-12-14 准）：
    # tier 0=核心追蹤（日更）、1=報告引用比較池（週期覆核）、2=長尾（不主動覆核，
    # 被報告引用時經 `watch sync-reports` 升入 1）。把覆核流量從全庫 7 天輪
    # （~2,400 頁/日，591 已開始擋鎖）壓到 ~300 頁/日的人類量級。
    if "tier" not in cols:
        conn.execute("ALTER TABLE property ADD COLUMN tier INTEGER NOT NULL DEFAULT 2")
    if "tier_updated_at" not in cols:
        conn.execute("ALTER TABLE property ADD COLUMN tier_updated_at TEXT")

DOC_TEXT_LIMIT = 30_000   # 頁面文字放進全文索引的上限（完整內容仍在快照檔）


class HouseConn(sqlite3.Connection):
    """多帶一個 data_dir：快照、截圖、照片的存放目錄。"""
    data_dir: Path


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class SchemaVersionError(RuntimeError):
    pass


def _check_version(conn) -> None:
    """舊版（1.x）資料庫的結構不同（快照存在資料表裡、沒有標的物狀態），不能直接沿用。"""
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "raw_page" in tables:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(raw_page)")}
        if "listing_id" not in cols:
            raise SchemaVersionError(
                "這是 housedb 第 1 版的資料庫，結構和第 2 版不相容。"
                "請改用新的資料庫路徑（--db），再用 fetch 或 crawl 重新擷取；舊檔案可以保留備查。")


def connect(path: str, data_dir: str | None = None) -> HouseConn:
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, factory=HouseConn)
    conn.row_factory = sqlite3.Row
    _check_version(conn)
    conn.execute("PRAGMA foreign_keys = ON")
    # 背景擷取輪進行中也能寫入（等待而非報 locked）。多工併行時 1 號工開機展開
    # 可能持大交易數分鐘（D 碟 9p 上尤其慢），工作程用 env 拉高等待上限。
    conn.execute("PRAGMA busy_timeout = %d" % int(os.environ.get("HOUSEDB_BUSY_TIMEOUT", "30000")))
    conn.execute("PRAGMA journal_mode = WAL") if path != ":memory:" else None
    conn.executescript(SCHEMA)
    _migrate(conn)          # 舊檔缺 area_basis 等欄位時補上（冪等）
    for sql in (RTREE_SQL, FTS_SQL):
        try:
            conn.execute(sql)
        except sqlite3.OperationalError:
            pass  # 沒有 R*Tree 或 FTS5 模組時自動改用退路
    try:
        conn.execute("INSERT OR IGNORE INTO schema_meta VALUES ('version', ?)", (str(SCHEMA_VERSION),))
    except sqlite3.OperationalError:
        # 12-08 實測：併行時 1 號工的展開提交流水會讓 2–4 號工這行冪等寫入
        # 餓死到 busy_timeout 上限。版本已由 _check_version 保證，寫不進無妨。
        pass
    if data_dir:
        conn.data_dir = Path(data_dir).expanduser()
    elif path == ":memory:":
        conn.data_dir = Path(tempfile.mkdtemp(prefix="housedb_"))
    else:
        conn.data_dir = Path(path).expanduser().resolve().parent
    conn.data_dir.mkdir(parents=True, exist_ok=True)
    conn.commit()
    return conn


def _has_table(conn, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (name,)).fetchone() is not None


def has_rtree(conn) -> bool:
    return _has_table(conn, "property_rtree")


def has_fts(conn) -> bool:
    return _has_table(conn, "listing_fts")


# ------------------------------------------------------------------ 空間索引

def rebuild_spatial_index(conn) -> int:
    if not has_rtree(conn):
        return 0
    conn.execute("DELETE FROM property_rtree")
    cur = conn.execute(
        """INSERT INTO property_rtree (id, min_lat, max_lat, min_lng, max_lng)
           SELECT id, lat, lat, lng, lng FROM property WHERE lat IS NOT NULL AND lng IS NOT NULL""")
    return cur.rowcount


def properties_in_bbox(conn, lat0: float, lat1: float, lng0: float, lng1: float) -> list[int]:
    if has_rtree(conn):
        sql = """SELECT id FROM property_rtree
                 WHERE min_lat >= ? AND max_lat <= ? AND min_lng >= ? AND max_lng <= ?"""
    else:
        sql = "SELECT id FROM property WHERE lat >= ? AND lat <= ? AND lng >= ? AND lng <= ?"
    return [r[0] for r in conn.execute(sql, (lat0, lat1, lng0, lng1))]


# ------------------------------------------------------------------ 原始頁面

def save_raw(conn, snap: dict, listing_id: int | None = None) -> int:
    """保存一份原始頁面：快照與截圖寫成檔案，資料庫記錄索引。"""
    snap, shot = store.split_binary(snap)
    fetched_at = snap.get("fetched_at") or now()
    rid = conn.execute(
        "INSERT INTO raw_page (url, listing_id, fetched_at, http_status) VALUES (?,?,?,?)",
        (snap["url"], listing_id, fetched_at, snap.get("status"))).lastrowid
    path, sha, size = store.save_snapshot(conn.data_dir, rid, snap)
    shot_path = store.save_screenshot(conn.data_dir, rid, fetched_at, shot) if shot else None
    conn.execute("UPDATE raw_page SET path=?, sha256=?, bytes=?, screenshot_path=? WHERE id=?",
                 (path, sha, size, shot_path, rid))
    return rid


def load_raw(conn, raw_id: int) -> dict:
    r = conn.execute("SELECT path FROM raw_page WHERE id = ?", (raw_id,)).fetchone()
    if not r or not r["path"]:
        raise KeyError(f"raw_page #{raw_id} 不存在")
    return store.load_snapshot(conn.data_dir, r["path"])


def latest_raw_id(conn, listing_id: int) -> int | None:
    r = conn.execute("SELECT id FROM raw_page WHERE listing_id=? ORDER BY fetched_at DESC, id DESC LIMIT 1",
                     (listing_id,)).fetchone()
    return r[0] if r else None


# ------------------------------------------------------------------ 銷售頁面

def upsert_listing(conn, d: dict, fetched_at: str, raw_page_id: int | None) -> int:
    attrs = json.dumps({k: d.get(k) for k in ATTR_KEYS}, ensure_ascii=False)
    raw_attrs = json.dumps(d.get("raw_attrs") or {}, ensure_ascii=False)
    row = conn.execute("SELECT id FROM listing WHERE source = ? AND source_id = ?",
                       (d["source"], d["source_id"])).fetchone()
    cols = dict(url=d["url"], title=d.get("title"), description=d.get("description"), agency=d.get("agency"),
                listing_type=d["listing_type"], kind=d.get("kind"), posted_at=d.get("posted_at"),
                attrs=attrs, raw_attrs=raw_attrs)
    if row:
        lid = row["id"]
        conn.execute(
            f"UPDATE listing SET {', '.join(k + '=?' for k in cols)}, last_seen=?, is_active=1, "
            "gone_at=NULL, gone_reason=NULL WHERE id=?", [*cols.values(), fetched_at, lid])
    else:
        lid = conn.execute(
            f"INSERT INTO listing (source, source_id, {', '.join(cols)}, first_seen, last_seen) "
            f"VALUES (?, ?, {', '.join('?' * len(cols))}, ?, ?)",
            [d["source"], d["source_id"], *cols.values(), fetched_at, fetched_at]).lastrowid
    conn.execute(
        """INSERT INTO listing_snapshot (listing_id, fetched_at, price, deposit, extra, raw_page_id)
           VALUES (?,?,?,?,?,?)""",
        (lid, fetched_at, d.get("price"), d.get("deposit"), json.dumps(d.get("extra") or {}, ensure_ascii=False),
         raw_page_id))
    if raw_page_id:
        conn.execute("UPDATE raw_page SET listing_id=? WHERE id=?", (lid, raw_page_id))
    # parser 抽到的「標籤：值」也寫進屬性表，和 AI、人工補充的屬性用同一種方式搜尋
    for key, value in (d.get("raw_attrs") or {}).items():
        set_attr(conn, lid, key, value, source="parser", raw_page_id=raw_page_id, commit=False)
    refresh_doc(conn, lid, page_text=d.get("_text"))
    return lid


def mark_gone(conn, listing_id: int, at: str, reason: str) -> None:
    conn.execute("UPDATE listing SET is_active=0, gone_at=?, gone_reason=? WHERE id=?",
                 (at, reason, listing_id))


# ------------------------------------------------------------------ 屬性

_NUM_RE = re.compile(r"-?\d+(?:,\d{3})*(?:\.\d+)?")


def parse_num(value) -> tuple[float | None, str | None]:
    """從值裡取出第一個數字與單位，例如「3,500元/月」→ (3500, '元/月')；「1.2萬」→ (12000, '元')。"""
    if value is None:
        return None, None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value), None
    s = str(value).translate(str.maketrans("０１２３４５６７８９．，", "0123456789.,"))
    m = _NUM_RE.search(s)
    if not m:
        return None, None
    n = float(m.group().replace(",", ""))
    rest = s[m.end():].strip()
    if rest.startswith("萬"):
        return n * 10_000, "元" + rest[1:].strip()
    if rest.startswith("億"):
        return n * 100_000_000, "元" + rest[1:].strip()
    unit = re.match(r"[^\s，,。；;（(]{1,6}", rest)
    return n, unit.group() if unit else None


def norm_key(key: str) -> str:
    return re.sub(r"[\s:：]+", "", str(key).translate(str.maketrans("（）", "()")))[:60]


# parser 自動欄位的白名單（Ed 2026-12-04 決定：欄位白名單＋既有庫回填清除）。
# 591/信義頁面底部的導覽與頁尾（客戶服務、房貸試算、北歐風…）會被「標籤：值」
# 啟發式誤當成欄位；只有列在這裡的欄名才會以 source='parser' 入庫。
# AI 與人工欄位不受限制。
PARSER_KEYS = {norm_key(k) for k in (
    "總價 售價 單價 租金 月租 押金 管理費 車位 車位價格 車位類型 車位坪數 停車空間".split()
    + "建坪 權狀坪數 主建物 附屬建物 陽台 公設 公設比 共有部分 共有部份 地坪 土地坪數 雨遮".split()
    + "格局 樓層 總樓層 本層樓數 屋齡 型態 類型 建物型態 用途 法定用途 謄本用途 現況 屋況特色".split()
    + "裝潢程度 建物朝向 大門朝向 落地窗朝向 朝向 座向 建物結構 外牆建材 該層戶數 警衛管理 電梯 電梯數量".split()
    + "使用分區 地目 土地種類 臨路寬 面寬 縱深 容積率 建蔽率 社區 社區名稱 學區 地址 地段 位置".split()
    + "刊登日期 更新日期 上架日期 有效期 刊登期間 最短租期 可養寵物 可開伙 身分要求 性別要求".split()
    + "家具 設備 電梯 帶租約 邊間 暗房 加蓋 目前開價 參考月付 參考貸率 實價登錄 房貸 銀行貸款 銀行".split()
    + "土地持分 持分 權狀持分 登記情況 缴稅義務 繳稅義務 付款情况 付款情況 新成屋 中古屋 公寓 電梯大樓 華廈 別墅".split()
    + "土地單價 建物單價 建坪單價 地坪單價 每坪單價 每樓單價 總坪數 登記坪數 實際坪數 使用面積 面積 分割".split()
    + "素地 耕地 建地 建築用地 生活機能 週邊機能 周边機能 交通 捷運 距離 房屋介紹 建築/代銷公司 代銷公司".split()
    + "營造公司 建商 交屋時間 進駐時間 完工時間 房屋編號 建號 地段號".split()
)}


def set_attr(conn, listing_id: int, key: str, value, *, source: str, model: str | None = None,
             raw_page_id: int | None = None, confidence: float | None = None,
             evidence: str | None = None, unit: str | None = None, commit: bool = True) -> None:
    key = norm_key(key)
    if not key:
        return
    if source == "parser" and key not in PARSER_KEYS:
        return  # 白名單外（導覽/頁尾雜訊）不入庫
    num, parsed_unit = parse_num(value)
    conn.execute(
        """INSERT INTO listing_attr (listing_id, key, value, num, unit, source, model, raw_page_id,
                                     confidence, evidence, created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(listing_id, key, source) DO UPDATE SET value=excluded.value, num=excluded.num,
               unit=excluded.unit, model=excluded.model, raw_page_id=excluded.raw_page_id,
               confidence=excluded.confidence, evidence=excluded.evidence, created_at=excluded.created_at""",
        (listing_id, key, None if value is None else str(value), num, unit or parsed_unit, source, model,
         raw_page_id, confidence, evidence, now()))
    if commit:
        refresh_doc(conn, listing_id)
        conn.commit()


def listing_attrs(conn, listing_id: int) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT * FROM listing_attr WHERE listing_id=? ORDER BY key, source", (listing_id,))]


# ------------------------------------------------------------------ 全文

def refresh_doc(conn, listing_id: int, page_text: str | None = None) -> None:
    """重建一筆銷售頁面的全文：標題、說明、所有屬性，加上頁面文字。"""
    r = conn.execute("SELECT title, description, agency FROM listing WHERE id=?", (listing_id,)).fetchone()
    if r is None:
        return
    if page_text is None:
        old = conn.execute("SELECT text FROM listing_doc WHERE listing_id=?", (listing_id,)).fetchone()
        page_text = old[0].split("\n\n---page---\n", 1)[1] if old and "\n\n---page---\n" in old[0] else ""
    attrs = "\n".join(f"{a['key']}：{a['value']}" for a in conn.execute(
        "SELECT key, value FROM listing_attr WHERE listing_id=?", (listing_id,)))
    head = "\n".join(filter(None, [r["title"], r["description"], r["agency"], attrs]))
    text = head + "\n\n---page---\n" + (page_text or "")[:DOC_TEXT_LIMIT]
    conn.execute("INSERT OR REPLACE INTO listing_doc (listing_id, text) VALUES (?,?)", (listing_id, text))
    if has_fts(conn):
        conn.execute("DELETE FROM listing_fts WHERE rowid=?", (listing_id,))
        conn.execute("INSERT INTO listing_fts (rowid, text) VALUES (?,?)", (listing_id, text))


# ------------------------------------------------------------------ 照片

def add_photos(conn, listing_id: int, photos: list[dict], raw_page_id: int | None, keep: int = 1) -> int:
    """photos：[{url, data, mime}]。回傳新增的照片關聯數。

    keep：前幾張落地存檔（預設 1＝只存封面照，Ed 12-04 決定）。其餘仍下載、
    計算 sha256/dHash 記錄（跨平台比對與去重不受影響），但檔案不落盤 stored=0。
    """
    n = 0
    for pos, p in enumerate(photos):
        data, mime = p["data"], p.get("mime")
        if pos < keep:
            info = store.save_photo(conn.data_dir, data, mime)
            stored = 1
        else:
            info = store.photo_info(data, mime)
            stored = 0
        conn.execute(
            """INSERT OR IGNORE INTO photo (sha256, path, bytes, mime, width, height, dhash, created_at, stored)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (info["sha256"], info["path"] or "", info["bytes"], info["mime"], info["width"], info["height"],
             info["dhash"], now(), stored))
        row = conn.execute("SELECT id, stored, path FROM photo WHERE sha256=?", (info["sha256"],)).fetchone()
        pid = row["id"]
        if pos < keep and not row["stored"]:
            # 之前只留雜湊、這次要落地（例如在別當封面照）：補寫檔案
            info = store.save_photo(conn.data_dir, data, mime)
            conn.execute("UPDATE photo SET path=?, stored=1 WHERE id=?", (info["path"], pid))
        cur = conn.execute(
            "INSERT OR IGNORE INTO listing_photo (listing_id, photo_id, url, position, raw_page_id) VALUES (?,?,?,?,?)",
            (listing_id, pid, p.get("url"), pos, raw_page_id))
        n += cur.rowcount
    return n


# ------------------------------------------------------------------ 載入（去重用）

def load_listings(conn) -> list[dict]:
    rows = conn.execute(
        """SELECT l.*, s.price AS latest_price
           FROM listing l
           LEFT JOIN listing_snapshot s ON s.id = (
               SELECT id FROM listing_snapshot WHERE listing_id = l.id
               ORDER BY fetched_at DESC, id DESC LIMIT 1)""").fetchall()
    photos: dict[int, list[tuple[str, str | None]]] = {}
    for lid, sha, dh in conn.execute(
            "SELECT lp.listing_id, p.sha256, p.dhash FROM listing_photo lp JOIN photo p ON p.id = lp.photo_id"):
        photos.setdefault(lid, []).append((sha, dh))
    out = []
    for r in rows:
        d = dict(r)
        d.update(json.loads(d.pop("attrs")))
        d.pop("raw_attrs", None)
        d["coords"] = [tuple(c) for c in d.get("coords") or []]
        d["photos"] = photos.get(d["id"], [])
        out.append(d)
    return out
