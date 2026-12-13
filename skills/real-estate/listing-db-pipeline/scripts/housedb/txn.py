"""實價登錄 txn_record 表層（Ed 12-13 批准動工，設計定案 2026-12-04）。

定位：掛牌 listing 是會變動、會下架的廣告視角；成交登記是永不變的事實，
分開存放才不污染掛牌統計。自然鍵 (season, ttype, case_no)＝內政部案號，
季內實測唯一（115S3 台北 sale 5,716／rent 1,201 筆零重複）；新季池已合併
更正檔，更正以同案號覆寫＝最新登記為準，原樣全存不做內容去重。

來源正典：/mnt/d/h-data/lvr-cache/season/<季>.zip（使用者自行下載，唯讀），
每季 a_lvr_land_a.csv＝不動產買賣、a_lvr_land_b.csv＝租賃（a＝臺北市，
city 參數可換縣市代碼）。CSV 第二列為英文對照列，必跳。

座標：門牌庫 door_taipei.db（使用者資產，唯讀 immutable）＋同段最近號插補
（實價門牌常缺單號；gap≤6 直用、≤20 兜底，來源標「門牌庫近號」）——1127A
第五節已驗證做法。TWD97 TM2(EPSG:3826)→WGS84 純 Python 反解，以
data.taipei 官方門牌（龍江路215號 25.056685,121.540630，12-13 對信義錨 ±6m）
交叉核對 <3e-6 度。

配對（成交↔掛牌）依定案閘門：成交前 0～max_days 天有 gone_at 的刊登、
坪數 ±10%、樓層吻合；一成交只配最高分，低於下限留 NULL 不硬配；
命中寫 property_event(type='txn') 當成交旗標。
"""
from __future__ import annotations

import csv
import io
import json
import math
import re
import unicodedata
import zipfile

DOOR_DB_DEFAULT = "/mnt/d/h-data/geo/door_taipei.db"
SEASON_DIR_DEFAULT = "/mnt/d/h-data/lvr-cache/season"

TXN_SQL = """
CREATE TABLE IF NOT EXISTS txn_record (
    season        TEXT NOT NULL,               -- 內政部季別 112S4..
    ttype         TEXT NOT NULL,               -- sale / rent
    case_no       TEXT NOT NULL,               -- 內政部案號（永久識別號）
    ymd           TEXT,                        -- 交易日 ISO
    city          TEXT, district TEXT, door TEXT,
    deal_target   TEXT,                        -- 交易標的
    btype         TEXT,                        -- 建物型態
    use_zone      TEXT,                        -- 都市土地使用分區
    area_m2       REAL,                        -- 建物移轉總面積（無建物則為土地）
    unit_price_m2 REAL,                        -- 單價元平方公尺（租賃為元/月欄位原值）
    total         INTEGER,                     -- 總價元（租賃＝月租）
    park_price    INTEGER,                     -- 車位總價元（勿併入單價）
    balcony_m2    REAL, main_m2 REAL,
    floor_src     TEXT, floor_total TEXT, elevator TEXT,
    room INTEGER, hall INTEGER, bath INTEGER,
    built_ym      TEXT,                        -- 建築完成 YYYY-MM
    note          TEXT,                        -- 備註原文（含更正標記）
    raw           TEXT NOT NULL,               -- 整列 CSV 原文 JSON
    lat REAL, lng REAL, geo_src TEXT,
    listing_id  INTEGER, property_id INTEGER, match_score REAL,
    PRIMARY KEY (season, ttype, case_no)
);
CREATE INDEX IF NOT EXISTS idx_txn_ymd ON txn_record(ymd);
CREATE INDEX IF NOT EXISTS idx_txn_prop ON txn_record(property_id);
CREATE INDEX IF NOT EXISTS idx_txn_geo ON txn_record(lat, lng);
"""


def ensure_table(conn) -> None:
    conn.executescript(TXN_SQL)


# ---------------------------------------------------------------- 日期
def roc_ymd(v):
    """'1150902' → '2026-09-02'；不合法回 None。"""
    s = re.sub(r"\D", "", str(v or ""))
    if len(s) == 7:
        s = "0" + s
    if len(s) != 8:
        return None
    y, m, d = int(s[:4]), int(s[4:6]), int(s[6:8])
    if not (1 <= m <= 12 and 1 <= d <= 31):
        return None
    return f"{y + 1911:04d}-{m:02d}-{d:02d}"


def roc_ym(v):
    s = re.sub(r"\D", "", str(v or ""))
    if len(s) == 6:
        s = "0" + s
    if len(s) != 7:
        return None
    y, m = int(s[:3]), int(s[3:5])
    if not (1 <= m <= 12):
        return None
    return f"{y + 1911:04d}-{m:02d}"


def _num(v):
    try:
        s = str(v or "").strip()
        return float(s) if s else None
    except ValueError:
        return None


def _int(v):
    f = _num(v)
    return int(f) if f is not None else None


# ---------------------------------------------------------------- 投影 EPSG:3826 → WGS84
# 座標教訓（11-13）：投影只准單源。pyproj 官方定義與 1127A 同源，實測
# 龍江路215號 (304546.635,2772165.080)→(25.0566847,121.5406299) 對
# data.taipei 官方真值零偏差。缺 pyproj 時明確報錯，不留第二套未驗證實作。
_TF = None


def tm2_to_wgs84(x, y):
    """TWD97 TM2（EPSG:3826，門牌庫口徑）→ (lat, lng)。"""
    global _TF
    if _TF is None:
        try:
            from pyproj import Transformer
        except ImportError as e:
            raise RuntimeError("座標轉換需 pyproj（單源紀律，勿另實作）") from e
        _TF = Transformer.from_crs("EPSG:3826", "EPSG:4326", always_xy=True)
    lng, lat = _TF.transform(x, y)
    return lat, lng


# ---------------------------------------------------------------- 門牌定位
def _N(s):
    return unicodedata.normalize("NFKC", str(s or "")).strip()


RE_ADDR = re.compile(
    r"(台?北市)?\s*([一-龥]{2,3}區)?\s*([一-龥0-9\-之]{2,25}?(?:路|街|道))\s*"
    r"(第?([一二三四五六七八九1-9])段)?\s*(?:(\d{1,4})巷)?\s*(?:(\d{1,3})弄)?\s*"
    r"(?:之?(\d{1,4}(?:之\d+)?)號?)?")


class DoorGeo:
    """door_taipei.db 唯讀定位：精準門牌 → 同段最近號插補。"""

    def __init__(self, db_path: str = DOOR_DB_DEFAULT):
        import sqlite3
        self.conn = sqlite3.connect(f"file:{db_path}?mode=ro&immutable=1", uri=True)
        self.dmap = dict(self.conn.execute("select code,name from district"))
        self.code_by_name = {}
        for code, nm in self.dmap.items():
            self.code_by_name.setdefault(nm, []).append(code)
        self.idx = {}     # (code,road,xiang,nong,hao) -> (e,n)
        self.rng = {}     # (code,road,xiang,nong) -> [(hao_int,e,n)]
        for code, road, xiang, nong, hao, e, n in self.conn.execute(
                "select code,road,xiang,nong,hao,e,n from door"):
            hao = _N(hao)
            self.idx[(code, _N(road), xiang, nong, hao)] = (e, n)
            b = hao.split("之")[0]
            if b.isdigit():
                self.rng.setdefault((code, _N(road), xiang, nong), []).append((int(b), e, n))
        self.cache: dict[str, tuple | None] = {}

    def _parse(self, addr):
        a = _N(addr).replace(" ", "").replace("臺", "台")
        m = RE_ADDR.search(a)
        if not m or not m.group(3):
            return None
        dn, road, seg = m.group(2), m.group(3), m.group(5)
        xiang, nong = m.group(6) or "", m.group(7) or ""
        hao = (m.group(8) or "").split("之")[0]
        rd = road + (seg + "段" if seg else "")
        codes = self.code_by_name.get(dn) or list(self.dmap)
        return dn, rd, road, xiang, nong, hao, codes

    def geo(self, addr):
        """回傳 (lat, lng, 來源) 或 None。來源∈{門牌庫, 門牌庫近號}。"""
        key = _N(addr)
        if key in self.cache:
            return self.cache[key]
        out = self._geo_nocache(addr)
        self.cache[key] = out
        return out

    def _geo_nocache(self, addr):
        p = self._parse(addr)
        if not p:
            return None
        dn, rd, road, xiang, nong, hao, codes = p
        for r_ in (rd, road):                       # 精準
            if hao:
                for code in codes:
                    for hk in (hao, hao + "號"):
                        v = self.idx.get((code, r_, xiang, nong, hk))
                        if v:
                            return tm2_to_wgs84(*v) + ("門牌庫",)
            elif not xiang and not nong:            # 無號＝整路：取路段平均
                pts = [vv for k, vv in self.idx.items() if k[0] in codes and k[1] == r_ and not k[2]]
                if len(pts) >= 3:
                    e = sum(t[0] for t in pts) / len(pts)
                    n = sum(t[1] for t in pts) / len(pts)
                    return tm2_to_wgs84(e, n) + ("門牌庫路段",)
        if not hao.isdigit():
            return None
        best = None                                 # 近號插補
        for code in codes:
            for r_ in (rd, road):
                lst = self.rng.get((code, r_, xiang, nong))
                if not lst:
                    continue
                d0 = min(lst, key=lambda t: abs(t[0] - int(hao)))
                gap = abs(d0[0] - int(hao))
                if gap <= 6:
                    return tm2_to_wgs84(d0[1], d0[2]) + ("門牌庫近號",)
                if best is None or gap < best[3]:
                    best = (d0[1], d0[2], r_, gap)
        if best and best[3] <= 20:
            return tm2_to_wgs84(best[0], best[1]) + ("門牌庫近號",)
        return None


# ---------------------------------------------------------------- 匯入
FILES = {"sale": "lvr_land_a.csv", "rent": "lvr_land_b.csv"}

COL = {
    "district": ("鄉鎮市區",),
    "door": ("土地位置建物門牌", "建物位置", "地址"),
    "deal_target": ("交易標的",),
    "btype": ("建物型態",),
    "use_zone": ("都市土地使用分區",),
    "ymd": ("交易年月日", "交易日"),
    "floor_src": ("移轉層次",),
    "floor_total": ("總樓層數",),
    "area_m2": ("建物移轉總面積平方公尺", "土地移轉總面積平方公尺"),
    "unit_price_m2": ("單價元平方公尺", "單價元第二欄", "單價元"),
    "total": ("總價元",),
    "park_price": ("車位總價元",),
    "balcony_m2": ("陽台面積",),
    "main_m2": ("主建物面積",),
    "room": ("建物現況格局-房",),
    "hall": ("建物現況格局-廳",),
    "bath": ("建物現況格局-衛",),
    "built_ym": ("建築完成年月",),
    "note": ("備註",),
    "elevator": ("電梯", "有無電梯"),
    "case_no": ("編號", "案號"),
}


def _col(row, names):
    for n in names:
        if n in row and row[n] not in (None, ""):
            return row[n]
    for n in names:  # 欄存在但值空也要能回 None 繼續找
        if n in row:
            return row[n]
    return None


INSERT_SQL = """
INSERT OR REPLACE INTO txn_record
(season,ttype,case_no,ymd,city,district,door,deal_target,btype,use_zone,
 area_m2,unit_price_m2,total,park_price,balcony_m2,main_m2,
 floor_src,floor_total,elevator,room,hall,bath,built_ym,note,raw,lat,lng,geo_src)
VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
"""


def import_zip(conn, zip_path, season, city="a", city_name=None, types=("sale", "rent"),
               door_geo=None, batch=5000):
    """匯入一季 zip 的買賣/租賃 CSV。回傳統計 dict。冪等（同鍵覆寫）。"""
    ensure_table(conn)
    z = zipfile.ZipFile(zip_path)
    import os
    if door_geo is not None:
        dg = door_geo
    elif os.path.exists(DOOR_DB_DEFAULT):
        dg = DoorGeo()
    else:
        dg = None
    stats = {}
    for ttype in types:
        fname = f"{city}_{FILES[ttype]}"
        if fname not in z.namelist():
            stats[ttype] = {"rows": 0, "skipped": 0, "geo": 0, "missing_file": fname}
            continue
        rd = csv.DictReader(io.StringIO(z.read(fname).decode("utf-8-sig", errors="replace")))
        rows, buf = [], [0, 0, 0]   # rows, buf=[n, skipped, geo_ok]
        cname = city_name or {"a": "臺北市", "e": "高雄市", "b": "臺中市", "o": "新竹市"}.get(city, city)
        for r in rd:
            if not r:
                continue
            dist_v = _col(r, COL["district"]) or ""
            if str(dist_v).startswith("The ") or not dist_v:   # 英文對照列
                continue
            case = _col(r, COL["case_no"])
            if not case:
                buf[1] += 1
                continue
            door = _col(r, COL["door"])
            g = dg.geo(door) if (dg is not None and door) else None
            area = _num(_col(r, COL["area_m2"]))
            if area in (None, 0):
                area = _num(r.get("土地移轉總面積平方公尺"))
            rows.append((
                season, ttype, _N(case), roc_ymd(_col(r, COL["ymd"])), cname, dist_v, door,
                _col(r, COL["deal_target"]), _col(r, COL["btype"]), _col(r, COL["use_zone"]),
                area, _num(_col(r, COL["unit_price_m2"])), _int(_col(r, COL["total"])),
                _int(_col(r, COL["park_price"])), _num(_col(r, COL["balcony_m2"])),
                _num(_col(r, COL["main_m2"])),
                _col(r, COL["floor_src"]), _col(r, COL["floor_total"]), _col(r, COL["elevator"]),
                _int(_col(r, COL["room"])), _int(_col(r, COL["hall"])), _int(_col(r, COL["bath"])),
                roc_ym(_col(r, COL["built_ym"])), _col(r, COL["note"]),
                json.dumps(r, ensure_ascii=False),
                g[0] if g else None, g[1] if g else None, g[2] if g else None))
            buf[0] += 1
            if g:
                buf[2] += 1
            if len(rows) >= batch:
                conn.executemany(INSERT_SQL, rows)
                conn.commit()
                rows = []
        if rows:
            conn.executemany(INSERT_SQL, rows)
            conn.commit()
        stats[ttype] = {"rows": buf[0], "skipped": buf[1], "geo": buf[2]}
    return stats


def import_seasons(conn, season_dir=SEASON_DIR_DEFAULT, seasons=None, city="a",
                   city_name=None, types=("sale", "rent"), door_geo=None):
    import os
    seasons = seasons or sorted(f[:-4] for f in os.listdir(season_dir) if f.endswith(".zip"))
    dg = door_geo if door_geo is not None else DoorGeo() if os.path.exists(DOOR_DB_DEFAULT) else None
    total = {"rows": 0, "geo": 0, "seasons": 0}
    for s in seasons:
        p = os.path.join(season_dir, s + ".zip")
        if not os.path.exists(p):
            continue
        st = import_zip(conn, p, s, city=city, city_name=city_name, types=types, door_geo=dg)
        total["seasons"] += 1
        for v in st.values():
            total["rows"] += v["rows"]
            total["geo"] += v.get("geo", 0)
    return total


# ---------------------------------------------------------------- 配對
CN_FLOOR = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8,
            "九": 9, "十": 10}


def fl_no(text):
    """'11層'/'三層，騎樓'/'B1' → 樓層數字（地下負）；解不了 None。"""
    t = _N(text)
    if not t:
        return None
    if re.match(r"^B\d", t, re.I):
        return -int(re.sub(r"\D", "", t))
    m = re.match(r"^(\d+)", t)
    if m:
        return int(m.group(1))
    m = re.match(r"^([一二三四五六七八九十]+)層", t)
    if m:
        s = m.group(1)
        if s == "十":
            return 10
        if len(s) > 1 and s[0] == "十":
            return 10 + CN_FLOOR.get(s[1], 0)
        if len(s) > 1 and s[-1] == "十":
            return CN_FLOOR[s[0]] * 10
        return CN_FLOOR.get(s, None)
    return None


def _m2ping(m):
    return m / 3.30578 if m else None


def match_txn(conn, max_days=90, area_tol=0.10, min_score=0.55, only_unmatched=True):
    """成交↔下架掛牌配對（定案閘門）。回傳寫入統計。"""
    ensure_table(conn)
    from datetime import date, timedelta
    q = """SELECT t.rowid, t.ymd, t.district, t.door, t.area_m2, t.floor_src,
                  t.total, t.lat, t.lng
           FROM txn_record t WHERE t.ttype='sale' AND t.ymd IS NOT NULL"""
    if only_unmatched:
        q += " AND t.listing_id IS NULL"
    written = 0
    for rid, ymd, district, door, area, floor_src, total, tlat, tlng in conn.execute(q):
        d0 = date.fromisoformat(ymd)
        lo = (d0 - timedelta(days=max_days)).isoformat()
        best = None
        cur = conn.execute(
            """SELECT l.id, l.property_id, l.gone_at, p.building_ping, p.floor,
                      p.lat, p.lng, p.total_floors, p.road
               FROM listing l JOIN property p ON p.id = l.property_id
               WHERE l.is_active=0 AND l.gone_at BETWEEN ? AND ?
                 AND p.district=? AND p.building_ping IS NOT NULL""",
            (lo + "T00:00:00", ymd + "T23:59:59", (district or "").replace("市", "")))
        for lid, pid, gone, ping, pfloor, plat, plng, ptot, proad in cur:
            tp = _m2ping(area) if area else None
            if not tp or not ping:
                continue
            if abs(tp - ping) / ping > area_tol:
                continue
            tf, pf = fl_no(floor_src), pfloor
            if tf is not None and pf is not None and abs(tf - pf) > 1:
                continue
            score = 0.5 * (1 - min(abs(tp - ping) / ping, area_tol) / area_tol * 0.5)
            if tf is not None and pf is not None:
                score += 0.2 if tf == pf else 0.1
            ddoor = _N(door or "")
            if proad and ddoor and proad in ddoor:
                score += 0.3
            elif tlat is not None and plat is not None:
                dm = math.hypot((tlat - plat) * 111320, (tlng - plng) * 100640)
                if dm <= 60:
                    score += 0.3
                elif dm <= 150:
                    score += 0.15
            if score >= min_score and (best is None or score > best[1]):
                best = (lid, score, pid)
        if best:
            lid, score, pid = best
            conn.execute("UPDATE txn_record SET listing_id=?, property_id=?, match_score=? "
                         "WHERE rowid=?", (lid, pid, round(score, 3), rid))
            conn.execute("INSERT INTO property_event(property_id,at,type,listing_id,detail) "
                         "VALUES (?,datetime('now'),'txn',?,?)",
                         (pid, lid, json.dumps({"rowid": rid, "score": round(score, 3)},
                                               ensure_ascii=False)))
            written += 1
    conn.commit()
    return {"matched": written}


# ---------------------------------------------------------------- 查詢
def near(conn, lat, lng, km=1.0, ttype=None, city=None):
    ensure_table(conn)
    sql = ("SELECT season,ttype,case_no,ymd,district,door,deal_target,btype,area_m2,"
           "unit_price_m2,total,park_price,floor_src,floor_total,room,hall,bath,"
           "listing_id,property_id,match_score,lat,lng,geo_src FROM txn_record "
           "WHERE lat BETWEEN ? AND ? AND lng BETWEEN ? AND ?")
    args = [lat - km / 111.32, lat + km / 111.32,
            lng - km / (111.32 * math.cos(math.radians(lat))),
            lng + km / (111.32 * math.cos(math.radians(lat)))]
    if ttype:
        sql += " AND ttype=?"
        args.append(ttype)
    if city:
        sql += " AND city=?"
        args.append(city)
    out = []
    for r in conn.execute(sql, args):
        r = tuple(r)
        dm = math.hypot((r[20] - lat) * 111320, (r[21] - lng) * 100640)
        if dm <= km * 1000:
            out.append(dict(zip(
                ("season", "ttype", "case_no", "ymd", "district", "door", "deal_target",
                 "btype", "area_m2", "unit_price_m2", "total", "park_price", "floor_src",
                 "floor_total", "room", "hall", "bath", "listing_id", "property_id",
                 "match_score", "lat", "lng", "geo_src", "dist_m"), r + (round(dm),))))
    out.sort(key=lambda x: x["ymd"] or "", reverse=True)
    return out
