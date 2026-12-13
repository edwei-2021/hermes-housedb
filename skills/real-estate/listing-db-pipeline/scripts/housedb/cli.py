"""命令列介面。所有子指令都支援全域 --json，輸出機器可讀的結果（給 agent 用）。

資料
  fetch URL...                 擷取 → 保存快照、截圖、照片 → 解析 → 入庫（需要 Playwright）
  ingest FILE...               匯入已存的 snapshot JSON
  inspect FILE                 只解析不入庫：欄位命中哪個標籤、頁面上所有「標籤：值」、缺哪些關鍵欄位
  reparse                      解析規則修改後，從保存的快照重新解析全部資料
  snapshot LISTING --out FILE  匯出某個銷售頁面最新的快照（JSON）；--raw-page ID 指定原始頁面

標的物
  dedupe                       找出同一個標的物的銷售頁面，更新主要網址與狀態
  show PROPERTY                標的物完整資料：所有網址、價格歷史、屬性與來源、照片、快照、事件
  events [--property ID] [--hours H] [--type T]   事件：主要網址替換、推定成交、重新上架、價格變動
  gone LISTING [--reason R] [--undo]               手動標記銷售頁面已下架（或取消）
  review / label / decisions   人工審核去重
  report [--csv FILE]          列出全部標的物

搜尋
  search [條件...]             條件、全文、屬性、經緯度、網址（見 search -h）
  need add|list|run|delete     需求：儲存的搜尋條件

彈性屬性與 AI
  attr list|set|delete         查看或補充屬性（parser／ai／manual）
  ai prepare LISTING           產生給 Hermes 讀的解析資料（頁面文字、截圖、照片路徑）
  ai extract [...]             呼叫 OpenAI 相容 API 批次抽取屬性

定時擷取
  queue add|status|retry-failed|clear-cooldown
  seed add|list|enable|disable
  crawl [--max-pages N --max-minutes M --quiet --notify all|errors]
  changes [--hours 24]

其他
  sites                        已支援的平台

結束碼：0 成功；1 部分失敗；2 參數錯誤；3 crawl 被網站阻擋；4 crawl 連線錯誤。
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import ai, crawl, db, lifecycle, match, parsers, query, slim, store, watch

OUT_JSON = False
TW = timezone(timedelta(hours=8))   # 台灣沒有日光節約時間，用固定時差即可


def emit(obj, text: str | None = None) -> None:
    """--json 時輸出 JSON，否則輸出人類可讀文字。"""
    if OUT_JSON:
        print(json.dumps(obj, ensure_ascii=False, indent=1, default=str))
    elif text is not None:
        print(text)


def fail(msg: str, code: int = 2) -> int:
    emit({"error": msg}, f"錯誤：{msg}")
    return code


def _wan(x):
    return f"{x / 10_000:,.0f}萬" if x and x >= 100_000 else (f"{x:,}元" if x else "-")


def _pct(old, new):
    return f"{(new - old) / old:+.1%}" if old else ""


def _tw(iso_str: str | None) -> str:
    if not iso_str:
        return "-"
    try:
        return datetime.fromisoformat(iso_str).astimezone(TW).strftime("%m/%d %H:%M")
    except ValueError:
        return iso_str


# ------------------------------------------------------------------ 資料

def _summary(d: dict, lid: int | None = None, photos: int = 0) -> dict:
    return {"listing_id": lid, "source": d["source"], "source_id": d["source_id"],
            "listing_type": d["listing_type"], "kind": d.get("kind"), "price": d["price"],
            "building_ping": d["building_ping"], "land_ping": d.get("land_ping"), "floor": d["floor"],
            "total_floors": d["total_floors"], "coords": len(d["coords"]),
            "raw_attrs": len(d.get("raw_attrs") or {}), "photos": photos,
            "missing": [k for k in parsers.KEY_FIELDS if d.get(k) in (None, [], "")]}


def ingest_snapshots(conn, items: list[tuple[dict, list[dict]]]) -> tuple[list, list]:
    """items：[(snapshot, 照片清單)]。單筆失敗不影響其他筆；解析失敗時快照仍會保存。"""
    ok, failed = [], []
    for snap, photos in items:
        raw_id = db.save_raw(conn, snap)
        try:
            d = parsers.parse(snap)
        except Exception as e:
            conn.commit()
            failed.append({"url": snap.get("url"), "raw_page_id": raw_id, "error": f"{type(e).__name__}: {e}"})
            continue
        lid = db.upsert_listing(conn, d, snap.get("fetched_at") or db.now(), raw_id)
        n = db.add_photos(conn, lid, photos, raw_id) if photos else 0
        ok.append(_summary(d, lid, n))
    conn.commit()
    return ok, failed


def _print_ingest(ok, failed):
    lines = []
    for s in ok:
        miss = f"  缺：{','.join(s['missing'])}" if s["missing"] else ""
        lines.append(f"  OK  [{s['source']}:{s['source_id']}] 頁面 #{s['listing_id']} {s['listing_type']} "
                     f"{s['kind'] or ''} 價格={s['price']} 建坪={s['building_ping']} 樓層={s['floor']}/"
                     f"{s['total_floors']} 座標={s['coords']} 標籤值={s['raw_attrs']} 照片={s['photos']}{miss}")
    for f in failed:
        lines.append(f"  ERR {f['url']}  {f['error']}")
    emit({"ingested": ok, "failed": failed}, "\n".join(lines))
    return 1 if failed else 0


def cmd_fetch(conn, args):
    if getattr(args, "keep_html", False):
        os.environ["HOUSEDB_KEEP_HTML"] = "1"
    from .fetch import fetch_many  # 延遲載入，離線使用時不需要 Playwright
    items, fetch_failed = fetch_many(args.urls, headless=not args.headed,
                                     screenshot=not args.no_screenshot, photos=not args.no_photos)
    ok, failed = ingest_snapshots(conn, items)
    if ok and not args.no_dedupe:
        match.run(conn, db.load_listings(conn))
    return _print_ingest(ok, fetch_failed + failed)


def cmd_ingest(conn, args):
    items = [(json.loads(Path(f).read_text(encoding="utf-8")), []) for f in args.files]
    return _print_ingest(*ingest_snapshots(conn, items))


def cmd_inspect(conn, args):
    snap = json.loads(Path(args.file).read_text(encoding="utf-8"))
    site = parsers.site_for(snap["url"])
    from .normalize import clean
    text = clean(snap.get("text", ""))
    hits = {}
    for key, labels in site.labels.items():
        h = parsers.field_with_label(text, labels)
        hits[key] = {"label": h[0], "raw": h[1]} if h else None
    d = site.parse(snap)
    d.pop("_text", None)
    result = {"site": site.name, "parsed": d, "label_hits": hits,
              "missing_key_fields": [k for k in parsers.KEY_FIELDS if d.get(k) in (None, [], "")],
              "images": len(snap.get("images") or []), "text_preview": text[:600]}
    lines = [f"平台：{site.name}", "標籤命中："]
    for k, h in hits.items():
        lines.append(f"  {k:<14} " + (f"「{h['label']}」→ {h['raw'][:40]}" if h else "（未命中）"))
    lines.append("解析結果：")
    for k in parsers.LISTING_FIELDS:
        if k != "raw_attrs":
            lines.append(f"  {k:<14} {d.get(k)}")
    lines.append(f"頁面上的「標籤：值」（{len(d['raw_attrs'])} 組）：")
    lines += [f"  {k}：{v[:50]}" for k, v in list(d["raw_attrs"].items())[:40]]
    lines.append(f"缺少的關鍵欄位：{result['missing_key_fields'] or '無'}")
    emit(result, "\n".join(lines))
    return 0


def cmd_reparse(conn, args):
    n, failed = 0, []
    for r in conn.execute("SELECT id, url, fetched_at FROM raw_page WHERE path IS NOT NULL ORDER BY id").fetchall():
        try:
            snap = db.load_raw(conn, r["id"])
            if not snap.get("html") and not snap.get("text"):
                failed.append({"raw_page_id": r["id"], "url": r["url"],
                               "error": "快照既無 HTML 也無文字，無法重解析"})
                continue
            d = parsers.parse(snap)
        except Exception as e:
            failed.append({"raw_page_id": r["id"], "url": r["url"], "error": f"{type(e).__name__}: {e}"})
            continue
        row = conn.execute("SELECT id FROM listing WHERE source=? AND source_id=?",
                           (d["source"], d["source_id"])).fetchone()
        if row is None:     # 以前解析失敗、現在成功的頁面：當成新資料入庫
            db.upsert_listing(conn, d, r["fetched_at"], r["id"])
            n += 1
            continue
        attrs = json.dumps({k: d.get(k) for k in db.ATTR_KEYS}, ensure_ascii=False)
        conn.execute("""UPDATE listing SET attrs=?, raw_attrs=?, title=?, description=?, agency=?, kind=?,
                        posted_at=COALESCE(?, posted_at) WHERE id=?""",
                     (attrs, json.dumps(d["raw_attrs"], ensure_ascii=False), d["title"], d["description"],
                      d["agency"], d["kind"], d["posted_at"], row["id"]))
        conn.execute("UPDATE listing_snapshot SET price=?, deposit=?, extra=? WHERE raw_page_id=?",
                     (d["price"], d["deposit"], json.dumps(d["extra"], ensure_ascii=False), r["id"]))
        for k, v in d["raw_attrs"].items():
            db.set_attr(conn, row["id"], k, v, source="parser", raw_page_id=r["id"], commit=False)
        db.refresh_doc(conn, row["id"], page_text=d.get("_text"))
        n += 1
    conn.commit()
    emit({"reparsed": n, "failed": failed},
         f"重新解析 {n} 份快照" + (f"，失敗 {len(failed)} 份" if failed else "") + "。請接著執行 dedupe。")
    return 1 if failed else 0


def cmd_compact(conn, args):
    """回填：既有快照 HTML 瘦身、既有截圖轉 WebP。

    安全閘門：瘦身前後必須能解析且關鍵欄位完全相同，否則該檔跳過不處理。
    """
    key_fields = ("source", "source_id", "title", "kind", "price", "rent", "deposit",
                  "building_ping", "usable_ping", "rooms", "address", "floor", "extra",
                  "raw_attrs")
    def key(d):
        return json.dumps({k: d.get(k) for k in key_fields}, ensure_ascii=False, sort_keys=True, default=str)

    rows = conn.execute("SELECT id, path, screenshot_path FROM raw_page WHERE path IS NOT NULL").fetchall()
    n_slime = n_skip = n_shot = 0
    saved_snap = saved_shot = 0
    data_dir = Path(conn.data_dir)
    for r in rows:
        p = data_dir / r["path"]
        if not p.exists():
            continue
        try:
            snap = store.load_snapshot(data_dir, r["path"])
        except Exception:
            n_skip += 1
            continue
        if "html" not in snap and slim.is_slimmed(snap):
            pass   # 已瘦身且 HTML 已刪除：不需再處理
        if "html" in snap and not slim.is_slimmed(snap):
            before = p.stat().st_size
            new = slim.slim_snapshot(snap)
            try:
                same = key(parsers.parse(snap)) == key(parsers.parse(new))
            except Exception:
                same = False
            if not same:
                n_skip += 1
            else:
                path, sha, size = store.save_snapshot(data_dir, r["id"], new)
                np = data_dir / path
                if np.exists() and np != p:
                    p.unlink()
                conn.execute("UPDATE raw_page SET path=?, sha256=?, bytes=? WHERE id=?",
                             (path, sha, size, r["id"]))
                saved_snap += max(0, before - size)
                n_slime += 1
        if not args.no_screenshots and r["screenshot_path"]:
            sp = data_dir / r["screenshot_path"]
            if sp.exists() and sp.suffix.lower() in (".jpg", ".jpeg", ".png"):
                conv = store._to_webp(sp.read_bytes())
                if conv:
                    npath = sp.with_suffix(".webp")
                    npath.write_bytes(conv[0])
                    saved_shot += sp.stat().st_size - npath.stat().st_size
                    sp.unlink()
                    conn.execute("UPDATE raw_page SET screenshot_path=? WHERE id=?",
                                 (str(npath.relative_to(data_dir)), r["id"]))
                    n_shot += 1
    # HTML 刪除回填（Ed 12-04：預設不保留 HTML；瘦身閘門已於上方驗證過）
    n_drop = saved_drop = 0
    if not args.keep_html:
        for r in rows:
            p2 = data_dir / r["path"]
            if not p2.exists():
                continue
            try:
                snap = store.load_snapshot(data_dir, r["path"])
            except Exception:
                continue
            if "html" not in snap:
                continue
            before = p2.stat().st_size
            snap.pop("html")
            path, sha, size = store.save_snapshot(data_dir, r["id"], snap, keep_html=False)
            np = data_dir / path
            if np.exists() and np != p2:
                p2.unlink()
            conn.execute("UPDATE raw_page SET path=?, sha256=?, bytes=? WHERE id=?",
                         (path, sha, size, r["id"]))
            saved_drop += max(0, before - size)
            n_drop += 1
        conn.commit()
    # 照片回填（Ed 12-04：只留封面照）：非封面且仍落盤的檔案刪除，雜湊與中繼資料保留
    n_photo = saved_photo = 0
    if not args.no_photos:
        keepers = {r[0] for r in conn.execute(
            "SELECT DISTINCT photo_id FROM listing_photo WHERE position = 0")}
        for r in conn.execute("SELECT id, path FROM photo WHERE stored = 1").fetchall():
            if r[0] in keepers:
                continue
            fp = data_dir / r[1] if r[1] else None
            if fp and fp.exists():
                saved_photo += fp.stat().st_size
                fp.unlink()
            conn.execute("UPDATE photo SET stored = 0, path = '' WHERE id = ?", (r[0],))
            n_photo += 1
    conn.commit()
    emit({"snapshots_slimmed": n_slime, "snapshots_skipped": n_skip, "screenshots_converted": n_shot,
          "html_dropped": n_drop, "photos_pruned": n_photo,
          "saved_snapshot_bytes": saved_snap, "saved_screenshot_bytes": saved_shot,
          "saved_photo_bytes": saved_photo},
         f"快照瘦身 {n_slime} 份（省 {saved_snap/1e6:.1f} MB），刪 HTML {n_drop} 份（省 {saved_drop/1e6:.1f} MB），"
         f"截圖轉 WebP {n_shot} 張（省 {saved_shot/1e6:.1f} MB）"
         + (f"，刪除非封面照 {n_photo} 張（省 {saved_photo/1e6:.1f} MB）" if not args.no_photos else "")
         + (f"，欄位不一致跳過 {n_skip} 份" if n_skip else "") + "。")
    return 0


def cmd_snapshot(conn, args):
    if args.raw_page:
        rid = args.raw_page
    elif args.listing_id:
        rid = db.latest_raw_id(conn, args.listing_id)
    else:
        return fail("請指定銷售頁面 ID，或用 --raw-page 指定原始頁面 ID（解析失敗的頁面在 failed 裡有 raw_page_id）")
    if not rid or not conn.execute("SELECT 1 FROM raw_page WHERE id=?", (rid,)).fetchone():
        return fail("找不到快照")
    out = Path(args.out).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(db.load_raw(conn, rid), ensure_ascii=False, indent=1), encoding="utf-8")
    emit({"listing_id": args.listing_id, "raw_page_id": rid, "file": str(out)}, f"已寫入 {out}")
    return 0


# ------------------------------------------------------------------ 標的物

def cmd_dedupe(conn, args):
    s = match.run(conn, db.load_listings(conn))
    lc = s["lifecycle"]
    extra = "、".join(f"{k} {v}" for k, v in lc.items() if v and k != "listed")
    emit(s, f"銷售頁面 {s['listings']} 筆、候選配對 {s['candidate_pairs']} 組 → 標的物 {s['properties']} 個；"
            f"待人工審核 {s['needs_review']} 組" + (f"；狀態變化：{extra}" if extra else ""))
    return 0


def format_properties(props: list[dict]) -> list[str]:
    lines = []
    for p in props:
        loc = "".join(filter(None, [p["city"], p["district"], p["road"]]))
        dist = f"  距離 {p['distance_m']:,} m" if p.get("distance_m") is not None else ""
        status = "／".join(filter(None, [
            lifecycle.STATUS_LABEL.get(p.get("sale_status")) if p.get("sale_status") else None,
            lifecycle.STATUS_LABEL.get(p.get("rent_status")) if p.get("rent_status") else None]))
        size = f"建坪 {p['building_ping']}" if p.get("building_ping") else (
            f"地坪 {p['land_ping']}" if p.get("land_ping") else "")
        lines.append(f"\n■ 標的物 #{p['property_id']}  {p.get('kind') or ''}  {loc}  {p['building_type'] or ''}  "
                     f"{p['floor'] or '-'}/{p['total_floors'] or '-'}F  {p['rooms'] or '-'}房  {size}  "
                     f"建築年 {p['built_year'] or '-'}  [{status or '-'}]  照片 {p.get('photos', 0)}{dist}")
        if p.get("primary_url"):
            lines.append(f"   主要網址：{p['primary_url']}")
        for l in p["listings"]:
            hist = ""
            e, c = l["earliest_known_price"], l["latest_price"]
            if e and c and e != c:
                hist = f"（原 {_wan(e)}，{(c - e) / e:+.1%}）"
            mark = "★" if l["lid"] == p.get("primary_listing_id") else " "
            gone = f"  [已下架 {_tw(l.get('gone_at'))}]" if not l.get("is_active", 1) else ""
            lines.append(f"  {mark}[{l['listing_type']}] {l['source']}:{l['source_id']:<10} "
                         f"{_wan(c):>8}{hist}  {l['agency'] or ''}{gone}")
        if p["sale_price_spread"]:
            lines.append(f"   跨平台價差：{_wan(p['sale_price_spread'])}")
    return lines


def cmd_report(conn, args):
    rows = query.report_rows(conn)
    if args.csv:
        with open(args.csv, "w", newline="", encoding="utf-8-sig") as f:  # utf-8-sig 讓 Excel 正確顯示中文
            w = csv.DictWriter(f, fieldnames=list(rows[0]) if rows else ["id"], extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
        emit({"csv": args.csv, "rows": len(rows)}, f"已輸出 {len(rows)} 列到 {args.csv}")
        return 0
    props = query.group_by_property(query.with_photo_counts(conn, rows))
    lines = format_properties(props)
    emit({"properties": props}, "\n".join(lines) if lines else "資料庫內沒有標的物")
    return 0


def cmd_show(conn, args):
    d = query.property_detail(conn, args.property_id)
    if d is None:
        return fail(f"標的物 #{args.property_id} 不存在")
    dd = Path(d["data_dir"])
    loc = "".join(filter(None, [d["city"], d["district"], d["road"]]))
    lines = [f"標的物 #{d['id']}  {d['kind'] or ''}  {loc}  {d['building_type'] or ''}",
             f"狀態：出售 {d['status_label']['sale']}、出租 {d['status_label']['rent']}（自 {_tw(d['status_since'])}）",
             f"主要網址：{d['primary_url'] or '-'}",
             f"座標：{d['lat']}, {d['lng']}　樓層 {d['floor']}/{d['total_floors']}　建坪 {d['building_ping']}　"
             f"地坪 {d['land_ping']}　{d['rooms']}房{d['halls'] or 0}廳{d['baths'] or 0}衛　建築年 {d['built_year']}",
             "", f"銷售頁面（{len(d['listings'])}）："]
    for l in d["listings"]:
        prices = " → ".join(_wan(h["price"]) for h in l["price_history"] if h["price"])
        state = "刊登中" if l["is_active"] else f"已下架 {_tw(l['gone_at'])}（{l['gone_reason']}）"
        lines.append(f"  {'★' if l['is_primary'] else ' '} #{l['id']} [{l['listing_type']}] {l['source']}:"
                     f"{l['source_id']}  {state}  刊登 {l['posted_at'] or _tw(l['first_seen'])}")
        lines.append(f"      {l['url']}")
        lines.append(f"      價格：{prices or '-'}　快照 {len(l['snapshots'])} 份")
    lines += ["", f"屬性（{len(d['attributes'])}）："]
    seen = set()
    for a in d["attributes"]:
        if (a["key"], a["value"]) in seen:
            continue
        seen.add((a["key"], a["value"]))
        conf = f" {a['confidence']:.0%}" if a["confidence"] is not None else ""
        lines.append(f"  {a['key']}：{a['value']}　[{a['source']}{('/' + a['model']) if a['model'] else ''}{conf}]")
        if len(seen) >= args.max_attrs:
            lines.append(f"  …（共 {len(d['attributes'])} 筆，用 --json 看全部）")
            break
    lines += ["", f"照片（{len(d['photos'])}）："] + [f"  {dd / p['path']}" for p in d["photos"][:10]]
    shots = [s for l in d["listings"] for s in l["snapshots"] if s["screenshot_path"]]
    if shots:
        lines.append(f"最新截圖：{dd / shots[-1]['screenshot_path']}")
    lines += ["", "事件："] + [f"  {_tw(e['at'])} {e['type']} {json.dumps(e['detail'], ensure_ascii=False)[:120]}"
                                for e in d["events"][:15]]
    emit(d, "\n".join(lines))
    return 0


def cmd_gone(conn, args):
    """手動標記銷售頁面已下架（例如已知成交），並重算標的物的主要網址與狀態。"""
    r = conn.execute("SELECT id, property_id, is_active FROM listing WHERE id=?", (args.listing,)).fetchone()
    if r is None:
        return fail(f"銷售頁面 #{args.listing} 不存在")
    at = db.now()
    if args.undo:
        conn.execute("UPDATE listing SET is_active=1, gone_at=NULL, gone_reason=NULL WHERE id=?", (args.listing,))
    else:
        db.mark_gone(conn, args.listing, at, args.reason)
    conn.commit()
    counts = lifecycle.refresh(conn, [r["property_id"]], at=at) if r["property_id"] else {}
    p = conn.execute("SELECT * FROM property WHERE id=?", (r["property_id"],)).fetchone() if r["property_id"] else None
    msg = f"銷售頁面 #{args.listing} 已{'恢復為刊登中' if args.undo else '標記為下架'}"
    if p is not None:
        msg += (f"；標的物 #{p['id']}：出售 {lifecycle.STATUS_LABEL.get(p['sale_status'])}、"
                f"出租 {lifecycle.STATUS_LABEL.get(p['rent_status'])}，主要網址 {p['primary_url'] or '-'}")
    emit({"listing_id": args.listing, "property": dict(p) if p else None, "events": counts}, msg)
    return 0


EVENT_LABEL = {"listed": "新標的物", "primary_changed": "主要網址替換", "presumed_sold": "推定已售出",
               "presumed_rented": "推定已出租", "relisted": "重新上架", "price_changed": "價格變動"}


def _event_text(e: dict) -> str:
    d = e["detail"]
    if e["type"] == "primary_changed":
        return f"{d.get('old_url')} → {d.get('new_url')}（{d.get('reason')}）"
    if e["type"] == "price_changed":
        return f"{_wan(d.get('old'))} → {_wan(d.get('new'))}（{d.get('pct')}%）"
    if e["type"] in ("presumed_sold", "presumed_rented"):
        return f"{len(d.get('pages', []))} 個銷售頁面都已下架"
    if e["type"] == "relisted":
        return d.get("url") or ""
    return ""


def cmd_events(conn, args):
    since = (datetime.now(timezone.utc) - timedelta(hours=args.hours)).isoformat(timespec="seconds") \
        if args.hours else None
    evs = lifecycle.events(conn, property_id=args.property, since=since, types=args.type, limit=args.limit)
    emit({"events": evs}, "\n".join(
        f"{_tw(e['at'])}  標的物 #{e['property_id']}  {EVENT_LABEL.get(e['type'], e['type'])}  {_event_text(e)}"
        for e in evs) or "沒有事件")
    return 0


def review_rows(conn) -> list[dict]:
    rows = conn.execute(
        """SELECT p.a, p.b, p.score, p.detail,
                  la.source sa, la.source_id ia, la.url ua, lb.source sb, lb.source_id ib, lb.url ub
           FROM match_pair p JOIN listing la ON la.id=p.a JOIN listing lb ON lb.id=p.b
           WHERE ((p.score >= ? AND p.score < ?) OR json_extract(p.detail, '$.group_conflict') = 1)
             AND NOT EXISTS (SELECT 1 FROM match_decision d WHERE d.a=p.a AND d.b=p.b)
           ORDER BY p.score DESC""", (match.REVIEW_MIN, match.AUTO_MERGE)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["detail"] = json.loads(d["detail"] or "{}")
        out.append(d)
    return out


def cmd_review(conn, args):
    rows = review_rows(conn)
    emit({"pending": rows}, "沒有待審核的配對" if not rows else "\n".join(
        f"#{r['a']} {r['sa']}:{r['ia']}  ↔  #{r['b']} {r['sb']}:{r['ib']}  score={r['score']:.3f}  "
        f"{json.dumps(r['detail'], ensure_ascii=False)}" for r in rows))
    return 0


def cmd_dups(conn, args):
    """重複記錄的「去重信心度」清單（Ed 2026-12-05）：預設只列低信心（<0.90）建議人工複核的。"""
    where = "WHERE l.dedup_review=1" if args.low_only else "WHERE l.duplicated<>0"
    rows = conn.execute(
        f"""SELECT l.id, l.duplicated, l.source, l.source_id, l.url,
                   l.dedup_confidence, l.dedup_note,
                   m.source sm, m.source_id mi,
                   s1.price p1, s2.price p2,
                   json_extract(l.attrs,'$.address') addr,
                   json_extract(l.attrs,'$.building_ping') ping,
                   json_extract(l.attrs,'$.floor') fl,
                   json_extract(l.attrs,'$.rooms') rm,
                   json_extract(l.attrs,'$.halls') hl,
                   json_extract(l.attrs,'$.baths') ba
            FROM listing l
            JOIN listing m ON m.id = l.duplicated
            LEFT JOIN listing_snapshot s1 ON s1.id = (SELECT id FROM listing_snapshot
                WHERE listing_id=l.id ORDER BY fetched_at DESC, id DESC LIMIT 1)
            LEFT JOIN listing_snapshot s2 ON s2.id = (SELECT id FROM listing_snapshot
                WHERE listing_id=m.id ORDER BY fetched_at DESC, id DESC LIMIT 1)
            {where} ORDER BY l.dedup_confidence ASC LIMIT ?""", (args.limit,)).fetchall()
    if not rows:
        emit([], "沒有需要人工複核的重複記錄（信心度都夠高）")
        return 0
    lines = [f"低信心重複 {len(rows)} 筆（信心度由 {rows[0]['dedup_confidence']} 起，共 {args.limit} 上限）："
             if args.low_only else f"重複記錄 {len(rows)} 筆："]
    for r in rows:
        layout = "、".join(x for x in (
            f"{r['rm']}房" if r["rm"] is not None else None,
            f"{r['hl']}廳" if r["hl"] is not None else None,
            f"{r['ba']}衛" if r["ba"] is not None else None) if x)
        ev = "、".join(x for x in (
            f"地址 {r['addr']}" if r["addr"] else None,
            f"{r['ping']}坪" if r["ping"] else None,
            f"{r['fl']}樓" if r["fl"] else None,
            layout or None,
            f"價 {r['p1']:,}" if r["p1"] else None) if x)
        lines.append(
            f"#{r['id']} {r['source']}:{r['source_id']} 信心 {r['dedup_confidence'] or '?'}｜"
            f"併入 #{r['duplicated']} {r['sm']}:{r['mi']}｜{ev}"
            + (f"｜{r['dedup_note']}" if r["dedup_note"] else ""))
    emit([dict(r) for r in rows], "\n".join(lines))
    return 0


def cmd_label(conn, args):
    a, b = sorted((args.a, args.b))
    if conn.execute("SELECT COUNT(*) FROM listing WHERE id IN (?,?)", (a, b)).fetchone()[0] != 2:
        return fail(f"銷售頁面 #{a} 或 #{b} 不存在")
    conn.execute("INSERT OR REPLACE INTO match_decision (a, b, same, note, decided_at) VALUES (?,?,?,?,?)",
                 (a, b, 1 if args.decision == "same" else 0, args.note, db.now()))
    conn.commit()
    emit({"a": a, "b": b, "decision": args.decision, "note": args.note},
         f"已記錄 #{a} ↔ #{b}：{args.decision}。請重跑 dedupe。")
    return 0


def cmd_decisions(conn, args):
    rows = []
    for r in conn.execute(
        """SELECT d.*, la.source || ':' || la.source_id AS la, lb.source || ':' || lb.source_id AS lb,
                  p.score, p.detail
           FROM match_decision d JOIN listing la ON la.id=d.a JOIN listing lb ON lb.id=d.b
           LEFT JOIN match_pair p ON p.a=d.a AND p.b=d.b ORDER BY d.decided_at"""):
        d = dict(r)
        d["detail"] = json.loads(d["detail"]) if d["detail"] else None
        rows.append(d)
    emit({"decisions": rows}, "\n".join(
        f"#{r['a']} {r['la']} ↔ #{r['b']} {r['lb']}：{'same' if r['same'] else 'different'}  {r['note'] or ''}"
        for r in rows) or "尚無人工判定")
    return 0


# ------------------------------------------------------------------ 搜尋與需求

def add_search_args(p: argparse.ArgumentParser) -> None:
    g = p.add_argument_group("位置")
    g.add_argument("--near", help="中心座標「緯度,經度」，例如 25.0478,121.5170")
    g.add_argument("--near-property", type=int, help="以某個標的物為中心")
    g.add_argument("--radius", type=float, default=500, help="半徑（公尺，預設 500）")
    g.add_argument("--city"); g.add_argument("--district")
    g.add_argument("--road", help="路段，部分比對")
    g = p.add_argument_group("標的物條件")
    g.add_argument("--kind", help="住宅／土地／店面／辦公／廠房／車位")
    g.add_argument("--type", help="型態：公寓、電梯大樓、華廈、透天厝、建地、農地…")
    g.add_argument("--floor", type=int)
    g.add_argument("--min-ping", type=float, help="坪數下限（土地為地坪）"); g.add_argument("--max-ping", type=float)
    g.add_argument("--min-rooms", type=int); g.add_argument("--max-rooms", type=int)
    g.add_argument("--built-after", type=int, help="建築年不早於，例如 2000")
    g = p.add_argument_group("刊登條件")
    g.add_argument("--listing-type", choices=["sale", "rent"])
    g.add_argument("--min-price", help="出售寫 2000 或 2000萬（單位萬）；租金寫 25000（元）")
    g.add_argument("--max-price")
    g.add_argument("--status", choices=list(query.STATUSES), default="on_market",
                   help="on_market（預設）／presumed_sold／presumed_rented／any")
    g.add_argument("--multi-listing", action="store_true", help="只看有多個銷售頁面的標的物")
    g.add_argument("--all-duplicates", action="store_true", dest="all_duplicates",
                   help="連 duplicated≠0 的重複紀錄一起列（預設跳過）")
    g = p.add_argument_group("內容")
    g.add_argument("--text", action="append", help="全文關鍵字（可重複；空白分隔的每個詞都要出現）")
    g.add_argument("--attr", action="append", help="屬性條件，例如「車位」「管理費<=3000」「使用分區=住」（可重複）")
    g = p.add_argument_group("輸出")
    g.add_argument("--sort", choices=list(query.SORT_KEYS), help="預設：有指定位置時依距離，否則依價格")
    g.add_argument("--limit", type=int, default=20, help="最多回傳幾個（預設 20，0 = 全部）")


def search_kwargs(args) -> dict:
    lt = args.listing_type
    kw = dict(near=query.parse_latlng(args.near) if args.near else None, near_property=args.near_property,
              radius_m=args.radius, city=args.city, district=args.district, road=args.road, floor=args.floor,
              building_type=args.type, kind=args.kind, min_ping=args.min_ping, max_ping=args.max_ping,
              min_rooms=args.min_rooms, max_rooms=args.max_rooms, built_after=args.built_after,
              listing_type=lt, min_price=query.parse_price_arg(args.min_price, lt),
              max_price=query.parse_price_arg(args.max_price, lt), multi_listing=args.multi_listing,
              text=args.text, attrs=args.attr, status=args.status, sort=args.sort, limit=args.limit,
              include_duplicates=args.all_duplicates)
    return kw


def _search_text(res) -> str:
    head = f"符合 {res['total']} 個標的物" + (f"，顯示前 {len(res['properties'])} 個"
                                           if res["total"] > len(res["properties"]) else "")
    return "\n".join([head] + [f"（{n}）" for n in res["notes"]] + format_properties(res["properties"]))


def cmd_search(conn, args):
    try:
        if args.url or args.source_id:
            res = query.search(conn, url=args.url, source=args.source, source_id=args.source_id)
        else:
            res = query.search(conn, **search_kwargs(args))
    except ValueError as e:
        return fail(str(e))
    emit(res, _search_text(res))
    return 0


def cmd_need(conn, args):
    if args.action == "add":
        try:
            kw = {k: v for k, v in search_kwargs(args).items()
                  if v not in (None, False, [], "") and not (k == "radius_m" and not (args.near or args.near_property))}
            if kw.get("status") == "on_market":
                kw.pop("status")
            if kw.get("limit") == 20:
                kw.pop("limit")
            nid = query.need_save(conn, args.name, kw, args.note)
        except ValueError as e:
            return fail(str(e))
        emit({"need_id": nid, "args": kw}, f"已儲存需求「{args.name}」：{json.dumps(kw, ensure_ascii=False)}")
    elif args.action == "list":
        rows = query.need_list(conn)
        emit({"needs": rows}, "\n".join(
            f"「{r['name']}」 {json.dumps(r['args'], ensure_ascii=False)}  上次執行 {_tw(r['last_run_at'])}"
            + (f"\n    {r['note']}" if r["note"] else "") for r in rows) or "沒有儲存的需求")
    elif args.action == "run":
        since = (datetime.now(timezone.utc) - timedelta(hours=args.since_hours)).isoformat(timespec="seconds") \
            if args.since_hours else None
        try:
            res = query.need_run(conn, args.name, since)
        except ValueError as e:
            return fail(str(e))
        text = _search_text(res)
        if since:
            text = f"其中 {res['new_count']} 個是過去 {args.since_hours:g} 小時新出現的\n" + text
        emit(res, f"需求「{args.name}」\n" + text)
    elif args.action == "delete":
        n = conn.execute("DELETE FROM need WHERE name=?", (args.name,)).rowcount
        conn.commit()
        emit({"deleted": n}, f"已刪除需求「{args.name}」" if n else f"找不到需求「{args.name}」")
    return 0


# ------------------------------------------------------------------ 屬性與 AI

def cmd_attr(conn, args):
    if args.action == "list":
        if args.property:
            rows = query.property_detail(conn, args.property)
            rows = rows["attributes"] if rows else []
        else:
            rows = db.listing_attrs(conn, args.listing)
        emit({"attributes": rows}, "\n".join(
            f"{r['key']}：{r['value']}　[{r['source']}{('/' + r['model']) if r.get('model') else ''}]"
            for r in rows) or "沒有屬性")
    elif args.action == "set":
        if not conn.execute("SELECT 1 FROM listing WHERE id=?", (args.listing,)).fetchone():
            return fail(f"銷售頁面 #{args.listing} 不存在")
        db.set_attr(conn, args.listing, args.key, args.value, source=args.source, model=args.model,
                    raw_page_id=args.raw_page, confidence=args.confidence, evidence=args.evidence)
        emit({"listing_id": args.listing, "key": db.norm_key(args.key), "value": args.value, "source": args.source},
             f"已記錄 #{args.listing} {args.key}：{args.value}（{args.source}）")
    elif args.action == "delete":
        n = conn.execute("DELETE FROM listing_attr WHERE listing_id=? AND key=? AND source=?",
                         (args.listing, db.norm_key(args.key), args.source)).rowcount
        db.refresh_doc(conn, args.listing)
        conn.commit()
        emit({"deleted": n}, f"刪除 {n} 筆")
    return 0


def cmd_cleanup_attrs(conn, args):
    """回填清除：把白名單外的 parser 導覽雜訊屬性刪掉（Ed 2026-12-04 決定）。"""
    keys = sorted(db.PARSER_KEYS)
    ph = ",".join("?" * len(keys))
    where = f"source='parser' AND key NOT IN ({ph})"
    if args.dry_run:
        n = conn.execute(f"SELECT COUNT(*) FROM listing_attr WHERE {where}", keys).fetchone()[0]
        emit({"would_delete": n}, f"將清除 {n} 筆白名單外 parser 屬性（--dry-run 未動手）")
        return 0
    ids = [r[0] for r in conn.execute(f"SELECT DISTINCT listing_id FROM listing_attr WHERE {where}", keys)]
    n = conn.execute(f"DELETE FROM listing_attr WHERE {where}", keys).rowcount
    for lid in ids:
        db.refresh_doc(conn, lid)
    conn.commit()
    emit({"deleted": n, "listings_touched": len(ids)},
         f"已清除 {n} 筆白名單外 parser 屬性，重建 {len(ids)} 個銷售頁面的搜尋索引")
    return 0


def cmd_ai(conn, args):
    fields = [f.strip() for f in args.fields.split(",")] if getattr(args, "fields", None) else None
    if args.action == "prepare":
        try:
            md = ai.prepare(conn, args.listing, fields)
        except (ValueError, KeyError) as e:
            return fail(str(e))
        if args.out:
            Path(args.out).expanduser().write_text(md, encoding="utf-8")
            emit({"file": args.out}, f"已寫入 {args.out}")
        else:
            emit({"markdown": md}, md)
        return 0
    ids = list(args.listing or [])
    if args.property:
        ids += [r[0] for r in conn.execute("SELECT id FROM listing WHERE property_id=?", (args.property,))]
    if args.missing:
        ids += ai.listings_missing(conn, args.missing, args.limit)
    ids = list(dict.fromkeys(ids))[: args.limit]
    if not ids:
        return fail("沒有要處理的銷售頁面（用 --listing、--property 或 --missing 指定）")
    if len(ids) > ai.MAX_BATCH_WITHOUT_CONFIRM and not args.yes:
        return fail(f"這次會呼叫模型 {len(ids)} 次，超過 {ai.MAX_BATCH_WITHOUT_CONFIRM} 次需要加 --yes 確認")
    try:
        ai._llm_config()
    except ai.LLMError as e:
        return fail(str(e))
    r = ai.extract(conn, ids, fields)
    emit(r, f"處理 {r['processed']} 個頁面，寫入 " + str(sum(x["attributes"] for x in r["results"])) + " 筆屬性"
         + (f"；失敗 {len(r['errors'])} 個：" + "；".join(f"#{e['listing_id']} {e['error']}" for e in r["errors"][:5])
            if r["errors"] else ""))
    return 1 if r["errors"] else 0


# ------------------------------------------------------------------ 定時擷取

def cmd_queue(conn, args):
    if args.action == "add":
        urls = list(args.urls)
        if args.file:
            urls += Path(args.file).expanduser().read_text(encoding="utf-8").splitlines()
        r = crawl.enqueue(conn, urls, priority=args.priority)
        emit(r, f"新增 {r['added']} 筆、重新排入 {r['requeued']} 筆、已在佇列 {r['skipped']} 筆")
    elif args.action == "status":
        r = crawl.queue_status(conn)
        lines = ["佇列：" + ("、".join(f"{k} {v}" for k, v in sorted(r["counts"].items())) or "空"),
                 f"現在可以抓的：{r['due_now']} 筆"]
        if r["cooldown_until"]:
            lines.append(f"冷卻中，到 {_tw(r['cooldown_until'])}（台北時間）")
        if r["last_run"]:
            lr = r["last_run"]
            lines.append(f"上次執行：{_tw(lr['started_at'])} {lr['status']}，成功 {lr['pages_ok']} 頁、"
                         f"失敗 {lr['pages_failed']} 頁、新刊登 {lr['new_listings']} 筆、照片 {lr['photos']} 張")
        for sd in r["seeds"]:
            lines.append(f"種子 #{sd['id']} {'啟用' if sd['enabled'] else '停用'} 每 {sd['every_hours']:g} 小時 "
                         f"{sd['pages']} 頁：{sd['url_template']}")
        for f in r["recent_failed"]:
            lines.append(f"失敗：{f['url']}  {f['last_error']}")
        emit(r, "\n".join(lines))
    elif args.action == "retry-failed":
        n = crawl.retry_failed(conn)
        emit({"requeued": n}, f"重新排入 {n} 筆失敗項目")
    elif args.action == "clear-cooldown":
        crawl.clear_cooldown(conn)
        emit({"cleared": True}, "已解除冷卻。請先確認網站已不再阻擋，再執行 crawl")
    return 0


def cmd_seed(conn, args):
    if args.action == "add":
        try:
            sid = crawl.add_seed(conn, args.url_template, args.pages, args.every, args.note)
        except ValueError as e:
            return fail(str(e))
        emit({"seed_id": sid}, f"已加入種子 #{sid}")
    elif args.action == "list":
        rows = [dict(r) for r in conn.execute("SELECT * FROM crawl_seed ORDER BY id")]
        emit({"seeds": rows}, "\n".join(
            f"#{r['id']} {'啟用' if r['enabled'] else '停用'} 每 {r['every_hours']:g} 小時 {r['pages']} 頁 "
            f"上次 {_tw(r['last_run_at'])}：{r['url_template']}" for r in rows) or "沒有種子")
    else:
        conn.execute("UPDATE crawl_seed SET enabled=? WHERE id=?", (1 if args.action == "enable" else 0, args.id))
        conn.commit()
        emit({"seed_id": args.id, "enabled": args.action == "enable"},
             f"種子 #{args.id} 已{'啟用' if args.action == 'enable' else '停用'}")
    return 0


def _crawl_text(r: dict) -> str:
    if r["status"] == "locked":
        return "另一個 crawl 正在執行，本次略過"
    if r["status"] == "cooldown":
        return f"冷卻中，到 {_tw(r['cooldown_until'])}（台北時間）才會繼續"
    if r["status"] == "idle":
        return "佇列無可抓項目（無到期件，亦無距上次嘗試逾補抓門檻的退避件）"
    lines = [f"housedb 擷取：成功 {r['pages_ok']} 頁、失敗 {r['pages_failed']} 頁、照片 {r['photos']} 張"
             + (f"，從列表頁發現 {r['discovered']} 個新物件" if r["discovered"] else "")]
    if r["new_listings"]:
        lines.append(f"新刊登 {len(r['new_listings'])} 筆：" + "、".join(
            f"{x['source']}:{x['source_id']} {_wan(x['price'])}" for x in r["new_listings"][:8])
            + ("…" if len(r["new_listings"]) > 8 else ""))
    for x in r["price_changes"][:10]:
        lines.append(f"價格變動：{x['source']}:{x['source_id']} {_wan(x['old'])} → {_wan(x['new'])}"
                     f"（{_pct(x['old'], x['new'])}）")
    for e in r.get("events", [])[:10]:
        lines.append(f"{EVENT_LABEL.get(e['type'], e['type'])}：標的物 #{e['property_id']} {_event_text(e)}")
    for x in r["gone"][:10]:
        lines.append(f"下架確認：{x['url']}（{x['reason']}）")
    if r.get("suspect"):
        lines.append(f"疑似下架 {len(r['suspect'])} 筆，{crawl.GONE_CONFIRM_HOURS} 小時後再確認")
    for e in [e for e in r["errors"] if e.get("parser")][:5]:
        lines.append(f"解析問題：{e['url']}  {e['error']}")
    if r["status"] == "blocked":
        lines.append(f"被網站阻擋（{r.get('note')}），暫停到 {_tw(r['cooldown_until'])}（台北時間）")
    elif r["status"] == "error":
        lines.append(r.get("note", ""))
    elif r.get("note"):
        lines.append(r["note"])
    if r.get("dedupe"):
        d = r["dedupe"]
        lines.append(f"去重後共 {d['properties']:,} 個標的物" + (f"，{d['needs_review']} 組待審核" if d["needs_review"] else "")
                     + (f"，重複記錄中 {d.get('low_conf_dups', 0):,} 筆低信心（<0.90）建議人工複核"
                        if d.get("low_conf_dups") else ""))
    lines.append(f"佇列剩 {r['queue_due']:,} 筆")
    return "\n".join(lines)


def cmd_crawl(conn, args):
    if getattr(args, "keep_html", False):
        os.environ["HOUSEDB_KEEP_HTML"] = "1"
    from .fetch import BrowserFetcher
    try:
        lo, hi = (float(x) for x in args.delay.split(","))
    except ValueError:
        return fail("--delay 格式為「最短,最長」秒數，例如 3,6")
    r = crawl.run(conn, lambda: BrowserFetcher(delay=(lo, hi), headless=not args.headed,
                                               screenshot=not args.no_screenshot, max_photos=args.max_photos,
                                               keep_photos=getattr(args, "keep_photos", 1)),
                  db_path=str(Path(args.db).expanduser()), max_pages=args.max_pages,
                  max_minutes=args.max_minutes, refresh_days=args.refresh_days,
                  save_dir=args.save_dir, dedupe=not args.no_dedupe, photos=args.max_photos > 0)
    parser_err = [e for e in r.get("errors", []) if e.get("parser")]
    problems = r["status"] in ("blocked", "error") or bool(parser_err)
    changed = bool(r.get("new_listings") or r.get("price_changes") or r.get("gone") or r.get("events"))
    notable = problems or (changed and args.notify == "all")
    if not (args.quiet and not notable):
        emit(r, _crawl_text(r))
    if r["status"] == "blocked":
        return 3
    if r["status"] == "error":
        return 4
    return 1 if parser_err else 0


def cmd_changes(conn, args):
    r = crawl.changes(conn, args.hours)
    c = r["crawl"]
    lines = [f"過去 {args.hours:g} 小時：擷取 {c['n']} 次、成功 {c['ok']} 頁、失敗 {c['failed']} 頁"
             + (f"、被擋 {c['blocked']} 次" if c["blocked"] else ""),
             f"新刊登 {len(r['new_listings'])} 筆、價格變動 {len(r['price_changes'])} 筆、下架 {len(r['gone'])} 筆、"
             f"標的物事件 {len(r['events'])} 筆",
             f"待審核配對 {r['needs_review']} 組、解析失敗 {r['parser_failed']} 筆、佇列待抓 {r['queue_pending']:,} 筆"]
    if r["cooldown_until"]:
        lines.append(f"目前冷卻中，到 {_tw(r['cooldown_until'])}（台北時間）")
    n_dup = conn.execute("SELECT COUNT(*) FROM property WHERE duplicated <> 0").fetchone()[0]
    n_gone = conn.execute("SELECT COUNT(*) FROM listing WHERE gone_at IS NOT NULL").fetchone()[0]
    if n_dup or n_gone:
        lines.append(f"庫中保留：重複紀錄 {n_dup} 筆、下架網址紀錄 {n_gone} 筆（軟去重，一律不刪）；"
                     "若要設定清除的時間與區域，告訴 H 即可")
    for e in r["events"][:20]:
        lines.append(f"  {EVENT_LABEL.get(e['type'], e['type'])} 標的物 #{e['property_id']}：{_event_text(e)}")
    for x in r["price_changes"][:20]:
        lines.append(f"  價格 {x['source']}:{x['source_id']}（標的物 #{x['property_id']}）"
                     f"{_wan(x['old'])} → {_wan(x['new'])}（{_pct(x['old'], x['new'])}）")
    for x in r["new_listings"][:20]:
        multi = f"，同一標的物共 {x['n_listings']} 個頁面" if x["n_listings"] and x["n_listings"] > 1 else ""
        lines.append(f"  新增 {x['source']}:{x['source_id']}（標的物 #{x['property_id']}）{_wan(x['price'])}{multi}")
    for x in r["gone"][:20]:
        lines.append(f"  下架 {x['source'] or ''}:{x['source_id'] or ''} {x['url']}")
    emit(r, "\n".join(lines))
    return 0


def cmd_sites(conn, args):
    sites = [{"name": s.name, "labels": s.labels, "detail_re": s.detail_re.pattern if s.detail_re else None}
             for s in parsers.SITES]
    emit({"sites": sites}, "\n".join(f"- {s['name']}" for s in sites))
    return 0


# ------------------------------------------------------------------ 參數

def cmd_watch(conn, args):
    """更新分層管理（tier 0/1/2，見 watch.py 模組說明）。"""
    if args.action == "add":
        r = watch.add_watch(conn, source=args.source, source_id=args.source_id,
                            tier=args.tier)
        if not r.get("ok"):
            print(r["error"])
            return 1
        print(f"{'已設為' if r['changed'] else '本來就是'} tier {r['tier']}"
              f"（property {r['property_id']}）")
        return 0
    if args.action == "sync-reports":
        st = watch.sync_tiers(conn, days=args.days)
        print(f"報告代碼 {st['codes']}｜命中資料庫 {st['matched']}"
              f"｜升入 tier1 {st['promoted']}｜已在核心 {st['already_core']}"
              f"｜查無此碼 {st['unmatched']}")
        return 0
    st = watch.tier_stats(conn)
    total = sum(st.values()) or 1
    print(f"{'層':<20}{'數量':>8}{'比例':>8}")
    for k, name in (("0", "核心追蹤(日更)"), ("1", "比較池(週期覆核)"),
                    ("2", "長尾(不覆核)")):
        n = st.get(k, 0)
        print(f"{name:<20}{n:>8}{n / total:>7.1%}")
    return 0


def cmd_txn(conn, args):
    """實價登錄（Ed 12-13 動工）：import 匯入季池 / match 配對下架掛牌 /
    near 半徑查詢 / stats 統計。成交登記＝永不變事實，獨立 txn_record 表。"""
    from . import txn
    txn.ensure_table(conn)
    if args.action == "import":
        door_db = args.door_db or txn.DOOR_DB_DEFAULT
        dg = txn.DoorGeo(door_db) if Path(door_db).exists() else None
        st = txn.import_seasons(
            conn, args.season_dir or txn.SEASON_DIR_DEFAULT,
            seasons=args.seasons.split(",") if args.seasons else None,
            city=args.city, types=tuple(args.types.split(",")), door_geo=dg)
        if OUT_JSON:
            print(json.dumps(st, ensure_ascii=False))
        else:
            print(f"季數 {st['seasons']}｜筆數 {st['rows']}｜有座標 {st['geo']}"
                  f"（{st['geo']*100//max(st['rows'],1)}%）")
        return 0
    if args.action == "match":
        st = txn.match_txn(conn, max_days=args.max_days)
        print(f"成交配對寫入 {st['matched']} 筆（property_event type=txn）")
        return 0
    if args.action == "near":
        rows = txn.near(conn, args.lat, args.lng, km=args.km,
                        ttype=args.ttype, city=args.city)
        if OUT_JSON:
            print(json.dumps(rows, ensure_ascii=False))
            return 0
        print(f"半徑 {args.km}km 內實登 {len(rows)} 筆")
        for r in rows[:60]:
            price = (r["unit_price_m2"] or 0) * 3.30578 / 10000
            print(f"  {r['ymd']} {r['ttype']:4} {r['district']}{(r['door'] or '')[:24]}"
                  f"｜{(r['area_m2'] or 0)/3.30578:.1f}坪｜總價{r['total'] or 0:,}"
                  f"｜單價{price:.2f}萬/坪｜{r['floor_src']}/{r['floor_total']}"
                  f"｜{r['geo_src'] or '無定位'}｜距{r['dist_m']}m｜案號{r['case_no']}")
        return 0
    # stats
    rows = conn.execute(
        "SELECT ttype, COUNT(*), SUM(ymd IS NOT NULL), SUM(lat IS NOT NULL),"
        " SUM(listing_id IS NOT NULL), MIN(ymd), MAX(ymd) FROM txn_record"
        " GROUP BY ttype").fetchall()
    for ttype, n, has_ymd, has_geo, matched, lo, hi in rows:
        print(f"{ttype}: {n} 筆｜日期 {has_ymd}｜座標 {has_geo}"
              f"｜已配對 {matched}｜期間 {lo}~{hi}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="housedb", description="台灣房地產銷售與租賃資料庫")
    ap.add_argument("--db", default="houses.db", help="SQLite 檔案路徑（預設 houses.db）")
    ap.add_argument("--data-dir", help="快照、截圖、照片的目錄（預設為資料庫所在目錄）")
    ap.add_argument("--json", action="store_true", help="輸出 JSON")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("fetch", help="擷取網址（含照片與截圖）並入庫")
    p.add_argument("urls", nargs="+")
    p.add_argument("--no-photos", action="store_true"); p.add_argument("--no-screenshot", action="store_true")
    p.add_argument("--no-dedupe", action="store_true"); p.add_argument("--headed", action="store_true")
    p = sub.add_parser("ingest"); p.add_argument("files", nargs="+")
    p = sub.add_parser("inspect"); p.add_argument("file")
    sub.add_parser("reparse")
    p = sub.add_parser("compact", help="回填：既有快照 HTML 瘦身、截圖轉 WebP")
    p.add_argument("--no-screenshots", action="store_true", help="只瘦快照，不動截圖")
    p.add_argument("--no-photos", action="store_true", help="不動照片（預設刪除非封面照，雜湊保留）")
    p.add_argument("--keep-html", action="store_true", help="快照保留瘦身版 HTML（預設刪除，Ed 12-04）")
    p = sub.add_parser("snapshot"); p.add_argument("listing_id", type=int, nargs="?")
    p.add_argument("--raw-page", type=int, help="原始頁面 ID（解析失敗的頁面用這個）"); p.add_argument("--out", required=True)

    sub.add_parser("dedupe")
    p = sub.add_parser("show", help="標的物完整資料"); p.add_argument("property_id", type=int)
    p.add_argument("--max-attrs", type=int, default=60)
    p = sub.add_parser("events"); p.add_argument("--property", type=int); p.add_argument("--hours", type=float)
    p.add_argument("--type", action="append", choices=list(EVENT_LABEL)); p.add_argument("--limit", type=int, default=100)
    p = sub.add_parser("gone", help="手動標記銷售頁面已下架")
    p.add_argument("listing", type=int); p.add_argument("--reason", default="手動標記")
    p.add_argument("--undo", action="store_true", help="取消標記，恢復為刊登中")
    sub.add_parser("review")
    p = sub.add_parser("dups", help="重複記錄的去重信心度清單（預設只列低信心<0.90）")
    p.add_argument("--all", dest="low_only", action="store_false", help="列全部重複記錄")
    p.add_argument("--limit", type=int, default=50)
    p.set_defaults(low_only=True)
    p = sub.add_parser("label"); p.add_argument("a", type=int); p.add_argument("b", type=int)
    p.add_argument("decision", choices=["same", "different"]); p.add_argument("--note", help="判定理由（建議必填）")
    sub.add_parser("decisions")
    p = sub.add_parser("report"); p.add_argument("--csv")

    p = sub.add_parser("watch", help="更新分層：0=核心日更 1=報告引用池 2=長尾不覆核")
    wsub = p.add_subparsers(dest="action", required=True)
    q = wsub.add_parser("add", help="把既有刊登的標的物設為指定層")
    q.add_argument("--source", default="591"); q.add_argument("--source-id", required=True)
    q.add_argument("--tier", type=int, choices=(0, 1), required=True)
    q = wsub.add_parser("sync-reports", help="近 N 日任務報告引用過的掛牌升入 tier 1")
    q.add_argument("--days", type=int, default=30)
    wsub.add_parser("stats", help="各層物件數")

    p = sub.add_parser("txn", help="實價登錄成交/租賃登記（獨立 txn_record 表）")
    ns = p.add_subparsers(dest="action", required=True)
    q = ns.add_parser("import", help="匯入實登季池 zip（冪等，同案號覆寫＝更正版）")
    q.add_argument("--season-dir", default=None)
    q.add_argument("--seasons", help="逗號分隔季別；預設目錄內全部")
    q.add_argument("--city", default="a", help="縣市代碼（a=台北市 o=新竹市 e=高雄市）")
    q.add_argument("--types", default="sale,rent")
    q.add_argument("--door-db", default=None)
    q = ns.add_parser("match", help="成交配對下架掛牌（gone_at 閘門）")
    q.add_argument("--max-days", type=int, default=90)
    q = ns.add_parser("near", help="半徑查詢")
    q.add_argument("--lat", type=float, required=True); q.add_argument("--lng", type=float, required=True)
    q.add_argument("--km", type=float, default=1.0)
    q.add_argument("--ttype", choices=["sale", "rent"]); q.add_argument("--city")
    ns.add_parser("stats")

    p = sub.add_parser("search", help="搜尋標的物")
    g = p.add_argument_group("指定物件")
    g.add_argument("--url", help="銷售頁面網址：回傳它所屬的標的物與所有銷售頁面")
    g.add_argument("--source"); g.add_argument("--source-id")
    add_search_args(p)

    p = sub.add_parser("need", help="需求：儲存的搜尋條件")
    ns = p.add_subparsers(dest="action", required=True)
    q = ns.add_parser("add"); q.add_argument("name"); q.add_argument("--note"); add_search_args(q)
    ns.add_parser("list")
    q = ns.add_parser("run"); q.add_argument("name")
    q.add_argument("--since-hours", type=float, help="標出這段時間內新出現的標的物")
    q = ns.add_parser("delete"); q.add_argument("name")

    p = sub.add_parser("attr", help="彈性屬性")
    as_ = p.add_subparsers(dest="action", required=True)
    q = as_.add_parser("list"); q.add_argument("listing", type=int, nargs="?"); q.add_argument("--property", type=int)
    q = as_.add_parser("set"); q.add_argument("listing", type=int); q.add_argument("key"); q.add_argument("value")
    q.add_argument("--source", choices=["manual", "ai", "parser"], default="manual")
    q.add_argument("--model"); q.add_argument("--raw-page", type=int); q.add_argument("--confidence", type=float)
    q.add_argument("--evidence")
    q = as_.add_parser("delete"); q.add_argument("listing", type=int); q.add_argument("key")
    q.add_argument("--source", choices=["manual", "ai", "parser"], default="manual")

    p = sub.add_parser("cleanup-attrs", help="回填清除白名單外的 parser 導覽雜訊屬性")
    p.add_argument("--dry-run", action="store_true")

    p = sub.add_parser("ai", help="AI 重新解析快照")
    ais = p.add_subparsers(dest="action", required=True)
    q = ais.add_parser("prepare"); q.add_argument("listing", type=int); q.add_argument("--fields")
    q.add_argument("--out")
    q = ais.add_parser("extract"); q.add_argument("--listing", type=int, action="append")
    q.add_argument("--property", type=int); q.add_argument("--missing", help="處理還沒有這個屬性的頁面")
    q.add_argument("--fields", help="只抽這些欄位，逗號分隔"); q.add_argument("--limit", type=int, default=20)
    q.add_argument("--yes", action="store_true", help=f"確認呼叫超過 {ai.MAX_BATCH_WITHOUT_CONFIRM} 次")

    p = sub.add_parser("queue")
    qs = p.add_subparsers(dest="action", required=True)
    q = qs.add_parser("add"); q.add_argument("urls", nargs="*"); q.add_argument("--file")
    q.add_argument("--priority", type=int, default=crawl.PRIORITY_USER)
    qs.add_parser("status"); qs.add_parser("retry-failed"); qs.add_parser("clear-cooldown")
    p = sub.add_parser("seed")
    ss = p.add_subparsers(dest="action", required=True)
    q = ss.add_parser("add"); q.add_argument("url_template", help="列表頁網址，分頁處寫 {page}")
    q.add_argument("--pages", type=int, default=1)
    q.add_argument("--every", type=float, default=24, help="每幾小時重抓一次（預設 24）"); q.add_argument("--note")
    ss.add_parser("list")
    for a in ("enable", "disable"):
        q = ss.add_parser(a); q.add_argument("id", type=int)
    p = sub.add_parser("crawl", help="從佇列擷取一批（給排程用）")
    p.add_argument("--max-pages", type=int, default=40); p.add_argument("--max-minutes", type=float, default=25)
    p.add_argument("--refresh-days", type=float, default=14,
                   help="tier1 比較池抓過幾天要回頭更新（0 = 不更新；tier0 固定日更、tier2 不覆核）")
    p.add_argument("--delay", default="3,6", help="每頁間隔秒數「最短,最長」")
    p.add_argument("--max-photos", type=int, default=1, help="每頁抓取幾張照片（預設 1＝只抓封面照，Ed 12-04）")
    p.add_argument("--keep-photos", type=int, default=1, help="每頁落地幾張照片（預設 1＝只存封面照）")
    p.add_argument("--keep-html", action="store_true", help="快照保留瘦身版 HTML（預設不保留，Ed 12-04）")
    p.add_argument("--no-screenshot", action="store_true")
    p.add_argument("--save-dir", help="另存一份 snapshot JSON 的目錄（除錯用）")
    p.add_argument("--no-dedupe", action="store_true")
    p.add_argument("--quiet", action="store_true", help="沒有值得通知的變化時不輸出")
    p.add_argument("--notify", choices=["all", "errors"], default="all")
    p.add_argument("--headed", action="store_true")
    p = sub.add_parser("changes"); p.add_argument("--hours", type=float, default=24)
    sub.add_parser("sites")
    return ap


HANDLERS = {"fetch": cmd_fetch, "ingest": cmd_ingest, "inspect": cmd_inspect, "reparse": cmd_reparse,
            "compact": cmd_compact, "cleanup-attrs": cmd_cleanup_attrs,
            "snapshot": cmd_snapshot, "dedupe": cmd_dedupe, "show": cmd_show, "events": cmd_events, "gone": cmd_gone,
            "review": cmd_review, "dups": cmd_dups, "label": cmd_label, "decisions": cmd_decisions, "report": cmd_report,
            "search": cmd_search, "need": cmd_need, "attr": cmd_attr, "ai": cmd_ai, "queue": cmd_queue,
            "seed": cmd_seed, "crawl": cmd_crawl, "changes": cmd_changes, "sites": cmd_sites,
            "txn": cmd_txn, "watch": cmd_watch}


NO_DB = {"inspect", "sites"}      # 不需要開資料庫的指令


def main(argv=None) -> int:
    global OUT_JSON
    args = build_parser().parse_args(argv)
    OUT_JSON = args.json
    if args.cmd in NO_DB:
        return HANDLERS[args.cmd](None, args) or 0
    try:
        conn = db.connect(str(Path(args.db).expanduser()), args.data_dir)
    except db.SchemaVersionError as e:
        return fail(str(e))
    return HANDLERS[args.cmd](conn, args) or 0


if __name__ == "__main__":
    sys.exit(main())
