"""定時擷取：佇列、種子（列表頁）、被擋偵測、冷卻與重試。

設計成「每次只做一小批、可以被中斷、下次接著做」：
  - 每次 crawl 最多抓 max_pages 頁、最多跑 max_minutes 分鐘，適合每 1–2 小時排程一次。
  - 偵測到被擋（403/429、驗證碼頁）立刻停止，進入冷卻：連續第 1、2、3 次以上分別冷卻 2、6、24 小時。
  - 一般錯誤（逾時、空白頁）退避重試：1、2、4 小時後再試，4 次都失敗標記為 failed。
  - 物件下架（404、被轉址到列表頁、頁面寫已下架）分兩段確認：第一次標記 suspect，
    GONE_CONFIRM_HOURS 小時後再抓一次仍是下架才標記 gone，對應銷售頁面設為已下架，
    並立刻重算標的物的主要網址與狀態（還有其他頁面 → 換主要網址；都下架 → 推定成交）。
  - 物件頁會一併下載照片、保存全頁截圖（BrowserFetcher 的設定）。
  - 同一個資料庫同時只會有一個 crawl 在跑（鎖檔）。

所有時間以 UTC ISO 8601 字串儲存。
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from . import bff591, db, lifecycle, match, parsers, robots, spa591, store
from .query import lookup_listing

PRIORITY_USER = 10       # 使用者指定的網址
PRIORITY_LIST = 8        # 種子展開的列表頁
PRIORITY_DISCOVERED = 5  # 從列表頁發現的物件頁
PRIORITY_REFRESH = 1     # 定期回頭更新價格的舊物件

MAX_ATTEMPTS = 4
COOLDOWN_HOURS = [2, 6, 24]
MAX_CONSECUTIVE_ERRORS = 3   # 連續這麼多次連線錯誤就停止本次執行（多半是網路斷線）
LOCK_STALE_HOURS = 3
GONE_CONFIRM_HOURS = 6       # 第一次判定下架後，隔多久再確認一次
PRIORITY_CONFIRM = 9         # 下架確認的優先權

BLOCK_STATUS = {403, 429, 503}
BLOCK_RE = re.compile(r"captcha|recaptcha|驗證碼|我不是機器人|機器人驗證|access denied|too many requests|"
                      r"請求過於頻繁|存取被拒|just a moment|attention required|cf-chl", re.I)
GONE_STATUS = {404, 410}
GONE_RE = re.compile(r"物件已下架|此物件已(?:下架|成交|售出|出租|關閉)|物件不存在|查無此物件|"
                     r"找不到(?:此|該)物件|已結案")


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


# ------------------------------------------------------------------ 佇列

def enqueue(conn: sqlite3.Connection, urls, *, priority: int = PRIORITY_USER, seed_id: int | None = None,
            requeue_done: bool = True, now: datetime | None = None) -> dict:
    """加入佇列。物件頁會先標準化（去掉查詢參數），其他網址視為列表頁。

    requeue_done：已經抓過（done/gone/failed）的網址是否重新排入。使用者手動加入時為 True；
    從列表頁發現的連結為 False（避免每次都重抓）。"""
    now = now or utcnow()
    added = requeued = skipped = 0
    for raw in urls:
        raw = (raw or "").strip()
        if not raw or raw.startswith("#"):
            continue
        url = parsers.canonical_detail_url(raw)
        kind = "detail"
        if url is None:
            url, kind = raw, "list"
        row = conn.execute("SELECT status, priority FROM crawl_queue WHERE url = ?", (url,)).fetchone()
        if row is None:
            conn.execute("""INSERT INTO crawl_queue (url, kind, seed_id, priority, status, added_at)
                            VALUES (?,?,?,?, 'pending', ?)""", (url, kind, seed_id, priority, iso(now)))
            added += 1
        elif row["status"] in ("pending", "suspect"):
            if priority > row["priority"]:
                conn.execute("UPDATE crawl_queue SET priority = ? WHERE url = ?", (priority, url))
            skipped += 1
        elif requeue_done:
            conn.execute("""UPDATE crawl_queue SET status='pending', priority=?, attempts=0,
                            next_attempt_at=NULL, last_error=NULL WHERE url = ?""", (priority, url))
            requeued += 1
        else:
            skipped += 1
    conn.commit()
    return {"added": added, "requeued": requeued, "skipped": skipped}


def add_seed(conn, url_template: str, pages: int = 1, every_hours: float = 24, note: str | None = None) -> int:
    if pages > 1 and "{page}" not in url_template:
        raise ValueError("pages > 1 時，網址必須包含 {page}，例如 ...&page={page}")
    conn.execute("""INSERT INTO crawl_seed (url_template, pages, every_hours, note) VALUES (?,?,?,?)
                    ON CONFLICT(url_template) DO UPDATE SET pages=excluded.pages,
                    every_hours=excluded.every_hours, note=excluded.note, enabled=1""",
                 (url_template, pages, every_hours, note))
    conn.commit()
    return conn.execute("SELECT id FROM crawl_seed WHERE url_template = ?", (url_template,)).fetchone()[0]


def expand_seeds(conn, now: datetime, *, bff_expand: Callable | None = None,
                 bff_gate=None) -> int:
    """把到期的種子展開加入佇列。

    普通種子展開成列表頁網址；`bff591://` 種子直接走官方列表 API 分頁，
    把價格帶內所有掛牌的詳情頁網址一次排入（已抓過的不重排，Ed 2026-12-04）；
    `spa591rent://` 種子走 591 租屋列表 HTML 分頁（套件/車位，Ed 2026-12-06）。
    """
    n = 0
    for s in conn.execute("SELECT * FROM crawl_seed WHERE enabled = 1").fetchall():
        if s["last_run_at"] and datetime.fromisoformat(s["last_run_at"]) + \
                timedelta(hours=s["every_hours"]) > now:
            continue
        if s["url_template"].startswith("bff591://"):
            try:
                if bff_expand:
                    total, urls = bff_expand(s["url_template"])
                else:
                    gate = bff_gate if bff_gate is not None else robots.RobotsGate()
                    total, urls = bff591.detail_urls(bff591.params_from_template(s["url_template"]), gate=gate)
                res = enqueue(conn, urls, priority=PRIORITY_LIST, seed_id=s["id"],
                              requeue_done=False, now=now)
                n += res["added"]
                _set_state(conn, f"bff_seed_{s['id']}",
                           f"{iso(now)}：591 列表 {total} 筆，排入新網址 {res['added']}")
            except PermissionError as e:
                _set_state(conn, f"bff_seed_{s['id']}", f"{iso(now)}：{e}")
            conn.execute("UPDATE crawl_seed SET last_run_at = ? WHERE id = ?", (iso(now), s["id"]))
            continue
        if s["url_template"].startswith("spa591rent://"):
            # 591 租屋列表（SPA SSR HTML）：套件/車位全覆蓋（Ed 2026-12-06）
            try:
                gate = bff_gate if bff_gate is not None else robots.RobotsGate()
                total, urls = spa591.detail_urls(
                    spa591.params_from_template(s["url_template"]), gate=gate)
                res = enqueue(conn, urls, priority=PRIORITY_LIST, seed_id=s["id"],
                              requeue_done=False, now=now)
                n += res["added"]
                _set_state(conn, f"spa_seed_{s['id']}",
                           f"{iso(now)}：591 租屋列表找到 {total} 筆，排入新網址 {res['added']}")
            except PermissionError as e:
                _set_state(conn, f"spa_seed_{s['id']}", f"{iso(now)}：{e}")
            conn.execute("UPDATE crawl_seed SET last_run_at = ? WHERE id = ?", (iso(now), s["id"]))
            continue
        pages = range(1, s["pages"] + 1) if "{page}" in s["url_template"] else [None]
        urls = [s["url_template"].replace("{page}", str(p)) if p else s["url_template"] for p in pages]
        n += sum(enqueue(conn, urls, priority=PRIORITY_LIST, seed_id=s["id"], now=now).values())
        conn.execute("UPDATE crawl_seed SET last_run_at = ? WHERE id = ?", (iso(now), s["id"]))
    conn.commit()
    return n


REFRESH_TIER0_DAYS = 1    # 核心追蹤物件：固定日更（watch add --tier 0）
REFRESH_TIER0_CAP = 60    # 核心每日上限（目前標的 <10，留大餘裕；防異常膨脹）


def enqueue_refresh(conn, now: datetime, days: float, limit: int) -> int:
    """更新排入——分層（第一招「縮小需求面」，Ed 12-14 准）：

    tier 0 核心追蹤：固定每 REFRESH_TIER0_DAYS 天覆核（不受 days 參數影響）。
    tier 1 比較池：抓過超過 days 天（--refresh-days，預設 14）覆核，上限 limit。
    tier 2 長尾：不主動覆核——報告引用到时由 `watch sync-reports` 升入 tier 1。
    """
    if limit <= 0:
        return 0
    total = 0
    cutoff0 = iso(now - timedelta(days=REFRESH_TIER0_DAYS))
    cur = conn.execute(
        """UPDATE crawl_queue SET status='pending', priority=?, attempts=0, next_attempt_at=NULL
           WHERE url IN (SELECT q.url FROM crawl_queue q
                         JOIN listing l ON l.url = q.url
                         JOIN property p ON p.id = l.property_id
                         WHERE q.kind='detail' AND q.status='done' AND p.tier=0
                           AND q.done_at < ? ORDER BY q.done_at LIMIT ?)""",
        (PRIORITY_REFRESH, cutoff0, REFRESH_TIER0_CAP))
    total += cur.rowcount
    if days > 0:
        cutoff1 = iso(now - timedelta(days=days))
        cur = conn.execute(
            """UPDATE crawl_queue SET status='pending', priority=?, attempts=0, next_attempt_at=NULL
               WHERE url IN (SELECT q.url FROM crawl_queue q
                             JOIN listing l ON l.url = q.url
                             JOIN property p ON p.id = l.property_id
                             WHERE q.kind='detail' AND q.status='done' AND p.tier=1
                               AND q.done_at < ? ORDER BY q.done_at LIMIT ?)""",
            (PRIORITY_REFRESH, cutoff1, limit))
        total += cur.rowcount
    conn.commit()
    return total


def _pick_due(conn, now: datetime):
    """取件選擇：到期優先；全沒到期時補一筆最早退避的（idle fallback）。

    背景（12-09）：蜜罐 dead-id 重試風暴把上万筆正常項目的 next_attempt_at 退避到下午，
    早上開工「沒有到期項目」→ 83 秒自然收工 → 包裝迴圈誤判崩壞 sleep 600 空轉。
    補抓限制：距上次嘗試超過 HOUSEDB_IDLE_FALLBACK_GAP_MIN（預設 15）分鐘才補，
    避免對剛失敗的 URL 連打；只要還有到期件就永遠輪不到補抓，退避語意不變。
    """
    row = conn.execute(
        """SELECT url, status FROM crawl_queue WHERE status IN ('pending', 'suspect')
             AND (next_attempt_at IS NULL OR next_attempt_at <= ?)
           ORDER BY priority DESC, added_at, url LIMIT 1""", (iso(now),)).fetchone()
    if row is not None:
        return row
    gap = int(os.environ.get("HOUSEDB_IDLE_FALLBACK_GAP_MIN", "15"))
    return conn.execute(
        """SELECT url, status FROM crawl_queue WHERE status IN ('pending', 'suspect')
             AND (last_attempt_at IS NULL OR last_attempt_at <= ?)
           ORDER BY next_attempt_at, priority DESC, added_at, url LIMIT 1""",
        (iso(now - timedelta(minutes=gap)),)).fetchone()


def pick_next(conn, now: datetime, claim: bool = False):
    """取下一筆待抓。claim=True 時一步 UPDATE…RETURNING 原子認領（status→leased）：
    多工作程併行（`crawl --workers` 場景＝多個 crawl 行程共用同一庫）必須用 claim 取件，
    否則 SELECT+UPDATE 兩步會搶同一筆（12-06 Ed 提速 1200頁/時，多程併行改造）。"""
    if claim:
        # 先挑（不加鎖）再以 status 條件 UPDATE 搶佔：搶不到（已被別程認領，rowcount=0）就換下一筆。
        # 不用 UPDATE…RETURNING 是因為它回傳「更新後」的列，會把認領前的 pending/suspect
        # 狀態蓋掉——gone 二次確認等邏輯要看原狀態。
        for _ in range(100):
            row = _pick_due(conn, now)
            if row is None:
                return None
            cur = conn.execute(
                """UPDATE crawl_queue SET status='leased', attempts=attempts+1, last_attempt_at=?
                   WHERE url=? AND status IN ('pending', 'suspect')""", (iso(now), row["url"]))
            if cur.rowcount == 1:
                conn.commit()  # 認領立即寫入：抓頁期間不持鎖，多工作程才不會互鎖
                fresh = dict(conn.execute("SELECT * FROM crawl_queue WHERE url=?", (row["url"],)).fetchone())
                fresh["status"] = row["status"]  # 保留認領前狀態供 gone 二次確認等邏輯判別
                return fresh
        return None
    row = _pick_due(conn, now)
    if row is None:
        return None
    return conn.execute("SELECT * FROM crawl_queue WHERE url=?", (row["url"],)).fetchone()


def queue_status(conn, now: datetime | None = None) -> dict:
    now = now or utcnow()
    counts = {f"{r[0]}/{r[1]}": r[2] for r in conn.execute(
        "SELECT kind, status, COUNT(*) FROM crawl_queue GROUP BY kind, status")}
    due = conn.execute("""SELECT COUNT(*) FROM crawl_queue WHERE status IN ('pending', 'suspect')
                          AND (next_attempt_at IS NULL OR next_attempt_at <= ?)""", (iso(now),)).fetchone()[0]
    last = conn.execute("SELECT * FROM crawl_run ORDER BY id DESC LIMIT 1").fetchone()
    failed = [dict(r) for r in conn.execute(
        "SELECT url, attempts, last_error FROM crawl_queue WHERE status='failed' ORDER BY last_attempt_at DESC LIMIT 10")]
    seeds = [dict(r) for r in conn.execute("SELECT * FROM crawl_seed ORDER BY id")]
    return {"counts": counts, "due_now": due, "cooldown_until": cooldown_until(conn, now),
            "last_run": dict(last) if last else None, "recent_failed": failed, "seeds": seeds}


def retry_failed(conn) -> int:
    cur = conn.execute("""UPDATE crawl_queue SET status='pending', attempts=0, next_attempt_at=NULL
                          WHERE status='failed'""")
    conn.commit()
    return cur.rowcount


# ------------------------------------------------------------------ 冷卻與鎖

def _state(conn, key, default=None):
    r = conn.execute("SELECT value FROM crawl_state WHERE key = ?", (key,)).fetchone()
    return r[0] if r else default


def _set_state(conn, key, value):
    conn.execute("INSERT OR REPLACE INTO crawl_state (key, value) VALUES (?, ?)", (key, value))


def cooldown_until(conn, now: datetime) -> str | None:
    v = _state(conn, "cooldown_until")
    return v if v and datetime.fromisoformat(v) > now else None


def clear_cooldown(conn) -> None:
    conn.execute("DELETE FROM crawl_state WHERE key IN ('cooldown_until', 'consecutive_blocks')")
    conn.commit()


def _start_cooldown(conn, now: datetime) -> str:
    n = int(_state(conn, "consecutive_blocks", "0")) + 1
    until = iso(now + timedelta(hours=COOLDOWN_HOURS[min(n, len(COOLDOWN_HOURS)) - 1]))
    _set_state(conn, "consecutive_blocks", str(n))
    _set_state(conn, "cooldown_until", until)
    conn.commit()
    return until


class CrawlLock:
    """以鎖檔避免同一個資料庫同時跑兩個 crawl。超過 LOCK_STALE_HOURS 的鎖檔視為殘留，自動清除。"""

    def __init__(self, db_path: str):
        # 多工作程併行（12-06 提速）：每程設 HOUSEDB_WORKER=N 各持自己的鎖檔；
        # 佇列不搶同一筆改由 pick_next(claim=True) 原子認領保證。
        worker = os.environ.get("HOUSEDB_WORKER", "")
        self.path = Path(str(db_path) + ".crawl.lock" + (f".{worker}" if worker else ""))
        self.acquired = False

    def __enter__(self):
        if self.path.exists() and time.time() - self.path.stat().st_mtime > LOCK_STALE_HOURS * 3600:
            self.path.unlink(missing_ok=True)
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
            self.acquired = True
        except FileExistsError:
            self.acquired = False
        return self

    def __exit__(self, *exc):
        if self.acquired:
            self.path.unlink(missing_ok=True)


# ------------------------------------------------------------------ 判斷頁面狀態

def classify(snap: dict, kind: str) -> tuple[str, str]:
    """回傳 (狀態, 原因)。狀態：ok / blocked / gone / empty。"""
    status = snap.get("status")
    text = snap.get("text") or ""
    title = snap.get("title") or ""
    if status in BLOCK_STATUS:
        return "blocked", f"HTTP {status}"
    # 驗證碼字樣只在標題，或內文很短時才採信，避免一般頁面頁尾的字樣造成誤判
    if BLOCK_RE.search(title) or (len(text) < 2000 and BLOCK_RE.search(text)):
        return "blocked", "疑似驗證或阻擋頁面"
    if status in GONE_STATUS:
        return "gone", f"HTTP {status}"
    if kind == "detail":
        final = snap.get("final_url")
        if final and parsers.canonical_detail_url(final) != parsers.canonical_detail_url(snap["url"]):
            return "gone", f"轉址到 {final}"
    if kind == "detail" and len(text.strip()) < 50:
        return "empty", "頁面幾乎沒有文字"
    if kind == "list" and not snap.get("links") and len(text.strip()) < 50:
        return "empty", "列表頁沒有文字也沒有連結"   # 列表頁看連結，文字少不代表失敗
    return "ok", ""


# ------------------------------------------------------------------ 執行

def run(conn: sqlite3.Connection, fetcher_factory: Callable, *, db_path: str,
        max_pages: int = 40, max_minutes: float = 25, refresh_days: float = 7,
        save_dir: str | None = None, dedupe: bool = True, photos: bool = True,
        now_fn: Callable[[], datetime] = utcnow) -> dict:
    """執行一批擷取。fetcher_factory() 必須回傳 context manager，提供 fetch(url, scrolls=) -> snapshot。"""
    with CrawlLock(db_path) as lock:
        if not lock.acquired:
            return {"status": "locked", "note": "另一個 crawl 正在執行"}
        return _run(conn, fetcher_factory, max_pages=max_pages, max_minutes=max_minutes,
                    refresh_days=refresh_days, save_dir=save_dir, dedupe=dedupe, photos=photos, now_fn=now_fn)


def _run(conn, fetcher_factory, *, max_pages, max_minutes, refresh_days, save_dir, dedupe, photos,
         now_fn) -> dict:
    now = now_fn()
    cd = cooldown_until(conn, now)
    if cd:
        return {"status": "cooldown", "cooldown_until": cd}

    # 崩潰工作程的遺留leased回收（lease 超過 1 小時視為死認領）
    reclaimed = conn.execute(
        """UPDATE crawl_queue SET status='pending', next_attempt_at=NULL
           WHERE status='leased' AND last_attempt_at < ?""",
        (iso(now - timedelta(minutes=60)),)).rowcount
    if reclaimed:
        conn.commit()

    # 併行提速（12-08）：展開只做一次、由 1 號工（或獨跑）負責——4 工同展開
    # 會重複抓同一批列表頁，且 1 號工的展開長交易會把 2–4 號的連線寫入撞死
    # （12-08 實測 sqlite3.OperationalError: database is locked）。
    _worker = os.environ.get("HOUSEDB_WORKER", "")
    seeds_expanded = expand_seeds(conn, now) if _worker in ("", "1") else 0
    refreshed = enqueue_refresh(conn, now, refresh_days, max_pages)
    if pick_next(conn, now) is None:
        return {"status": "idle", "seeds_expanded": seeds_expanded, "refresh_queued": refreshed}

    run_id = conn.execute("INSERT INTO crawl_run (started_at, status) VALUES (?, 'running')",
                          (iso(now),)).lastrowid
    conn.commit()
    run_started = iso(now)
    out = {"status": "ok", "run_id": run_id, "pages_ok": 0, "pages_failed": 0, "discovered": 0,
           "new_listings": [], "price_changes": [], "gone": [], "suspect": [], "errors": [],
           "robots_paused": [], "photos": 0,
           "seeds_expanded": seeds_expanded, "refresh_queued": refreshed}
    started = time.monotonic()
    page_times: list[float] = []
    consecutive_errors = 0
    snap_dir = Path(save_dir).expanduser() if save_dir else None
    if snap_dir:
        snap_dir.mkdir(parents=True, exist_ok=True)

    with fetcher_factory() as fetcher:
        while out["pages_ok"] + out["pages_failed"] < max_pages:
            avg = sum(page_times) / len(page_times) if page_times else 0
            if (time.monotonic() - started + avg) / 60 > max_minutes:
                out["note"] = "已達時間上限，剩餘項目留到下次"
                break
            now = now_fn()
            item = pick_next(conn, now, claim=True)  # 原子認領：多工作程共用佇列不搶同一筆
            if item is None:
                break
            # 認領立即 commit：抓頁（數秒）期間不持有寫入交易，多工作程才不會互鎖
            conn.commit()
            url, kind = item["url"], item["kind"]
            t0 = time.monotonic()
            try:
                snap = fetcher.fetch(url, scrolls=4 if kind == "list" else 2)  # 詳情 2 捲觸發相簿 lazy-load
            except robots.RobotsBlockedError as e:
                # robots 擋下：不重試、不硬抓。暫停這個來源，交人工決定（決定紀錄 2026-12-04 第 4 條）
                _robots_pause(conn, item, now, e.rule, out)
                continue
            except Exception as e:
                page_times.append(time.monotonic() - t0)
                consecutive_errors += 1
                _retry_later(conn, item, now, f"{type(e).__name__}: {e}", out)
                if consecutive_errors >= MAX_CONSECUTIVE_ERRORS:
                    out["status"] = "error"
                    out["note"] = f"連續 {consecutive_errors} 次連線錯誤，停止本次執行（請檢查網路）"
                    break
                continue
            page_times.append(time.monotonic() - t0)
            consecutive_errors = 0

            state, reason = classify(snap, kind)
            if state == "blocked":
                # 被擋不算這個網址的失敗：退回 attempts，整個 crawl 進入冷卻
                conn.execute("UPDATE crawl_queue SET status='pending', attempts = attempts - 1 WHERE url = ?", (url,))
                out["status"] = "blocked"
                out["cooldown_until"] = _start_cooldown(conn, now)
                out["note"] = f"{url}：{reason}"
                break
            if snap_dir:
                name = re.sub(r"[^0-9A-Za-z]+", "_", url.split("://", 1)[-1])[:120]
                plain, _ = store.split_binary(snap)
                (snap_dir / f"{name}.json").write_text(json.dumps(plain, ensure_ascii=False), encoding="utf-8")

            if state == "empty":
                _retry_later(conn, item, now, reason, out)
            elif kind == "list":
                found = parsers.extract_detail_links(snap.get("links", []))
                res = enqueue(conn, found, priority=PRIORITY_DISCOVERED, seed_id=item["seed_id"],
                              requeue_done=False, now=now)
                out["discovered"] += res["added"]
                _done(conn, url, now)
                out["pages_ok"] += 1
                if not found:
                    out["errors"].append({"url": url, "error": "列表頁沒有找到任何物件連結"})
            elif state == "gone":
                _gone_or_suspect(conn, item, now, reason, out)
                out["pages_ok"] += 1
            else:
                _ingest_detail(conn, item, snap, now, out, fetcher if photos else None)

    if out["status"] == "ok":
        _set_state(conn, "consecutive_blocks", "0")   # 順利跑完一批，冷卻時間從頭計算
    if dedupe and (out["new_listings"] or out["price_changes"] or out["gone"]):
        out["dedupe"] = match.run(conn, db.load_listings(conn), at=iso(now_fn()))
    # 本次執行期間發生的標的物事件（主要網址替換、推定成交、重新上架）
    out["events"] = [e for e in lifecycle.events(conn, since=run_started,
                                                 types=("primary_changed", "presumed_sold",
                                                        "presumed_rented", "relisted"))]
    conn.execute(
        """UPDATE crawl_run SET finished_at=?, status=?, pages_ok=?, pages_failed=?, discovered=?,
               new_listings=?, price_changes=?, gone=?, photos=?, note=? WHERE id=?""",
        (iso(now_fn()), out["status"], out["pages_ok"], out["pages_failed"], out["discovered"],
         len(out["new_listings"]), len(out["price_changes"]), len(out["gone"]), out["photos"],
         out.get("note"), run_id))
    conn.commit()
    out["queue_due"] = conn.execute(
        "SELECT COUNT(*) FROM crawl_queue WHERE status='pending'").fetchone()[0]
    return out


def _done(conn, url, now):
    conn.execute("""UPDATE crawl_queue SET status='done', done_at=?, last_error=NULL,
                    next_attempt_at=NULL WHERE url=?""", (iso(now), url))
    conn.commit()


def _retry_later(conn, item, now, error, out):
    attempts = item["attempts"]  # claim 取件時已 +1（RETURNING 回傳新值）
    if attempts >= MAX_ATTEMPTS:
        conn.execute("UPDATE crawl_queue SET status='failed', last_error=? WHERE url=?", (error, item["url"]))
    else:
        nxt = iso(now + timedelta(hours=2 ** (attempts - 1)))
        conn.execute("""UPDATE crawl_queue SET status='pending', next_attempt_at=?, last_error=? WHERE url=?""",
                     (nxt, error, item["url"]))
    conn.commit()
    out["pages_failed"] += 1
    out["errors"].append({"url": item["url"], "error": error, "attempts": attempts})


def _robots_pause(conn, item, now, rule, out):
    """robots.txt 不允許：網址標記 paused、停用所屬種子，等人決定後才恢復。
    不算失敗、不進冷卻、不重試——這是政策問題，不是網路問題。"""
    url = item["url"]
    error = f"robots_disallowed: {rule}"
    conn.execute("UPDATE crawl_queue SET status='paused', last_error=?, next_attempt_at=NULL WHERE url=?",
                 (error, url))
    seed_id = item["seed_id"]
    if seed_id:
        conn.execute("UPDATE crawl_seed SET enabled = 0 WHERE id = ?", (seed_id,))
    conn.commit()
    out["robots_paused"].append({"url": url, "rule": rule, "seed_id": seed_id})
    out["note"] = (out.get("note", "") + f"；{url} 被 robots.txt 擋下，已暫停"
                   if out.get("note") else f"{url} 被 robots.txt 擋下，已暫停這個來源，等人工決定").strip("；")


def _gone_or_suspect(conn, item, now, reason, out):
    """下架兩段確認：第一次只標記 suspect，隔 GONE_CONFIRM_HOURS 小時再抓；第二次仍下架才確定。"""
    url = item["url"]
    if item["status"] != "suspect":
        conn.execute("""UPDATE crawl_queue SET status='suspect', priority=?, next_attempt_at=?, last_error=?
                        WHERE url=?""",
                     (PRIORITY_CONFIRM, iso(now + timedelta(hours=GONE_CONFIRM_HOURS)), reason, url))
        conn.commit()
        out["suspect"].append({"url": url, "reason": reason})
        return
    _mark_gone(conn, url, now, reason, out)


def _mark_gone(conn, url, now, reason, out):
    conn.execute("UPDATE crawl_queue SET status='gone', done_at=?, last_error=? WHERE url=?",
                 (iso(now), reason, url))
    rows = lookup_listing(conn, url=url)
    for r in rows:
        db.mark_gone(conn, r["id"], iso(now), reason)
    pids = sorted({r["property_id"] for r in rows if r["property_id"]})
    conn.commit()
    if pids:
        lifecycle.refresh(conn, pids, at=iso(now))   # 換主要網址，或推定成交
    out["gone"].append({"url": url, "reason": reason, "listing_ids": [r["id"] for r in rows],
                        "property_ids": pids})


def _ingest_detail(conn, item, snap, now, out, fetcher=None):
    url = item["url"]
    try:
        d = parsers.parse(snap)
    except Exception as e:
        # 解析錯誤是程式問題，重試也不會好：直接標記 failed，交給 listing-parser-authoring
        conn.execute("UPDATE crawl_queue SET status='failed', last_error=? WHERE url=?",
                     (f"parse {type(e).__name__}: {e}", url))
        conn.commit()
        out["pages_failed"] += 1
        out["errors"].append({"url": url, "error": f"parse {type(e).__name__}: {e}", "parser": True})
        return
    if d["price"] is None and GONE_RE.search(snap.get("text") or ""):
        _gone_or_suspect(conn, item, now, "頁面顯示物件已下架或成交", out)
        out["pages_ok"] += 1
        return
    prev = conn.execute(
        """SELECT l.id, l.property_id, l.is_active, (SELECT price FROM listing_snapshot WHERE listing_id=l.id
                         ORDER BY fetched_at DESC, id DESC LIMIT 1) AS price
           FROM listing l WHERE l.source=? AND l.source_id=?""",
        (d["source"], d["source_id"])).fetchone()
    raw_id = db.save_raw(conn, snap)
    lid = db.upsert_listing(conn, d, snap.get("fetched_at") or iso(now), raw_id)
    if fetcher is not None and hasattr(fetcher, "fetch_photos"):
        try:
            out["photos"] += db.add_photos(conn, lid, fetcher.fetch_photos(snap), raw_id,
                                         keep=getattr(fetcher, "keep_photos", 1))
        except Exception as e:
            out["errors"].append({"url": url, "error": f"照片下載失敗：{type(e).__name__}: {e}"})
    _done(conn, url, now)
    out["pages_ok"] += 1
    if prev is not None and prev["property_id"] and not prev["is_active"]:
        lifecycle.refresh(conn, [prev["property_id"]], at=iso(now))     # 之前判定下架，現在又出現
    if prev is None:
        out["new_listings"].append({"listing_id": lid, "source": d["source"], "source_id": d["source_id"],
                                    "price": d["price"]})
    elif d["price"] and prev["price"] and d["price"] != prev["price"]:
        out["price_changes"].append({"listing_id": lid, "source": d["source"], "source_id": d["source_id"],
                                     "old": prev["price"], "new": d["price"]})
        lifecycle.record_price_change(conn, prev["property_id"], lid, prev["price"], d["price"], iso(now))
        conn.commit()
    missing = [k for k in ("price", "building_ping") if d.get(k) is None]
    if missing:
        out["errors"].append({"url": url, "error": f"缺少關鍵欄位 {missing}", "parser": True})


# ------------------------------------------------------------------ 變化摘要

def changes(conn: sqlite3.Connection, hours: float = 24, now: datetime | None = None) -> dict:
    """過去 hours 小時內的變化：新刊登、價格變動、下架、擷取狀況、待審核數。"""
    now = now or utcnow()
    since = iso(now - timedelta(hours=hours))
    new = [dict(r) for r in conn.execute(
        """SELECT l.id listing_id, l.source, l.source_id, l.listing_type, l.property_id, l.url,
                  (SELECT price FROM listing_snapshot WHERE listing_id=l.id
                   ORDER BY fetched_at DESC, id DESC LIMIT 1) price,
                  (SELECT COUNT(*) FROM listing o WHERE o.property_id = l.property_id) n_listings
           FROM listing l WHERE l.first_seen >= ? ORDER BY l.first_seen""", (since,))]
    price = [dict(r) for r in conn.execute(
        """WITH s AS (SELECT listing_id, fetched_at, price,
                             LAG(price) OVER (PARTITION BY listing_id ORDER BY fetched_at, id) AS prev
                      FROM listing_snapshot)
           SELECT l.id listing_id, l.source, l.source_id, l.listing_type, l.property_id, l.url,
                  s.prev AS old, s.price AS new, s.fetched_at
           FROM s JOIN listing l ON l.id = s.listing_id
           WHERE s.fetched_at >= ? AND s.prev IS NOT NULL AND s.price IS NOT NULL AND s.price != s.prev
           ORDER BY (s.price - s.prev) * 1.0 / s.prev""", (since,))]
    gone = [dict(r) for r in conn.execute(
        """SELECT l.url, l.gone_at done_at, l.gone_reason reason, l.id listing_id, l.source, l.source_id,
                  l.property_id FROM listing l WHERE l.is_active = 0 AND l.gone_at >= ?""", (since,))]
    events = lifecycle.events(conn, since=since, types=("primary_changed", "presumed_sold",
                                                        "presumed_rented", "relisted"))
    runs = conn.execute(
        """SELECT COUNT(*) n, COALESCE(SUM(pages_ok),0) ok, COALESCE(SUM(pages_failed),0) failed,
                  COALESCE(SUM(discovered),0) discovered,
                  COALESCE(SUM(status='blocked'),0) blocked, COALESCE(SUM(status='error'),0) errors
           FROM crawl_run WHERE started_at >= ?""", (since,)).fetchone()
    review = conn.execute(
        """SELECT COUNT(*) FROM match_pair p
           WHERE ((p.score >= ? AND p.score < ?) OR json_extract(p.detail, '$.group_conflict') = 1)
             AND NOT EXISTS (SELECT 1 FROM match_decision d WHERE d.a=p.a AND d.b=p.b)""",
        (match.REVIEW_MIN, match.AUTO_MERGE)).fetchone()[0]
    parser_failed = conn.execute(
        "SELECT COUNT(*) FROM crawl_queue WHERE status='failed' AND last_error LIKE 'parse%'").fetchone()[0]
    return {"since": since, "hours": hours, "new_listings": new, "price_changes": price, "gone": gone,
            "events": events,
            "crawl": dict(runs), "needs_review": review, "parser_failed": parser_failed,
            "cooldown_until": cooldown_until(conn, now),
            "queue_pending": conn.execute("SELECT COUNT(*) FROM crawl_queue WHERE status='pending'").fetchone()[0]}
