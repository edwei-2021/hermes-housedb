"""標的物生命週期：主要網址、銷售狀態、事件紀錄。

規則：
  - 主要網址 = 仍在刊登中的銷售頁面裡「最新刊登」的那一個。
    「最新刊登」依頁面上的刊登日期（posted_at）；頁面沒寫時用第一次看到的時間（first_seen）。
    同時有出售與出租頁面時，以出售頁面為準；出售頁面都下架了才用出租頁面。
  - 主要頁面下架、但還有其他頁面在刊登 → 換成其他頁面中最新刊登的，記錄 primary_changed。
  - 出售頁面全部下架 → sale_status = presumed_sold（推定已售出），記錄 presumed_sold 與依據。
    出租頁面全部下架 → rent_status = presumed_rented。
    「推定」是因為下架也可能是撤銷委託、暫停刊登；要確認成交需要實價登錄等外部資料。
  - 推定成交後又出現刊登中的頁面 → 恢復 on_market，記錄 relisted。

refresh() 是冪等的：狀態沒變就不會產生事件，可以在任何時候重跑。
"""
from __future__ import annotations

import json
import sqlite3

from .db import now

ON_MARKET = "on_market"
PRESUMED_SOLD = "presumed_sold"
PRESUMED_RENTED = "presumed_rented"

STATUS_LABEL = {ON_MARKET: "刊登中", PRESUMED_SOLD: "推定已售出", PRESUMED_RENTED: "推定已出租", None: "-"}


def _event(conn, pid, at, type_, listing_id=None, **detail):
    conn.execute("INSERT INTO property_event (property_id, at, type, listing_id, detail) VALUES (?,?,?,?,?)",
                 (pid, at, type_, listing_id, json.dumps(detail, ensure_ascii=False)))


def _recency(l) -> str:
    return l["posted_at"] or l["first_seen"] or ""


def pick_primary(listings: list) -> sqlite3.Row | dict | None:
    """刊登中的頁面裡選最新刊登的；同時有出售與出租時，以出售頁面為準。"""
    active = [l for l in listings if l["is_active"]]
    if not active:
        return None
    return max(active, key=lambda l: (l["listing_type"] == "sale", _recency(l), l["last_seen"] or "", l["id"]))


def _type_status(listings, listing_type, gone_status):
    ls = [l for l in listings if l["listing_type"] == listing_type]
    if not ls:
        return None
    return ON_MARKET if any(l["is_active"] for l in ls) else gone_status


def promote_duplicates(conn, at: str | None = None) -> int:
    """Ed 2026-12-04：主要標的紀錄的銷售/租賃頁面全部下架、而某重複紀錄仍有刊登中頁面時，
    把該重複紀錄晉升為主要（duplicated 重設 0），舊主要紀錄改指向新主要；兩邊紀錄都保留。"""
    at = at or now()
    promoted = 0
    for m in conn.execute("SELECT id, primary_url FROM property WHERE duplicated = 0").fetchall():
        if conn.execute("SELECT 1 FROM listing WHERE property_id=? AND is_active=1 LIMIT 1",
                        (m["id"],)).fetchone():
            continue  # 主要紀錄還有刊登中的頁面，不需晉升
        cand = conn.execute(
            """SELECT d.id FROM property d JOIN listing l ON l.property_id = d.id
               WHERE d.duplicated = ? AND l.is_active = 1
               ORDER BY l.last_seen DESC, l.id DESC LIMIT 1""", (m["id"],)).fetchone()
        if cand is None:
            continue
        new_id = cand["id"]
        conn.execute("UPDATE property SET duplicated=0 WHERE id=?", (new_id,))
        conn.execute("UPDATE property SET duplicated=? WHERE id=?", (new_id, m["id"]))
        conn.execute("UPDATE property SET duplicated=? WHERE duplicated=?", (new_id, m["id"]))
        _event(conn, new_id, at, "duplicate_promoted", None,
               demoted_property=m["id"], note="原主要紀錄的頁面已下架，由重複紀錄接班為主要紀錄")
        promoted += 1
    if promoted:
        conn.commit()
    return promoted


def refresh(conn, property_ids=None, at: str | None = None) -> dict:
    """重新計算標的物的主要網址與狀態，有變化時寫入事件。回傳各類事件數。"""
    at = at or now()
    if property_ids is None:
        property_ids = [r[0] for r in conn.execute("SELECT id FROM property")]
    counts = {"primary_changed": 0, "presumed_sold": 0, "presumed_rented": 0, "relisted": 0, "listed": 0}
    for pid in property_ids:
        p = conn.execute("SELECT * FROM property WHERE id=?", (pid,)).fetchone()
        if p is None:
            continue
        listings = conn.execute(
            """SELECT id, url, listing_type, is_active, posted_at, first_seen, last_seen, gone_at, gone_reason,
                      source, source_id FROM listing WHERE property_id=?""", (pid,)).fetchall()
        if not listings:
            continue
        primary = pick_primary(listings)
        sale = _type_status(listings, "sale", PRESUMED_SOLD)
        rent = _type_status(listings, "rent", PRESUMED_RENTED)

        first_time = p["sale_status"] is None and p["rent_status"] is None and p["primary_listing_id"] is None
        if first_time:
            _event(conn, pid, at, "listed", primary["id"] if primary else None,
                   urls=[l["url"] for l in listings])
            counts["listed"] += 1

        old_primary = p["primary_listing_id"]
        new_primary = primary["id"] if primary else None
        if not first_time and new_primary and new_primary != old_primary:
            old = next((l for l in listings if l["id"] == old_primary), None)
            reason = ("原主要頁面已下架" if old is not None and not old["is_active"]
                      else "有更新刊登的頁面" if old is not None else "原主要頁面已不屬於此標的物")
            _event(conn, pid, at, "primary_changed", new_primary,
                   old_url=p["primary_url"], new_url=primary["url"], reason=reason,
                   old_gone_reason=old["gone_reason"] if old is not None else None)
            counts["primary_changed"] += 1

        for col, new, gone_status, ev in (("sale_status", sale, PRESUMED_SOLD, "presumed_sold"),
                                          ("rent_status", rent, PRESUMED_RENTED, "presumed_rented")):
            old = p[col]
            if first_time or old == new:
                continue
            if new == gone_status:
                lt = "sale" if col == "sale_status" else "rent"
                gone = [dict(url=l["url"], gone_at=l["gone_at"], reason=l["gone_reason"])
                        for l in listings if l["listing_type"] == lt]
                _event(conn, pid, at, ev, None, pages=gone,
                       note="所有銷售頁面都已下架，推定已成交（也可能是撤銷委託或暫停刊登）")
                counts[ev] += 1
            elif new == ON_MARKET and old == gone_status:
                _event(conn, pid, at, "relisted", new_primary, url=primary["url"] if primary else None)
                counts["relisted"] += 1

        changed_status = (sale != p["sale_status"] or rent != p["rent_status"])
        # Ed 2026-12-04 軟去重（刊登層）：主要刊登 duplicated=0，其餘刊登指向主要刊登；
        # 主要刊登下架時，下次刷新自動由仍在刊登的重複頁面接班。
        if new_primary:
            conn.execute("UPDATE listing SET duplicated=? WHERE property_id=? AND id<>?",
                         (new_primary, pid, new_primary))
            conn.execute("UPDATE listing SET duplicated=0 WHERE id=?", (new_primary,))
        conn.execute(
            """UPDATE property SET sale_status=?, rent_status=?, primary_listing_id=?, primary_url=?,
                   status_since = CASE WHEN ? THEN ? ELSE COALESCE(status_since, ?) END
               WHERE id=?""",
            (sale, rent, new_primary, primary["url"] if primary else p["primary_url"],
             changed_status, at, at, pid))
    # 重複紀錄（duplicated≠0）的刊登都已併到主要紀錄底下，狀態直接鏡射主要紀錄，
    # 這樣 --all-duplicates 搜尋時能看到重複紀錄的即時狀態。
    conn.execute("""UPDATE property
                        SET sale_status = (SELECT m.sale_status FROM property m WHERE m.id = property.duplicated),
                            rent_status = (SELECT m.rent_status FROM property m WHERE m.id = property.duplicated)
                      WHERE duplicated <> 0""")
    conn.commit()
    return counts


def record_price_change(conn, property_id: int | None, listing_id: int, old: int, new: int, at: str) -> None:
    if property_id:
        _event(conn, property_id, at, "price_changed", listing_id, old=old, new=new,
               pct=round((new - old) / old * 100, 1) if old else None)


def events(conn, property_id: int | None = None, since: str | None = None, types=None, limit: int = 200):
    sql, params = "SELECT * FROM property_event WHERE 1=1", []
    if property_id is not None:
        sql += " AND property_id=?"
        params.append(property_id)
    if since:
        sql += " AND at >= ?"
        params.append(since)
    if types:
        sql += f" AND type IN ({','.join('?' * len(types))})"
        params += list(types)
    sql += " ORDER BY at DESC, id DESC LIMIT ?"
    params.append(limit)
    out = []
    for r in conn.execute(sql, params):
        d = dict(r)
        d["detail"] = json.loads(d["detail"] or "{}")
        out.append(d)
    return out
