"""更新分層管理（第一招「縮小需求面」，Ed 2026-12-14 准）。

分層目的：覆核流量決定被擋風險。全庫 1.6 萬刊登以 7 天輪覆核 ≈ 2,400 頁/日，
591 已從 12-12 起擋鎖；實際上會被使用的只有「追蹤中的物件」與「報告引用過的
比較對象」。分層後（tier0 日更＋tier1 週期覆核）總量 ≈ 300 頁/日。

tier 語意：
  0 核心追蹤 ——  watchdog 標的（1122A/1114D/5A 等），每天覆核
  1 比較池   ——  近 30 日任務報告引用過的掛牌，依 --refresh-days（預設 14 天）覆核
  2 長尾     ——  不主動覆核；報告引用到時經 sync-reports 升入 1

代碼來源以「報告裡出現的 591 詳情頁 URL」為準（比全文正則精準——實測全文抽
12,005 碼 vs URL 級 3,684 碼）；同一掛牌換代碼時以 listing.source_id 對應。
"""
from __future__ import annotations

import re
import time
from datetime import datetime, timezone
from pathlib import Path

# 任務報告目錄（新增任務報告目錄時在此登記）
REPORT_DIRS: tuple = (
    "~/HousePurchase",   # 任務3 系列（正常售房屋/地）
    "~/Task1127A",       # 1127A 合江街圈
    "~/Task5/out",       # 5A 低單價公寓
    "~/共同任務A",        # 界域相關
)
REPORT_SUFFIXES = (".md", ".txt", ".kml", ".json")
BAK_HINTS = ("bak", "data_bak")            # 檔名/路徑含這些字樣視為備份，跳過

# 591 詳情頁：sale.591.com.tw/home/house/detail/2/<id>.html、land.591.com.tw/sale/<id>…
URL_591 = re.compile(
    r"591\.com\.tw/[a-z]+/(?:house/detail/\d/|sale/|rent/)(\d{7,9})")


def extract_report_codes(days: int = 30, now_ts: float | None = None) -> set[str]:
    """從近 days 日的任務報告檔案抽 591 掛牌代碼（URL 級，避免全文誤擷）。"""
    now_ts = now_ts or time.time()
    cutoff = now_ts - days * 86400
    codes: set[str] = set()
    for base in REPORT_DIRS:
        root = Path(base).expanduser()
        if not root.is_dir():
            continue
        for f in root.rglob("*"):
            if not f.is_file() or f.suffix not in REPORT_SUFFIXES:
                continue
            low = str(f).lower()
            if any(h in low for h in BAK_HINTS):
                continue
            try:
                if f.stat().st_mtime < cutoff:
                    continue
                codes.update(URL_591.findall(f.read_text(errors="ignore")))
            except OSError:
                continue
    return codes


def _set_tier(conn, property_ids, tier: int, now_iso: str) -> int:
    n = 0
    for pid in property_ids:
        cur = conn.execute(
            "UPDATE property SET tier=?, tier_updated_at=? "
            "WHERE id=? AND tier <> ?", (tier, now_iso, pid, tier))
        n += cur.rowcount
    conn.commit()
    return n


def sync_tiers(conn, *, days: int = 30, source: str = "591",
               now_iso: str | None = None) -> dict:
    """報告引用過的掛牌 → tier 1（已是 0 的核心維持不動）。回統計。"""
    now_iso = now_iso or datetime.now(timezone.utc).isoformat(timespec="seconds")
    codes = extract_report_codes(days=days)
    matched, already0, promoted = 0, 0, 0
    pids, unmatched = [], []
    for code in codes:
        row = conn.execute(
            """SELECT p.id, p.tier FROM listing l JOIN property p ON p.id = l.property_id
               WHERE l.source=? AND l.source_id=? AND l.duplicated=0
               ORDER BY l.duplicated LIMIT 1""", (source, code)).fetchone()
        if row is None:
            unmatched.append(code)
            continue
        matched += 1
        if row[1] == 0:
            already0 += 1
        else:
            pids.append(row[0])
    promoted = _set_tier(conn, pids, 1, now_iso)
    return {"codes": len(codes), "matched": matched, "promoted": promoted,
            "already_core": already0, "unmatched": len(unmatched)}


def add_watch(conn, *, source: str, source_id: str, tier: int,
              now_iso: str | None = None) -> dict:
    """把既有刊登的標的物設為指定 tier（watchdog 標的用 tier 0）。"""
    now_iso = now_iso or datetime.now(timezone.utc).isoformat(timespec="seconds")
    row = conn.execute(
        """SELECT p.id, p.tier FROM listing l JOIN property p ON p.id = l.property_id
           WHERE l.source=? AND l.source_id=? AND l.duplicated=0 LIMIT 1""",
        (source, source_id)).fetchone()
    if row is None:
        return {"ok": False, "source_id": source_id,
                "error": f"資料庫找不到刊登 {source}:{source_id}（先 fetch 再標）"}
    changed = _set_tier(conn, [row[0]], tier, now_iso)
    return {"ok": True, "property_id": row[0], "tier": tier, "changed": changed}


def tier_stats(conn) -> dict:
    rows = conn.execute(
        "SELECT tier, COUNT(*) FROM property WHERE duplicated=0 GROUP BY tier").fetchall()
    return {str(t): n for t, n in rows}
