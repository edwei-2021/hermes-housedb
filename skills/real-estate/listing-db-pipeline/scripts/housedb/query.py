"""查詢：報表與搜尋共用的讀取邏輯。

搜尋以「房屋（property）」為單位：先用 SQL 和空間索引篩出候選房屋，
再載入各房屋的刊登，套用價格、刊登類型等需要看刊登的條件，最後排序。
"""
from __future__ import annotations

import json
import math
import re
import sqlite3

from . import normalize as N
from . import parsers
from .db import has_fts, parse_num, properties_in_bbox

PROPERTY_COLS = ["kind", "sale_status", "rent_status", "status_since", "primary_url", "primary_listing_id",
                 "city", "district", "road", "lat", "lng", "building_type", "floor", "total_floors",
                 "built_year", "building_ping", "main_ping", "balcony_ping", "land_ping",
                 "area_basis", "rooms", "halls", "baths"]
LISTING_COLS = ["lid", "source", "source_id", "listing_type", "title", "agency", "url", "match_score",
                "latest_price", "earliest_known_price", "posted_at", "first_seen", "last_seen", "is_active",
                "gone_at", "gone_reason"]

# 坪數比較用的值：建坪優先，其次主+陽、主建物（和去重的比對順序一致）
AREA_EXPR = "COALESCE(p.building_ping, p.main_ping + p.balcony_ping, p.main_ping)"


def report_rows(conn: sqlite3.Connection, property_ids: list[int] | None = None) -> list[dict]:
    """每列是一筆刊登，附上所屬房屋的屬性與最新價格。property_ids 為 None 時回傳全部。"""
    where, params = "", []
    if property_ids is not None:
        where = "WHERE p.id IN (SELECT value FROM json_each(?))"
        params.append(json.dumps(property_ids))
    rows = conn.execute(
        f"""SELECT p.*, l.id lid, l.source, l.source_id, l.listing_type, l.title, l.agency, l.url,
                  l.match_score, l.posted_at, l.first_seen, l.last_seen, l.is_active, l.gone_at, l.gone_reason,
                  (SELECT price FROM listing_snapshot WHERE listing_id=l.id
                     ORDER BY fetched_at DESC, id DESC LIMIT 1) latest_price,
                  (SELECT price FROM listing_snapshot WHERE listing_id=l.id
                     ORDER BY fetched_at ASC, id ASC LIMIT 1) first_price,
                  (SELECT extra FROM listing_snapshot WHERE listing_id=l.id
                     ORDER BY fetched_at DESC, id DESC LIMIT 1) extra
           FROM property p JOIN listing l ON l.property_id = p.id
           {where}
           ORDER BY p.id, l.listing_type, latest_price""", params).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        extra = json.loads(d.pop("extra") or "{}")
        # 頁面上標示的「前價」也算進價格歷史
        d["earliest_known_price"] = extra.get("previous_price") or d["first_price"]
        out.append(d)
    return out


def group_by_property(rows: list[dict]) -> list[dict]:
    props: dict[int, dict] = {}
    for r in rows:
        p = props.setdefault(r["id"], {"property_id": r["id"], **{c: r[c] for c in PROPERTY_COLS},
                                       "listings": []})
        p["listings"].append({c: r[c] for c in LISTING_COLS})
    if props:
        counts = dict(conn_photo_counts(rows))
        for pid, p in props.items():
            p["photos"] = counts.get(pid, 0)
    for p in props.values():
        _summarize(p)
    return list(props.values())


def conn_photo_counts(rows):
    """group_by_property 只拿到 rows；照片數由呼叫端先放進 rows[0]['_photo_counts']。"""
    return rows[0].get("_photo_counts", {}).items() if rows else []


def _summarize(p: dict) -> None:
    active = [l for l in p["listings"] if l["is_active"]]
    p["active_listings"] = len(active)
    # 價格摘要只看仍在架上的刊登
    sale = [l["latest_price"] for l in active if l["listing_type"] == "sale" and l["latest_price"]]
    rent = [l["latest_price"] for l in active if l["listing_type"] == "rent" and l["latest_price"]]
    p["min_sale_price"] = min(sale) if sale else None
    p["min_rent_price"] = min(rent) if rent else None
    p["sale_price_spread"] = (max(sale) - min(sale)) if len(sale) > 1 else 0
    area = p["building_ping"] or ((p["main_ping"] or 0) + (p["balcony_ping"] or 0)) or p["main_ping"]
    # 單價只認權狀坪數（決定紀錄 2026-12-04 C）：使用坪或口徑未知時不顯示單價，不用別的坪數湊
    p["unit_price"] = (round(p["min_sale_price"] / area)
                       if p.get("area_basis") == "權狀" and p["min_sale_price"] and area else None)
    p["last_seen"] = max((l["last_seen"] or "" for l in p["listings"]), default=None)


def parse_price_arg(s: str | None, listing_type: str | None) -> int | None:
    """搜尋條件的價格。出售可寫 2000 或 2000萬（沒寫單位時視為萬）；租金寫 25000（元）。"""
    if s is None or str(s).strip() == "":
        return None
    s = str(s).strip()
    has_unit = any(u in s for u in ("萬", "億", "元"))
    v = N.to_yuan(s)
    if v is None:
        raise ValueError(f"看不懂的價格：{s}")
    if not has_unit and listing_type != "rent" and v < 100_000:
        v *= 10_000
    return v


def parse_latlng(s: str) -> tuple[float, float]:
    try:
        lat, lng = (float(x) for x in s.replace("，", ",").split(","))
    except ValueError:
        raise ValueError(f"座標格式應為「緯度,經度」，例如 25.0478,121.5170：{s}")
    if not N.valid_tw_coord(lat, lng):
        raise ValueError(f"座標不在台灣範圍內：{s}（請確認緯度在前、經度在後）")
    return lat, lng


def bbox(lat: float, lng: float, radius_m: float) -> tuple[float, float, float, float]:
    dlat = radius_m / 111_320
    dlng = radius_m / (111_320 * math.cos(math.radians(lat)))
    return lat - dlat, lat + dlat, lng - dlng, lng + dlng


def lookup_listing(conn: sqlite3.Connection, url: str | None = None,
                   source: str | None = None, source_id: str | None = None) -> list[sqlite3.Row]:
    """用網址或 (平台, 物件編號) 找刊登。網址會先經過 parser 取出物件編號，
    所以同一物件的不同網址寫法（帶查詢參數等）也找得到。"""
    if url:
        try:
            d = parsers.site_for(url).parse({"url": url, "text": "", "meta": {}})
            source, source_id = d["source"], d["source_id"]
        except ValueError:
            return conn.execute("SELECT * FROM listing WHERE url = ?", (url,)).fetchall()
    if source and source_id:
        return conn.execute("SELECT * FROM listing WHERE source = ? AND source_id = ?",
                            (source, source_id)).fetchall()
    if source_id:
        return conn.execute("SELECT * FROM listing WHERE source_id = ?", (source_id,)).fetchall()
    return []


SORT_KEYS = ("distance", "price", "unit_price", "ping", "newest", "listings")


STATUSES = ("on_market", "presumed_sold", "presumed_rented", "any")
_ATTR_RE = re.compile(r"^\s*(.+?)\s*(>=|<=|!=|=|>|<)\s*(.+?)\s*$")


def parse_attr_filter(expr: str) -> tuple[str, str | None, str | None]:
    """「管理費<=3000」→ ('管理費', '<=', '3000')；「車位」→ ('車位', None, None)。"""
    m = _ATTR_RE.match(expr)
    if not m:
        return expr.strip(), None, None
    return m.group(1), m.group(2), m.group(3)


def search(conn: sqlite3.Connection, *, url=None, source=None, source_id=None,
           near=None, near_property=None, radius_m=500.0,
           city=None, district=None, road=None, floor=None, building_type=None, kind=None,
           min_ping=None, max_ping=None, min_rooms=None, max_rooms=None, built_after=None,
           listing_type=None, min_price=None, max_price=None, multi_listing=False,
           text=None, attrs=None, status="on_market",
           include_inactive=False, sort=None, limit=50,
           include_duplicates=False) -> dict:
    """回傳 {"total": 符合的房屋數, "properties": [...前 limit 筆], "notes": [...]}。

    價格參數單位是元（CLI 會先用 parse_price_arg 轉換）。所有條件都是 AND。
    """
    notes: list[str] = []

    # 1. 指定物件：直接找出所屬房屋
    if url or source_id:
        found = lookup_listing(conn, url, source, source_id)
        if not found:
            return {"total": 0, "properties": [], "notes": ["資料庫裡沒有這筆刊登"]}
        pids = sorted({r["property_id"] for r in found if r["property_id"]})
        if not pids:
            return {"total": 0, "properties": [],
                    "notes": ["找到刊登，但還沒有執行 dedupe，尚未歸到任何房屋"],
                    "listings": [dict(r) for r in found]}
        props = group_by_property(with_photo_counts(conn, report_rows(conn, pids)))
        return {"total": len(props), "properties": props, "notes": notes}

    # 2. 空間條件：先用索引取矩形範圍
    center = None
    if near_property is not None:
        r = conn.execute("SELECT lat, lng FROM property WHERE id = ?", (near_property,)).fetchone()
        if not r or r["lat"] is None:
            return {"total": 0, "properties": [], "notes": [f"房屋 #{near_property} 不存在或沒有座標"]}
        center = (r["lat"], r["lng"])
    elif near is not None:
        center = near
    ids = None
    if center:
        ids = properties_in_bbox(conn, *bbox(*center, radius_m))

    # 3. 房屋屬性條件
    where, params = [], []
    if ids is not None:
        where.append("p.id IN (SELECT value FROM json_each(?))")
        params.append(json.dumps(ids))
    for col, val in (("city", city), ("district", district)):
        if val:
            vals = [N.clean(x).replace("臺", "台")
                    for x in re.split(r"[,，、]", str(val)) if str(x).strip()]
            if len(vals) > 1:
                where.append(f"p.{col} IN ({','.join('?' * len(vals))})")
                params.extend(vals)
            elif vals:
                where.append(f"p.{col} = ?")
                params.append(vals[0])
    if road:
        where.append("p.road LIKE ?")
        params.append(f"%{N.clean(road).replace('臺', '台')}%")
    if floor is not None:
        where.append("p.floor = ?")
        params.append(floor)
    if building_type:
        bt = N.normalize_building_type(building_type) or building_type
        where.append("p.building_type = ?")
        params.append(bt)
    if min_ping is not None:
        where.append(f"{AREA_EXPR} >= ?")
        params.append(min_ping)
    if max_ping is not None:
        where.append(f"{AREA_EXPR} <= ?")
        params.append(max_ping)
    if min_rooms is not None:
        where.append("p.rooms >= ?")
        params.append(min_rooms)
    if max_rooms is not None:
        where.append("p.rooms <= ?")
        params.append(max_rooms)
    if built_after is not None:
        where.append("p.built_year >= ?")
        params.append(built_after)
    if listing_type or min_price is not None or max_price is not None:
        # 價格與刊登類型要看刊登：至少一筆刊登符合
        sub = ["l.property_id = p.id"] + (["l.is_active = 1"] if status == "on_market" else [])
        if listing_type:
            sub.append("l.listing_type = ?")
            params.append(listing_type)
        price_sql = """(SELECT price FROM listing_snapshot s WHERE s.listing_id = l.id
                        ORDER BY fetched_at DESC, id DESC LIMIT 1)"""
        if min_price is not None:
            sub.append(f"{price_sql} >= ?")
            params.append(min_price)
        if max_price is not None:
            sub.append(f"{price_sql} <= ?")
            params.append(max_price)
        where.append(f"EXISTS (SELECT 1 FROM listing l WHERE {' AND '.join(sub)})")
    if multi_listing:
        where.append("(SELECT COUNT(*) FROM listing l WHERE l.property_id = p.id) > 1")
    if kind:
        where.append("p.kind = ?")
        params.append(kind)
    # 全文：每個關鍵字都要出現在這個標的物的某個銷售頁面（標題、說明、屬性、頁面文字）
    for term in ([text] if isinstance(text, str) else (text or [])):
        for t in str(term).split():
            if len(t) >= 3 and has_fts(conn):
                where.append("""EXISTS (SELECT 1 FROM listing l WHERE l.property_id = p.id AND l.id IN
                                (SELECT rowid FROM listing_fts WHERE listing_fts MATCH ?))""")
                params.append('"' + t.replace('"', '""') + '"')
            else:   # trigram 索引需要 3 個字以上；短詞用 LIKE
                where.append("""EXISTS (SELECT 1 FROM listing l JOIN listing_doc d ON d.listing_id = l.id
                                WHERE l.property_id = p.id AND d.text LIKE ?)""")
                params.append(f"%{t}%")
    # 屬性：parser、AI、人工任一來源符合即可；鍵用部分比對（各平台標籤寫法不同）
    for expr in attrs or []:
        key, op, val = parse_attr_filter(expr)
        cond, cparams = "", []
        if op in (">=", "<=", ">", "<"):
            num, _ = parse_num(val)
            if num is None:
                raise ValueError(f"屬性條件「{expr}」的比較值不是數字")
            cond, cparams = f" AND a.num {op} ?", [num]
        elif op == "=":
            cond, cparams = " AND a.value LIKE ?", [f"%{val}%"]
        elif op == "!=":
            cond, cparams = " AND a.value NOT LIKE ?", [f"%{val}%"]
        where.append(f"""EXISTS (SELECT 1 FROM listing l JOIN listing_attr a ON a.listing_id = l.id
                         WHERE l.property_id = p.id AND a.key LIKE ?{cond})""")
        params += [f"%{key}%", *cparams]
    # 狀態：預設只找仍在刊登中的標的物
    if include_inactive:
        status = "any"
    if status not in STATUSES:
        raise ValueError(f"status 必須是 {STATUSES} 之一")
    if status == "on_market":
        if listing_type == "sale":
            where.append("p.sale_status = 'on_market'")
        elif listing_type == "rent":
            where.append("p.rent_status = 'on_market'")
        else:
            where.append("(p.sale_status = 'on_market' OR p.rent_status = 'on_market')")
    elif status == "presumed_sold":
        where.append("p.sale_status = 'presumed_sold'")
    elif status == "presumed_rented":
        where.append("p.rent_status = 'presumed_rented'")

    dup_cond = 0
    if not include_duplicates:
        # Ed 2026-12-04 軟去重：搜尋預設跳過 duplicated≠0 的重複紀錄（要全部時加 --all-duplicates）
        where.append("p.duplicated = 0")
        dup_cond = 1
    sql = "SELECT p.id FROM property p" + (" WHERE " + " AND ".join(where) if where else "")
    pids = [r[0] for r in conn.execute(sql, params)]
    if len(where) == (1 if status == "on_market" else 0) + dup_cond:
        notes.append("沒有任何搜尋條件，回傳全部刊登中的標的物")

    # 4. 精算距離（矩形範圍的角落會超出半徑）
    dist = {}
    if center:
        coords = {r[0]: (r[1], r[2]) for r in conn.execute(
            "SELECT id, lat, lng FROM property WHERE id IN (SELECT value FROM json_each(?))",
            (json.dumps(pids),))}
        for pid in pids:
            dist[pid] = N.haversine_m(center, coords[pid])
        pids = [p for p in pids if dist[p] <= radius_m]
        if near_property is not None:
            pids = [p for p in pids if p != near_property]
        n_no_coord = conn.execute("SELECT COUNT(*) FROM property WHERE lat IS NULL AND duplicated = 0").fetchone()[0]
        if n_no_coord:
            notes.append(f"有 {n_no_coord} 間房屋沒有座標，不會出現在範圍搜尋結果中")

    # 5. 排序：先用 SQL 取得排序需要的欄位，只對前 limit 筆載入完整刊登
    sort = sort or ("distance" if center else "price")
    if sort not in SORT_KEYS:
        raise ValueError(f"sort 必須是 {SORT_KEYS} 之一")
    if sort == "distance" and not center:
        raise ValueError("依距離排序需要 --near 或 --near-property")
    keys = _sort_values(conn, pids, sort, dist, listing_type)
    have = [p for p in pids if keys.get(p) is not None]
    have.sort(key=keys.get, reverse=sort in ("newest", "listings"))
    pids = have + [p for p in pids if keys.get(p) is None]   # 缺排序值的放最後
    total = len(pids)
    top = pids[:limit] if limit else pids
    props = {p["property_id"]: p for p in group_by_property(with_photo_counts(conn, report_rows(conn, top)))}
    result = []
    for pid in top:
        p = props.get(pid)
        if p is None:
            continue   # 重複紀錄的刊登都在主要紀錄名下，沒有自己的列可顯示，僅計入 total
        if listing_type:
            p["listings"] = [l for l in p["listings"] if l["listing_type"] == listing_type]
        if center:
            p["distance_m"] = round(dist[pid])
        result.append(p)
    return {"total": total, "properties": result, "notes": notes}


def _sort_values(conn, pids, sort, dist, listing_type) -> dict:
    if sort == "distance":
        return dist
    if not pids:
        return {}
    j = json.dumps(pids)
    if sort == "ping":
        return dict(conn.execute(f"SELECT p.id, {AREA_EXPR} FROM property p "
                                 "WHERE p.id IN (SELECT value FROM json_each(?))", (j,)).fetchall())
    if sort == "listings":
        return dict(conn.execute("SELECT property_id, COUNT(*) FROM listing "
                                 "WHERE property_id IN (SELECT value FROM json_each(?)) "
                                 "GROUP BY property_id", (j,)).fetchall())
    if sort == "newest":
        return dict(conn.execute("SELECT property_id, MAX(last_seen) FROM listing "
                                 "WHERE property_id IN (SELECT value FROM json_each(?)) "
                                 "GROUP BY property_id", (j,)).fetchall())
    lt = listing_type or "sale"
    rows = conn.execute(
        f"""SELECT l.property_id,
                   MIN((SELECT price FROM listing_snapshot s WHERE s.listing_id = l.id
                        ORDER BY fetched_at DESC, id DESC LIMIT 1)) AS price,
                   (SELECT {AREA_EXPR} FROM property p WHERE p.id = l.property_id) AS area,
                   (SELECT area_basis FROM property p WHERE p.id = l.property_id) AS basis
            FROM listing l
            WHERE l.property_id IN (SELECT value FROM json_each(?)) AND l.listing_type = ?
              AND l.is_active = 1
            GROUP BY l.property_id""", (j, lt)).fetchall()
    if sort == "price":
        return {r[0]: r[1] for r in rows}
    # 單價排序同樣只認權狀坪數（決定紀錄 2026-12-04 C）
    return {r[0]: (r[1] / r[2] if r[3] == "權狀" and r[1] and r[2] else None) for r in rows}


def with_photo_counts(conn, rows: list[dict]) -> list[dict]:
    if rows:
        pids = sorted({r["id"] for r in rows})
        rows[0]["_photo_counts"] = dict(conn.execute(
            """SELECT l.property_id, COUNT(DISTINCT lp.photo_id) FROM listing l
               JOIN listing_photo lp ON lp.listing_id = l.id
               WHERE l.property_id IN (SELECT value FROM json_each(?)) GROUP BY l.property_id""",
            (json.dumps(pids),)).fetchall())
    return rows


# ------------------------------------------------------------------ 標的物完整資料

def property_detail(conn, property_id: int) -> dict | None:
    """一個標的物的所有資訊：屬性、所有銷售頁面與網址、價格歷史、彈性屬性（含來源）、照片、快照、事件。"""
    from . import lifecycle
    p = conn.execute("SELECT * FROM property WHERE id=?", (property_id,)).fetchone()
    if p is None:
        return None
    out = dict(p)
    out["status_label"] = {"sale": lifecycle.STATUS_LABEL.get(p["sale_status"]),
                           "rent": lifecycle.STATUS_LABEL.get(p["rent_status"])}
    out["listings"] = []
    for l in conn.execute("SELECT * FROM listing WHERE property_id=? ORDER BY is_active DESC, posted_at DESC, "
                          "first_seen DESC", (property_id,)):
        d = dict(l)
        d["attrs"] = json.loads(d["attrs"] or "{}")
        d["raw_attrs"] = json.loads(d["raw_attrs"] or "{}")
        d["is_primary"] = d["id"] == p["primary_listing_id"]
        d["price_history"] = [dict(r) for r in conn.execute(
            "SELECT fetched_at, price FROM listing_snapshot WHERE listing_id=? ORDER BY fetched_at, id", (l["id"],))]
        d["snapshots"] = [dict(r) for r in conn.execute(
            """SELECT id raw_page_id, fetched_at, http_status, path, screenshot_path, bytes
               FROM raw_page WHERE listing_id=? ORDER BY fetched_at""", (l["id"],))]
        out["listings"].append(d)
    out["attributes"] = [dict(r) for r in conn.execute(
        """SELECT a.key, a.value, a.num, a.unit, a.source, a.model, a.confidence, a.evidence, a.listing_id,
                  l.source AS site
           FROM listing_attr a JOIN listing l ON l.id = a.listing_id WHERE l.property_id=?
           ORDER BY a.key, CASE a.source WHEN 'manual' THEN 0 WHEN 'ai' THEN 1 ELSE 2 END""", (property_id,))]
    out["photos"] = [dict(r) for r in conn.execute(
        """SELECT DISTINCT ph.id, ph.path, ph.width, ph.height, ph.bytes, ph.sha256, lp.listing_id, lp.url
           FROM listing_photo lp JOIN photo ph ON ph.id = lp.photo_id JOIN listing l ON l.id = lp.listing_id
           WHERE l.property_id=? AND ph.path != '' ORDER BY lp.listing_id, lp.position""", (property_id,))]
    out["events"] = lifecycle.events(conn, property_id=property_id)
    out["data_dir"] = str(conn.data_dir)
    return out


# ------------------------------------------------------------------ 需求（儲存的搜尋）

SEARCH_KEYS = {"near", "near_property", "radius_m", "city", "district", "road", "floor", "building_type", "kind",
               "min_ping", "max_ping", "min_rooms", "max_rooms", "built_after", "listing_type", "min_price",
               "max_price", "multi_listing", "text", "attrs", "status", "sort", "limit"}


def need_save(conn, name: str, args: dict, note: str | None = None) -> int:
    from .db import now
    unknown = set(args) - SEARCH_KEYS
    if unknown:
        raise ValueError(f"不支援的搜尋參數：{sorted(unknown)}")
    conn.execute("""INSERT INTO need (name, args, note, created_at) VALUES (?,?,?,?)
                    ON CONFLICT(name) DO UPDATE SET args=excluded.args, note=excluded.note""",
                 (name, json.dumps(args, ensure_ascii=False), note, now()))
    conn.commit()
    return conn.execute("SELECT id FROM need WHERE name=?", (name,)).fetchone()[0]


def need_list(conn) -> list[dict]:
    out = []
    for r in conn.execute("SELECT * FROM need ORDER BY id"):
        d = dict(r)
        d["args"] = json.loads(d["args"])
        out.append(d)
    return out


def need_run(conn, name: str, since: str | None = None) -> dict:
    """執行儲存的需求。since：標出這個時間之後新出現、降價、重新上架的標的物。"""
    from .db import now
    r = conn.execute("SELECT * FROM need WHERE name=?", (name,)).fetchone()
    if r is None:
        raise ValueError(f"找不到需求「{name}」")
    args = json.loads(r["args"])
    if isinstance(args.get("near"), list):
        args["near"] = tuple(args["near"])
    res = search(conn, **{**args, "limit": args.get("limit", 0)})
    if since:
        pids = [p["property_id"] for p in res["properties"]]
        news = {row[0] for row in conn.execute(
            """SELECT property_id FROM listing WHERE property_id IN (SELECT value FROM json_each(?))
               GROUP BY property_id HAVING MIN(first_seen) >= ?""", (json.dumps(pids), since))}
        evs = {}
        for row in conn.execute(
                """SELECT property_id, type FROM property_event WHERE at >= ? AND type IN
                   ('price_changed', 'relisted', 'primary_changed') AND property_id IN
                   (SELECT value FROM json_each(?))""", (since, json.dumps(pids))):
            evs.setdefault(row[0], set()).add(row[1])
        for p in res["properties"]:
            p["is_new"] = p["property_id"] in news
            p["recent_events"] = sorted(evs.get(p["property_id"], []))
        res["new_count"] = sum(1 for p in res["properties"] if p["is_new"])
    conn.execute("UPDATE need SET last_run_at=? WHERE id=?", (now(), r["id"]))
    conn.commit()
    res["need"] = {"name": name, "args": args, "note": r["note"]}
    return res
